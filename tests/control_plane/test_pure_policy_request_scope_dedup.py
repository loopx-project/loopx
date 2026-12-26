"""Tests for audited pure-policy request-scoped reuse and structural IPC dedup."""

from __future__ import annotations

import io
import json
import re
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
from loopx.cli import main as cli_main
from loopx.control_plane import effect_runtime
from loopx.control_plane import effect_runtime_pure_projections as pure_projections
from loopx.control_plane.agents.workspace_guard import observe_goal_delivery_workspace_isolation
from loopx.control_plane.coordination.authority_source_capture import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.effect_runtime import (
    EffectRuntimeRejected,
    effect_runtime_request_scope,
    effect_runtime_result,
    restart_effect_runtime,
)
from loopx.control_plane.goals.goal_frontier import (
    build_goal_frontier_projection_context_from_status,
)
from test_status_prequota_hotpath_efficiency import (
    AGENT_ID,
    GOAL_ID,
    _capture_rpc_calls,
    _normalize_volatile,
    _run_status_cli,
    _write_goal_fixture,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_HANDLERS_FILE = _REPO_ROOT / "loopx" / "control_plane" / "effect_runtime_handlers.ts"
_CONTROL_PLANE_ROOT = _REPO_ROOT / "loopx" / "control_plane"

_IMPURE_TOKEN_PATTERN = re.compile(
    r"\b(?:node:fs|node:child_process|node:os|node:net|Date\.now|new Date|"
    r"Math\.random|randomUUID|process\.env|process\.cwd|performance\.now)\b"
)


@pytest.fixture(autouse=True)
def _isolated_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    isolate_sqlite_runtime(tmp_path, monkeypatch)  # type: ignore[no-untyped-call]
    yield
    restart_effect_runtime()


def _resolve_handler_module(method: str) -> tuple[Path, str]:
    handlers_source = _HANDLERS_FILE.read_text(encoding="utf-8")
    pattern = re.compile(
        re.escape(json.dumps(method))
        + r"\s*,\s*lazyHandler\(\(\)\s*=>\s*import\(\"([^\"]+)\"\)\s*,\s*\(\{([^}]+)\}\)",
        re.DOTALL,
    )
    match = pattern.search(handlers_source)
    assert match is not None, f"Pure request-scoped method {method!r} missing from effect_runtime_handlers.ts"
    rel_path = match.group(1).lstrip("./")
    export_name = match.group(2).strip().split(":")[0].strip()
    return (_CONTROL_PLANE_ROOT / rel_path).resolve(), export_name


def test_pure_request_scoped_methods_are_sync_and_side_effect_free() -> None:
    """Every allowlisted TS handler must remain synchronous and free of I/O/clock/env."""
    assert "todo.context.page" in pure_projections.PURE_REQUEST_SCOPED_METHODS
    for method in sorted(pure_projections.PURE_REQUEST_SCOPED_METHODS):
        module_path, export_name = _resolve_handler_module(method)
        assert module_path.is_file(), f"Missing TS handler file for {method}: {module_path}"
        source = module_path.read_text(encoding="utf-8")
        assert not re.search(
            rf"\bexport\s+async\s+function\s+{re.escape(export_name)}\b",
            source,
        ), f"Pure request-scoped handler {method} ({export_name}) must not be async"
        impure_hits = sorted(set(_IMPURE_TOKEN_PATTERN.findall(source)))
        assert not impure_hits, (
            f"Pure request-scoped handler {method} ({module_path.name}) references impure tokens: {impure_hits}"
        )


def test_request_scope_pure_reuse_isolation_invalidation_and_error_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict[str, object]]] = []
    fail_once = False

    def fake_request(
        method: str,
        params: dict[str, object],
        *,
        timeout: float = 10.0,
        retry_safe: bool = True,
        large_local_snapshot: bool = False,
    ) -> dict[str, object]:
        nonlocal fail_once
        calls.append((method, dict(params)))
        if fail_once:
            fail_once = False
            raise EffectRuntimeRejected("rejected", diagnostic_code="invalid_request")
        return {"result": {"method": method, "echo": dict(params), "call_no": len(calls)}}

    monkeypatch.setattr(effect_runtime, "effect_runtime_request", fake_request)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", lambda: "rev-fixed")

    # 1. Outside effect_runtime_request_scope: zero reuse even for pure methods.
    r1 = effect_runtime_result("work_item.lifecycle.evaluate", {"op": "goal_fields", "v": 1})
    r2 = effect_runtime_result("work_item.lifecycle.evaluate", {"op": "goal_fields", "v": 1})
    assert r1["call_no"] == 1
    assert r2["call_no"] == 2

    # 2. Inside scope: exact hit returns isolated copy; distinct types/order/methods miss;
    #    non-pure methods never reuse; errors never cache.
    calls.clear()
    with effect_runtime_request_scope():
        first = effect_runtime_result("work_item.lifecycle.evaluate", {"a": 1, "b": 0})
        first["echo"]["mutated"] = True
        second = effect_runtime_result("work_item.lifecycle.evaluate", {"a": 1, "b": 0})
        assert second["call_no"] == 1
        assert "mutated" not in second["echo"]

        # Distinct scalar types (bool vs int, float vs int) and key order must miss.
        bool_res = effect_runtime_result("work_item.lifecycle.evaluate", {"a": True, "b": 0})
        float_res = effect_runtime_result("work_item.lifecycle.evaluate", {"a": 1, "b": 0.0})
        order_res = effect_runtime_result("work_item.lifecycle.evaluate", {"b": 0, "a": 1})
        assert len({first["call_no"], bool_res["call_no"], float_res["call_no"], order_res["call_no"]}) == 4

        # Same params under a different pure method must never collide.
        other_method = effect_runtime_result("agents.scope.evaluate", {"a": 1, "b": 0})
        assert other_method["method"] == "agents.scope.evaluate"
        assert other_method["call_no"] == 5

        # Non-pure methods (authority reads, stateful decisions) must NEVER reuse.
        np1 = effect_runtime_result("todo.read", {"goal_id": "g1"})
        np2 = effect_runtime_result("todo.read", {"goal_id": "g1"})
        assert np1["call_no"] != np2["call_no"]

        # Rejections must never be cached.
        fail_once = True
        with pytest.raises(EffectRuntimeRejected):
            effect_runtime_result("work_item.lifecycle.evaluate", {"retry_after_error": True})
        recovered = effect_runtime_result("work_item.lifecycle.evaluate", {"retry_after_error": True})
        assert recovered["echo"]["retry_after_error"] is True

    # 3. Exiting scope clears stored results immediately: next scope recomputes fresh.
    with effect_runtime_request_scope():
        fresh = effect_runtime_result("work_item.lifecycle.evaluate", {"a": 1, "b": 0})
        assert fresh["call_no"] == len(calls)
        assert fresh["call_no"] > first["call_no"]


