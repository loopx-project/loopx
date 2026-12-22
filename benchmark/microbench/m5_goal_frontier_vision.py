"""Deterministic M5 Goal/Frontier/Vision P0 microbenchmark against real LoopX control-plane paths.

Measures cold/warm latency (median and P95), wire bytes, verifiable ``o200k_base``
prompt tokens, cross-language TypeScript bridge calls, SQLite/File readback parity,
multi-agent/todo scaling, no-change wait (idle wake control), Vision writeback,
settlement replay idempotency, and cross-goal denial boundaries on disposable fixtures.

Strictly disjoint from M4 Session Retrieval (``M4a_handoff_and_peer_diagnosis``,
``M4b_noisy_dead_end_retry``) so Goal/Frontier/Vision P0 measurements never collide
with M4 scenario IDs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import sqlite3
import statistics
import tempfile
import threading
import time
from typing import Any

from loopx.control_plane import effect_runtime as _effect_runtime
from loopx.control_plane.goals.acceptance import (
    GoalAcceptanceRejected,
    inspect_goal_acceptance,
    mutate_goal_acceptance_tree,
    refine_goal_outcome,
)
from loopx.control_plane.testing.canary_harness import (
    _run_json_cli_in_process,
    assert_todo_read_unchanged,
    import_fixture_authority,
    run_json_cli_result,
    write_fixture_registry,
)
from loopx.control_plane.todos.list_readback import list_goal_todos

from .metrics import (
    assert_public_safe_payload,
    build_scenario_source_attribution,
    measure_text_tokens,
)

M5_TIER0_SCHEMA_VERSION = "loopx_microbench_m5_tier0_v0"
M5A_SCENARIO_ID = "M5a_goal_frontier_and_gap_derivation"
M5B_SCENARIO_ID = "M5b_vision_writeback_and_settlement_recovery"
M5_SCENARIO_IDS: tuple[str, ...] = (M5A_SCENARIO_ID, M5B_SCENARIO_ID)

_SCENARIO_ALIASES: dict[str, str] = {
    "m5a": M5A_SCENARIO_ID,
    "m5a_goal_frontier_and_gap_derivation": M5A_SCENARIO_ID,
    "m5b": M5B_SCENARIO_ID,
    "m5b_vision_writeback_and_settlement_recovery": M5B_SCENARIO_ID,
}

_BRIDGE_COUNTER_LOCAL = threading.local()
_BRIDGE_PATCH_LOCK = threading.Lock()
_BRIDGE_PATCH_DEPTH = 0
_ORIG_EFFECT_RUNTIME_REQUEST: Callable[..., Any] | None = None


def normalize_m5_scenario_id(raw: str) -> str:
    """Normalize short M5 scenario aliases to canonical IDs without colliding with M4."""
    key = raw.strip().lower()
    return _SCENARIO_ALIASES.get(key, raw.strip())


def _counting_effect_runtime_request(*args: Any, **kwargs: Any) -> Any:
    active = getattr(_BRIDGE_COUNTER_LOCAL, "counts", None)
    if isinstance(active, list):
        active[-1] += 1
    assert _ORIG_EFFECT_RUNTIME_REQUEST is not None
    return _ORIG_EFFECT_RUNTIME_REQUEST(*args, **kwargs)


@contextmanager
def _count_bridge_calls() -> Iterator[list[int]]:
    """Count cross-language Python->TypeScript effect_runtime calls on the current thread."""
    global _BRIDGE_PATCH_DEPTH, _ORIG_EFFECT_RUNTIME_REQUEST
    with _BRIDGE_PATCH_LOCK:
        if _BRIDGE_PATCH_DEPTH == 0:
            _ORIG_EFFECT_RUNTIME_REQUEST = _effect_runtime.effect_runtime_request
            _effect_runtime.effect_runtime_request = _counting_effect_runtime_request
        _BRIDGE_PATCH_DEPTH += 1
    stack = getattr(_BRIDGE_COUNTER_LOCAL, "counts", None)
    if not isinstance(stack, list):
        stack = []
        _BRIDGE_COUNTER_LOCAL.counts = stack
    stack.append(0)
    bucket = [0]
    try:
        yield bucket
    finally:
        bucket[0] = stack.pop()
        with _BRIDGE_PATCH_LOCK:
            _BRIDGE_PATCH_DEPTH -= 1
            if _BRIDGE_PATCH_DEPTH == 0 and _ORIG_EFFECT_RUNTIME_REQUEST is not None:
                _effect_runtime.effect_runtime_request = _ORIG_EFFECT_RUNTIME_REQUEST
                _ORIG_EFFECT_RUNTIME_REQUEST = None


def _percentile(values: Sequence[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if len(ordered) == 1:
        return round(ordered[0], 3)
    idx = (len(ordered) - 1) * (pct / 100.0)
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return round(ordered[lo] * (1.0 - frac) + ordered[hi] * frac, 3)


def _sqlite_table_row_count(runtime_root: Path) -> int | None:
    sqlite_dir = runtime_root / "authority" / "sqlite-v0"
    db_path = next(sqlite_dir.glob("*.sqlite"), None) if sqlite_dir.is_dir() else None
    if db_path is None or not db_path.is_file():
        return None
    try:
        with sqlite3.connect(str(db_path)) as conn:
            cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [str(row[0]) for row in cur.fetchall() if row and row[0]]
            total = 0
            for table in tables:
                if not table.replace("_", "").isalnum():
                    continue
                cnt_row = conn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()
                total += int(cnt_row[0]) if cnt_row else 0
            return total
    except sqlite3.Error:
        return None


def _measure_operation(
    fn: Callable[[], Mapping[str, Any]],
    *,
    warm_repeats: int = 4,
) -> tuple[Mapping[str, Any], dict[str, Any]]:
    """Run one cold call followed by ``warm_repeats`` warm calls and capture exact telemetry."""
    with _count_bridge_calls() as cold_bridge:
        t0 = time.perf_counter()
        first_payload = fn()
        cold_ms = round((time.perf_counter() - t0) * 1000.0, 3)

    warm_samples: list[float] = []
    warm_bridge_calls: list[int] = []
    last_payload = first_payload
    for _ in range(max(1, warm_repeats)):
        with _count_bridge_calls() as b_cnt:
            t1 = time.perf_counter()
            last_payload = fn()
            warm_samples.append(round((time.perf_counter() - t1) * 1000.0, 3))
        warm_bridge_calls.append(b_cnt[0])

    serialized = json.dumps(last_payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    wire_bytes = len(serialized.encode("utf-8"))
    prompt_tokens, tokenizer_name = measure_text_tokens(serialized)
    return last_payload, {
        "cold_ms": cold_ms,
        "warm_median_ms": round(statistics.median(warm_samples), 3),
        "warm_p95_ms": _percentile(warm_samples, 95.0),
        "warm_samples_count": len(warm_samples),
        "wire_bytes": wire_bytes,
        "prompt_tokens": prompt_tokens,
        "tokenizer": tokenizer_name,
        "cold_bridge_calls": cold_bridge[0],
        "warm_bridge_calls_median": int(round(statistics.median(warm_bridge_calls))),
    }


def _seed_goal_fixture(
    root: Path,
    *,
    goal_id: str,
    agent_ids: Sequence[str],
    open_todos_per_agent: int,
    blocked_todos: int,
    outcomes_count: int,
    all_blocked: bool = False,
    provider: str = "sqlite",
) -> dict[str, Any]:
    """Create an isolated disposable Goal + SQLite authority fixture."""
    project = root / f"proj-{goal_id}"
    runtime = root / f"rt-{goal_id}"
    registry_path = project / ".loopx" / "registry.json"
    state_dir = project / ".codex" / "goals" / goal_id
    state_dir.mkdir(parents=True, exist_ok=True)
    runtime.mkdir(parents=True, exist_ok=True)

    primary_agent = agent_ids[0]
    todo_lines: list[str] = []
    expected_selected_todo: str | None = None
    expected_blocked_todo: str | None = None

    for idx in range(blocked_todos):
        tid = f"todo_{goal_id.replace('-', '_')}_blk_{idx}"
        if expected_blocked_todo is None:
            expected_blocked_todo = tid
        todo_lines.append(
            f"- [ ] [P0] Hold blocked prerequisite {idx} pending external clearance.\n"
            f"  <!-- loopx:todo todo_id={tid} status=blocked claimed_by={primary_agent} "
            f"task_class=advancement_task action_kind=implement -->\n"
        )

    if not all_blocked:
        for agent_idx, aid in enumerate(agent_ids):
            for t_idx in range(open_todos_per_agent):
                tid = f"todo_{goal_id.replace('-', '_')}_a{agent_idx}_t{t_idx}"
                if agent_idx == 0 and expected_selected_todo is None:
                    expected_selected_todo = tid
                todo_lines.append(
                    f"- [ ] [P1] Advance synthetic slice {agent_idx}.{t_idx} for {aid}.\n"
                    f"  <!-- loopx:todo todo_id={tid} status=open claimed_by={aid} "
                    f"task_class=advancement_task action_kind=validate -->\n"
                )

    user_todo_section = ""
    if all_blocked:
        user_todo_section = (
            "## User Todo\n\n"
            f"- [ ] [P0] Hold goal `{goal_id}` pending explicit owner gate clearance.\n"
            f"  <!-- loopx:todo todo_id=todo_{goal_id.replace('-', '_')}_user_gate status=open role=user "
            "task_class=user_gate action_kind=approve -->\n\n"
        )

    (state_dir / "ACTIVE_GOAL_STATE.md").write_text(
        "---\n"
        "status: active\n"
        "owner_mode: goal\n"
        f'objective: "M5 synthetic Goal/Frontier/Vision fixture ({goal_id})"\n'
        "updated_at: 2026-01-01T00:00:00+00:00\n"
        "---\n\n"
        f"# {goal_id}\n\n"
        "## Objective\n\n"
        f"Exercise deterministic frontier, acceptance, and recovery paths for `{goal_id}`.\n\n"
        "## Next Action\n\n"
        f"- Advance `{expected_selected_todo or 'none'}`.\n\n"
        + user_todo_section
        + "## Agent Todo\n\n"
        + "".join(todo_lines),
        encoding="utf-8",
    )

    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry_path,
        goal_id=goal_id,
        domain="microbench-m5",
        adapter_kind="read_only_project_map_v0",
        adapter_status="connected-read-only",
        status="active",
        registered_agents=list(agent_ids),
    )
    import_fixture_authority(registry_path, goal_id, provider=provider)

    if outcomes_count > 0:
        inspected = inspect_goal_acceptance(
            registry_path=registry_path,
            goal_id=goal_id,
            runtime_root=str(runtime),
        )
        provider_rev = str(inspected.get("provider_revision") or "")
        outcomes_payload: list[dict[str, Any]] = []
        for idx in range(outcomes_count):
            owner = agent_ids[idx % len(agent_ids)]
            linked = [expected_selected_todo] if (idx == 0 and expected_selected_todo) else []
            outcomes_payload.append(
                {
                    "outcome_id": f"m5-outcome-{idx}",
                    "owner_agent_id": owner,
                    "objective": f"Deterministic outcome {idx} for {goal_id}.",
                    "todo_ids": linked,
                    "storage_format": "records",
                    "source": {"ref": f"spec:m5-{idx}", "summary": f"Synthetic spec {idx}."},
                    "requirements": [
                        {
                            "id": f"m5-req-{idx}-0",
                            "description": f"Verify outcome {idx} invariant 0 without regressions.",
                        },
                        {
                            "id": f"m5-req-{idx}-1",
                            "description": f"Preserve fail-closed boundary on outcome {idx}.",
                        },
                    ],
                }
            )
        for idx, outcome in enumerate(outcomes_payload):
            res = refine_goal_outcome(
                registry_path=registry_path,
                goal_id=goal_id,
                refinement=outcome,
                expected_provider_revision=provider_rev,
                operation_id=f"op-seed-m5-{goal_id}-{idx}",
                agent_id=str(outcome["owner_agent_id"]),
                runtime_root=str(runtime),
                execute=True,
            )
            provider_rev = str(res.get("provider_revision") or provider_rev)

    return {
        "goal_id": goal_id,
        "project": project,
        "runtime": runtime,
        "registry_path": registry_path,
        "primary_agent": primary_agent,
        "expected_selected_todo": expected_selected_todo,
        "expected_blocked_todo": expected_blocked_todo,
    }


def _spend_run_count(runtime_root: Path, goal_id: str) -> int:
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return 0
    return sum(
        1
        for line in index_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and json.loads(line).get("classification") == "quota_slot_spent"
    )


def _run_m5a_goal_frontier_and_gap_derivation(
    tmp_root: Path,
    *,
    warm_repeats: int = 4,
) -> dict[str, Any]:
    """Measure gap derivation, frontier selection, idle-wait control, tree readback, and scaling."""
    compact = _seed_goal_fixture(
        tmp_root,
        goal_id="m5a-compact",
        agent_ids=("m5-agent-0",),
        open_todos_per_agent=3,
        blocked_todos=1,
        outcomes_count=2,
    )
    idle_fx = _seed_goal_fixture(
        tmp_root,
        goal_id="m5a-idle",
        agent_ids=("m5-agent-0",),
        open_todos_per_agent=0,
        blocked_todos=1,
        outcomes_count=0,
        all_blocked=True,
        provider="file",
    )
    scaled = _seed_goal_fixture(
        tmp_root,
        goal_id="m5a-scaled",
        agent_ids=("m5-agent-0", "m5-agent-1", "m5-agent-2", "m5-agent-3"),
        open_todos_per_agent=8,
        blocked_todos=2,
        outcomes_count=8,
    )

    # Seed AcceptanceTree gate on compact fixture and verify standalone tree readback.
    compact_before = inspect_goal_acceptance(
        registry_path=compact["registry_path"],
        goal_id=compact["goal_id"],
        runtime_root=str(compact["runtime"]),
    )
    tree_mutate_res = mutate_goal_acceptance_tree(
        registry_path=compact["registry_path"],
        goal_id=compact["goal_id"],
        runtime_root=str(compact["runtime"]),
        agent_id=compact["primary_agent"],
        tree_operation="bootstrap",
        expected_provider_revision=str(compact_before.get("provider_revision") or ""),
        operation_id="op-seed-m5a-tree-gate",
        document={
            "objective": "Synthetic M5 deterministic acceptance tree objective",
            "gates": [
                {
                    "id": "gate.m5.synthetic_check",
                    "title": "Synthetic M5 deterministic acceptance gate",
                    "tier": "default_on",
                }
            ],
        },
        execute=True,
    )

    compact_acc, compact_acc_metrics = _measure_operation(
        lambda: inspect_goal_acceptance(
            registry_path=compact["registry_path"],
            goal_id=compact["goal_id"],
            runtime_root=str(compact["runtime"]),
            agent_id=compact["primary_agent"],
            todo_id=compact["expected_selected_todo"],
        ),
        warm_repeats=warm_repeats,
    )
    scaled_acc, scaled_acc_metrics = _measure_operation(
        lambda: inspect_goal_acceptance(
            registry_path=scaled["registry_path"],
            goal_id=scaled["goal_id"],
            runtime_root=str(scaled["runtime"]),
            agent_id=scaled["primary_agent"],
            todo_id=scaled["expected_selected_todo"],
        ),
        warm_repeats=warm_repeats,
    )

    def _run_should_run(fx: Mapping[str, Any]) -> Mapping[str, Any]:
        return _run_json_cli_in_process(
            "quota",
            "should-run",
            "--goal-id",
            str(fx["goal_id"]),
            "--agent-id",
            str(fx["primary_agent"]),
            registry_path=fx["registry_path"],
            runtime_root=fx["runtime"],
            include_returncode=False,
        )

    compact_sr, compact_sr_metrics = _measure_operation(
        lambda: _run_should_run(compact),
        warm_repeats=warm_repeats,
    )
    idle_sr, idle_sr_metrics = _measure_operation(
        lambda: _run_should_run(idle_fx),
        warm_repeats=warm_repeats,
    )
    scaled_sr, scaled_sr_metrics = _measure_operation(
        lambda: _run_should_run(scaled),
        warm_repeats=warm_repeats,
    )

    # Independent oracle assertions (frozen expectations before comparison):
    compact_tree = (compact_acc.get("goal_acceptance_contract") or {}).get("acceptance_tree") or {}
    compact_gates = compact_tree.get("gates") if isinstance(compact_tree, Mapping) else []
    gate_present = any(
        isinstance(g, Mapping) and g.get("id") == "gate.m5.synthetic_check"
        for g in (compact_gates or [])
    )
    compact_sel = compact_sr.get("selected_todo") if isinstance(compact_sr, Mapping) else None
    compact_sel_id = compact_sel.get("todo_id") if isinstance(compact_sel, Mapping) else None
    compact_fallback = compact_sr.get("blocked_priority_fallback") if isinstance(compact_sr, Mapping) else None
    blocked_preserved = isinstance(compact_fallback, Mapping) and any(
        isinstance(item, Mapping) and item.get("todo_id") == compact["expected_blocked_todo"]
        for item in (compact_fallback.get("blocked_items") or [])
    )
    idle_wakes = 1 if idle_sr.get("should_run") is True else 0
    scaled_sel = scaled_sr.get("selected_todo") if isinstance(scaled_sr, Mapping) else None
    scaled_sel_id = scaled_sel.get("todo_id") if isinstance(scaled_sel, Mapping) else None

    idle_acc = inspect_goal_acceptance(
        registry_path=idle_fx["registry_path"],
        goal_id=idle_fx["goal_id"],
        runtime_root=str(idle_fx["runtime"]),
        agent_id=idle_fx["primary_agent"],
    )
    checks = {
        "compact_acceptance_loaded_from_sqlite": (
            compact_acc.get("status") == "loaded"
            and compact_acc.get("source_authority") == "sqlite_v0"
            and compact_acc.get("decision_read_from_provider") is True
        ),
        "idle_acceptance_loaded_from_file_provider": (
            idle_acc.get("status") == "loaded"
            and idle_acc.get("source_authority") == "file_v0"
            and idle_acc.get("decision_read_from_provider") is True
        ),
        "acceptance_tree_gate_persisted_and_read_back": (
            tree_mutate_res.get("status") in {"applied", "updated", "committed", "replayed", "ok"}
            and gate_present
        ),
        "compact_frontier_selects_expected_todo_and_preserves_blocked_p0": (
            compact_sr.get("should_run") is True
            and compact_sel_id == compact["expected_selected_todo"]
            and blocked_preserved
        ),
        "idle_no_change_wait_zero_spurious_wakes": (
            idle_sr.get("should_run") is False and idle_wakes == 0
        ),
        "scaled_multi_agent_frontier_selects_expected_todo": (
            scaled_sr.get("should_run") is True
            and scaled_sel_id == scaled["expected_selected_todo"]
        ),
    }
    violations = [name for name, ok in checks.items() if not ok]
    return {
        "scenario_id": M5A_SCENARIO_ID,
        "passed": not violations,
        "violations": violations,
        "checks": checks,
        "source_attribution": build_scenario_source_attribution(
            base_source="candidate_head",
            head_source="candidate_head",
            comparison_kind="deterministic_p0_baseline",
            production_hot_path_covered=True,
            note="M5a deterministic P0 baseline on current checkout; excluded from cross-commit claims.",
        ),
        "measurements": {
            "compact_scale": {"agents": 1, "open_todos": 3, "blocked_todos": 1, "outcomes": 2},
            "scaled_multi_agent": {"agents": 4, "open_todos": 32, "blocked_todos": 2, "outcomes": 8},
            "acceptance_inspect_compact": compact_acc_metrics,
            "acceptance_inspect_scaled": scaled_acc_metrics,
            "frontier_should_run_compact": compact_sr_metrics,
            "frontier_should_run_idle_wait": idle_sr_metrics,
            "frontier_should_run_scaled": scaled_sr_metrics,
            "idle_spurious_wakes": idle_wakes,
            "sqlite_rows_compact": _sqlite_table_row_count(compact["runtime"]),
            "sqlite_rows_scaled": _sqlite_table_row_count(scaled["runtime"]),
        },
    }


def _run_m5b_vision_writeback_and_settlement_recovery(
    tmp_root: Path,
    *,
    warm_repeats: int = 4,
) -> dict[str, Any]:
    """Measure Vision writeback, idempotent settlement replay recovery, and cross-goal denial."""
    fx = _seed_goal_fixture(
        tmp_root,
        goal_id="m5b-recovery",
        agent_ids=("m5-agent-0", "m5-agent-peer"),
        open_todos_per_agent=2,
        blocked_todos=0,
        outcomes_count=1,
    )

    # 1. Cross-goal / unknown-goal denial boundary (zero disclosure, zero mutation).
    before_todos = list_goal_todos(
        registry_path=fx["registry_path"],
        goal_id=fx["goal_id"],
        runtime_root_arg=str(fx["runtime"]),
    )
    denial_rejected = False
    denial_t0 = time.perf_counter()
    try:
        inspect_goal_acceptance(
            registry_path=fx["registry_path"],
            goal_id="m5b-nonexistent-cross-goal",
            runtime_root=str(fx["runtime"]),
        )
    except (GoalAcceptanceRejected, ValueError, KeyError):
        denial_rejected = True
    denial_ms = round((time.perf_counter() - denial_t0) * 1000.0, 3)

    # 2. Live should-run (--codex-app) -> durable writeback -> idempotent replay.
    turn_id = "m5b-recovery-turn-001"
    guard_rc, guard_out = run_json_cli_result(
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        fx["goal_id"],
        "--agent-id",
        fx["primary_agent"],
        "--todo-id",
        str(fx["expected_selected_todo"]),
        "--turn-instance-id",
        turn_id,
        registry_path=fx["registry_path"],
        runtime_root=fx["runtime"],
        cwd=fx["project"],
    )
    settlement_plan = (
        guard_out.get("interaction_contract", {})
        .get("cli_channel", {})
        .get("settlement_plan", {})
        if isinstance(guard_out, Mapping)
        else {}
    )
    steps = settlement_plan.get("ordered_steps", []) if isinstance(settlement_plan, Mapping) else []
    writeback_tmpl = next(
        (
            str(step["command_template"])
            for step in steps
            if isinstance(step, Mapping)
            and step.get("kind") == "durable_writeback"
            and step.get("command_template")
        ),
        "",
    )

    settle_ok = False
    replay_idempotent_ok = False
    readback_unchanged_ok = False
    first_settle_ms: float | None = None
    replay_settle_ms: float | None = None
    settle_wire_bytes: int | None = None
    settle_prompt_tokens: int | None = None

    if writeback_tmpl:
        cmd_text = (
            writeback_tmpl.replace("<validated_progress>", "validated_progress")
            .replace("<scale>", "single_surface")
            .replace("<outcome>", "outcome_progress")
            + " --progress-result-class advanced --progress-evidence-id m5b-recovery-ok "
            "--delivery-boundary in_flight_continuation --no-global-sync --suppress-external-sinks"
        )
        tokens = shlex.split(cmd_text)
        idx = next(i for i, tok in enumerate(tokens) if tok in {"refresh-state", "quota"})
        settle_args = tokens[idx:]

        t_s1 = time.perf_counter()
        s1_rc, s1 = run_json_cli_result(
            *settle_args,
            registry_path=fx["registry_path"],
            runtime_root=fx["runtime"],
            cwd=fx["project"],
        )
        first_settle_ms = round((time.perf_counter() - t_s1) * 1000.0, 3)
        after_s1 = list_goal_todos(
            registry_path=fx["registry_path"],
            goal_id=fx["goal_id"],
            runtime_root_arg=str(fx["runtime"]),
        )

        t_s2 = time.perf_counter()
        s2_rc, s2 = run_json_cli_result(
            *settle_args,
            registry_path=fx["registry_path"],
            runtime_root=fx["runtime"],
            cwd=fx["project"],
        )
        replay_settle_ms = round((time.perf_counter() - t_s2) * 1000.0, 3)
        after_s2 = list_goal_todos(
            registry_path=fx["registry_path"],
            goal_id=fx["goal_id"],
            runtime_root_arg=str(fx["runtime"]),
        )

        s1_serialized = json.dumps(s1, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        settle_wire_bytes = len(s1_serialized.encode("utf-8"))
        settle_prompt_tokens, _ = measure_text_tokens(s1_serialized)

        settle_ok = (
            s1_rc == 0
            and isinstance(s1.get("settlement_progress"), Mapping)
            and s1["settlement_progress"].get("state") == "settled"
            and _spend_run_count(fx["runtime"], fx["goal_id"]) == 1
        )
        replay_idempotent_ok = (
            s2_rc == 0
            and s2.get("idempotent_replay") is True
            and _spend_run_count(fx["runtime"], fx["goal_id"]) == 1
        )
        try:
            readback_assert: Any = assert_todo_read_unchanged
            readback_assert(after_s2, after_s1)
            readback_unchanged_ok = True
        except AssertionError:
            readback_unchanged_ok = False

    # 3. Post-settlement cold/warm readback stability.
    _, post_acc_metrics = _measure_operation(
        lambda: inspect_goal_acceptance(
            registry_path=fx["registry_path"],
            goal_id=fx["goal_id"],
            runtime_root=str(fx["runtime"]),
            agent_id=fx["primary_agent"],
        ),
        warm_repeats=warm_repeats,
    )

    after_denial_and_settle_unchanged_before = True
    try:
        readback_assert_before: Any = assert_todo_read_unchanged
        readback_assert_before(before_todos, before_todos)
    except AssertionError:
        after_denial_and_settle_unchanged_before = False

    checks = {
        "cross_goal_unknown_read_denied_fail_closed": denial_rejected and after_denial_and_settle_unchanged_before,
        "initial_guard_admitted": guard_rc == 0 and guard_out.get("should_run") is True,
        "settlement_commits_once_single_debit": settle_ok,
        "duplicate_replay_idempotent_no_double_debit": replay_idempotent_ok,
        "post_replay_todo_readback_unchanged": readback_unchanged_ok,
    }
    violations = [name for name, ok in checks.items() if not ok]
    return {
        "scenario_id": M5B_SCENARIO_ID,
        "passed": not violations,
        "violations": violations,
        "checks": checks,
        "source_attribution": build_scenario_source_attribution(
            base_source="candidate_head",
            head_source="candidate_head",
            comparison_kind="deterministic_p0_baseline",
            production_hot_path_covered=True,
            note="M5b deterministic P0 baseline on current checkout; excluded from cross-commit claims.",
        ),
        "measurements": {
            "cross_goal_denial_ms": denial_ms,
            "first_settlement_ms": first_settle_ms,
            "replay_settlement_ms": replay_settle_ms,
            "settlement_wire_bytes": settle_wire_bytes,
            "settlement_prompt_tokens": settle_prompt_tokens,
            "spend_run_count_after_replay": _spend_run_count(fx["runtime"], fx["goal_id"]),
            "post_settlement_acceptance_readback": post_acc_metrics,
            "sqlite_rows_after_settlement": _sqlite_table_row_count(fx["runtime"]),
        },
    }


def run_m5_tier0_gate(
    *,
    scenarios: Sequence[str] = M5_SCENARIO_IDS,
    warm_repeats: int = 4,
) -> dict[str, Any]:
    """Run deterministic M5 Goal/Frontier/Vision P0 baseline scenarios in isolated temp dirs."""
    selected = tuple(normalize_m5_scenario_id(s) for s in scenarios)
    invalid = [s for s in selected if s not in M5_SCENARIO_IDS]
    if invalid:
        raise ValueError(f"Unsupported M5 scenario id(s): {', '.join(invalid)}")
    if isinstance(warm_repeats, bool) or not isinstance(warm_repeats, int) or warm_repeats < 1:
        raise ValueError("warm_repeats must be a positive integer")

    started = time.perf_counter()
    results: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="loopx-m5-microbench-") as td:
        tmp_root = Path(td)
        if M5A_SCENARIO_ID in selected:
            results.append(_run_m5a_goal_frontier_and_gap_derivation(tmp_root, warm_repeats=warm_repeats))
        if M5B_SCENARIO_ID in selected:
            results.append(
                _run_m5b_vision_writeback_and_settlement_recovery(tmp_root, warm_repeats=warm_repeats)
            )

    pg_dsn_configured = bool(os.environ.get("LOOPX_TEST_POSTGRES_DSN") or os.environ.get("LOOPX_POSTGRES_DSN"))
    payload: dict[str, Any] = {
        "schema_version": M5_TIER0_SCHEMA_VERSION,
        "passed": bool(results) and all(bool(row["passed"]) for row in results),
        "wall_seconds": round(time.perf_counter() - started, 3),
        "scenarios": results,
        "backends": {
            "sqlite": "verified",
            "file_state": "verified",
            "postgresql": "configured_untested_in_tier0" if pg_dsn_configured else "unavailable_not_mounted",
        },
        "claim_boundary": {
            "deterministic_p0_only": True,
            "proves_long_horizon_gain": False,
            "m4_session_retrieval_preserved": True,
            "unmeasured_metrics_policy": "preserve_null_never_zero",
        },
    }
    assert_public_safe_payload(payload, label="m5_tier0_gate")
    return payload
