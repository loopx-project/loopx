"""Regression tests for stat-validated verified prefix caching in managed_watch.observation_window."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

from loopx.capabilities.native_chat import managed_watch as mw
from loopx.capabilities.native_chat.steward_monitor_turns import monitor_turn_id
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.quota.turn_envelope import compose_turn_decision
from loopx.control_plane.scheduler.monitor_todo import monitor_next_due_at


def _make_watch_fixture(
    tmp_path: Path,
    *,
    window_count: int = 20,
) -> tuple[ChatSessionStore, Any, dict[str, Any], dict[str, Any], dict[str, Any], list[Path]]:
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    store = ChatSessionStore(runtime_root)
    sid = "sess-watch-cache-1"
    goal_id = "goal-watch-cache"
    agent_id = "agent-watch-cache"
    todo_id = "todo_watch_cache_1"
    target_key = "watch-cache-target"
    cadence = "30m"
    first_due = (datetime.now(timezone.utc) - timedelta(hours=window_count + 2)).replace(microsecond=0)
    first_due_iso = first_due.isoformat().replace("+00:00", "Z")

    actor: dict[str, Any] = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": goal_id,
        "goal_instance_id": None,
        "session_id": sid,
        "agent_id": agent_id,
        "workspace_path": str(tmp_path),
    }
    source: dict[str, Any] = {
        "todo_id": todo_id,
        "target_key": target_key,
        "next_due_at": first_due_iso,
        "cadence": cadence,
        "action_kind": "monitor",
    }
    def build_guard(override_target_key: str = target_key) -> dict[str, Any]:
        return compose_turn_decision(
            {
                "ok": True,
                "goal_id": goal_id,
                "agent_id": agent_id,
                "agent_identity": {"agent_id": agent_id, "registered_agents": [agent_id]},
                "decision": "run",
                "should_run": True,
                "effective_action": "normal_run",
                "state": "eligible",
                "reason": "watch due",
                "normal_delivery_allowed": True,
                "recovery_delivery_allowed": False,
                "self_repair_allowed": False,
                "capability_repair_allowed": False,
                "workspace_repair_allowed": False,
                "safe_bypass_allowed": False,
                "safe_bypass_kind": None,
                "blocked_action_scope": None,
                "scheduler_hint": {
                    "action": "run_now",
                    "execution_context": {"valid": True, "scheduler_owner": "outer_controller"},
                },
                "selected_todo": {
                    "todo_id": todo_id,
                    "priority": "P2",
                    "status": "open",
                    "task_class": "continuous_monitor",
                    "claimed_by": agent_id,
                    "target_key": override_target_key,
                    "next_due_at": first_due_iso,
                    "text": "[P2] Watch target.",
                },
                "interaction_contract": {
                    "schema_version": "loopx_interaction_contract_v0",
                    "mode": "normal_run",
                    "agent_channel": {
                        "primary_action": "Run watch.",
                        "delivery_allowed": True,
                        "must_attempt": True,
                        "quiet_noop_allowed": False,
                        "required_reads": [],
                    },
                    "cli_channel": {"next_cli_actions": []},
                    "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
                },
            }
        )

    guard = build_guard()

    class _DummyCtrl:
        coordination_runtime_root = runtime_root
        registry_path = tmp_path / "registry.json"

    class _DummyService:
        def __init__(self) -> None:
            self.store = store
            self.controller = _DummyCtrl()

        def _request(self, s: str, a: str, op: str, tid: str | None = None) -> dict[str, Any]:
            return {
                "operation": "native_turn",
                "host": "codex-app-server",
                "actor": actor,
                "turn_instance_id": f"managed-session.{op}",
                "todo_id": tid,
                "work_kind": "native_turn",
                "validation_command": None,
            }

    service = _DummyService()
    turns_dir = store._session_dir(sid) / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)

    turn_paths: list[Path] = []
    deadline = first_due_iso
    for idx in range(window_count):
        op = monitor_turn_id({"todo_id": todo_id, "next_due_at": deadline})
        turn_id = f"turn-{idx:04d}"
        completed_dt = (
            datetime.now(timezone.utc) - timedelta(minutes=5)
            if idx == window_count - 1
            else datetime.fromisoformat(deadline.replace("Z", "+00:00")) + timedelta(minutes=1)
        )
        completed_iso = completed_dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        turn_key = f"sha256:{idx:064x}"
        effect_id = f"{goal_id}:{agent_id}:{todo_id}:managed-session.{op}"
        req = {**service._request(sid, agent_id, op, todo_id), "registered_watch": source}
        turn_doc = {
            "schema_version": "loopx_chat_turn_state_v1",
            "turn_id": turn_id,
            "session_id": sid,
            "client_turn_id": "managed." + op,
            "origin": "native_loopx",
            "loopx_execution": True,
            "_automatic_continuation": True,
            "status": "completed",
            "created_at": completed_iso,
            "completed_at": completed_iso,
            "loopx_request": req,
            "response": {
                "schema_version": "loopx_chat_agent_response_v0",
                "message": "quiet wait",
                "native_loopx": {
                    "ok": True,
                    "schema_version": "loopx_turn_execution_v0",
                    "mode": "run_once",
                    "dry_run": False,
                    "replayed": False,
                    "execution_mode": "isolated-headless",
                    "resume_turn_key": turn_key,
                    "status": "stopped",
                    "result_kind": "wait",
                    "quota_slot_spend_count": 0,
                    "host": {"kind": "codex-app-server", "executable": "built-in"},
                    "scheduler": {"completed": False},
                    "receipt": {
                        "ok": True,
                        "schema_version": "loopx_turn_receipt_validation_v0",
                        "turn_key": turn_key,
                        "lineage": {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
                        "settlement_effect_id": effect_id,
                        "result_kind": "wait",
                        "completed_phases": ["host_execute", "typed_result"],
                        "failed_phase": None,
                        "status": "stopped",
                        "next_phase": None,
                        "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
                        "errors": [],
                    },
                    "effects": {
                        "host_invoked": True,
                        "state_written": False,
                        "quota_spent": False,
                        "scheduler_acknowledged": False,
                    },
                },
            },
        }
        path = store._turn_path(sid, turn_id)
        path.write_text(json.dumps(turn_doc), encoding="utf-8")
        turn_paths.append(path)
        deadline = monitor_next_due_at(generated_at=completed_iso, cadence=cadence)

    return store, service, actor, source, guard, turn_paths, build_guard


def test_observation_window_verified_prefix_cache_cuts_ipc_and_fails_closed_on_tamper_or_guard_drift(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    mw._WATCH_PREFIX_CACHE.clear()
    store, service, actor, source, guard, turn_paths, build_guard = _make_watch_fixture(tmp_path, window_count=20)

    orig_fu = mw.scheduled_turn_followups
    orig_tfc = store.turn_for_client
    fu_counts: list[int] = []
    tfc_count = 0

    def counted_fu(g: Any, checks: Any, **kw: Any) -> Any:
        fu_counts.append(len(checks))
        return orig_fu(g, checks, **kw)

    def counted_tfc(*a: Any, **kw: Any) -> Any:
        nonlocal tfc_count
        tfc_count += 1
        return orig_tfc(*a, **kw)

    monkeypatch.setattr(mw, "scheduled_turn_followups", counted_fu)
    monkeypatch.setattr(store, "turn_for_client", counted_tfc)

    # 1. Cold walk verifies all 20 windows (2 TS IPC batches: 16 + 4).
    cold_cand, cold_due = mw.observation_window(service, actor, source, guard)
    assert cold_cand is None and cold_due is not None
    assert fu_counts == [16, 4]
    assert tfc_count == 20

    # 2. Warm walk reuses stat-verified prefix (0..18) and checks live tail (#19) via 1 TS IPC!
    fu_counts.clear()
    tfc_count = 0
    warm_cand, warm_due = mw.observation_window(service, actor, source, guard)
    assert (warm_cand, warm_due) == (cold_cand, cold_due)
    assert fu_counts == [1]
    assert tfc_count == 1

    # 3. Live guard drift is still rejected fail-closed on a warm cache hit!
    bad_guard = build_guard("drifted-target")
    fu_counts.clear()
    assert mw.observation_window(service, actor, source, bad_guard) == (None, None)
    assert fu_counts == [1]

    # 4. Mutating a historical turn in the cached prefix (#5) invalidates the cache fail-closed!
    tampered = json.loads(turn_paths[5].read_text(encoding="utf-8"))
    tampered["response"]["native_loopx"]["effects"]["quota_spent"] = True
    turn_paths[5].write_text(json.dumps(tampered), encoding="utf-8")
    fu_counts.clear()
    tfc_count = 0
    assert mw.observation_window(service, actor, source, guard) == (None, None)
    assert fu_counts == [16]
    assert tfc_count == 16
