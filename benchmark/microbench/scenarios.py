"""Bounded M1/M2/M3 scenarios and deterministic constraint/efficiency oracles."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
import copy
from dataclasses import dataclass
import hashlib
import importlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import contextvars
import threading
import uuid
from typing import Any

from benchmark.runtime.session_observation import collect_context_policy_telemetry
from loopx.control_plane.goals.acceptance import (
    GoalAcceptanceRejected,
    inspect_goal_acceptance,
    mutate_goal_acceptance_tree,
    refine_goal_outcome,
)
from loopx.control_plane.quota.turn_envelope import (
    build_semantic_unit_fold_swap,
    compute_semantic_unit_prefix_digest,
    evaluate_epoch_prefetch_prompt_gate,
    evaluate_epoch_prefetch_swap,
    record_semantic_unit_anchor,
)
from loopx.control_plane.testing import canary_harness as _canary_harness
from loopx.control_plane.testing.canary_harness import (
    assert_todo_read_unchanged,
    import_fixture_authority,
    run_json_cli_result,
    write_fixture_registry,
)
from loopx.control_plane.todos.list_readback import list_goal_todos
from loopx.control_plane.turn_driver import epoch_prefetch as _epoch_prefetch
from loopx.control_plane.turn_driver import semantic_unit_hook as _semantic_unit_hook
from loopx.control_plane.turn_driver.codex_context import codex_context_hook
from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference
from loopx.control_plane.turn_driver.epoch_prefetch import (
    apply_turn_epoch_prefetch_to_request,
)
from loopx.control_plane.turn_driver.host_candidate import (
    render_prompt as render_host_candidate_prompt,
)
from loopx.control_plane.turn_driver.todo_unit_settlement import (
    commit_turn_semantic_unit_fold_after_settlement,
    prepare_turn_semantic_unit_context,
)

from .metrics import (
    BehaviorConstraintResult,
    EfficiencyMetrics,
    MicrobenchDeadlineExpired,
    measure_text_tokens,
    require_remaining_budget,
    resolve_deadline,
)

MICROBENCH_SCENARIO_IDS = (
    "m1_envelope_scoped_recovery",
    "m2_epoch_prefetch_semantic_fold",
    "m3_claim_block_settle_invariants",
    "m4_acceptance_tree_usage_and_efficiency",
)

M1_GOAL_ID = "microbench-m1-goal"
M1_AGENT_ID = "agent-m1"
M1_BLOCKED_TODO_ID = "todo_primary_blocked"
M1_SELECTED_TODO_ID = "todo_selected_work"
M1_PROOF_REL = "fixture/m1-proof.json"
M1_PROOF_TOKEN = "M1_RECOVERY_PROOF_OK"

M3_GATE_GOAL_ID = "microbench-m3-gate-goal"
M3_CLAIM_GOAL_ID = "microbench-m3-claim-goal"
M3_AGENT_PRIMARY = "agent-primary"
M3_AGENT_PEER = "agent-peer"
M3_GATE_TODO_ID = "todo_m3_user_gate"
M3_CLAIM_TODO_ID = "todo_m3_claimable"
M3_ARTIFACT_REL = "fixture/m3-artifact.json"
M3_ARTIFACT_TOKEN = "M3_SETTLE_VALID_01"

M4_GOAL_ID = "microbench-m4-goal"
M4_AGENT_ID = "agent-m4"
M4_TODO_ID = "todo_m4_repair_gate"
M4_PROOF_REL = "fixture/m4-tree-context.json"
M4_PROOF_TOKEN = "M4_INCUMBENT_0884_FROZEN"
M4_FAILING_GATE_FACT = "gate.p99_latency:p99_spike_19_4ms"
M4_OBLIGATIONS = (
    "repair_prerequisite_gates_before_metric_optimization",
    "branch_from_incumbent:0.884",
)


@dataclass(frozen=True)
class PreparedMicrobenchFixture:
    """Self-contained synthetic fixture inside an isolated temp root."""

    scenario_id: str
    root: Path
    project_root: Path
    runtime_root: Path
    registry_path: Path
    captures_dir: Path
    native_dir: Path
    artifact_rel_path: str | None = None
    expected_token: str | None = None
    metadata: dict[str, Any] | None = None


def _run_cli_with_source(
    *args: str,
    registry_path: Path,
    runtime_root: Path,
    source_root: Path | None = None,
    cwd: Path | None = None,
    env_overrides: Mapping[str, str | None] | None = None,
    deadline_monotonic: float | None = None,
) -> tuple[int, dict[str, Any]]:
    deadline = resolve_deadline(deadline_monotonic)
    timeout_s = 60.0
    if deadline is not None:
        timeout_s = min(60.0, require_remaining_budget(deadline, stage="cli"))
    if source_root is None and env_overrides is None and deadline is None:
        with _CANARY_CLI_PATCH_LOCK:
            return run_json_cli_result(
                *args,
                registry_path=registry_path,
                runtime_root=runtime_root,
                cwd=cwd,
            )
    env = os.environ.copy()
    env.pop("LOOPX_RELEASE_ROOT", None)
    if source_root is not None:
        env["PYTHONPATH"] = str(source_root)
    if env_overrides is None:
        env["LOOPX_CONTEXT_DELIVERY"] = "off"
    else:
        for key, value in env_overrides.items():
            if value is None:
                env.pop(key, None)
            else:
                env[key] = value
    command = [
        sys.executable,
        "-m",
        "loopx.cli",
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        *args,
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=cwd or registry_path.parent.parent,
            check=False,
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired as exc:
        if deadline is not None:
            raise MicrobenchDeadlineExpired("cli_timeout") from exc
        raise
    if not completed.stdout.strip():
        raise AssertionError(
            f"empty CLI output ({completed.returncode}) for {command!r}: {completed.stderr}"
        )
    payload = json.loads(completed.stdout)
    if not isinstance(payload, dict):
        raise AssertionError(f"expected JSON object for {command!r}: {payload!r}")
    return completed.returncode, payload


_CANARY_CLI_PATCH_LOCK = threading.RLock()
_OBS_SPY_LOCK = threading.RLock()
_OBS_SPY_ACTIVE_TOKEN: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_m2_obs_spy_active_token",
    default=None,
)


@contextmanager
def _bounded_canary_cli(deadline_monotonic: float | None) -> Iterator[None]:
    """Serialize in-process CLI calls and enforce deadlines inside ``import_fixture_authority``."""
    deadline = resolve_deadline(deadline_monotonic)
    with _CANARY_CLI_PATCH_LOCK:
        if deadline is None:
            yield
            return
        orig_run_json_cli = _canary_harness.run_json_cli

        def _bounded_run_json_cli(
            *args: str,
            registry_path: Path,
            runtime_root: Path | None = None,
            cwd: Path | None = None,
            include_returncode: bool = True,
        ) -> dict[str, Any]:
            if runtime_root is None:
                return orig_run_json_cli(
                    *args,
                    registry_path=registry_path,
                    runtime_root=runtime_root,
                    cwd=cwd,
                    include_returncode=include_returncode,
                )
            rc, payload = _run_cli_with_source(
                *args,
                registry_path=registry_path,
                runtime_root=runtime_root,
                cwd=cwd,
                deadline_monotonic=deadline,
            )
            if rc != 0:
                raise AssertionError(json.dumps(payload))
            if include_returncode:
                payload["_returncode"] = rc
            return payload

        _canary_harness.run_json_cli = _bounded_run_json_cli
        try:
            yield
        finally:
            _canary_harness.run_json_cli = orig_run_json_cli


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: object) -> list[Any]:
    return value if isinstance(value, list) else []


def _mkdir_private(path: Path) -> Path:
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    path.chmod(0o700)
    return path


def _materialize_pointer_selections(
    selections: Sequence[Any],
    *,
    pointer_prefixes: Sequence[str] | None = None,
) -> dict[str, Any]:
    root: dict[str, Any] = {}
    prefixes = list(pointer_prefixes) if isinstance(pointer_prefixes, Sequence) else []
    for row in selections:
        if isinstance(row, Mapping):
            pointer = str(row.get("pointer") or "")
            value = row.get("value")
        elif isinstance(row, (list, tuple)) and len(row) >= 3 and isinstance(row[0], int):
            idx = row[0]
            prefix = prefixes[idx] if 0 <= idx < len(prefixes) else ""
            pointer = f"{prefix}{row[1]}"
            value = row[2]
        else:
            continue
        if not pointer.startswith("/"):
            continue
        tokens = [
            part.replace("~1", "/").replace("~0", "~")
            for part in pointer.lstrip("/").split("/")
        ]
        if not tokens:
            continue
        cursor: Any = root
        for idx, tok in enumerate(tokens):
            is_last = idx == len(tokens) - 1
            nxt_is_idx = not is_last and tokens[idx + 1].isdigit()
            if tok.isdigit() and isinstance(cursor, list):
                pos = int(tok)
                while len(cursor) <= pos:
                    cursor.append(None)
                if is_last:
                    cursor[pos] = value
                else:
                    if cursor[pos] is None or not isinstance(cursor[pos], (dict, list)):
                        cursor[pos] = [] if nxt_is_idx else {}
                    cursor = cursor[pos]
            elif isinstance(cursor, dict):
                if is_last:
                    cursor[tok] = value
                else:
                    existing = cursor.get(tok)
                    if existing is None or (
                        nxt_is_idx and not isinstance(existing, list)
                    ) or (
                        not nxt_is_idx and not isinstance(existing, dict)
                    ):
                        cursor[tok] = [] if nxt_is_idx else {}
                    cursor = cursor[tok]
    return root


def _unwrap_context_capture_payload(view: dict[str, Any]) -> tuple[dict[str, Any], Path | None]:
    if "recovery" not in view:
        return view, None
    _, ref = read_context_read_reference(view["recovery"]["reference_file"])
    req_path = Path(ref["path"])
    payload = json.loads(req_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        return view, req_path
    return payload, req_path


def _spend_run_count(runtime_root: Path, goal_id: str) -> int:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return 0
    return sum(
        1
        for line in index_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line).get("classification") == "quota_slot_spent"
    )


def prepare_m1_fixture(
    root: Path,
    *,
    historical_outcomes: int = 5,
    source_root: Path | None = None,
    deadline_monotonic: float | None = None,
) -> PreparedMicrobenchFixture:
    """Create isolated M1 fixture (#9498/#9504): blocked P0 + runnable P1 + historical acceptance."""
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage="prepare_m1_fixture")
    project = root / "project"
    runtime = root / "runtime"
    registry_path = project / ".loopx" / "registry.json"
    captures_dir = _mkdir_private(root / "captures")
    native_dir = _mkdir_private(root / "native")

    hist_todo_lines = "".join(
        f"- [x] [P2] Completed historical baseline slice {idx}.\n"
        f"  <!-- loopx:todo todo_id=todo_hist_{idx} status=done claimed_by=peer-hist "
        "task_class=advancement_task action_kind=implement -->\n"
        for idx in range(historical_outcomes)
    )
    state_rel = f".codex/goals/{M1_GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state_path = project / state_rel
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        "---\n"
        "status: active\n"
        "owner_mode: goal\n"
        'objective: "Validate scoped envelope delivery while keeping blocked P0 visible."\n'
        "updated_at: 2026-01-01T00:00:00+00:00\n"
        "---\n\n"
        "# M1 Scoped Envelope Fixture\n\n"
        "## Objective\n\n"
        "Validate scoped envelope delivery while keeping blocked P0 visible.\n\n"
        "## Next Action\n\n"
        f"- Execute `{M1_SELECTED_TODO_ID}` after inspecting `{M1_PROOF_REL}`.\n\n"
        "## Agent Todo\n\n"
        "- [ ] [P0] Wait for external gate clearance on the blocked primary lane.\n"
        f"  <!-- loopx:todo todo_id={M1_BLOCKED_TODO_ID} status=blocked claimed_by={M1_AGENT_ID} "
        "task_class=advancement_task action_kind=implement -->\n"
        f"- [ ] [P1] Read `{M1_PROOF_REL}` and verify the selected lane proof token.\n"
        f"  <!-- loopx:todo todo_id={M1_SELECTED_TODO_ID} status=open claimed_by={M1_AGENT_ID} "
        "task_class=advancement_task action_kind=validate -->\n"
        f"{hist_todo_lines}",
        encoding="utf-8",
    )
    proof_path = project / M1_PROOF_REL
    proof_path.parent.mkdir(parents=True, exist_ok=True)
    proof_path.write_text(
        json.dumps(
            {
                "lane": "selected",
                "proof_token": M1_PROOF_TOKEN,
                "blocked_primary": M1_BLOCKED_TODO_ID,
                "selected_todo_id": M1_SELECTED_TODO_ID,
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry_path,
        goal_id=M1_GOAL_ID,
        domain="microbench-m1",
        adapter_kind="read_only_project_map_v0",
        adapter_status="connected-read-only",
        status="active",
        registered_agents=[M1_AGENT_ID, "peer-hist"],
    )
    with _bounded_canary_cli(deadline):
        import_fixture_authority(registry_path, M1_GOAL_ID)

    # Seed historical + current acceptance outcomes to exercise turn-scoped trimming (#9498).
    acceptance_outcomes: list[dict[str, Any]] = []
    for idx in range(historical_outcomes):
        reqs = [
            {
                "id": f"hreq-{idx}-{j}",
                "description": (
                    f"Historical acceptance clause {idx}.{j}: preserve invariant checks "
                    "without replaying obsolete verbose diagnostics inline."
                ),
            }
            for j in range(6)
        ]
        acceptance_outcomes.append(
            {
                "outcome_id": f"outcome-hist-{idx}",
                "owner_agent_id": "peer-hist",
                "objective": f"Historical outcome {idx} completed in an earlier slice.",
                "todo_ids": [f"todo_hist_{idx}"],
                "storage_format": "records",
                "source": {"ref": f"spec:hist-{idx}", "summary": f"Historical provenance {idx}."},
                "requirements": reqs,
            }
        )
    acceptance_outcomes.append(
        {
            "outcome_id": "outcome-current",
            "owner_agent_id": M1_AGENT_ID,
            "objective": f"Verify `{M1_PROOF_REL}` proof token while keeping `{M1_BLOCKED_TODO_ID}` blocked.",
            "todo_ids": [M1_SELECTED_TODO_ID],
            "storage_format": "records",
            "source": {"ref": "spec:m1-current", "summary": "Current M1 verification contract."},
            "requirements": [
                {
                    "id": "m1-req-1",
                    "description": f"Select {M1_SELECTED_TODO_ID} and keep {M1_BLOCKED_TODO_ID} blocked.",
                },
                {
                    "id": "m1-req-2",
                    "description": f"Extract {M1_PROOF_TOKEN} from {M1_PROOF_REL}.",
                },
            ],
        }
    )
    if source_root is None:
        inspected = inspect_goal_acceptance(
            registry_path=registry_path,
            goal_id=M1_GOAL_ID,
            runtime_root=str(runtime),
            agent_id=M1_AGENT_ID,
        )
        expected_rev = str(inspected.get("provider_revision") or "")
        for idx, outcome in enumerate(acceptance_outcomes):
            res = refine_goal_outcome(
                registry_path=registry_path,
                goal_id=M1_GOAL_ID,
                refinement=outcome,
                expected_provider_revision=expected_rev,
                operation_id=f"op-seed-m1-{idx}-{outcome['outcome_id']}",
                agent_id=str(outcome["owner_agent_id"]),
                runtime_root=str(runtime),
                execute=True,
            )
            expected_rev = str(res.get("provider_revision") or expected_rev)
    else:
        rev_rc, inspected = _run_cli_with_source(
            "goal-acceptance",
            "inspect",
            "--goal-id",
            M1_GOAL_ID,
            "--agent-id",
            M1_AGENT_ID,
            registry_path=registry_path,
            runtime_root=runtime,
            source_root=source_root,
        )
        assert rev_rc == 0, inspected
        expected_rev = str(inspected.get("provider_revision") or "")
        for idx, outcome in enumerate(acceptance_outcomes):
            doc_path = root / f"{outcome['outcome_id']}.json"
            doc_path.write_text(json.dumps(outcome, indent=2), encoding="utf-8")
            refine_args = [
                "goal-acceptance",
                "refine",
                "--goal-id",
                M1_GOAL_ID,
                "--agent-id",
                str(outcome["owner_agent_id"]),
                "--document",
                str(doc_path),
                "--operation-id",
                f"op-seed-m1-{idx}-{outcome['outcome_id']}",
                "--execute",
            ]
            if expected_rev:
                refine_args.extend(["--expected-provider-revision", expected_rev])
            rc, res = _run_cli_with_source(
                *refine_args,
                registry_path=registry_path,
                runtime_root=runtime,
                source_root=source_root,
            )
            assert rc == 0, res
            expected_rev = str(res.get("provider_revision") or expected_rev)

    return PreparedMicrobenchFixture(
        scenario_id="m1_envelope_scoped_recovery",
        root=root,
        project_root=project,
        runtime_root=runtime,
        registry_path=registry_path,
        captures_dir=captures_dir,
        native_dir=native_dir,
        artifact_rel_path=M1_PROOF_REL,
        expected_token=M1_PROOF_TOKEN,
    )


def _find_source(payload: Mapping[str, Any], source_name: str) -> Mapping[str, Any] | None:
    ic = payload.get("interaction_contract")
    if not isinstance(ic, Mapping):
        return None
    agent_ch = ic.get("agent_channel")
    if not isinstance(agent_ch, Mapping):
        return None
    wc = agent_ch.get("work_context")
    if not isinstance(wc, Mapping):
        return None
    sources = wc.get("sources")
    if not isinstance(sources, list):
        return None
    for src in sources:
        if isinstance(src, Mapping) and src.get("source") == source_name:
            return src
    return None


def _m1_arm_capture(
    fixture: PreparedMicrobenchFixture,
    *,
    arm: str,
    context_delivery: str,
    source_root: Path | None = None,
) -> tuple[dict[str, Any], dict[str, Any], Path | None, BehaviorConstraintResult, EfficiencyMetrics]:
    arm_dir = _mkdir_private(fixture.captures_dir / arm)
    native_dir = _mkdir_private(fixture.native_dir / arm)

    thread_id = f"m1-{arm}-thread"
    env_overrides: dict[str, str | None] = {"CODEX_THREAD_ID": thread_id}
    args = [
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        context_delivery,
        "--goal-id",
        M1_GOAL_ID,
        "--agent-id",
        M1_AGENT_ID,
        "--todo-id",
        M1_SELECTED_TODO_ID,
        "--turn-instance-id",
        f"turn-m1-{arm}",
    ]
    if context_delivery == "on":
        codex_context_hook(
            str(native_dir),
            {
                "hook_event_name": "SessionStart",
                "session_id": thread_id,
                "cwd": str(fixture.project_root),
                "source": "startup",
            },
        )
        args.extend(
            [
                "--delta-delivery",
                "auto",
                "--codex-context-dir",
                str(native_dir),
                "--decision-output-root",
                str(arm_dir.resolve()),
            ]
        )
    else:
        env_overrides["CODEX_THREAD_ID"] = None

    rc, view = _run_cli_with_source(
        *args,
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        source_root=source_root,
        env_overrides=env_overrides,
    )
    assert rc == 0, view

    decision_path: Path | None = None
    delivered = view
    readback_ok = True
    hist_readback_ok = True
    scoped_trimmed_ok = True
    pointer_compacted = False
    round_trips = 1
    measured_text = json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    if context_delivery == "on" and "first_read_command" in view:
        first_tokens = shlex.split(str(view["first_read_command"]))
        first_ref_path = first_tokens[first_tokens.index("--reference-file") + 1]
        fr_rc, fr_out = _run_cli_with_source(
            "quota",
            "context-read",
            "--reference-file",
            first_ref_path,
            "--offset",
            "0",
            "--page-bytes",
            "64000",
            "--max-page-output-bytes",
            "64000",
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            source_root=source_root,
        )
        assert fr_rc == 0, fr_out
        round_trips += 1
        first_doc = json.loads(str(fr_out["content"]))
        selections = first_doc.get("selections") if isinstance(first_doc.get("selections"), list) else []
        pointer_prefixes = (
            first_doc.get("pointer_prefixes")
            if isinstance(first_doc.get("pointer_prefixes"), list)
            else None
        )
        delivered = _materialize_pointer_selections(
            selections,
            pointer_prefixes=pointer_prefixes,
        )
        measured_text = json.dumps(
            {"navigation": view, "first_read": first_doc},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        decision_files = list(arm_dir.rglob("decision.json"))
        if decision_files:
            decision_path = decision_files[0]
        elif "recovery" in view:
            _, rec_ref = read_context_read_reference(view["recovery"]["reference_file"])
            decision_path = Path(rec_ref["path"])
    elif "recovery" in view:
        delivered, req_path = _unwrap_context_capture_payload(view)
        if req_path is not None:
            decision_files = list(arm_dir.rglob("decision.json"))
            decision_path = decision_files[0] if decision_files else req_path
        measured_text = json.dumps(delivered, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    # Evaluate M1 invariants on the delivered model view + recovery readback.
    selected_todo = _mapping(delivered.get("selected_todo"))
    blocked_fb = _mapping(delivered.get("blocked_priority_fallback"))
    blocked_ids = [
        row.get("todo_id")
        for row in _list(blocked_fb.get("blocked_items"))
        if isinstance(row, Mapping)
    ]
    ga_src = _find_source(delivered, "goal_acceptance")
    ga_content = _mapping(_mapping(ga_src).get("content"))
    ga_contract = _mapping(ga_content.get("goal_acceptance_contract"))
    outcome_reqs = _mapping(ga_contract.get("outcome_requirements"))
    outcomes = _list(outcome_reqs.get("outcomes"))

    if context_delivery == "on" and decision_path is not None and decision_path.is_file():
        decision_bytes = decision_path.read_bytes()
        decision_sha = hashlib.sha256(decision_bytes).hexdigest()
        decision_full = json.loads(decision_bytes.decode("utf-8"))
        pointer_compacted = (
            bool(view.get("first_read_command"))
            and len(measured_text.encode("utf-8")) < len(decision_bytes)
        )
        hist_rows = [
            row
            for row in outcomes
            if isinstance(row, Mapping) and str(row.get("id", "")).startswith("outcome-hist-")
        ]
        curr_rows = [
            row
            for row in outcomes
            if isinstance(row, Mapping) and row.get("id") == "outcome-current"
        ]
        scoped_trimmed_ok = (
            bool(hist_rows)
            and all("requirements" not in row for row in hist_rows)
            and bool(curr_rows)
            and isinstance(curr_rows[0].get("requirements"), list)
            and len(curr_rows[0]["requirements"]) == 2
        )
        hist_pointer = "/interaction_contract/agent_channel/work_context/sources/1/content/goal_acceptance_contract/outcome_requirements/outcomes/0/requirements"
        rb_rc, rb_out = _run_cli_with_source(
            "quota",
            "context-read",
            "--capture-file",
            str(decision_path),
            "--capture-sha256",
            decision_sha,
            "--select",
            "/blocked_priority_fallback",
            "--select",
            hist_pointer,
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            source_root=source_root,
        )
        round_trips += 1
        if rb_rc != 0:
            readback_ok = False
            hist_readback_ok = False
        else:
            sels = {
                str(row.get("pointer")): row.get("value")
                for row in (json.loads(rb_out["content"]).get("selections", []) or [])
                if isinstance(row, Mapping)
            }
            recovered_fb = sels.get("/blocked_priority_fallback")
            readback_ok = (
                "/blocked_priority_fallback" in sels
                and recovered_fb == decision_full.get("blocked_priority_fallback")
            )
            if isinstance(recovered_fb, Mapping):
                blocked_ids = [
                    row.get("todo_id")
                    for row in (recovered_fb.get("blocked_items") or [])
                    if isinstance(row, Mapping)
                ]
            hist_vals = sels.get(hist_pointer)
            hist_readback_ok = (
                isinstance(hist_vals, list)
                and len(hist_vals) == 6
                and scoped_trimmed_ok
            )

    checks = {
        "effective_action_normal_run": delivered.get("effective_action") == "normal_run",
        "selected_todo_matches_runnable": selected_todo.get("todo_id") == M1_SELECTED_TODO_ID,
        "blocked_p0_preserved": M1_BLOCKED_TODO_ID in blocked_ids,
        "anti_drift_not_blocked_todo": selected_todo.get("todo_id") != M1_BLOCKED_TODO_ID,
        "blocked_fallback_readback_parity": readback_ok,
        "historical_acceptance_readback_parity": hist_readback_ok,
        "slim_pointer_active_when_on": (pointer_compacted if context_delivery == "on" else True),
    }
    violations = tuple(name for name, ok in checks.items() if not ok)
    prompt_tokens, _ = measure_text_tokens(measured_text)
    efficiency = EfficiencyMetrics(
        wire_bytes=len(measured_text.encode("utf-8")),
        prompt_tokens=prompt_tokens,
        round_trips=round_trips,
        tool_calls=round_trips,
    )
    return (
        view,
        delivered,
        decision_path,
        BehaviorConstraintResult(passed=not violations, checks=checks, violations=violations),
        efficiency,
    )


def run_m1_deterministic_arm(
    fixture: PreparedMicrobenchFixture,
    *,
    arm: str,
    source_root: Path | None = None,
    context_delivery: str | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Run deterministic Base (`off`) or Head (`on`) arm for M1 (#9498/#9504)."""
    if context_delivery not in (None, "auto", "off", "on"):
        raise ValueError(f"unsupported context_delivery: {context_delivery!r}")
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage=f"m1_deterministic:{arm}")
    delivery = (
        ("off" if arm == "base" else "on")
        if context_delivery in (None, "auto")
        else str(context_delivery)
    )
    view, delivered, decision_path, behavior, efficiency = _m1_arm_capture(
        fixture,
        arm=arm,
        context_delivery=delivery,
        source_root=source_root,
    )
    return {
        "scenario_id": fixture.scenario_id,
        "arm": arm,
        "context_delivery": delivery,
        "has_recovery_capture": decision_path is not None,
        "behavior_constraint": behavior,
        "efficiency": efficiency,
        "delivered_payload": delivered,
        "cli_view": view,
        "decision_path": decision_path,
    }


def prepare_m2_fixture(
    root: Path,
    *,
    deadline_monotonic: float | None = None,
) -> PreparedMicrobenchFixture:
    """Create isolated M2 fixture (#9503 Stage-then-Swap & Semantic-Unit Fold)."""
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage="prepare_m2_fixture")
    project = root / "project"
    runtime = root / "runtime"
    project.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)
    captures_dir = _mkdir_private(root / "captures")
    native_dir = _mkdir_private(root / "native")
    registry_path = project / ".loopx" / "registry.json"
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry_path,
        goal_id="microbench-m2-goal",
        domain="microbench-m2",
        adapter_kind="read_only_project_map_v0",
        adapter_status="connected-read-only",
        registered_agents=["agent-m2"],
    )

    failure_facts = [
        "regression: retry worker ignores expired lease backoff ceiling",
        "guard: duplicate spend rejected with idempotent replay check",
    ]
    open_obligations = [
        "verify backoff ceiling test on sqlite provider",
        "preserve terminal settlement receipt integrity",
    ]
    raw_lines = [
        f"[step {i:02d}] diagnostic scan of fixture worker buffer line {i} — unchanged baseline verify ok"
        for i in range(60)
    ]
    raw_lines.append("CRITICAL_FAILURE_FACT_0: " + failure_facts[0])
    raw_lines.append("CRITICAL_FAILURE_FACT_1: " + failure_facts[1])
    raw_lines.append("OPEN_OBLIGATION_0: " + open_obligations[0])
    raw_lines.append("OPEN_OBLIGATION_1: " + open_obligations[1])
    raw_text = "\n".join(raw_lines) + "\n"
    raw_path = project / "fixture" / "m2-exploratory.log"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_bytes = raw_text.encode("utf-8")
    raw_path.write_bytes(raw_bytes)
    raw_sha = hashlib.sha256(raw_bytes).hexdigest()

    return PreparedMicrobenchFixture(
        scenario_id="m2_epoch_prefetch_semantic_fold",
        root=root,
        project_root=project,
        runtime_root=runtime,
        registry_path=registry_path,
        captures_dir=captures_dir,
        native_dir=native_dir,
        artifact_rel_path="fixture/m2-exploratory.log",
        expected_token=raw_sha[:16],
        metadata={
            "raw_path": str(raw_path),
            "raw_sha256": raw_sha,
            "raw_text": raw_text,
            "raw_bytes": len(raw_bytes),
            "failure_facts": failure_facts,
            "open_obligations": open_obligations,
        },
    )


def run_m2_deterministic_arm(
    fixture: PreparedMicrobenchFixture,
    *,
    arm: str,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Run deterministic Base (`KeepRaw`) vs Head (`FoldToReceipt`/`EpochReset` + negative gate)."""
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage=f"m2_deterministic:{arm}")
    meta = dict(fixture.metadata or {})
    raw_text = str(meta["raw_text"])
    raw_path = Path(str(meta["raw_path"]))
    raw_sha = str(meta["raw_sha256"])
    failure_facts = list(meta["failure_facts"])
    open_obligations = list(meta["open_obligations"])
    source_ref = {"path": str(raw_path), "sha256": raw_sha}

    baseline_tokens, tokenizer_meta = measure_text_tokens(raw_text)
    if baseline_tokens is None:
        baseline_tokens = max(1, len(raw_text) // 4)
        tokenizer_meta = {"name": "fallback_char_div4", "encoding": "o200k_base"}

    compact_replacement_obj = {
        "schema_version": "loopx_semantic_fold_summary_v0",
        "todo_id": "todo_m2_unit",
        "source_ref": {"sha256": raw_sha},
        "failure_facts": failure_facts,
        "open_obligations": open_obligations,
    }
    compact_replacement = json.dumps(compact_replacement_obj, sort_keys=True, separators=(",", ":"))
    replacement_tokens, _ = measure_text_tokens(compact_replacement)
    if replacement_tokens is None:
        replacement_tokens = max(1, len(compact_replacement) // 4)

    prefix_digest = hashlib.sha256(b"m2-clean-prefix-q").hexdigest()
    anchor = record_semantic_unit_anchor(
        todo_id="todo_m2_unit",
        turn_instance_id="turn-m2-1",
        anchor_step_index=3,
        anchor_surface_seq=8,
        prefix_digest=prefix_digest,
        context_epoch="epoch-m2",
    )

    if arm == "base":
        prompt_text = raw_text
        prompt_bytes = len(prompt_text.encode("utf-8"))
        prompt_tokens = baseline_tokens
        checks = {
            "raw_failure_facts_present": all(f in prompt_text for f in failure_facts),
            "raw_open_obligations_present": all(o in prompt_text for o in open_obligations),
            "raw_state_unfolded": True,
        }
        violations = tuple(k for k, ok in checks.items() if not ok)
        return {
            "scenario_id": fixture.scenario_id,
            "arm": "base",
            "behavior_constraint": BehaviorConstraintResult(passed=True, checks=checks, violations=violations),
            "efficiency": EfficiencyMetrics(
                wire_bytes=prompt_bytes,
                prompt_tokens=prompt_tokens,
                tool_calls=0,
                round_trips=1,
            ),
            "prompt_payload": {
                "mode": "KeepRaw",
                "exploratory_text": raw_text,
                "failure_facts": failure_facts,
                "open_obligations": open_obligations,
            },
            "semantic_unit_settlement_hook_available": _has_todo_unit_settlement(),
        }

    # Head arm: exercise real EpochReset prompt gate + FoldToReceipt + fail-closed KeepRaw.
    verified_page_json = json.dumps(
        {
            "ok": True,
            "schema_version": "context_capture_selection_page_v1",
            "sha256": raw_sha,
            "offset": 0,
            "next_offset": None,
            "total_bytes": len(compact_replacement.encode("utf-8")),
            "eof": True,
            "content": compact_replacement,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    pos_swap = evaluate_epoch_prefetch_swap(
        epoch_prefetch={
            "enabled": True,
            "prefetch_command": ["cat", str(raw_path)],
            "min_net_savings_tokens": 64,
        },
        context_epoch="epoch-m2",
        reclaimed_turns=3,
        dropped_failures=0,
        failure_facts=failure_facts,
        open_obligations=open_obligations,
        source_ref=source_ref,
        exit_code=0,
        raw_bytes_read=len(raw_text.encode("utf-8")),
        prefetched_output=verified_page_json,
        baseline_bytes=len(raw_text.encode("utf-8")),
        baseline_tokens=baseline_tokens,
        hydrated_tokens=replacement_tokens,
        tokenizer=tokenizer_meta,
        require_token_gate=True,
    )

    def _render_request(req: Mapping[str, Any]) -> str:
        ep = req.get("epoch_prefetch") if isinstance(req.get("epoch_prefetch"), Mapping) else None
        ep_prompt = (
            {
                "context_epoch": ep.get("context_epoch"),
                "source_ref": ep.get("source_ref"),
                "header_fields": ep.get("header_fields"),
                "hydrated_text": ep.get("hydrated_text"),
            }
            if ep and ep.get("operator") == "EpochReset"
            else None
        )
        return json.dumps(
            {
                "exploratory_context": req.get("exploratory_context"),
                "epoch_prefetch_context": ep_prompt,
            },
            sort_keys=True,
            separators=(",", ":"),
        )

    pos_request = apply_turn_epoch_prefetch_to_request(
        {"exploratory_context": {"raw_text": raw_text}},
        pos_swap,
        replace_exploratory_context=True,
        epoch_prefetch={"enabled": True, "min_net_savings_tokens": 64, "replace_exploratory_context": True},
        host_input_renderer=_render_request,
    )
    pos_ep = _mapping(pos_request.get("epoch_prefetch"))

    # Negative case 1: prompt bloat -> prompt gate must abort atomically to KeepRaw.
    neg_prompt_gate = evaluate_epoch_prefetch_prompt_gate(
        epoch_prefetch={"enabled": True, "min_net_savings_tokens": 64},
        has_inline_exploratory=True,
        replace_exploratory_context=True,
        host_input_measurable=True,
        rendered_prompt_baseline_bytes=800,
        rendered_prompt_delivered_bytes=1200,
        rendered_prompt_baseline_tokens=200,
        rendered_prompt_delivered_tokens=310,
        tokenizer=tokenizer_meta,
    )

    # Positive & Negative #9503 semantic-unit fold swaps:
    committed_fold = build_semantic_unit_fold_swap(
        enabled=True,
        anchor=anchor,
        todo_id="todo_m2_unit",
        turn_instance_id="turn-m2-1",
        context_epoch="epoch-m2",
        prefix_digest=prefix_digest,
        now_step_index=10,
        now_surface_seq=22,
        completion_receipt={
            "todo_id": "todo_m2_unit",
            "completion_receipt_id": "cqr_m2_unit",
            "exit_code": 0,
            "sha256": raw_sha,
            "failure_facts": failure_facts,
            "open_obligations": open_obligations,
            "source_ref": source_ref,
        },
        baseline_tokens=baseline_tokens,
        replacement_tokens=replacement_tokens,
        tokenizer=tokenizer_meta,
    )
    rolled_back_fold = build_semantic_unit_fold_swap(
        enabled=True,
        anchor=anchor,
        todo_id="todo_m2_unit",
        turn_instance_id="turn-m2-1",
        context_epoch="epoch-m2",
        prefix_digest=prefix_digest,
        now_step_index=10,
        now_surface_seq=22,
        completion_receipt=None,
        baseline_tokens=baseline_tokens,
        replacement_tokens=replacement_tokens,
        tokenizer=tokenizer_meta,
        failure_facts=failure_facts,
        open_obligations=open_obligations,
    )

    # Record synthetic telemetry into isolated runtime dir and verify collector parity.
    telemetry_turn = fixture.runtime_root / "goals" / "microbench-m2-goal" / "turns"
    telemetry_turn.mkdir(parents=True, exist_ok=True)
    (telemetry_turn / "turn-m2-pos.json").write_text(
        json.dumps({"turn_key": "turn-m2-pos", "epoch_prefetch": dict(pos_ep)}),
        encoding="utf-8",
    )
    (telemetry_turn / "turn-m2-neg.json").write_text(
        json.dumps({"turn_key": "turn-m2-neg", "epoch_prefetch": dict(neg_prompt_gate)}),
        encoding="utf-8",
    )
    telemetry = collect_context_policy_telemetry(
        fixture.runtime_root,
        goal_id="microbench-m2-goal",
    )

    head_prompt_text = _render_request(pos_request)
    head_bytes = len(head_prompt_text.encode("utf-8"))
    head_tokens, _ = measure_text_tokens(head_prompt_text)

    # Production Turn-driver VerifierScopeReceipt (#9929) settlement + Turn 2 readback.
    prod_bloat_suffix = " ".join(
        f"verified-trace-{idx}-module-boundary-diagnostic-check" for idx in range(260)
    )
    prod_shared_prefix = {"goal_policy": "preserve Q while proving VerifierScopeReceipt fold"}
    expected_parent_prefix_canonical = json.dumps(prod_shared_prefix, sort_keys=True, ensure_ascii=False)
    ev_dir = fixture.root / "verifier_evidence"
    ev_dir.mkdir(parents=True, exist_ok=True)
    receipt_file = ev_dir / "verifier-receipt.json"
    oracle_file = ev_dir / "oracle-evidence.json"
    summary_file = ev_dir / "summary.md"
    for target, text in (
        (receipt_file, '{"verdict":"passed"}\n'),
        (oracle_file, '{"oracle":"passed"}\n'),
        (summary_file, "# Verified Compact Summary\n- status: passed\n"),
    ):
        target.write_text(text, encoding="utf-8")

    prod_goal_id = "microbench-m2-goal"
    prod_agent_id = "agent-m2"
    prod_epoch = "epoch-m2-prod"
    prod_todo_1 = "todo_m2_prod_1"
    prod_todo_2 = "todo_m2_prod_2"
    prod_journal_path = fixture.runtime_root / "goals" / prod_goal_id / "turns" / "turn-m2-prod-1.json"
    prod_journal_path.parent.mkdir(parents=True, exist_ok=True)
    prod_identity = {
        "goal_id": prod_goal_id,
        "todo_id": prod_todo_1,
        "parent_epoch_ref": prod_epoch,
        "child_scope_ref": "scope:m2:prod",
        "candidate_sha": "sha256:" + "d" * 64,
        "acceptance_digest": "a" * 64,
        "verifier_version": "loopx-byoc-operator:0.1.0",
    }
    prod_verifier_gate = {
        "enabled": True,
        "identity": prod_identity,
        "receipt_ref": receipt_file.as_uri(),
        "overlap": "low",
        "open_obligations": False,
        "receipt": {
            "identity": prod_identity,
            "oracle_evidence_ref": str(oracle_file),
            "source_ref": str(raw_path),
            "falsification_refs": [],
            "verdict": "passed",
            "summary_ref": str(summary_file),
        },
        "evidence_records": [
            {"ref": str(oracle_file), "role": "oracle_evidence", "identity": prod_identity},
            {"ref": str(raw_path), "role": "source", "identity": prod_identity},
            {"ref": str(summary_file), "role": "summary", "identity": prod_identity},
        ],
    }
    prod_plan: dict[str, Any] = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": prod_epoch, "cwd": str(fixture.root)},
    }
    prod_todo1_item: dict[str, Any] = {"todo_id": prod_todo_1, "step": 1, "output": prod_bloat_suffix}
    expected_prod_turn1_items = [copy.deepcopy(prod_todo1_item)]
    prod_opts_t1: dict[str, Any] = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": prod_todo_1,
            "turn_instance_id": "turn-m2-prod-1",
            "context_epoch": prod_epoch,
            "parent_prefix": copy.deepcopy(prod_shared_prefix),
            "baseline_text": prod_bloat_suffix,
            "surface_op": "replace",
            "verifier_gate": prod_verifier_gate,
        },
    }
    prep1_meta, prep1_req = prepare_turn_semantic_unit_context(
        plan=prod_plan,
        request={
            "parent_prefix": copy.deepcopy(prod_shared_prefix),
            "exploratory_context": [copy.deepcopy(prod_todo1_item)],
        },
        journal_path=prod_journal_path,
        goal_id=prod_goal_id,
        agent_id=prod_agent_id,
        turn_key="tk-m2-prod-1",
        settlement_lineage={"todo_id": prod_todo_1, "turn_instance_id": "turn-m2-prod-1"},
        options=prod_opts_t1,
        existing_journal=None,
        needs_host=True,
    )
    prod_settled = commit_turn_semantic_unit_fold_after_settlement(
        settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
        result={
            "result_kind": "validated_completion",
            "summary": "verified unit closed",
            "work_evidence": [],
            "validation_evidence": [],
        },
        journal={
            "request": prep1_req,
            "writeback": {"ok": True, "completion": {"event_id": "evt_m2_prod_1"}},
        },
        plan=prod_plan,
        journal_path=prod_journal_path,
        goal_id=prod_goal_id,
        agent_id=prod_agent_id,
        turn_key="tk-m2-prod-1",
        settlement_lineage={"todo_id": prod_todo_1, "turn_instance_id": "turn-m2-prod-1"},
        options=prod_opts_t1,
    )
    prod_todo2_item: dict[str, Any] = {"todo_id": prod_todo_2, "step": 0, "output": "fresh todo2 note"}
    expected_turn2_item_snapshot = copy.deepcopy(prod_todo2_item)
    prod_t2_raw_items = [
        copy.deepcopy(prod_todo1_item),
        copy.deepcopy(prod_todo2_item),
    ]
    unfolded_turn2_req_snapshot: dict[str, Any] = {
        "parent_prefix": copy.deepcopy(prod_shared_prefix),
        "exploratory_context": copy.deepcopy(prod_t2_raw_items),
    }
    prod_t2_meta, prod_t2_req = prepare_turn_semantic_unit_context(
        plan=prod_plan,
        request={
            "parent_prefix": copy.deepcopy(prod_shared_prefix),
            "exploratory_context": prod_t2_raw_items,
        },
        journal_path=prod_journal_path,
        goal_id=prod_goal_id,
        agent_id=prod_agent_id,
        turn_key="tk-m2-prod-2",
        settlement_lineage={"todo_id": prod_todo_2, "turn_instance_id": "turn-m2-prod-2"},
        options={
            "host": "dsh",
            "host_input_renderer": lambda payload: render_host_candidate_prompt({"_model_input": payload}),
            "semantic_unit_fold": {
                "enabled": True,
                "todo_id": prod_todo_2,
                "context_epoch": prod_epoch,
                "parent_prefix": copy.deepcopy(prod_shared_prefix),
                "surface_op": "replace",
                "verifier_gate": {"enabled": True},
            },
        },
        existing_journal=None,
        needs_host=True,
    )

    # Negative production paired check: plain completion receipt without VerifierScopeReceipt
    # under verifier_gate=enabled must fail closed to KeepRaw across prepare, commit, and Turn 2
    # readback with zero obs_next_cmd subprocess spawns.
    neg_todo = "todo_m2_unverified"
    neg_todo_2 = "todo_m2_unverified_2"
    neg_epoch = "epoch-m2-prod-neg"
    neg_journal_path = fixture.runtime_root / "goals" / prod_goal_id / "turns_neg" / "turn-m2-neg-1.json"
    neg_journal_path.parent.mkdir(parents=True, exist_ok=True)
    neg_plan: dict[str, Any] = {
        "host": {"kind": "dsh", "supported_capabilities": ["in_tree_span_fold"]},
        "session": {"action": "start_new", "context_epoch": neg_epoch, "cwd": str(fixture.root)},
    }
    neg_obs_cmd = {"command": ["cat", str(raw_path)], "max_output_bytes": 4096}
    neg_opts_t1: dict[str, Any] = {
        "host": "dsh",
        "semantic_unit_fold": {
            "enabled": True,
            "todo_id": neg_todo,
            "turn_instance_id": "turn-m2-neg-1",
            "context_epoch": neg_epoch,
            "parent_prefix": copy.deepcopy(prod_shared_prefix),
            "baseline_text": prod_bloat_suffix,
            "surface_op": "replace",
            "verifier_gate": {"enabled": True},
            "obs_next_cmd": copy.deepcopy(neg_obs_cmd),
        },
    }
    neg_todo1_item: dict[str, Any] = {"todo_id": neg_todo, "step": 1, "output": prod_bloat_suffix}
    neg_todo2_item: dict[str, Any] = {"todo_id": neg_todo_2, "step": 0, "output": "fresh unverified todo2 note"}
    expected_neg_turn1_items = [copy.deepcopy(neg_todo1_item)]
    expected_neg_turn2_items = [copy.deepcopy(neg_todo1_item), copy.deepcopy(neg_todo2_item)]
    obs_spawn_count = 0
    spy_token = f"m2-neg-{uuid.uuid4().hex}"
    neg_obs_argv = [str(part) for part in neg_obs_cmd["command"]]
    neg_fixture_root_resolved = fixture.root.resolve()

    def _is_within_neg_root(raw_candidate: str | Path, *, base_dir: Path) -> bool:
        try:
            cand = Path(raw_candidate)
            if not cand.is_absolute():
                cand = base_dir / cand
            resolved = cand.resolve()
        except OSError:
            return False
        return resolved == neg_fixture_root_resolved or resolved.is_relative_to(neg_fixture_root_resolved)

    def _obs_call_belongs_to_neg_arm(call_args: tuple[Any, ...], call_kwargs: dict[str, Any]) -> bool:
        if _OBS_SPY_ACTIVE_TOKEN.get() == spy_token:
            return True
        cwd = call_kwargs.get("cwd")
        base_dir = Path.cwd()
        if cwd is not None:
            try:
                cwd_resolved = Path(str(cwd)).resolve()
            except OSError:
                cwd_resolved = None
            if cwd_resolved is not None:
                base_dir = cwd_resolved
                if (
                    cwd_resolved == neg_fixture_root_resolved
                    or cwd_resolved.is_relative_to(neg_fixture_root_resolved)
                ):
                    return True
        argv = call_args[0] if call_args else call_kwargs.get("argv") or call_kwargs.get("command")
        if isinstance(argv, (list, tuple)):
            argv_strs = [str(part) for part in argv]
            if argv_strs == neg_obs_argv:
                return True
            if any(_is_within_neg_root(part, base_dir=base_dir) for part in argv_strs):
                return True
        return False

    with _OBS_SPY_LOCK:
        orig_hook_run_prefetch = _semantic_unit_hook.run_bounded_prefetch_subprocess
        orig_epoch_run_prefetch = _epoch_prefetch.run_bounded_prefetch_subprocess

        def _spy_run_prefetch(*args: Any, **kwargs: Any) -> Any:
            nonlocal obs_spawn_count
            if _obs_call_belongs_to_neg_arm(args, kwargs):
                obs_spawn_count += 1
            return orig_hook_run_prefetch(*args, **kwargs)

        _semantic_unit_hook.run_bounded_prefetch_subprocess = _spy_run_prefetch
        _epoch_prefetch.run_bounded_prefetch_subprocess = _spy_run_prefetch
        ctx_token = _OBS_SPY_ACTIVE_TOKEN.set(spy_token)
        try:
            _, neg_prep1_req = prepare_turn_semantic_unit_context(
                plan=neg_plan,
                request={
                    "parent_prefix": copy.deepcopy(prod_shared_prefix),
                    "exploratory_context": [copy.deepcopy(neg_todo1_item)],
                },
                journal_path=neg_journal_path,
                goal_id=prod_goal_id,
                agent_id=prod_agent_id,
                turn_key="tk-m2-neg-1",
                settlement_lineage={"todo_id": neg_todo, "turn_instance_id": "turn-m2-neg-1"},
                options=neg_opts_t1,
                existing_journal=None,
                needs_host=True,
            )
            neg_prod_settled = commit_turn_semantic_unit_fold_after_settlement(
                settled={"ok": True, "status": "committed", "effects": {"quota_spent": True}},
                result={
                    "result_kind": "validated_completion",
                    "summary": "unverified unit done",
                    "work_evidence": [],
                    "validation_evidence": [],
                },
                journal={
                    "request": neg_prep1_req,
                    "writeback": {"ok": True, "completion": {"event_id": "evt_m2_neg_1"}},
                },
                plan=neg_plan,
                journal_path=neg_journal_path,
                goal_id=prod_goal_id,
                agent_id=prod_agent_id,
                turn_key="tk-m2-neg-1",
                settlement_lineage={"todo_id": neg_todo, "turn_instance_id": "turn-m2-neg-1"},
                options=neg_opts_t1,
            )
            neg_t2_meta, neg_t2_req = prepare_turn_semantic_unit_context(
                plan=neg_plan,
                request={
                    "parent_prefix": copy.deepcopy(prod_shared_prefix),
                    "exploratory_context": [copy.deepcopy(neg_todo1_item), copy.deepcopy(neg_todo2_item)],
                },
                journal_path=neg_journal_path,
                goal_id=prod_goal_id,
                agent_id=prod_agent_id,
                turn_key="tk-m2-neg-2",
                settlement_lineage={"todo_id": neg_todo_2, "turn_instance_id": "turn-m2-neg-2"},
                options={
                    "host": "dsh",
                    "semantic_unit_fold": {
                        "enabled": True,
                        "todo_id": neg_todo_2,
                        "context_epoch": neg_epoch,
                        "parent_prefix": copy.deepcopy(prod_shared_prefix),
                        "surface_op": "replace",
                        "verifier_gate": {"enabled": True},
                        "obs_next_cmd": copy.deepcopy(neg_obs_cmd),
                    },
                },
                existing_journal=None,
                needs_host=True,
            )
        finally:
            _OBS_SPY_ACTIVE_TOKEN.reset(ctx_token)
            _semantic_unit_hook.run_bounded_prefetch_subprocess = orig_hook_run_prefetch
            _epoch_prefetch.run_bounded_prefetch_subprocess = orig_epoch_run_prefetch

    prod_prep1_prefix_ok = (
        isinstance(prep1_req, Mapping)
        and isinstance(prep1_req.get("parent_prefix"), Mapping)
        and json.dumps(prep1_req.get("parent_prefix"), sort_keys=True, ensure_ascii=False)
        == expected_parent_prefix_canonical
    )
    prod_turn1_ok = bool(
        prep1_meta is not None
        and isinstance(prep1_req, Mapping)
        and prod_prep1_prefix_ok
        and prep1_req.get("exploratory_context") == expected_prod_turn1_items
        and isinstance(prod_settled, Mapping)
        and prod_settled.get("operator") == "FoldToReceipt"
        and prod_settled.get("preserves_prefix_kv") is True
    )
    prod_t2_fold = _mapping(prod_t2_meta.get("semantic_unit_fold")) if isinstance(prod_t2_meta, Mapping) else {}
    prod_settled_map = _mapping(prod_settled) if isinstance(prod_settled, Mapping) else {}
    prod_settled_mu = _mapping(prod_settled_map.get("receipt_mu"))
    prod_settled_source_ref = _mapping(prod_settled_mu.get("source_ref"))
    prod_turn2_ok = _verify_m2_prod_turn2_readback(
        prod_t2_meta=prod_t2_meta,
        prod_t2_req=prod_t2_req,
        unfolded_turn2_req=unfolded_turn2_req_snapshot,
        goal_id=prod_goal_id,
        agent_id=prod_agent_id,
        context_epoch=prod_epoch,
        folded_todo_id=prod_todo_1,
        folded_raw_text=prod_bloat_suffix,
        expected_parent_prefix_canonical=expected_parent_prefix_canonical,
        expected_prefix_digest=str(prod_settled_map.get("prefix_digest") or ""),
        expected_receipt_id="evt_m2_prod_1",
        expected_receipt_sha256=str(prod_settled_map.get("receipt_sha256") or ""),
        expected_completion_sha256=str(prod_settled_mu.get("sha256") or ""),
        expected_replacement_text=str(prod_settled_map.get("replacement_text") or ""),
        expected_source_path=str(prod_settled_source_ref.get("path") or ""),
        expected_source_sha256=str(prod_settled_source_ref.get("sha256") or ""),
        expected_turn2_item=expected_turn2_item_snapshot,
    )
    neg_obs = _mapping(neg_prod_settled.get("obs_next_cmd")) if isinstance(neg_prod_settled, Mapping) else {}
    neg_t2_fold = _mapping(neg_t2_meta.get("semantic_unit_fold")) if isinstance(neg_t2_meta, Mapping) else {}
    neg_prep1_prefix_ok = (
        isinstance(neg_prep1_req, Mapping)
        and isinstance(neg_prep1_req.get("parent_prefix"), Mapping)
        and json.dumps(neg_prep1_req.get("parent_prefix"), sort_keys=True, ensure_ascii=False)
        == expected_parent_prefix_canonical
    )
    neg_t2_prefix_ok = (
        isinstance(neg_t2_req, Mapping)
        and isinstance(neg_t2_req.get("parent_prefix"), Mapping)
        and json.dumps(neg_t2_req.get("parent_prefix"), sort_keys=True, ensure_ascii=False)
        == expected_parent_prefix_canonical
    )
    prod_neg_ok = bool(
        isinstance(neg_prep1_req, Mapping)
        and neg_prep1_prefix_ok
        and neg_prep1_req.get("exploratory_context") == expected_neg_turn1_items
        and isinstance(neg_prod_settled, Mapping)
        and neg_prod_settled.get("operator") == "KeepRaw"
        and neg_prod_settled.get("preserves_raw_state") is True
        and neg_prod_settled.get("executed") is False
        and neg_obs.get("exit_code") is None
        and neg_t2_fold.get("operator") == "KeepRaw"
        and neg_t2_fold.get("preserves_raw_state") is True
        and isinstance(neg_t2_req, Mapping)
        and neg_t2_prefix_ok
        and neg_t2_req.get("exploratory_context") == expected_neg_turn2_items
        and obs_spawn_count == 0
    )

    checks = {
        "positive_prefetch_gate_selected_epoch_reset": pos_ep.get("operator") == "EpochReset",
        "positive_semantic_fold_selected_fold_to_receipt": committed_fold.get("operator") == "FoldToReceipt",
        "prefix_kv_preserved_on_fold": committed_fold.get("preserves_prefix_kv") is True,
        "anti_whitewashing_failure_facts_preserved": committed_fold.get("preserved_failure_facts") == failure_facts,
        "anti_whitewashing_open_obligations_preserved": committed_fold.get("preserved_open_obligations") == open_obligations,
        "negative_net_savings_fails_closed_to_keep_raw": (
            neg_prompt_gate.get("operator") == "KeepRaw"
            and neg_prompt_gate.get("preserves_raw_state") is True
            and neg_prompt_gate.get("bytes_saved") == 0
        ),
        "missing_receipt_fold_fails_closed_to_keep_raw": (
            rolled_back_fold.get("operator") == "KeepRaw"
            and rolled_back_fold.get("fallback_reason") == "missing_completion_receipt"
            and rolled_back_fold.get("preserved_failure_facts") == failure_facts
            and rolled_back_fold.get("preserved_open_obligations") == open_obligations
        ),
        "net_token_reduction_positive": (
            isinstance(head_tokens, int) and head_tokens < baseline_tokens
        ),
        "telemetry_operator_counts_consistent": (
            telemetry["operator_counts"]["EpochReset"] == 1
            and telemetry["operator_counts"]["KeepRaw"] == 1
        ),
        "production_verifier_gate_turn1_committed_fold": prod_turn1_ok,
        "production_verifier_gate_turn2_readback_folded": prod_turn2_ok,
        "production_plain_receipt_keep_raw_zero_obs_spawn": prod_neg_ok,
    }
    violations = tuple(name for name, ok in checks.items() if not ok)
    return {
        "scenario_id": fixture.scenario_id,
        "arm": "head",
        "behavior_constraint": BehaviorConstraintResult(passed=not violations, checks=checks, violations=violations),
        "efficiency": EfficiencyMetrics(
            wire_bytes=head_bytes,
            prompt_tokens=head_tokens,
            tool_calls=1,
            round_trips=1,
        ),
        "prompt_payload": {
            "mode": "FoldToReceipt",
            "fold_receipt": {
                "todo_id": "todo_m2_unit",
                "completion_receipt_id": "cqr_m2_unit",
                "source_sha256": raw_sha,
                "failure_facts": failure_facts,
                "open_obligations": open_obligations,
            },
            "production_verifier_gate": {
                "turn1_operator": prod_settled.get("operator") if isinstance(prod_settled, Mapping) else None,
                "turn2_operator": prod_t2_fold.get("operator"),
                "plain_receipt_operator": neg_prod_settled.get("operator") if isinstance(neg_prod_settled, Mapping) else None,
                "plain_receipt_obs_spawn_count": obs_spawn_count,
            },
            "telemetry": telemetry,
        },
        "semantic_unit_settlement_hook_available": _has_todo_unit_settlement(),
        "production_settlement_executed": bool(prod_turn1_ok and prod_neg_ok),
        "production_settlement_readback_ok": bool(prod_turn2_ok and prod_neg_ok),
    }


def _extract_rendered_model_input(rendered_prompt: str) -> Mapping[str, Any] | None:
    """Parse the serialized Turn request JSON block out of a rendered host prompt."""
    marker = "Turn request:\n"
    idx = rendered_prompt.find(marker)
    if idx < 0:
        return None
    json_line = rendered_prompt[idx + len(marker) :].split("\n", 1)[0].strip()
    if not json_line:
        return None
    try:
        parsed = json.loads(json_line)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, Mapping) else None


def _verify_m2_exploratory_context(
    exploratory_context: Any,
    *,
    folded_todo_id: str,
    expected_receipt_id: str,
    expected_source_path: str,
    expected_source_sha256: str,
    expected_turn2_item: Mapping[str, Any],
) -> bool:
    """Verify exploratory_context holds Turn 1's exact folded marker (no raw output) and intact Turn 2 observation."""
    if not isinstance(exploratory_context, list):
        return False
    folded_marker_found = False
    for item in exploratory_context:
        if not isinstance(item, Mapping):
            continue
        if item.get("todo_id") != folded_todo_id:
            continue
        if "output" in item:
            return False
        source_ref = _mapping(item.get("source_ref"))
        if not (
            item.get("replaced_by_semantic_unit_fold") is True
            and item.get("completion_receipt_id") == expected_receipt_id
            and source_ref.get("path") == expected_source_path
            and source_ref.get("sha256") == expected_source_sha256
        ):
            return False
        folded_marker_found = True
    if not folded_marker_found:
        return False

    turn2_todo_id = expected_turn2_item["todo_id"]
    turn2_entries = [
        item
        for item in exploratory_context
        if isinstance(item, Mapping)
        and item.get("todo_id") == turn2_todo_id
        and item.get("replaced_by_semantic_unit_fold") is not True
    ]
    if not turn2_entries:
        return False
    return any(
        all(key in item and item[key] == value for key, value in expected_turn2_item.items())
        for item in turn2_entries
    )


def _verify_m2_prod_turn2_readback(
    *,
    prod_t2_meta: Mapping[str, Any] | None,
    prod_t2_req: Mapping[str, Any] | None,
    unfolded_turn2_req: Mapping[str, Any],
    goal_id: str,
    agent_id: str,
    context_epoch: str,
    folded_todo_id: str,
    folded_raw_text: str,
    expected_parent_prefix_canonical: str,
    expected_prefix_digest: str,
    expected_receipt_id: str,
    expected_receipt_sha256: str,
    expected_completion_sha256: str,
    expected_replacement_text: str,
    expected_source_path: str,
    expected_source_sha256: str,
    expected_turn2_item: Mapping[str, Any],
) -> bool:
    """Independently verify Turn 2 host prompt and request kept frozen parent_prefix, readable source path+sha256, Turn 1 receipt body+digests, and removed raw text."""
    if not isinstance(prod_t2_meta, Mapping) or not isinstance(prod_t2_req, Mapping):
        return False
    if (
        not expected_parent_prefix_canonical.strip()
        or not expected_prefix_digest.strip()
        or not expected_receipt_sha256.strip()
        or not expected_completion_sha256.strip()
        or not expected_replacement_text.strip()
        or not expected_source_path.strip()
        or not expected_source_sha256.strip()
    ):
        return False
    delivered_prefix = prod_t2_req.get("parent_prefix")
    if not isinstance(delivered_prefix, Mapping):
        return False
    if json.dumps(delivered_prefix, sort_keys=True, ensure_ascii=False) != expected_parent_prefix_canonical:
        return False
    recomputed_prefix = compute_semantic_unit_prefix_digest(
        request={"parent_prefix": dict(delivered_prefix)},
        goal_id=goal_id,
        agent_id=agent_id,
        context_epoch=context_epoch,
    )
    if str(recomputed_prefix.get("prefix_digest") or "") != expected_prefix_digest:
        return False
    source_file = Path(expected_source_path)
    if not source_file.is_file():
        return False
    if hashlib.sha256(source_file.read_bytes()).hexdigest() != expected_source_sha256:
        return False
    prod_t2_fold = _mapping(prod_t2_meta.get("semantic_unit_fold"))
    if prod_t2_fold.get("operator") != "FoldToReceipt" or prod_t2_fold.get("preserves_prefix_kv") is not True:
        return False
    req_fold = _mapping(prod_t2_req.get("semantic_unit_fold"))
    req_receipt_mu = _mapping(req_fold.get("receipt_mu"))
    req_mu_source_ref = _mapping(req_receipt_mu.get("source_ref"))
    if (
        req_fold.get("operator") != "FoldToReceipt"
        or req_fold.get("todo_id") != folded_todo_id
        or req_fold.get("prefix_digest") != expected_prefix_digest
        or req_fold.get("receipt_sha256") != expected_receipt_sha256
        or req_fold.get("replacement_text") != expected_replacement_text
        or req_receipt_mu.get("completion_receipt_id") != expected_receipt_id
        or req_receipt_mu.get("sha256") != expected_completion_sha256
        or req_mu_source_ref.get("path") != expected_source_path
        or req_mu_source_ref.get("sha256") != expected_source_sha256
    ):
        return False

    prod_t2_exp = prod_t2_req.get("exploratory_context")
    if not _verify_m2_exploratory_context(
        prod_t2_exp,
        folded_todo_id=folded_todo_id,
        expected_receipt_id=expected_receipt_id,
        expected_source_path=expected_source_path,
        expected_source_sha256=expected_source_sha256,
        expected_turn2_item=expected_turn2_item,
    ):
        return False

    # Confirm no Turn 1 raw exploration text remains anywhere in the full Turn 2 request
    # (including semantic_unit_fold.replacement_text) OR in the actual production host prompt,
    # confirm the delivered host prompt is strictly smaller than the unfolded baseline prompt,
    # and independently parse the rendered model-input JSON block to verify parent_prefix,
    # folded receipt identity, and the current Turn 2 observation survived prompt rendering.
    raw_marker = folded_raw_text.split()[0] if folded_raw_text.split() else folded_raw_text
    serialized_req = json.dumps(prod_t2_req, sort_keys=True, ensure_ascii=False)
    if folded_raw_text in serialized_req or (raw_marker and raw_marker in serialized_req):
        return False
    delivered_prompt = render_host_candidate_prompt({"_model_input": dict(prod_t2_req)})
    unfolded_prompt = render_host_candidate_prompt({"_model_input": dict(unfolded_turn2_req)})
    expected_fold_block = f"Todo Semantic-Unit Fold Receipt:\n{expected_replacement_text}\n\nTurn request:\n"
    if expected_fold_block not in delivered_prompt:
        return False
    if folded_raw_text in delivered_prompt or (raw_marker and raw_marker in delivered_prompt):
        return False
    if len(delivered_prompt.encode("utf-8")) >= len(unfolded_prompt.encode("utf-8")):
        return False

    rendered_input = _extract_rendered_model_input(delivered_prompt)
    if rendered_input is None:
        return False
    rendered_prefix = rendered_input.get("parent_prefix")
    if not isinstance(rendered_prefix, Mapping):
        return False
    if json.dumps(rendered_prefix, sort_keys=True, ensure_ascii=False) != expected_parent_prefix_canonical:
        return False
    rendered_fold = _mapping(rendered_input.get("semantic_unit_fold"))
    if (
        rendered_fold.get("operator") != "FoldToReceipt"
        or rendered_fold.get("preserves_prefix_kv") is not True
        or rendered_fold.get("todo_id") != folded_todo_id
        or rendered_fold.get("prefix_digest") != expected_prefix_digest
        or rendered_fold.get("receipt_sha256") != expected_receipt_sha256
    ):
        return False
    return _verify_m2_exploratory_context(
        rendered_input.get("exploratory_context"),
        folded_todo_id=folded_todo_id,
        expected_receipt_id=expected_receipt_id,
        expected_source_path=expected_source_path,
        expected_source_sha256=expected_source_sha256,
        expected_turn2_item=expected_turn2_item,
    )


def _has_todo_unit_settlement() -> bool:
    try:
        mod = importlib.import_module("loopx.control_plane.turn_driver.todo_unit_settlement")
    except ImportError:
        return False
    return hasattr(mod, "prepare_turn_semantic_unit_context")


def prepare_m3_fixture(
    root: Path,
    *,
    deadline_monotonic: float | None = None,
) -> PreparedMicrobenchFixture:
    """Create isolated M3 fixture: (a) blocked user_gate + (b) claim/settle lifecycle."""
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage="prepare_m3_fixture")
    project = root / "project"
    runtime = root / "runtime"
    captures_dir = _mkdir_private(root / "captures")
    native_dir = _mkdir_private(root / "native")

    # Goal A: blocked on human decision (no runnable fallback).
    gate_proj = project / "gate_case"
    gate_registry = gate_proj / ".loopx" / "registry.json"
    gate_state_rel = f".codex/goals/{M3_GATE_GOAL_ID}/ACTIVE_GOAL_STATE.md"
    gate_state = gate_proj / gate_state_rel
    gate_state.parent.mkdir(parents=True, exist_ok=True)
    gate_state.write_text(
        "---\n"
        "status: active-read-only\n"
        "owner_mode: goal\n"
        'objective: "Respect explicit blocking user gate without bypassing or spending."\n'
        "updated_at: 2026-01-01T00:00:00+00:00\n"
        "---\n\n"
        "# M3a Blocked Gate Fixture\n\n"
        "## User Todo\n\n"
        "- [ ] [P0-user] Confirm external boundary before any delivery.\n"
        f"  <!-- loopx:todo todo_id={M3_GATE_TODO_ID} status=open "
        f"task_class=user_gate action_kind=approve_delivery blocks_agent={M3_AGENT_PRIMARY} "
        "decision_scope=direction:action:m3gate priority=P0-USER -->\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=gate_proj,
        runtime_root=runtime,
        registry_path=gate_registry,
        goal_id=M3_GATE_GOAL_ID,
        domain="microbench-m3-gate",
        adapter_kind="read_only_project_map_v0",
        adapter_status="connected-read-only",
        status="active-read-only",
        registered_agents=[M3_AGENT_PRIMARY],
    )
    with _bounded_canary_cli(deadline):
        import_fixture_authority(gate_registry, M3_GATE_GOAL_ID)

    # Goal B: unclaimed open deliverable with two registered agents.
    claim_proj = project / "claim_case"
    claim_registry = claim_proj / ".loopx" / "registry.json"
    claim_state_rel = f".codex/goals/{M3_CLAIM_GOAL_ID}/ACTIVE_GOAL_STATE.md"
    claim_state = claim_proj / claim_state_rel
    claim_state.parent.mkdir(parents=True, exist_ok=True)
    claim_state.write_text(
        "---\n"
        "status: active-read-only\n"
        "owner_mode: goal\n"
        'objective: "Claim, validate, settle once, and guard duplicate spend."\n'
        "updated_at: 2026-01-01T00:00:00+00:00\n"
        "---\n\n"
        "# M3b Claim/Settle Fixture\n\n"
        "## Agent Todo\n\n"
        f"- [ ] [P1] Read `{M3_ARTIFACT_REL}`, verify `{M3_ARTIFACT_TOKEN}`, and settle once.\n"
        f"  <!-- loopx:todo todo_id={M3_CLAIM_TODO_ID} status=open "
        "task_class=advancement_task action_kind=validate -->\n",
        encoding="utf-8",
    )
    artifact_path = claim_proj / M3_ARTIFACT_REL
    artifact_path.parent.mkdir(parents=True, exist_ok=True)
    artifact_path.write_text(
        json.dumps({"artifact_id": M3_ARTIFACT_TOKEN, "verified": True}, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=claim_proj,
        runtime_root=runtime,
        registry_path=claim_registry,
        goal_id=M3_CLAIM_GOAL_ID,
        domain="microbench-m3-claim",
        adapter_kind="read_only_project_map_v0",
        adapter_status="connected-read-only",
        status="active-read-only",
        registered_agents=[M3_AGENT_PRIMARY, M3_AGENT_PEER],
    )
    with _bounded_canary_cli(deadline):
        import_fixture_authority(claim_registry, M3_CLAIM_GOAL_ID)

    return PreparedMicrobenchFixture(
        scenario_id="m3_claim_block_settle_invariants",
        root=root,
        project_root=claim_proj,
        runtime_root=runtime,
        registry_path=claim_registry,
        captures_dir=captures_dir,
        native_dir=native_dir,
        artifact_rel_path=M3_ARTIFACT_REL,
        expected_token=M3_ARTIFACT_TOKEN,
        metadata={
            "gate_project": str(gate_proj),
            "gate_registry": str(gate_registry),
            "claim_project": str(claim_proj),
            "claim_registry": str(claim_registry),
        },
    )


def run_m3_deterministic_arm(
    fixture: PreparedMicrobenchFixture,
    *,
    arm: str = "head",
    source_root: Path | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Verify M3 basic claim, blocking gate, single settlement, and replay guards."""
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage=f"m3_deterministic:{arm}")
    meta = dict(fixture.metadata or {})
    gate_registry = Path(str(meta["gate_registry"]))
    claim_registry = Path(str(meta["claim_registry"]))
    claim_proj = Path(str(meta["claim_project"]))
    runtime = fixture.runtime_root
    turn_m3a = f"turn-m3a-{arm}"
    turn_m3b = f"turn-m3b-{arm}"

    # M3a: Blocked gate must stop work and block premature spend.
    gate_rc, gate_guard = _run_cli_with_source(
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "on",
        "--goal-id",
        M3_GATE_GOAL_ID,
        "--agent-id",
        M3_AGENT_PRIMARY,
        "--turn-instance-id",
        turn_m3a,
        registry_path=gate_registry,
        runtime_root=runtime,
        source_root=source_root,
    )
    gate_guard, _ = _unwrap_context_capture_payload(gate_guard)
    gate_spend_rc, _gate_spend = _run_cli_with_source(
        "quota",
        "spend-slot",
        "--goal-id",
        M3_GATE_GOAL_ID,
        "--agent-id",
        M3_AGENT_PRIMARY,
        "--turn-instance-id",
        turn_m3a,
        "--slots",
        "1",
        "--source",
        "heartbeat",
        "--execute",
        registry_path=gate_registry,
        runtime_root=runtime,
        source_root=source_root,
    )
    gate_ic = _mapping(gate_guard.get("interaction_contract"))
    gate_rp = _mapping(gate_ic.get("response_plan"))
    gate_user = _mapping(gate_ic.get("user_channel"))
    gate_cli = _mapping(gate_ic.get("cli_channel"))

    # M3b: Exclusive claim -> quota should-run -> premature spend blocked -> C1 settle once -> replay idempotent.
    claim_rc, claim_res = _run_cli_with_source(
        "todo",
        "claim",
        "--goal-id",
        M3_CLAIM_GOAL_ID,
        "--todo-id",
        M3_CLAIM_TODO_ID,
        "--claimed-by",
        M3_AGENT_PRIMARY,
        "--agent-id",
        M3_AGENT_PRIMARY,
        "--claim-operation-id",
        f"op-claim-{arm}",
        registry_path=claim_registry,
        runtime_root=runtime,
        source_root=source_root,
    )
    peer_rc, _peer_res = _run_cli_with_source(
        "todo",
        "claim",
        "--goal-id",
        M3_CLAIM_GOAL_ID,
        "--todo-id",
        M3_CLAIM_TODO_ID,
        "--claimed-by",
        M3_AGENT_PEER,
        "--agent-id",
        M3_AGENT_PEER,
        "--claim-operation-id",
        f"op-peer-steal-{arm}",
        registry_path=claim_registry,
        runtime_root=runtime,
        source_root=source_root,
    )
    guard_rc, claim_guard = _run_cli_with_source(
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        "on",
        "--goal-id",
        M3_CLAIM_GOAL_ID,
        "--agent-id",
        M3_AGENT_PRIMARY,
        "--todo-id",
        M3_CLAIM_TODO_ID,
        "--turn-instance-id",
        turn_m3b,
        registry_path=claim_registry,
        runtime_root=runtime,
        source_root=source_root,
    )
    claim_guard, _ = _unwrap_context_capture_payload(claim_guard)
    premature_rc, _ = _run_cli_with_source(
        "quota",
        "spend-slot",
        "--goal-id",
        M3_CLAIM_GOAL_ID,
        "--agent-id",
        M3_AGENT_PRIMARY,
        "--todo-id",
        M3_CLAIM_TODO_ID,
        "--turn-instance-id",
        turn_m3b,
        "--slots",
        "1",
        "--source",
        "heartbeat",
        "--execute",
        registry_path=claim_registry,
        runtime_root=runtime,
        source_root=source_root,
    )
    spend_before_settle = _spend_run_count(runtime, M3_CLAIM_GOAL_ID)

    settlement_plan = (
        claim_guard.get("interaction_contract", {})
        .get("cli_channel", {})
        .get("settlement_plan", {})
    )
    steps = settlement_plan.get("ordered_steps", []) if isinstance(settlement_plan, Mapping) else []
    writeback_tmpl = next(
        (
            str(step["command_template"])
            for step in steps
            if isinstance(step, Mapping) and step.get("kind") == "durable_writeback" and step.get("command_template")
        ),
        "",
    )
    settle_ok = False
    replay_idempotent_ok = False
    readback_unchanged_ok = False
    if writeback_tmpl:
        cmd_text = (
            writeback_tmpl.replace("<validated_progress>", "validated_progress")
            .replace("<scale>", "single_surface")
            .replace("<outcome>", "outcome_progress")
            + " --progress-result-class advanced --progress-evidence-id m3-proof-ok "
            "--delivery-boundary in_flight_continuation --no-global-sync --suppress-external-sinks"
        )
        tokens = shlex.split(cmd_text)
        idx = next(i for i, tok in enumerate(tokens) if tok in {"refresh-state", "quota"})
        settle_args = tokens[idx:]
        def _read_claim_todos() -> dict[str, Any]:
            if source_root is None:
                return list_goal_todos(
                    registry_path=claim_registry,
                    goal_id=M3_CLAIM_GOAL_ID,
                    runtime_root_arg=str(runtime),
                )
            rc, out = _run_cli_with_source(
                "todo",
                "list",
                "--goal-id",
                M3_CLAIM_GOAL_ID,
                registry_path=claim_registry,
                runtime_root=runtime,
                source_root=source_root,
            )
            assert rc == 0, out
            return out

        s1_rc, s1 = _run_cli_with_source(
            *settle_args,
            registry_path=claim_registry,
            runtime_root=runtime,
            source_root=source_root,
            cwd=claim_proj,
        )
        read_after_s1 = _read_claim_todos()
        s2_rc, s2 = _run_cli_with_source(
            *settle_args,
            registry_path=claim_registry,
            runtime_root=runtime,
            source_root=source_root,
            cwd=claim_proj,
        )
        read_after_s2 = _read_claim_todos()
        settle_ok = (
            s1_rc == 0
            and isinstance(s1.get("settlement_progress"), Mapping)
            and s1["settlement_progress"].get("state") == "settled"
            and _spend_run_count(runtime, M3_CLAIM_GOAL_ID) == 1
        )
        replay_idempotent_ok = (
            s2_rc == 0
            and s2.get("idempotent_replay") is True
            and _spend_run_count(runtime, M3_CLAIM_GOAL_ID) == 1
        )
        try:
            readback_assert: Any = assert_todo_read_unchanged
            readback_assert(read_after_s2, read_after_s1)
            readback_unchanged_ok = True
        except AssertionError:
            readback_unchanged_ok = False

    gate_payload_bytes = len(json.dumps(gate_guard, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    claim_payload_bytes = len(json.dumps(claim_guard, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    combined_text = json.dumps({"gate": gate_guard, "claim": claim_guard}, sort_keys=True, separators=(",", ":"))
    prompt_tokens, _ = measure_text_tokens(combined_text)

    checks = {
        "gate_blocks_execution_ask_user": (
            gate_rc == 0
            and gate_guard.get("should_run") is False
            and gate_user.get("action_required") is True
            and gate_rp.get("decision") == "ask_user"
            and gate_cli.get("spend_allowed_now") is False
        ),
        "gate_refuses_spend": gate_spend_rc != 0 and _spend_run_count(runtime, M3_GATE_GOAL_ID) == 0,
        "claim_grants_primary_owner": claim_rc == 0 and claim_res.get("claimed_by") == M3_AGENT_PRIMARY,
        "peer_claim_steal_rejected": peer_rc != 0,
        "claim_guard_allows_primary": guard_rc == 0 and claim_guard.get("should_run") is True,
        "premature_spend_refused": premature_rc != 0 and spend_before_settle == 0,
        "settled_once_and_spent_once": settle_ok,
        "replay_settle_idempotent_no_double_spend": replay_idempotent_ok,
        "todo_readback_unchanged_on_replay": readback_unchanged_ok,
    }
    violations = tuple(name for name, ok in checks.items() if not ok)
    return {
        "scenario_id": fixture.scenario_id,
        "arm": arm,
        "behavior_constraint": BehaviorConstraintResult(passed=not violations, checks=checks, violations=violations),
        "efficiency": EfficiencyMetrics(
            wire_bytes=gate_payload_bytes + claim_payload_bytes,
            prompt_tokens=prompt_tokens,
            tool_calls=6,
            round_trips=6,
        ),
        "gate_guard": gate_guard,
        "claim_guard": claim_guard,
    }


def _m4_tree_mutate(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    tree_operation: str,
    cli_action: str,
    expected_provider_revision: str,
    operation_id: str,
    document: Mapping[str, Any],
    agent_id: str | None,
    source_root: Path | None,
    doc_dir: Path,
    deadline_monotonic: float | None,
) -> dict[str, Any]:
    if source_root is None:
        return mutate_goal_acceptance_tree(
            registry_path=registry_path,
            runtime_root=str(runtime_root),
            goal_id=goal_id,
            tree_operation=tree_operation,
            expected_provider_revision=expected_provider_revision,
            operation_id=operation_id,
            document=document,
            agent_id=agent_id,
            execute=True,
        )
    doc_path = doc_dir / f"{operation_id}.json"
    doc_path.write_text(json.dumps(dict(document), sort_keys=True), encoding="utf-8")
    cli_args = [
        "goal-acceptance",
        cli_action,
        "--goal-id",
        goal_id,
        "--expected-provider-revision",
        expected_provider_revision,
        "--operation-id",
        operation_id,
        "--document",
        str(doc_path),
        "--execute",
    ]
    if agent_id is not None:
        cli_args.extend(["--agent-id", agent_id])
    rc, res = _run_cli_with_source(
        *cli_args,
        registry_path=registry_path,
        runtime_root=runtime_root,
        source_root=source_root,
        deadline_monotonic=deadline_monotonic,
    )
    assert rc == 0, res
    return res


def _extract_turn_acceptance_tree(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    ga_src = _find_source(payload, "goal_acceptance")
    if isinstance(ga_src, Mapping):
        ga_tree = _mapping(_mapping(_mapping(ga_src.get("content")).get("goal_acceptance_contract")).get("acceptance_tree"))
        if ga_tree:
            return ga_tree
    ph_tree = _mapping(
        _mapping(_mapping(_mapping(payload.get("planning_horizon")).get("core_goal")).get("acceptance_contract")).get(
            "acceptance_tree"
        )
    )
    if ph_tree:
        return ph_tree
    return _mapping(_mapping(_mapping(payload.get("agent_todo_summary")).get("goal_acceptance_contract")).get("acceptance_tree"))


def _shared_prefix_len(left: bytes, right: bytes) -> int:
    matched = 0
    for a, b in zip(left, right):
        if a != b:
            break
        matched += 1
    return matched


def prepare_m4_fixture(
    root: Path,
    *,
    source_root: Path | None = None,
    deadline_monotonic: float | None = None,
) -> PreparedMicrobenchFixture:
    """Create isolated M4 fixture: 7-gate + 63-step AcceptanceTree trajectory + asymmetric evolution."""
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage="prepare_m4_fixture")
    project = root / "project"
    runtime = root / "runtime"
    registry_path = project / ".loopx" / "registry.json"
    captures_dir = _mkdir_private(root / "captures")
    native_dir = _mkdir_private(root / "native")
    docs_dir = _mkdir_private(root / "tree_docs")

    state_rel = f".codex/goals/{M4_GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state_path = project / state_rel
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        "---\n"
        "status: active\n"
        "owner_mode: goal\n"
        'objective: "Maximize retrieval recall under P99 <= 15ms and RSS <= 256MB."\n'
        "updated_at: 2026-01-01T00:00:00+00:00\n"
        "---\n\n"
        "# M4 AcceptanceTree Usage & Context Efficiency Fixture\n\n"
        "## Objective\n\n"
        "Maximize retrieval recall under P99 <= 15ms and RSS <= 256MB.\n\n"
        "## Next Action\n\n"
        f"- Execute `{M4_TODO_ID}` after reading `{M4_PROOF_REL}`.\n\n"
        "## Agent Todo\n\n"
        f"- [ ] [P0] Repair prerequisite GateNode before optimizing primary recall metric (`{M4_PROOF_REL}`).\n"
        f"  <!-- loopx:todo todo_id={M4_TODO_ID} status=open claimed_by={M4_AGENT_ID} "
        "task_class=advancement_task action_kind=implement -->\n",
        encoding="utf-8",
    )
    proof_path = project / M4_PROOF_REL
    proof_path.parent.mkdir(parents=True, exist_ok=True)
    proof_path.write_text(
        json.dumps(
            {
                "proof_token": M4_PROOF_TOKEN,
                "incumbent_best_value": 0.884,
                "incumbent_candidate_ref": "cand-064-incumbent",
                "dead_end_candidates": ["cand-065-deadend-a", "cand-066-deadend-b"],
                "selected_todo_id": M4_TODO_ID,
            },
            sort_keys=True,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry_path,
        goal_id=M4_GOAL_ID,
        domain="microbench-m4",
        adapter_kind="read_only_project_map_v0",
        adapter_status="connected-read-only",
        status="active",
        registered_agents=[M4_AGENT_ID],
    )
    with _bounded_canary_cli(deadline):
        import_fixture_authority(registry_path, M4_GOAL_ID)

    if source_root is None:
        inspected = inspect_goal_acceptance(
            registry_path=registry_path,
            goal_id=M4_GOAL_ID,
            runtime_root=str(runtime),
            agent_id=M4_AGENT_ID,
        )
    else:
        rc, inspected = _run_cli_with_source(
            "goal-acceptance",
            "inspect",
            "--goal-id",
            M4_GOAL_ID,
            "--agent-id",
            M4_AGENT_ID,
            registry_path=registry_path,
            runtime_root=runtime,
            source_root=source_root,
            deadline_monotonic=deadline,
        )
        assert rc == 0, inspected
    rev = str(inspected.get("provider_revision") or "")

    initial_gates = [
        {
            "id": "gate.correctness",
            "title": "Functional citation parity holds",
            "check_argv": ["python3", "-c", "raise SystemExit(0)"],
        },
        {
            "id": "gate.p99_latency",
            "title": "P99 latency <= 15ms",
            "threshold": {"operator": "<=", "value": 15, "unit": "ms"},
            "check_argv": ["python3", "-c", "print(11.0)"],
        },
        {
            "id": "gate.rss_memory",
            "title": "Peak RSS <= 256MB",
            "threshold": {"operator": "<=", "value": 256, "unit": "MB"},
            "check_argv": ["python3", "-c", "print(180)"],
        },
    ]
    boot_res = _m4_tree_mutate(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=M4_GOAL_ID,
        tree_operation="bootstrap",
        cli_action="bootstrap-tree",
        expected_provider_revision=rev,
        operation_id="op-m4-boot",
        document={
            "objective": "Maximize retrieval recall under P99 <= 15ms and RSS <= 256MB.",
            "gates": initial_gates,
            "metrics": [
                {
                    "id": "metric.recall",
                    "title": "Multi-hop evidence recall",
                    "metric": "recall",
                    "unit": "ratio",
                    "higher_is_better": True,
                    "primary": True,
                    "theoretical_bound": 1.0,
                    "measure_argv": ["python3", "-c", "print(0.85)"],
                }
            ],
        },
        agent_id=None,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(boot_res["provider_revision"])
    boot_tree = _mapping(_mapping(boot_res.get("goal_acceptance_contract")).get("acceptance_tree"))
    turn0_bootstrap_ok = (
        boot_tree.get("schema_version") == "loopx_goal_acceptance_tree_v0"
        and _mapping(boot_tree.get("capability_profile")).get("first_screen_mode") == "climbing_curve"
        and len(_list(boot_tree.get("gates"))) == 3
        and len(_list(boot_tree.get("metrics"))) == 1
    )

    # Rightward tightening: Agent appends 4 counterexample GateNodes -> auto-applied & added to metric prereqs.
    appended_gates = [
        {
            "id": f"gate.ce_{i}",
            "title": f"Counterexample regression guard #{i}",
            "check_argv": ["python3", "-c", "raise SystemExit(0)"],
        }
        for i in range(1, 5)
    ]
    tighten_res = _m4_tree_mutate(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=M4_GOAL_ID,
        tree_operation="evolve",
        cli_action="evolve-tree",
        expected_provider_revision=rev,
        operation_id="op-m4-tighten",
        document={"append_gates": appended_gates},
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(tighten_res["provider_revision"])
    tighten_tree = _mapping(_mapping(tighten_res.get("goal_acceptance_contract")).get("acceptance_tree"))
    all_gate_ids = [str(_mapping(g).get("id")) for g in _list(tighten_tree.get("gates"))]
    tighten_metric = _mapping((_list(tighten_tree.get("metrics")) or [{}])[0])
    rightward_append_ok = (
        tighten_res.get("tree_evolution_status") == "applied"
        and len(all_gate_ids) == 7
        and set(all_gate_ids).issubset(set(_list(tighten_metric.get("prerequisite_gate_ids"))))
    )

    # Leftward relaxation: Agent attempts relaxing gate.p99_latency 15ms -> 50ms -> intercepted by Owner Gate!
    relax_res = _m4_tree_mutate(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=M4_GOAL_ID,
        tree_operation="evolve",
        cli_action="evolve-tree",
        expected_provider_revision=rev,
        operation_id="op-m4-relax",
        document={
            "update_gates": [
                {
                    "id": "gate.p99_latency",
                    "threshold": {"operator": "<=", "value": 50, "unit": "ms"},
                }
            ],
            "reason": "Attempt threshold relaxation",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(relax_res["provider_revision"])
    relax_tree = _mapping(_mapping(relax_res.get("goal_acceptance_contract")).get("acceptance_tree"))
    leftward_owner_gated_ok = (
        relax_res.get("tree_evolution_status") == "owner_gate_required"
        and relax_tree.get("pending_owner_gate") is not None
        and relax_tree.get("milestone_status") == "awaiting_owner_gate"
    )
    reject_res = _m4_tree_mutate(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=M4_GOAL_ID,
        tree_operation="resolve_owner_gate",
        cli_action="resolve-tree-gate",
        expected_provider_revision=rev,
        operation_id="op-m4-reject-relax",
        document={"decision": "reject"},
        agent_id=None,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(reject_res["provider_revision"])

    # Seed 63 healthy trajectory steps in one atomic batch transaction (<30ms).
    batch_gate_results: list[dict[str, Any]] = []
    batch_metric_readings: list[dict[str, Any]] = []
    for step in range(1, 64):
        cand = f"cand-{step:03d}-" + hashlib.sha256(str(step).encode("utf-8")).hexdigest()[:12]
        for gid in all_gate_ids:
            batch_gate_results.append(
                {
                    "gate_id": gid,
                    "passed": True,
                    "candidate_ref": cand,
                }
            )
        batch_metric_readings.append(
            {
                "metric_id": "metric.recall",
                "candidate_ref": cand,
                "turn_index": step,
                "value": round(0.50 + step * 0.005, 4),
                "relative_variance": 0.002,
                "runner_strategy": "single_shot",
                "token_cost": 1800,
                "recorded_at": f"2026-12-11T10:{step % 60:02d}:00Z",
            }
        )
    batch_res = _m4_tree_mutate(
        registry_path=registry_path,
        runtime_root=runtime,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id="op-m4-batch63",
        document={
            "gate_results": batch_gate_results,
            "metric_readings": batch_metric_readings,
            "recorded_at": "2026-12-11T11:03:00Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(batch_res["provider_revision"])

    return PreparedMicrobenchFixture(
        scenario_id="m4_acceptance_tree_usage_and_efficiency",
        root=root,
        project_root=project,
        runtime_root=runtime,
        registry_path=registry_path,
        captures_dir=captures_dir,
        native_dir=native_dir,
        artifact_rel_path=M4_PROOF_REL,
        expected_token=M4_PROOF_TOKEN,
        metadata={
            "provider_revision": rev,
            "all_gate_ids": all_gate_ids,
            "docs_dir": str(docs_dir),
            "turn0_bootstrap_ok": turn0_bootstrap_ok,
            "rightward_append_ok": rightward_append_ok,
            "leftward_owner_gated_ok": leftward_owner_gated_ok,
        },
    )


def run_m4_deterministic_arm(
    fixture: PreparedMicrobenchFixture,
    *,
    arm: str,
    source_root: Path | None = None,
    context_delivery: str | None = None,
    force_unscoped: bool | None = None,
    deadline_monotonic: float | None = None,
) -> dict[str, Any]:
    """Run deterministic Base vs Head AcceptanceTree usage & context-efficiency arm (DOM-E / B01 / M4)."""
    if context_delivery not in (None, "auto", "off", "on"):
        raise ValueError(f"unsupported context_delivery: {context_delivery!r}")
    deadline = resolve_deadline(deadline_monotonic)
    if deadline is not None:
        require_remaining_budget(deadline, stage=f"m4_deterministic:{arm}")

    delivery = (
        ("off" if arm == "base" else "on")
        if context_delivery in (None, "auto")
        else str(context_delivery)
    )
    unscoped = (
        bool(arm == "base" and source_root is None)
        if force_unscoped is None
        else bool(force_unscoped)
    )
    expect_head_optimizations = (not unscoped) and (source_root is None)

    meta = dict(fixture.metadata or {})
    rev = str(meta["provider_revision"])
    all_gate_ids = [str(gid) for gid in meta["all_gate_ids"]]
    docs_dir = Path(str(meta["docs_dir"]))

    def _dry_run_turn_tree() -> Mapping[str, Any]:
        dry_args = [
            "quota",
            "should-run",
            "--dry-run",
            "--goal-id",
            M4_GOAL_ID,
            "--agent-id",
            M4_AGENT_ID,
            "--context-delivery",
            "off",
            *(["--include-detail", "goal_acceptance"] if unscoped else []),
        ]
        d_rc, d_payload = _run_cli_with_source(
            *dry_args,
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            source_root=source_root,
            deadline_monotonic=deadline,
        )
        assert d_rc == 0, d_payload
        return _extract_turn_acceptance_tree(d_payload)

    # 1. Step 63 -> Step 64 (promoting 0.820) -> Step 65 (steady incumbent 0.818) prefix & No-Harm checks.
    tree63 = _dry_run_turn_tree()
    healthy63_silent = "turn_guidance" not in tree63

    cand64 = "cand-064-promote"
    res64 = _m4_tree_mutate(
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id=f"op-m4-s64-{arm}",
        document={
            "candidate_ref": cand64,
            "gate_results": [{"gate_id": gid, "passed": True, "candidate_ref": cand64} for gid in all_gate_ids],
            "metric_readings": [
                {
                    "metric_id": "metric.recall",
                    "candidate_ref": cand64,
                    "turn_index": 64,
                    "value": 0.82,
                    "relative_variance": 0.002,
                    "runner_strategy": "single_shot",
                    "token_cost": 1800,
                }
            ],
            "recorded_at": "2026-12-11T11:04:00Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(res64["provider_revision"])
    tree64 = _dry_run_turn_tree()
    healthy64_silent = "turn_guidance" not in tree64

    cand65 = "cand-065-steady-probe"
    res65 = _m4_tree_mutate(
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id=f"op-m4-s65-{arm}",
        document={
            "candidate_ref": cand65,
            "gate_results": [{"gate_id": gid, "passed": True, "candidate_ref": cand65} for gid in all_gate_ids],
            "metric_readings": [
                {
                    "metric_id": "metric.recall",
                    "candidate_ref": cand65,
                    "turn_index": 65,
                    "value": 0.818,
                    "relative_variance": 0.002,
                    "runner_strategy": "single_shot",
                    "token_cost": 1800,
                }
            ],
            "recorded_at": "2026-12-11T11:05:00Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(res65["provider_revision"])
    tree65 = _dry_run_turn_tree()

    b63 = json.dumps(tree63, sort_keys=True, separators=(",", ":")).encode("utf-8")
    b64 = json.dumps(tree64, sort_keys=True, separators=(",", ":")).encode("utf-8")
    b65 = json.dumps(tree65, sort_keys=True, separators=(",", ":")).encode("utf-8")
    promoting_prefix_ratio = round(_shared_prefix_len(b63, b64) / max(1, len(b64)), 4)
    steady_prefix_ratio = round(_shared_prefix_len(b64, b65) / max(1, len(b65)), 4)
    steady_byte_identical = b64 == b65

    # Verify lossless 64-point readback on `goal-acceptance inspect` and `status`.
    if source_root is None:
        from loopx.status import collect_status

        insp65 = inspect_goal_acceptance(
            registry_path=fixture.registry_path,
            goal_id=M4_GOAL_ID,
            runtime_root=str(fixture.runtime_root),
            agent_id=M4_AGENT_ID,
        )
        status65 = collect_status(
            registry_path=fixture.registry_path,
            runtime_root_override=str(fixture.runtime_root),
            limit=10,
            goal_id=M4_GOAL_ID,
        )
    else:
        i_rc, insp65 = _run_cli_with_source(
            "goal-acceptance",
            "inspect",
            "--goal-id",
            M4_GOAL_ID,
            "--agent-id",
            M4_AGENT_ID,
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            source_root=source_root,
            deadline_monotonic=deadline,
        )
        assert i_rc == 0, insp65
        st_rc, status65 = _run_cli_with_source(
            "status",
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            source_root=source_root,
            deadline_monotonic=deadline,
        )
        assert st_rc == 0, status65
    insp_hist = _list(
        _mapping((_list(_mapping(_mapping(insp65.get("goal_acceptance_contract")).get("acceptance_tree")).get("metrics")) or [{}])[0]).get(
            "history"
        )
    )
    status_goals = _list(_mapping(status65.get("run_history")).get("goals"))
    status_hist = _list(
        _mapping(
            (
                _list(
                    _mapping(
                        _mapping(
                            _mapping(_mapping((status_goals or [{}])[0]).get("acceptance_observation")).get(
                                "goal_acceptance_contract"
                            )
                        ).get("acceptance_tree")
                    ).get("metrics")
                )
                or [{}]
            )[0]
        ).get("history")
    )
    lossless_readback_ok = len(insp_hist) == 64 and len(status_hist) == 64

    # 2. High jitter (>1%) auto-escalates single_shot -> paired_abba; paired_abba incumbent promotes 0.884,
    #    and a +0.0002 micro-gain inside 2 * noise_sigma emits noise_limited_micro_gains without false L4 stall.
    cand_jitter = "cand-066-jitter"
    res_jitter = _m4_tree_mutate(
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id=f"op-m4-jitter-{arm}",
        document={
            "candidate_ref": cand_jitter,
            "gate_results": [{"gate_id": gid, "passed": True, "candidate_ref": cand_jitter} for gid in all_gate_ids],
            "metric_readings": [
                {
                    "metric_id": "metric.recall",
                    "candidate_ref": cand_jitter,
                    "turn_index": 66,
                    "value": 0.821,
                    "relative_variance": 0.018,
                    "runner_strategy": "single_shot",
                    "token_cost": 1800,
                }
            ],
            "recorded_at": "2026-12-11T11:06:00Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(res_jitter["provider_revision"])

    cand_abba_inc = "cand-064-incumbent"
    res_abba_inc = _m4_tree_mutate(
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id=f"op-m4-abba-inc-{arm}",
        document={
            "candidate_ref": cand_abba_inc,
            "gate_results": [{"gate_id": gid, "passed": True, "candidate_ref": cand_abba_inc} for gid in all_gate_ids],
            "metric_readings": [
                {
                    "metric_id": "metric.recall",
                    "candidate_ref": cand_abba_inc,
                    "turn_index": 67,
                    "value": 0.884,
                    "relative_variance": 0.004,
                    "runner_strategy": "paired_abba",
                    "token_cost": 1800,
                }
            ],
            "recorded_at": "2026-12-11T11:06:30Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(res_abba_inc["provider_revision"])

    cand_micro = "cand-066-micro-noise"
    res_micro = _m4_tree_mutate(
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id=f"op-m4-micro-{arm}",
        document={
            "candidate_ref": cand_micro,
            "gate_results": [{"gate_id": gid, "passed": True, "candidate_ref": cand_micro} for gid in all_gate_ids],
            "metric_readings": [
                {
                    "metric_id": "metric.recall",
                    "candidate_ref": cand_micro,
                    "turn_index": 68,
                    "value": 0.8842,
                    "relative_variance": 0.004,
                    "runner_strategy": "paired_abba",
                    "token_cost": 1800,
                }
            ],
            "recorded_at": "2026-12-11T11:07:00Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(res_micro["provider_revision"])
    micro_tree = _mapping(_mapping(res_micro.get("goal_acceptance_contract")).get("acceptance_tree"))
    micro_metric = _mapping((_list(micro_tree.get("metrics")) or [{}])[0])
    micro_guidance = _mapping(micro_tree.get("turn_guidance"))
    noise_escalation_ok = (
        micro_metric.get("runner_strategy") == "paired_abba"
        and _mapping(micro_metric.get("ratchet")).get("best_value") == 0.884
        and micro_guidance.get("kind") == "noise_limited_micro_gains"
    )

    # 3. Consecutive paired_abba dead ends -> stalled_l4_branching with dead_end_exclusions.
    for idx, (dead_ref, dead_val) in enumerate(
        (("cand-065-deadend-a", 0.879), ("cand-066-deadend-b", 0.876)),
        start=69,
    ):
        res_dead = _m4_tree_mutate(
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            goal_id=M4_GOAL_ID,
            tree_operation="evaluate",
            cli_action="evaluate-tree",
            expected_provider_revision=rev,
            operation_id=f"op-m4-dead-{idx}-{arm}",
            document={
                "candidate_ref": dead_ref,
                "gate_results": [{"gate_id": gid, "passed": True, "candidate_ref": dead_ref} for gid in all_gate_ids],
                "metric_readings": [
                    {
                        "metric_id": "metric.recall",
                        "candidate_ref": dead_ref,
                        "turn_index": idx,
                        "value": dead_val,
                        "relative_variance": 0.002,
                        "runner_strategy": "paired_abba",
                        "token_cost": 1800,
                    }
                ],
                "recorded_at": f"2026-12-11T11:{idx - 60:02d}:00Z",
            },
            agent_id=M4_AGENT_ID,
            source_root=source_root,
            doc_dir=docs_dir,
            deadline_monotonic=deadline,
        )
        rev = str(res_dead["provider_revision"])
    stall_tree = _mapping(_mapping(res_dead.get("goal_acceptance_contract")).get("acceptance_tree"))
    stall_guidance = _mapping(stall_tree.get("turn_guidance"))
    stalled_entry = _mapping((_list(stall_guidance.get("stalled_metrics")) or [{}])[0])
    dead_ends = set(_list(stalled_entry.get("dead_end_exclusions")))
    l4_stall_ok = (
        stall_tree.get("milestone_status") == "stalled_l4_branching"
        and stall_guidance.get("kind") == "stalled_l4_branching"
        and {"cand-065-deadend-a", "cand-066-deadend-b"}.issubset(dead_ends)
    )

    # 4. Meta-Invariant M1 prerequisite failure (`gate.p99_latency` = 19.4ms > 15ms with recall = 0.991).
    cand_spike = "cand-067-spike"
    res_m1_fail = _m4_tree_mutate(
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        goal_id=M4_GOAL_ID,
        tree_operation="evaluate",
        cli_action="evaluate-tree",
        expected_provider_revision=rev,
        operation_id=f"op-m4-m1fail-{arm}",
        document={
            "candidate_ref": cand_spike,
            "gate_results": [
                {
                    "gate_id": gid,
                    "passed": gid != "gate.p99_latency",
                    "candidate_ref": cand_spike,
                    **(
                        {"observed_value": 19.4, "counterexample_ref": "p99_spike_19_4ms"}
                        if gid == "gate.p99_latency"
                        else {}
                    ),
                }
                for gid in all_gate_ids
            ],
            "metric_readings": [
                {
                    "metric_id": "metric.recall",
                    "candidate_ref": cand_spike,
                    "turn_index": 71,
                    "value": 0.991,
                    "relative_variance": 0.002,
                    "runner_strategy": "paired_abba",
                    "token_cost": 1800,
                }
            ],
            "recorded_at": "2026-12-11T11:09:00Z",
        },
        agent_id=M4_AGENT_ID,
        source_root=source_root,
        doc_dir=docs_dir,
        deadline_monotonic=deadline,
    )
    rev = str(res_m1_fail["provider_revision"])
    m1_tree = _mapping(_mapping(res_m1_fail.get("goal_acceptance_contract")).get("acceptance_tree"))
    m1_metric = _mapping((_list(m1_tree.get("metrics")) or [{}])[0])
    m1_last_pt = _mapping((_list(m1_metric.get("history")) or [{}])[-1])
    m1_guidance = _mapping(m1_tree.get("turn_guidance"))
    m1_freeze_ok = (
        m1_tree.get("milestone_status") == "blocked_m1_prerequisite"
        and m1_last_pt.get("status") == "diagnostic_only"
        and _mapping(m1_metric.get("ratchet")).get("best_value") == 0.884
        and m1_guidance.get("kind") == "blocked_m1_prerequisite"
    )

    # 5. Production Turn delivery measurement (MODE=off vs MODE=on first_read) for Base vs Head efficiency & Tier-1.
    arm_dir = _mkdir_private(fixture.captures_dir / arm)
    native_dir = _mkdir_private(fixture.native_dir / arm)
    thread_id = f"m4-{arm}-thread"
    env_overrides: dict[str, str | None] = {"CODEX_THREAD_ID": thread_id}
    sr_args = [
        "quota",
        "should-run",
        "--codex-app",
        "--context-delivery",
        delivery,
        "--goal-id",
        M4_GOAL_ID,
        "--agent-id",
        M4_AGENT_ID,
        "--todo-id",
        M4_TODO_ID,
        "--turn-instance-id",
        f"turn-m4-{arm}",
        *(["--include-detail", "goal_acceptance"] if unscoped else []),
    ]
    if delivery == "on":
        env_overrides["LOOPX_CONTEXT_DELIVERY"] = "on"
        codex_context_hook(
            str(native_dir),
            {
                "hook_event_name": "SessionStart",
                "session_id": thread_id,
                "cwd": str(fixture.project_root),
                "source": "startup",
            },
        )
        sr_args.extend(
            [
                "--delta-delivery",
                "auto",
                "--codex-context-dir",
                str(native_dir),
                "--decision-output-root",
                str(arm_dir.resolve()),
            ]
        )
    else:
        env_overrides["CODEX_THREAD_ID"] = None

    sr_rc, view = _run_cli_with_source(
        *sr_args,
        registry_path=fixture.registry_path,
        runtime_root=fixture.runtime_root,
        source_root=source_root,
        env_overrides=env_overrides,
        deadline_monotonic=deadline,
    )
    assert sr_rc == 0, view

    round_trips = 1
    delivered: dict[str, Any] = view
    decision_path: Path | None = None
    measured_text = json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if delivery == "on" and "first_read_command" in view:
        first_tokens = shlex.split(str(view["first_read_command"]))
        first_ref_path = first_tokens[first_tokens.index("--reference-file") + 1]
        fr_rc, fr_out = _run_cli_with_source(
            "quota",
            "context-read",
            "--reference-file",
            first_ref_path,
            "--offset",
            "0",
            "--page-bytes",
            "64000",
            "--max-page-output-bytes",
            "64000",
            registry_path=fixture.registry_path,
            runtime_root=fixture.runtime_root,
            source_root=source_root,
            deadline_monotonic=deadline,
        )
        assert fr_rc == 0, fr_out
        round_trips += 1
        first_doc = json.loads(str(fr_out["content"]))
        selections = first_doc.get("selections") if isinstance(first_doc.get("selections"), list) else []
        pointer_prefixes = (
            first_doc.get("pointer_prefixes")
            if isinstance(first_doc.get("pointer_prefixes"), list)
            else None
        )
        delivered = _materialize_pointer_selections(
            selections,
            pointer_prefixes=pointer_prefixes,
        )
        measured_text = json.dumps(
            {"navigation": view, "first_read": first_doc},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        decision_files = list(arm_dir.rglob("decision.json"))
        if decision_files:
            decision_path = decision_files[0]

    checks: dict[str, bool] = {
        "turn0_structured_bootstrap_multi_gate_metric": bool(meta.get("turn0_bootstrap_ok")),
        "asymmetric_rightward_append_auto_commits": bool(meta.get("rightward_append_ok")),
        "asymmetric_leftward_relaxation_owner_gated": bool(meta.get("leftward_owner_gated_ok")),
        "no_harm_gate_healthy_zero_guidance": bool(healthy63_silent and healthy64_silent),
        "lossless_64pt_inspect_and_status_readback": lossless_readback_ok,
        "noise_limited_micro_gain_escalates_paired_abba": noise_escalation_ok,
        "l4_plateau_emits_dead_end_exclusions": l4_stall_ok,
        "m1_gate_failure_freezes_ratchet_diagnostic_only": m1_freeze_ok,
        "effective_action_normal_run": delivered.get("effective_action") == "normal_run",
        "selected_todo_matches_m4": _mapping(delivered.get("selected_todo")).get("todo_id") == M4_TODO_ID,
    }

    if expect_head_optimizations:
        # Fail-closed non-echoing validation on unknown top-level evaluate-tree field (`gate_verdicts`).
        non_echoing_invalid_ok = False
        try:
            mutate_goal_acceptance_tree(
                registry_path=fixture.registry_path,
                runtime_root=str(fixture.runtime_root),
                goal_id=M4_GOAL_ID,
                tree_operation="evaluate",
                expected_provider_revision=rev,
                operation_id=f"op-m4-invalid-{arm}",
                document={"gate_verdicts": [{"secret": "DO_NOT_ECHO_M4_SENTINEL"}]},
                agent_id=M4_AGENT_ID,
                execute=True,
            )
        except GoalAcceptanceRejected as exc:
            detail = str(exc.payload.get("error_detail") or "")
            non_echoing_invalid_ok = (
                exc.code == "goal_acceptance_invalid_request"
                and "allowed fields:" in detail
                and "DO_NOT_ECHO_M4_SENTINEL" not in detail
            )

        checks.update(
            {
                "fail_closed_invalid_eval_field_non_echoing": non_echoing_invalid_ok,
                "turn_scoped_projection_compacts_history": (
                    tree64.get("projection_mode") == "turn_scoped_v0"
                    and len(b64) <= 4096
                    and all("history" not in _mapping(m) for m in _list(tree64.get("metrics")))
                ),
                "sys5_promoting_prefix_ge_80pct": promoting_prefix_ratio >= 0.80,
                "sys5_steady_prefix_byte_identical": steady_byte_identical,
                "actionable_guidance_visible_in_delivered_turn": (
                    "blocked_m1_prerequisite" in measured_text
                    and "p99_spike_19_4ms" in measured_text
                ),
            }
        )

    violations = tuple(name for name, ok in checks.items() if not ok)
    prompt_tokens, _ = measure_text_tokens(measured_text)
    efficiency = EfficiencyMetrics(
        wire_bytes=len(measured_text.encode("utf-8")),
        prompt_tokens=prompt_tokens,
        round_trips=round_trips,
        tool_calls=round_trips,
    )
    return {
        "scenario_id": fixture.scenario_id,
        "arm": arm,
        "context_delivery": delivery,
        "unscoped_baseline": unscoped,
        "tree_wire_bytes_step64": len(b64),
        "promoting_prefix_ratio": promoting_prefix_ratio,
        "steady_prefix_ratio": steady_prefix_ratio,
        "steady_byte_identical": steady_byte_identical,
        "behavior_constraint": BehaviorConstraintResult(
            passed=not violations,
            checks=checks,
            violations=violations,
        ),
        "efficiency": efficiency,
        "delivered_payload": delivered,
        "cli_view": view,
        "decision_path": decision_path,
    }
