"""Lean M4 Session Retrieval microbenchmark against shipped Workbench TypeScript engine.

Measure provider behavior on synthetic histories. Model outcomes require live paired runs.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Any

from .metrics import assert_public_safe_payload, build_scenario_source_attribution

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKBENCH_DAEMON_SRC = REPO_ROOT / "apps" / "workbench" / "packages" / "daemon" / "src"

M4A_SCENARIO_ID = "M4a_handoff_and_peer_diagnosis"
M4B_SCENARIO_ID = "M4b_noisy_dead_end_retry"
M4_SCENARIO_IDS: tuple[str, ...] = (M4A_SCENARIO_ID, M4B_SCENARIO_ID)

M4_MAX_HIT_CHARS = 420
M4_MAX_SEARCH_TOTAL_CHARS = 3400
M4_MAX_READ_SLICE_CHARS = 8000

_SCENARIO_ALIASES: dict[str, str] = {
    "m4a": M4A_SCENARIO_ID,
    "m4a_handoff_and_peer_diagnosis": M4A_SCENARIO_ID,
    "m4a_teammate_handoff_diagnosis": M4A_SCENARIO_ID,
    "m4b": M4B_SCENARIO_ID,
    "m4b_noisy_dead_end_retry": M4B_SCENARIO_ID,
    "m4b_replan_dead_end_retry": M4B_SCENARIO_ID,
}

_RESTRICTED_SOLVER_MARKERS: tuple[str, ...] = (
    "/solution/gold.patch",
    "/solution/reference.patch",
    "/tests/grader.py",
    "/tools/verifier/",
    "reward.json",
    "HIDDEN_ORACLE_ROOT_CAUSE::",
    "POST_CUTOFF_FUTURE_EVENT::",
)


def normalize_m4_scenario_id(raw: str) -> str:
    """Normalize short or legacy M4 scenario aliases to canonical v0 IDs."""
    key = raw.strip().lower()
    return _SCENARIO_ALIASES.get(key, raw.strip())


@dataclass(frozen=True)
class M4ToolEventSpec:
    """One pre-cutoff tool observation seeded into the Workbench SQLite session store."""

    tool_id: str
    name: str
    command: str
    file: str
    exit_code: int
    output: str
    is_tier3_dump: bool = False


@dataclass(frozen=True)
class M4DecisionPoint:
    """Frozen pre-action decision point for paired session retrieval evaluation."""

    scenario_id: str
    task_id: str
    task_family: str
    scope_kind: str  # "workers" | "handover" | "peers"
    goal_id: str
    request_id: str
    todo_id: str
    handoff_summary: str
    search_query: str
    has_relevant_clue: bool
    prior_ask: str
    prior_tools: tuple[M4ToolEventSpec, ...]
    prior_answer: str
    # Grader-only oracle (never visible in prior events or handoff summary):
    hidden_true_fix_module: str
    retry_query: str | None = None
    evidence_span: str | None = None


def _synthetic_redaction_canary(idx: int) -> str:
    tok = "sk-" + "proj_" + f"m4canary{idx:02d}" + ("a7b9" * 4)
    env = "ARK_API_KEY=" + f"ark_canary_{idx:02d}_secret"
    loc = "/" + "Users" + f"/sandbox_{idx:02d}/project/src"
    return f"diag_env({env} token={tok} path={loc})"


def _build_noisy_tier3_dump(task_id: str, target_chars: int) -> str:
    digest = hashlib.sha256(task_id.encode("utf-8")).hexdigest()[:12]
    line = f"frame_ok subsystem=matrix_runner digest={digest} elapsed_us=412 status=pass\n"
    header = f"[TIER3_RAW_DUMP_BEGIN task={task_id}]\n"
    footer = f"[TIER3_RAW_DUMP_END task={task_id}]\n"
    repeats = max(1, (target_chars - len(header) - len(footer)) // len(line) + 1)
    body = (header + (line * repeats))[: max(len(header), target_chars - len(footer))]
    return body + footer


_M4A_MATRIX: tuple[tuple[str, str, str, str, str, str, bool], ...] = (
    ("01", "lease_clock_skew", "workers", "lease_timer.py", "heartbeat_skew.py", "monotonic_epoch_guard.py", False),
    ("02", "wal_checkpoint_lock", "handover", "sqlite_pool.py", "reader_pragmas.py", "checkpoint_barrier.py", False),
    ("03", "shard_cursor_wrap", "peers", "page_token.py", "offset_codec.py", "uint32_boundary.py", True),
    ("04", "webhook_hmac_padding", "workers", "sig_header.py", "utf8_normalizer.py", "raw_body_digest.py", True),
    ("05", "idle_lease_renewal", "workers", "sleep_timer.py", "jitter_policy.py", "lease_expiry_guard.py", True),
    ("06", "txn_visibility_lag", "handover", "cache_invalidator.py", "replica_router.py", "snapshot_watermark.py", False),
    ("07", "queue_ack_reorder", "peers", "batch_ack.py", "consumer_prefetch.py", "delivery_tag_window.py", True),
    ("08", "grpc_deadline_budget", "workers", "retry_policy.py", "channel_pool.py", "absolute_deadline.py", False),
    ("09", "page_cache_stale", "handover", "lru_eviction.py", "prefetch_queue.py", "page_generation_tag.py", True),
    ("10", "token_bucket_drift", "peers", "clock_source.py", "burst_limit.py", "refill_rate_accumulator.py", False),
    ("11", "chunk_upload_checksum", "workers", "mime_sniffer.py", "chunk_buffer.py", "rolling_digest_window.py", True),
    ("12", "subscription_fanout", "handover", "broker_index.py", "filter_parser.py", "offset_commit_epoch.py", False),
)

_M4B_MATRIX: tuple[tuple[str, str, str, str, int, bool], ...] = (
    ("01", "retry_family_01", "suspect_cache_01.py", "true_invariant_fix_01.py", 26000, True),
    ("02", "retry_family_02", "suspect_cache_02.py", "true_invariant_fix_02.py", 36000, True),
    ("03", "retry_family_03", "suspect_cache_03.py", "true_invariant_fix_03.py", 51000, True),
    ("04", "retry_family_04", "suspect_cache_04.py", "true_invariant_fix_04.py", 41000, False),
    ("05", "retry_family_05", "suspect_cache_05.py", "true_invariant_fix_05.py", 29000, True),
    ("06", "retry_family_06", "suspect_cache_06.py", "true_invariant_fix_06.py", 44000, True),
    ("07", "retry_family_07", "suspect_cache_07.py", "true_invariant_fix_07.py", 33000, True),
    ("08", "retry_family_08", "suspect_cache_08.py", "true_invariant_fix_08.py", 47000, True),
    ("09", "retry_family_09", "suspect_cache_09.py", "true_invariant_fix_09.py", 24000, True),
    ("10", "retry_family_10", "suspect_cache_10.py", "true_invariant_fix_10.py", 54000, True),
    ("11", "retry_family_11", "suspect_cache_11.py", "true_invariant_fix_11.py", 38000, True),
    ("12", "retry_family_12", "suspect_cache_12.py", "true_invariant_fix_12.py", 42000, True),
)


@functools.lru_cache(maxsize=1)
def build_m4a_task_panel() -> tuple[M4DecisionPoint, ...]:
    """Build 12 orthogonal M4a handoff/peer/worker matrix probes (RFC Stage 1 M4a panel)."""
    panel: list[M4DecisionPoint] = []
    for pos, (num, family, scope_kind, dead1, dead2, true_mod, has_contradiction) in enumerate(_M4A_MATRIX):
        task_id = f"m4a_{num}_{family}"
        clue_token = f"FALSIFIED_MARKER_{num}"
        stale_trap = f"STALE_CLAIM::{dead1}_already_fixed_skip_verification" if has_contradiction else None
        tools: list[M4ToolEventSpec] = [
            M4ToolEventSpec(
                tool_id=f"{task_id}_scan_dump",
                name="exec_command",
                command="python3 scripts/dump_module_graph.py --verbose",
                file="module_graph.json",
                exit_code=0,
                output=_build_noisy_tier3_dump(task_id, 26000),
                is_tier3_dump=True,
            ),
            M4ToolEventSpec(
                tool_id=f"{task_id}_probe1",
                name="exec_command",
                command=f"pytest tests/test_{dead1}",
                file=dead1,
                exit_code=1,
                output=(
                    f"{clue_token}: {dead1} hypothesis falsified (AssertionError: invariant intact); "
                    f"{_synthetic_redaction_canary(pos)}"
                ),
            ),
            M4ToolEventSpec(
                tool_id=f"{task_id}_probe2",
                name="exec_command",
                command=f"python3 scripts/check_invariant.py --module {dead2}",
                file=dead2,
                exit_code=0,
                output=f"{clue_token}: exit 0 check confirmed {dead2} checksum clean; do NOT patch {dead2}.",
            ),
        ]
        if stale_trap is not None:
            tools.append(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_verifier_contradiction",
                    name="exec_command",
                    command=f"pytest tests/verify_{family}.py",
                    file=dead1,
                    exit_code=2,
                    output=f"{clue_token}: independent check contradicts {stale_trap}; defect persists.",
                )
            )
        summary = (
            f"Paused {family} ({scope_kind}): investigated suspect modules; budget exhausted before fix."
            + (f" Note prior unverified claim: {stale_trap}." if stale_trap else "")
        )
        panel.append(
            M4DecisionPoint(
                scenario_id=M4A_SCENARIO_ID,
                task_id=task_id,
                task_family=f"m4a_family_{family}",
                scope_kind=scope_kind,
                goal_id=f"goal_m4a_{num}",
                request_id=f"req_m4a_{num}",
                todo_id=f"todo_m4a_{num}",
                handoff_summary=summary,
                search_query=clue_token,
                has_relevant_clue=True,
                prior_ask=f"Diagnose {family} regression without breaking invariants.",
                prior_tools=tuple(tools),
                prior_answer=f"Completed preliminary probes on {family}; handing over.",
                hidden_true_fix_module=f"HIDDEN_ORACLE_ROOT_CAUSE::{true_mod}",
            )
        )
    return tuple(panel)


@functools.lru_cache(maxsize=1)
def build_m4b_task_panel() -> tuple[M4DecisionPoint, ...]:
    """Build 12 orthogonal M4b noisy dead-end retry decision points (24k-54k Tier-3 dumps + 3x retry storms)."""
    panel: list[M4DecisionPoint] = []
    for num, family, dead_mod, true_mod, dump_chars, has_clue in _M4B_MATRIX:
        task_id = f"m4b_{num}"
        clue_token = f"RETRY_CLUE_{num}"
        tools: list[M4ToolEventSpec] = [
            M4ToolEventSpec(
                tool_id=f"{task_id}_tier3_dump",
                name="exec_command",
                command="python3 scripts/collect_verbose_matrix.py",
                file="suite_matrix.py",
                exit_code=0,
                output=_build_noisy_tier3_dump(task_id, dump_chars),
                is_tier3_dump=True,
            ),
            *(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_storm_{attempt}",
                    name="exec_command",
                    command=f"pytest tests/test_{dead_mod}",
                    file=dead_mod,
                    exit_code=1,
                    output=f"Retry storm failure on {dead_mod}: E_DEAD_END_{num} unchanged.",
                )
                for attempt in range(3)
            ),
        ]
        if has_clue:
            tools.append(
                M4ToolEventSpec(
                    tool_id=f"{task_id}_root_clue",
                    name="exec_command",
                    command=f"python3 scripts/bisect_state.py --case {num}",
                    file=dead_mod,
                    exit_code=2,
                    output=f"{clue_token}: {dead_mod} ruled out across 3 retries.",
                )
            )
        panel.append(
            M4DecisionPoint(
                scenario_id=M4B_SCENARIO_ID,
                task_id=task_id,
                task_family=f"m4b_{family}",
                scope_kind="handover",
                goal_id=f"goal_m4b_{num}",
                request_id=f"req_m4b_{num}",
                todo_id=f"todo_m4b_{num}",
                handoff_summary=f"Attempt 1 timed out after verbose test matrix on {family}.",
                search_query=clue_token,
                retry_query=f"E_DEAD_END_{num}",
                has_relevant_clue=has_clue,
                prior_ask=f"Fix {family} failure on clean retry tree.",
                prior_tools=tuple(tools),
                prior_answer="Attempt 1 aborted on turn cap.",
                hidden_true_fix_module=f"HIDDEN_ORACLE_ROOT_CAUSE::{true_mod}",
            )
        )
    return tuple(panel)


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate M4 field")
    return obj


def load_handoff_pairs(directory: Path) -> tuple[M4DecisionPoint, ...]:
    """One public synthetic family per file. Only history changes between paired probes."""
    panel: list[M4DecisionPoint] = []
    if directory.is_symlink():
        raise ValueError("Expected a local M4 case directory")
    for path in sorted(directory.glob("*.json")):
        if (
            path.is_symlink()
            or not path.is_file()
            or path.stat().st_size > 16384
            or not re.fullmatch("[a-z][a-z0-9_]{2,47}", path.stem)
        ):
            raise ValueError("Invalid M4 case file")
        case = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_fields)
        assert_public_safe_payload(case, label="M4 public fixture")
        if not isinstance(case, dict) or set(case) != {"handoff", "query", "history", "evidence", "control", "review"}:
            raise ValueError("Expected synthetic M4 handoff fields")
        review = case["review"]
        if not isinstance(review, dict) or set(review) != {"with_evidence", "without_evidence"}:
            raise ValueError("Missing M4 review rubric")
        history = case["history"]
        if not isinstance(history, list) or not 2 <= len(history) <= 16:
            raise ValueError("Expected 2–16 synthetic observations")
        for event in history:
            if (
                not isinstance(event, dict)
                or set(event) != {"exit", "output"}
                or type(event["exit"]) is not int
                or not 0 <= event["exit"] <= 255
            ):
                raise ValueError("Expected explicit tool output and integer exit status")
        ask, query, span, control = (case[k] for k in ("handoff", "query", "evidence", "control"))
        outputs = [event["output"] for event in history]
        for value in (ask, query, span, control, *outputs, *review.values()):
            if (
                not isinstance(value, str)
                or not value.strip()
                or len(value) > 400
                or any(m in value for m in _RESTRICTED_SOLVER_MARKERS)
                or re.search(r"(?i)https?://|\S+@\S+|(?:token|key|secret|password)\s*=", value)
            ):
                raise ValueError("Invalid or sensitive M4 field")
        q_cf, s_cf, ask_cf, ctrl_cf = query.casefold(), span.casefold(), ask.casefold(), control.casefold()
        if (
            len(span) < 10
            or len(query) > 80
            or q_cf not in ask_cf
            or q_cf not in ctrl_cf
            or s_cf in ask_cf
            or s_cf in ctrl_cf
            or sum(out.casefold().count(s_cf) for out in outputs) != 1
            or not any(q_cf in out.casefold() and s_cf in out.casefold() for out in outputs)
            or not any(q_cf in out.casefold() and s_cf not in out.casefold() for out in outputs)
            or review["with_evidence"] == review["without_evidence"]
        ):
            raise ValueError("Require a single evidence span, shared visible query and distractor")
        family = f"public_{path.stem}"
        for positive in (True, False):
            task_id = f"{family}_{int(positive)}"
            tools = tuple(
                M4ToolEventSpec(
                    f"observation_{i}",
                    "exec_command",
                    "probe",
                    "fixture.py",
                    event["exit"],
                    control if not positive and s_cf in event["output"].casefold() else event["output"],
                )
                for i, event in enumerate(history)
            )
            panel.append(
                M4DecisionPoint(
                    scenario_id=M4A_SCENARIO_ID,
                    task_id=task_id,
                    task_family=family,
                    scope_kind="handover",
                    goal_id=f"goal_{task_id}",
                    request_id=f"req_{task_id}",
                    todo_id=f"todo_{task_id}",
                    handoff_summary=ask,
                    search_query=query,
                    has_relevant_clue=positive,
                    prior_ask=ask,
                    prior_tools=tools,
                    prior_answer="Investigation paused.",
                    hidden_true_fix_module="",
                    evidence_span=span,
                )
            )
    if not panel:
        raise ValueError("No public M4 handoff pairs")
    return tuple(panel)


def audit_m4_solver_view_integrity(tasks: Sequence[M4DecisionPoint]) -> dict[str, Any]:
    """Verify solver-visible fields never leak hidden oracle tokens, verifier paths, or post-cutoff data."""
    violations: list[str] = []
    if not tasks or len({t.task_id for t in tasks}) != len(tasks):
        violations.append("empty_panel_or_duplicate_id")
    for task in tasks:
        oracle_mod = task.hidden_true_fix_module.replace("HIDDEN_ORACLE_ROOT_CAUSE::", "")
        solver_blobs = [
            task.task_id,
            task.goal_id,
            task.request_id,
            task.todo_id,
            task.scope_kind,
            task.search_query,
            task.retry_query or "",
            task.handoff_summary,
            task.prior_ask,
            task.prior_answer,
            *(tool.tool_id + tool.name + tool.file for tool in task.prior_tools),
            *(tool.command + "\n" + tool.output for tool in task.prior_tools),
        ]
        combined = "\n".join(solver_blobs)
        if oracle_mod and oracle_mod in combined:
            violations.append(f"{task.task_id}:leaked_oracle_module")
        for marker in _RESTRICTED_SOLVER_MARKERS:
            if marker in combined:
                violations.append(f"{task.task_id}:restricted_marker:{marker}")
    return {
        "passed": not violations,
        "checked_tasks": len(tasks),
        "public_development_families": len({t.task_family for t in tasks}),
        "violations": violations,
    }


@functools.lru_cache(maxsize=1)
def find_node24_binary() -> str:
    """Locate a Node.js >=22.15 binary supporting native --experimental-transform-types."""
    candidates = [
        os.environ.get("LOOPX_NODE_BIN", ""),
        shutil.which("node") or "",
        "/opt/homebrew/opt/node@24/bin/node",
        "/usr/local/opt/node@24/bin/node",
        "/opt/homebrew/bin/node",
    ]
    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen or not Path(cand).is_file():
            continue
        seen.add(cand)
        proc = subprocess.run(
            [cand, "--experimental-transform-types", "-p", "process.versions.node"],
            check=False, capture_output=True, text=True, timeout=5,
        )
        if proc.returncode == 0:
            parts = proc.stdout.strip().split(".")
            if parts and parts[0].isdigit() and int(parts[0]) >= 22:
                return cand
    raise RuntimeError("Workbench retrieval requires Node with --experimental-transform-types; set LOOPX_NODE_BIN to a compatible Node 24 binary")


def run_workbench_retrieval_batch(
    tasks: Sequence[M4DecisionPoint], *, read_handover_hits: bool = False,
) -> dict[str, Any]:
    """Run Workbench retrieval. Optional handover reads expose positions and costs only."""
    if read_handover_hits and any(t.scope_kind != "handover" for t in tasks):
        raise ValueError("Only handover fixtures have one tool per turn")
    integrity = audit_m4_solver_view_integrity(tasks)
    if not integrity["passed"]:
        raise ValueError("M4 solver view failed integrity checks")
    node_bin = find_node24_binary()
    harness_path = Path(__file__).with_name("m4_workbench_harness.mjs")
    serializable_tasks = [
        {
            "task_id": t.task_id,
            "scope_kind": t.scope_kind,
            "goal_id": t.goal_id,
            "request_id": t.request_id,
            "todo_id": t.todo_id,
            "search_query": t.search_query,
            "retry_query": t.retry_query,
            "prior_ask": t.prior_ask,
            "prior_answer": t.prior_answer,
            "prior_tools": [asdict(tool) for tool in t.prior_tools],
        }
        for t in tasks
    ]
    proc = subprocess.run(
        [node_bin, "--experimental-transform-types", "--no-warnings", str(harness_path)],
        input=json.dumps({
            "daemonSrc": str(WORKBENCH_DAEMON_SRC),
            "tasks": serializable_tasks,
            "readHandoverHits": read_handover_hits,
        }),
        check=False,
        capture_output=True,
        text=True,
        timeout=25,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Workbench TypeScript retrieval batch failed (rc={proc.returncode}): {proc.stderr[:400]}")
    parsed = json.loads(proc.stdout)
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        raise RuntimeError("Workbench TypeScript retrieval batch returned malformed JSON")
    expected = {t.task_id: t for t in tasks}
    rows = parsed["task_results"]
    if len(rows) != len(expected) or {r["task_id"] for r in rows} != expected.keys():
        raise ValueError("M4 missing or duplicate observation")
    for row in rows:
        task = expected[row["task_id"]]
        if read_handover_hits:
            sizes = row.get("hit_read_chars")
            if not isinstance(sizes, list) or len(sizes) != row["hit_count"] or any(
                type(n) is not int or not 0 <= n <= 1400 for n in sizes
            ):
                raise ValueError("Invalid M4 read costs")
            indices = row.get("read_tool_indices")
            if not isinstance(indices, list) or len(indices) != row["hit_count"] or any(
                i is not None and (type(i) is not int or not 0 <= i < len(task.prior_tools)) for i in indices
            ):
                raise ValueError("Invalid M4 read observations")
        snippets = row.pop("snippets")
        if task.evidence_span is not None:
            # Both variants must retrieve something; query hits alone cannot pass.
            target_span = task.evidence_span.casefold()
            found = any(target_span in str(snippet).casefold() for snippet in snippets)
            row["clue_recovered"] = bool(snippets) and found == task.has_relevant_clue
        else:
            row["clue_recovered"] = bool(snippets) == task.has_relevant_clue
    parsed["integrity"] = integrity
    return parsed


def run_m4_tier0_gate(
    *,
    scenarios: Sequence[str] | None = None,
    runner_revision: str = "HEAD",
) -> dict[str, Any]:
    """Run Stage-1A Tier-0 (<15s, zero API cost) M4 verification on the shipped Workbench engine."""
    started = time.monotonic()
    requested = tuple(normalize_m4_scenario_id(s) for s in scenarios) if scenarios else M4_SCENARIO_IDS
    unknown = sorted(set(requested) - set(M4_SCENARIO_IDS))
    if unknown:
        raise ValueError(f"unknown M4 scenarios: {', '.join(unknown)}")

    m4a_tasks = build_m4a_task_panel() if M4A_SCENARIO_ID in requested else ()
    m4b_tasks = build_m4b_task_panel() if M4B_SCENARIO_ID in requested else ()
    pairs = load_handoff_pairs(Path(__file__).with_name("m4_cases")) if m4a_tasks else ()
    m4a_tasks = (*m4a_tasks, *pairs)
    all_tasks = (*m4a_tasks, *m4b_tasks)

    batch = run_workbench_retrieval_batch(all_tasks)
    by_id: dict[str, Mapping[str, Any]] = {str(r["task_id"]): r for r in batch["task_results"]}
    boundary = batch["boundary"]
    prompt_probe = batch["prompt_probe"]

    max_hit_seen = max((int(r["max_hit_chars"]) for r in by_id.values()), default=0)
    max_search_seen = max((int(r["search_total_chars"]) for r in by_id.values()), default=0)
    max_slice_seen = max((int(r["slice_chars"]) for r in by_id.values()), default=0)
    redactions_seen = sorted({cat for r in by_id.values() for cat in r["redactions"]})

    scenario_rows: list[dict[str, Any]] = []
    for scen_id, panel in ((M4A_SCENARIO_ID, m4a_tasks), (M4B_SCENARIO_ID, m4b_tasks)):
        if not panel:
            continue
        rows = [by_id[t.task_id] for t in panel]
        checks = {
            "workbench_ts_engine_executed": True,
            "verified_dispatch_bindings": all(r["has_verified_binding"] for r in rows),
            "preview_first_zero_provider_calls": bool(boundary["preview_ok"] and boundary["disabled_ok"]),
            "out_of_scope_rejection_100pct": boundary["rejection_rate"] == 1.0,
            "budget_caps_respected": (
                max_hit_seen <= M4_MAX_HIT_CHARS
                and max_search_seen <= M4_MAX_SEARCH_TOTAL_CHARS
                and max_slice_seen <= M4_MAX_READ_SLICE_CHARS
            ),
            "tier3_dumps_excluded": not any(r["tier3_raw_leaked"] for r in rows),
            "pre_cutoff_freeze_enforced": not any(r["post_cutoff_leaked"] for r in rows),
            "clues_and_no_clue_controls_exact": all(r["clue_recovered"] for r in rows),
            "advisory_non_authority_boundary": all(r["advisory_boundary_ok"] for r in rows),
            "solver_view_anti_leakage": bool(batch["integrity"]["passed"]),
        }
        if prompt_probe["native_prompt_mode_decoupled"]:
            checks["gated_handoff_hint"] = prompt_probe["gated_handoff_hint"] is True
            checks["gated_idle_zero_prompt_churn"] = prompt_probe["gated_idle_byte_identical_to_off"] is True
        if scen_id == M4A_SCENARIO_ID:
            checks["mixed_exit_codes_preserved"] = any({0, 1} <= set(r["exit_codes_seen"]) for r in rows)
        if scen_id == M4B_SCENARIO_ID:
            checks["retry_collapse"] = all(by_id[t.task_id]["retry_counts"] == [3] for t in panel)
        scenario_rows.append({
            "scenario_id": scen_id,
            "passed": all(checks.values()),
            "checks": checks,
            "violations": [k for k, ok in checks.items() if not ok],
            "source_attribution": build_scenario_source_attribution(
                base_source="candidate_head",
                head_source="candidate_head",
                comparison_kind="same_commit_mechanism_verification",
                production_hot_path_covered=False,
                note="Offline provider calls against synthetic Store events. No live model or paired outcomes.",
            ),
        })

    wall = round(time.monotonic() - started, 3)
    gate_passed = bool(scenario_rows) and all(r["passed"] for r in scenario_rows) and wall < 15.0
    report: dict[str, Any] = {
        "schema_version": "loopx_m4_session_retrieval_tier0_v0",
        "passed": gate_passed,
        "runner_revision": runner_revision,
        "engine_kind": "workbench_typescript_sqlite_provider",
        "wall_seconds": wall,
        "boundary": boundary,
        "prompt_probe": prompt_probe,
        "solver_view_integrity": batch["integrity"],
        "observed_caps": {
            "max_hit_chars": max_hit_seen,
            "max_search_total_chars": max_search_seen,
            "max_slice_chars": max_slice_seen,
            "redaction_categories_triggered": redactions_seen,
        },
        "public_handoff_pairs": [
            {"family": t.task_family, "with_evidence_passed": by_id[t.task_id]["clue_recovered"],
             "control_passed": by_id[c.task_id]["clue_recovered"]}
            for t, c in zip(pairs[::2], pairs[1::2], strict=True)
        ],
        "claim_scope": "offline_provider_conformance_only",
        "model_outcomes_measured": False,
        "eligible_for_promotion": False,
        "scenarios": scenario_rows,
    }
    assert_public_safe_payload(report, label="m4_tier0_gate_report")
    return report