def test_goal_frontier_and_workspace_guard_structural_dedup_outside_request_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Caller-side structural eliminations hold even without effect_runtime_request_scope()."""
    calls = _capture_rpc_calls(monkeypatch)
    status_payload: dict[str, Any] = {
        "attention_queue": {
            "items": [
                {
                    "goal_id": "g1",
                    "status": "active",
                    "agent_todos": {
                        "items": [
                            {
                                "todo_id": "todo_blocked_1",
                                "role": "agent",
                                "status": "blocked",
                                "task_class": "advancement_task",
                                "text": "[P1] Blocked task",
                            }
                        ],
                        "open_count": 0,
                        "deferred_count": 0,
                    },
                    "user_todos": {"items": [], "open_count": 0},
                }
            ]
        },
        "run_history": {"goals": [{"id": "g1", "status": "active"}]},
    }
    item = status_payload["attention_queue"]["items"][0]
    build_goal_frontier_projection_context_from_status(
        goal_id="g1",
        agent_id=AGENT_ID,
        status_payload=status_payload,
        item=item,
        project_asset=None,
        user_todo_summary=item["user_todos"],
        agent_todo_summary=item["agent_todos"],
        work_lane_contract=None,
        neutral_replan_ack_classifications=set(),
        agent_todo_source_items=item["agent_todos"]["items"],
        goal_status="active",
    )
    handoff_calls = [
        params
        for method, params in calls
        if method == "agents.scope.evaluate" and params.get("action") == "blocking_handoff_gates"
    ]
    assert len(handoff_calls) == 1

    # Deduplicate identical project_asset reference in observe_goal_delivery_workspace_isolation.
    calls.clear()
    shared_asset: dict[str, Any] = {
        "agent_todos": {
            "items": [
                {
                    "todo_id": "todo_ws_1",
                    "required_capabilities": ["shell"],
                    "required_write_scopes": [],
                }
            ]
        }
    }
    goal = {
        "goal_id": "g1",
        "agent_todos": shared_asset["agent_todos"],
        "project_asset": shared_asset,
    }
    observe_goal_delivery_workspace_isolation(
        goal,
        {"todo_id": "todo_ws_1", "action_kind": "verify"},
        project_asset=shared_asset,
    )
    resolve_calls = [
        params
        for method, params in calls
        if method == "quota.selected_todo.project"
        and params.get("operation") == "resolve_write_contract"
    ]
    assert len(resolve_calls) == 1
    assert len(resolve_calls[0]["matches"]) == 2


def _build_multi_goal_fixture(root: Path, *, provider: str, goal_count: int = 4) -> tuple[Path, Path]:
    runtime = root / "runtime"
    goals: list[dict[str, Any]] = []
    for idx in range(goal_count):
        gid = f"multi-goal-{idx}"
        project = root / f"project-{idx}"
        state = project / "ACTIVE_GOAL_STATE.md"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(f"# Goal {idx}\n", encoding="utf-8")
        records = [
            {
                "schema_version": "todo_item_v0",
                "todo_id": f"todo_g{idx}_primary",
                "index": 1,
                "role": "agent",
                "status": "open",
                "done": False,
                "text": f"[P1] Deliver slice for goal {idx}",
                "priority": "P1",
                "task_class": "advancement_task",
                "claimed_by": AGENT_ID,
                "archive_state": "active",
                "source_section": "Agent Todo",
                "required_capabilities": ["shell"],
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": f"todo_g{idx}_user",
                "index": 2,
                "role": "user",
                "status": "open",
                "done": False,
                "text": f"[P2] Review goal {idx}",
                "priority": "P2",
                "task_class": "user_action",
                "archive_state": "active",
                "source_section": "User Todo / Owner Review Reading Queue",
            },
        ]
        projection = build_todo_runtime_shadow_projection(goal_id=gid, todos=records)
        initialize_canonical_authority(runtime, gid, projection, state_path=state, provider=provider)
        goals.append(
            {
                "id": gid,
                "status": "active",
                "domain": "software",
                "repo": str(project),
                "state_file": state.name,
                "adapter": {"kind": "read_only_project_map_v0"},
                "coordination": {"registered_agents": [AGENT_ID]},
                "available_capabilities": ["shell"],
            }
        )
    registry = root / "registry.json"
    registry.write_text(
        json.dumps({"schema_version": 1, "common_runtime_root": str(runtime), "goals": goals}, indent=2),
        encoding="utf-8",
    )
    return registry, runtime


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_multi_goal_status_and_should_run_collapse_pure_rpcs_with_parity_and_freshness(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    reg_multi, rt_multi = _build_multi_goal_fixture(tmp_path / "multi", provider=provider, goal_count=4)
    calls = _capture_rpc_calls(monkeypatch)

    # Multi-goal plain status: lifecycle RPC collapses 12 -> 1 with exact output parity.
    fast_plain, _ = _run_status_cli(reg_multi, rt_multi, agent_id=None)
    fast_plain_methods = [method for method, _ in calls]
    assert fast_plain_methods.count("work_item.lifecycle.evaluate") == 1

    # Multi-goal agent status: lifecycle collapses 12 -> 1; blocking_handoff_gates and
    # selected_todo.project collapse to <=1 per Goal.
    calls.clear()
    fast_agent, _ = _run_status_cli(reg_multi, rt_multi, agent_id=AGENT_ID)
    fast_agent_calls = list(calls)
    fast_agent_methods = [method for method, _ in fast_agent_calls]
    assert fast_agent_methods.count("work_item.lifecycle.evaluate") == 1
    assert sum(
        1
        for method, params in fast_agent_calls
        if method == "agents.scope.evaluate" and params.get("action") == "blocking_handoff_gates"
    ) == 4
    assert sum(
        1
        for method, params in fast_agent_calls
        if method == "quota.selected_todo.project" and params.get("operation") == "project"
    ) == 4

    # Compare exact normalized parity against un-deduped pure-method baseline.
    monkeypatch.setattr(
        pure_projections,
        "PURE_REQUEST_SCOPED_METHODS",
        frozenset({"todo.context.page"}),
    )
    calls.clear()
    base_plain, _ = _run_status_cli(reg_multi, rt_multi, agent_id=None)
    base_plain_methods = [method for method, _ in calls]
    assert base_plain_methods.count("work_item.lifecycle.evaluate") == 12
    assert _normalize_volatile(fast_plain) == _normalize_volatile(base_plain)

    calls.clear()
    base_agent, _ = _run_status_cli(reg_multi, rt_multi, agent_id=AGENT_ID)
    assert len(fast_agent_calls) < len(calls)
    assert _normalize_volatile(fast_agent) == _normalize_volatile(base_agent)
    monkeypatch.undo()

    # Re-install capture after undo and verify quota should-run collapses causality classify +
    # selected_todo project + lifecycle + blocking_handoff_gates.
    calls = _capture_rpc_calls(monkeypatch)
    reg_one, rt_one, _ = _write_goal_fixture(
        tmp_path / "one", provider=provider, deferred_count=4, capability_granted=True
    )
    calls.clear()
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli_main(
            [
                "--registry",
                str(reg_one),
                "--runtime-root",
                str(rt_one),
                "--format",
                "json",
                "quota",
                "should-run",
                "--goal-id",
                GOAL_ID,
                "--agent-id",
                AGENT_ID,
                "--available-capability",
                "shell",
                "--available-capability",
                "external_evidence_poll",
            ]
        )
    assert rc == 0, buf.getvalue()
    sr_calls = list(calls)
    assert sum(1 for m, _ in sr_calls if m == "work_item.lifecycle.evaluate") == 1
    assert sum(
        1
        for m, p in sr_calls
        if m == "quota.selected_todo.project" and p.get("operation") == "project"
    ) == 1
    assert sum(
        1
        for m, p in sr_calls
        if m == "quota.delivery_workspace_causality.evaluate" and p.get("operation") == "classify"
    ) == 1
    assert sum(
        1
        for m, p in sr_calls
        if m == "agents.scope.evaluate" and p.get("action") == "blocking_handoff_gates"
    ) == 1

    # Freshness negative check: changing a Goal's registry status between sequential
    # status reads must immediately update its lifecycle projection.
    reg_data = json.loads(reg_multi.read_text(encoding="utf-8"))
    reg_data["goals"][0]["status"] = "planned"
    reg_data["goals"][0]["adapter"]["status"] = "planned"
    reg_multi.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")
    updated_plain, _ = _run_status_cli(reg_multi, rt_multi, agent_id=None)
    phases = {
        row["id"]: row["lifecycle_phase"]
        for row in updated_plain["run_history"]["goals"]
    }
    assert phases["multi-goal-0"] == "planned"
    assert phases["multi-goal-1"] != "planned"
