"""Regression tests for Steward-native monitor.update(operation='run_now') routing."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat import (
    steward_monitor_pump,
    steward_turn,
    steward_turn_common,
)
from loopx.chat.monitor_actions import ChatMonitorActionMixin
from loopx.chat.actions import ProtectedActionGate
from loopx.control_plane.effect_runtime import EffectRuntimeRejected


@dataclass
class _StubActionStore:
    applied: list[tuple[str, str, dict[str, object]]] = field(default_factory=list)

    def apply(
        self,
        proposal_id: str,
        *,
        current_state_fingerprint: str,
        receipt: Mapping[str, object],
    ) -> dict[str, object]:
        payload = dict(receipt)
        self.applied.append((proposal_id, current_state_fingerprint, payload))
        return {
            "proposal_id": proposal_id,
            "status": "applied" if payload else "stale",
            "expected_state_fingerprint": current_state_fingerprint,
            "receipt": payload,
        }


def test_monitor_update_run_now_routes_steward_native_and_preserves_non_steward(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened_sessions: list[dict[str, object]] = []
    submitted_generic: list[dict[str, object]] = []
    recovered_sessions: list[str] = []
    cleared_hints: list[str] = []
    steward_submissions: list[dict[str, object]] = []

    class _FakeBindings:
        def __init__(self, rows: list[dict[str, object]]) -> None:
            self._rows = rows

        def read(self) -> dict[str, object]:
            return {"bindings": self._rows}

    class _FakeController:
        def __init__(self, bindings: list[dict[str, object]]) -> None:
            self.project_contexts = SimpleNamespace(
                conversation_bindings=_FakeBindings(bindings)
            )

        def recover_exited_turn(self, session_id: str) -> None:
            recovered_sessions.append(session_id)

        def open_session(self, **kwargs: object) -> tuple[dict[str, object], bool]:
            opened_sessions.append(dict(kwargs))
            return {"session_id": "sess-generic-1"}, True

        def submit_turn(self, **kwargs: object) -> tuple[dict[str, object], bool]:
            submitted_generic.append(dict(kwargs))
            return {"turn_id": "turn-generic-1", "status": "queued"}, True

    class _MonitorHost(ChatMonitorActionMixin):
        def __init__(self, controller: object, *, repo: Path) -> None:
            self.runtime_controller = controller
            self.chat_store = object()
            self.store = _StubActionStore()
            self._repo = repo

        def _goal_state_fingerprint(self, goal_id: str) -> str:
            return f"fp-{goal_id}"

        def _goal(self, goal_id: str) -> dict[str, object]:
            return {"id": goal_id, "repo": str(self._repo), "domain": "engineering"}

        def _agent_eligibility(self, agent_id: str, *, project: Path) -> None:
            _ = (agent_id, project)

    binding_id = "bind123456"
    steward_goal_id = f"steward-agent-{binding_id}"
    controller = _FakeController(
        [
            {
                "binding_id": binding_id,
                "enabled": True,
                "managed_actor": {
                    "goal_id": steward_goal_id,
                    "agent_id": "steward",
                    "session_id": "steward-fg-1",
                },
            }
        ]
    )

    monkeypatch.setattr(
        steward_turn_common,
        "steward_monitor_for",
        lambda _ctrl: SimpleNamespace(
            todos=lambda _actor: [
                {
                    "todo_id": "todo_mon_1",
                    "task_class": "continuous_monitor",
                    "status": "open",
                    "next_due_at": "2026-12-06T06:00:00Z",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        steward_monitor_pump,
        "clear_steward_monitor_check_hints",
        lambda _ctrl, owner_key: cleared_hints.append(owner_key),
    )

    class _FakeStewardTurnHost:
        should_reject = False

        def __init__(self, _ctrl: object) -> None:
            pass

        @staticmethod
        def background_session_id(bid: str) -> str:
            return f"steward.background.{bid}"

        def submit(
            self,
            bid: str,
            *,
            turn_instance_id: str,
            todo_id: str | None = None,
            work_kind: str = "native_turn",
            monitor_deadline: str | None = None,
        ) -> tuple[dict[str, object], bool]:
            if self.should_reject:
                raise EffectRuntimeRejected(
                    "the steward background watch carrier is busy; retain its current observation"
                )
            steward_submissions.append(
                {
                    "binding_id": bid,
                    "turn_instance_id": turn_instance_id,
                    "todo_id": todo_id,
                    "work_kind": work_kind,
                    "monitor_deadline": monitor_deadline,
                }
            )
            return {
                "session_id": f"steward.background.{bid}",
                "turn_id": "turn-steward-mon-1",
                "status": "queued",
            }, True

    monkeypatch.setattr(steward_turn, "StewardTurnHost", _FakeStewardTurnHost)

    # 1. Managed Steward monitor routes through StewardTurnHost(work_kind="monitor"), not open_session.
    host = _MonitorHost(controller, repo=tmp_path)
    steward_res = host._apply_monitor_update(
        "prop-steward-1",
        {"expected_state_fingerprint": f"fp-{steward_goal_id}"},
        {
            "goal_id": steward_goal_id,
            "todo_id": "todo_mon_1",
            "agent_id": "steward",
            "operation": "run_now",
        },
    )
    assert recovered_sessions == [f"steward.background.{binding_id}"]
    assert cleared_hints == [binding_id]
    assert steward_submissions == [
        {
            "binding_id": binding_id,
            "turn_instance_id": "manual-run-now.prop-steward-1",
            "todo_id": "todo_mon_1",
            "work_kind": "monitor",
            "monitor_deadline": "2026-12-06T06:00:00Z",
        }
    ]
    assert opened_sessions == []
    assert submitted_generic == []
    assert steward_res["turn"] == {
        "turn_id": "turn-steward-mon-1",
        "status": "queued",
        "created": True,
    }
    proposal_map = steward_res["proposal"]
    assert isinstance(proposal_map, Mapping)
    receipt = proposal_map["receipt"]
    assert isinstance(receipt, Mapping)
    assert receipt["resource_ids"] == {
        "goal_id": steward_goal_id,
        "todo_id": "todo_mon_1",
        "session_id": f"steward.background.{binding_id}",
        "turn_id": "turn-steward-mon-1",
    }

    # 2. Busy Steward background carrier raises ProtectedActionGate without falling back to open_session.
    _FakeStewardTurnHost.should_reject = True
    with pytest.raises(ProtectedActionGate) as gate_err:
        host._apply_monitor_update(
            "prop-steward-2",
            {"expected_state_fingerprint": f"fp-{steward_goal_id}"},
            {
                "goal_id": steward_goal_id,
                "todo_id": "todo_mon_1",
                "agent_id": "steward",
                "operation": "run_now",
            },
        )
    assert gate_err.value.gate["kind"] == "monitor_carrier_busy"
    assert opened_sessions == []

    # 3. Non-Steward Goal retains existing open_session + submit_turn parity.
    _FakeStewardTurnHost.should_reject = False
    generic_res = host._apply_monitor_update(
        "prop-generic-1",
        {"expected_state_fingerprint": "fp-regular-goal"},
        {
            "goal_id": "regular-goal",
            "todo_id": "todo_reg_1",
            "agent_id": "codex",
            "operation": "run_now",
        },
    )
    assert len(opened_sessions) == 1
    assert opened_sessions[0]["channel_id"] == "task.todo_reg_1"
    assert len(submitted_generic) == 1
    assert submitted_generic[0]["session_id"] == "sess-generic-1"
    assert generic_res["turn"] == {
        "turn_id": "turn-generic-1",
        "status": "queued",
        "created": True,
    }


def _seed_future_monitors_fixture(
    tmp_path: Path,
    *,
    goal_id: str,
    agent_id: str,
    monitors: list[dict[str, object]],
    handoff_mode: str = "soft_claim",
    provider: str = "sqlite",
) -> tuple[Path, Path, Path]:
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.authority_source_capture import (
        build_todo_runtime_shadow_projection,
    )
    from loopx.control_plane.testing.canary_harness import write_fixture_registry

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state = project / ".codex" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    registry = project / ".loopx" / "registry.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        "---\nstatus: active\n---\n\n# Active Goal State\n\n## Agent Todo\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry,
        goal_id=goal_id,
        domain="loopx-platform",
        adapter_kind="harness_self_improvement",
        registered_agents=[agent_id],
        quota_allowed_slots=None,
    )
    initialize_canonical_authority(
        runtime,
        goal_id,
        build_todo_runtime_shadow_projection(
            goal_id=goal_id,
            todos=monitors,
            handoff_mode=handoff_mode,
        ),
        state_path=state,
        provider=provider,
    )
    return project, runtime, registry


def _native_adapter_monitor_poll(
    *,
    registry: Path,
    runtime: Path,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str,
    todo_id: str,
    target_key: str,
    result_hash: str,
) -> dict[str, object]:
    from loopx.cli_commands.lark_inbox import (
        build_lark_operator_inbox_urgency_projector,
    )
    from loopx.cli_commands.quota_context import prepare_quota_command_context
    from loopx.cli_runtime import _build_selected_parser
    from loopx.quota import record_quota_monitor_poll

    argv = [
        "--format",
        "json",
        "quota",
        "monitor-poll",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        todo_id,
        "--turn-instance-id",
        turn_instance_id,
        "--available-capability",
        "filesystem",
        "--available-capability",
        "external_evidence_poll",
        "--runtime-profile",
        "codex_app_server",
        "--target-key",
        target_key,
        "--result-hash",
        result_hash,
        "--execute",
    ]
    args = _build_selected_parser("quota").parse_args(argv)
    admission = prepare_quota_command_context(
        args,
        registry_path=registry,
        runtime_root_arg=str(runtime),
        operator_inbox_urgency_projector_factory=(
            build_lark_operator_inbox_urgency_projector
        ),
        force_projection_refresh=True,
    )
    return record_quota_monitor_poll(
        admission.status_payload,
        registry_path=registry,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        available_capabilities=args.available_capabilities,
        scheduler_execution_context=admission.scheduler_context,
        todo_id=args.todo_id,
        target_key=args.target_key,
        turn_instance_id=args.turn_instance_id,
        result_hash=args.result_hash,
        material_change=False,
        source="adapter",
        execute=True,
    )


def test_run_now_advances_future_steward_monitor_for_real_monitor_poll_and_rejects_unauthorized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.runtime.time import now_utc, parse_timestamp
    from loopx.control_plane.todos.list_readback import list_goal_todos

    binding_id = "bindfuture01"
    goal_id = f"steward-agent-{binding_id}"
    agent_id = "steward"
    future_due = "2099-01-01T06:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_adv_active_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Keep steward follow-up queue moving",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "advancement_task",
                "action_kind": "implement",
                "claimed_by": agent_id,
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_mon_future_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch mergeable PR candidates",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 2,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "steward-future-1",
                "cadence": "6h",
                "next_due_at": future_due,
                "watch_only": "true",
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_mon_future_2",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch sibling monitor",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 3,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "steward-future-2",
                "cadence": "12h",
                "next_due_at": future_due,
                "watch_only": "true",
            },
        ],
    )

    def read_todo(todo_id: str) -> dict[str, object]:
        rows = list_goal_todos(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            limit=None,
        )["todos"]
        return next(row for row in rows if row["todo_id"] == todo_id)

    # 1. Negative: unauthorized native poll before run_now must be rejected by TS monitor_poll_admission.
    res_unauth = _native_adapter_monitor_poll(
        registry=registry,
        runtime=runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="unauth-turn-1",
        todo_id="todo_mon_future_1",
        target_key="steward-future-1",
        result_hash="sha256:aaa",
    )
    assert res_unauth.get("ok") is False
    assert res_unauth.get("error_code") == "monitor_poll_admission_rejected"

    # Build a ChatMonitorActionMixin host backed by the real canonical registry/runtime.
    steward_submissions: list[dict[str, object]] = []
    carrier_busy = {"active": True}
    submit_race_error = {"active": False}

    class _FakeBindings:
        def read(self) -> dict[str, object]:
            return {
                "bindings": [
                    {
                        "binding_id": binding_id,
                        "enabled": True,
                        "managed_actor": {
                            "goal_id": goal_id,
                            "agent_id": agent_id,
                            "session_id": "steward-fg-1",
                        },
                    }
                ]
            }

    class _FakeStore:
        def load_session(self, session_id: str) -> dict[str, object] | None:
            if session_id == f"steward.background.{binding_id}" and carrier_busy["active"]:
                return {"session_id": session_id, "status": "busy", "active_turn_id": "turn-other"}
            return {"session_id": session_id, "status": "ready", "active_turn_id": None}

        def queued_turns(self, _session_id: str) -> list[dict[str, object]]:
            return []

    class _FakeController:
        project_contexts = SimpleNamespace(conversation_bindings=_FakeBindings())

        def recover_exited_turn(self, _session_id: str) -> None:
            pass

    class _RealTodoHost(ChatMonitorActionMixin):
        def __init__(self) -> None:
            self.registry_path = registry
            self.runtime_root = runtime
            self.runtime_controller = _FakeController()
            self.chat_store = _FakeStore()
            self.store = _StubActionStore()

        def _goal_state_fingerprint(self, gid: str) -> str:
            return f"fp-{gid}"

        def _goal(self, gid: str) -> dict[str, object]:
            return {"id": gid, "repo": str(project), "domain": "loopx-platform"}

        def _agent_eligibility(self, _agent_id: str, *, project: Path) -> None:
            _ = project

    monkeypatch.setattr(
        steward_turn_common,
        "steward_monitor_for",
        lambda _ctrl: SimpleNamespace(
            todos=lambda _actor: list_goal_todos(
                registry_path=registry,
                goal_id=goal_id,
                runtime_root_arg=str(runtime),
                limit=None,
            )["todos"]
        ),
    )
    monkeypatch.setattr(
        steward_monitor_pump,
        "clear_steward_monitor_check_hints",
        lambda _ctrl, _owner_key: None,
    )

    class _FakeStewardTurnHost:
        def __init__(self, _ctrl: object) -> None:
            pass

        @staticmethod
        def background_session_id(bid: str) -> str:
            return f"steward.background.{bid}"

        def submit(
            self,
            bid: str,
            *,
            turn_instance_id: str,
            todo_id: str | None = None,
            work_kind: str = "native_turn",
            monitor_deadline: str | None = None,
        ) -> tuple[dict[str, object], bool]:
            if submit_race_error["active"]:
                raise ValueError("steward background watch carrier raced to busy")
            steward_submissions.append(
                {
                    "binding_id": bid,
                    "turn_instance_id": turn_instance_id,
                    "todo_id": todo_id,
                    "work_kind": work_kind,
                    "monitor_deadline": monitor_deadline,
                }
            )
            return {
                "session_id": f"steward.background.{bid}",
                "turn_id": "turn-steward-future-1",
                "status": "queued",
            }, True

    monkeypatch.setattr(steward_turn, "StewardTurnHost", _FakeStewardTurnHost)

    host = _RealTodoHost()

    # 2. Negative: busy Steward carrier rejects run_now WITHOUT mutating future next_due_at.
    with pytest.raises(ProtectedActionGate) as busy_err:
        host._apply_monitor_update(
            "prop-busy-future",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_mon_future_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert busy_err.value.gate["kind"] == "monitor_carrier_busy"
    assert read_todo("todo_mon_future_1")["next_due_at"] == future_due

    # 2b. Negative: race where carrier becomes busy during submit restores future next_due_at.
    carrier_busy["active"] = False
    submit_race_error["active"] = True
    with pytest.raises(ProtectedActionGate) as race_err:
        host._apply_monitor_update(
            "prop-race-future",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_mon_future_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert race_err.value.gate["kind"] == "monitor_carrier_busy"
    assert read_todo("todo_mon_future_1")["next_due_at"] == future_due
    submit_race_error["active"] = False

    # 3. Positive: confirmed run_now advances todo_mon_future_1 next_due_at to <= now while preserving metadata.
    applied = host._apply_monitor_update(
        "prop-run-future-1",
        {"expected_state_fingerprint": f"fp-{goal_id}"},
        {
            "goal_id": goal_id,
            "todo_id": "todo_mon_future_1",
            "agent_id": agent_id,
            "operation": "run_now",
        },
    )
    assert applied["turn"]["turn_id"] == "turn-steward-future-1"
    updated_mon_1 = read_todo("todo_mon_future_1")
    updated_due_1 = parse_timestamp(str(updated_mon_1["next_due_at"]))
    assert updated_due_1 is not None and updated_due_1 <= now_utc()
    assert updated_mon_1["cadence"] == "6h"
    assert updated_mon_1["target_key"] == "steward-future-1"
    assert str(updated_mon_1["watch_only"]).lower() == "true"
    assert steward_submissions[0]["monitor_deadline"] == updated_mon_1["next_due_at"]
    # Sibling monitor remains untouched in the future.
    assert read_todo("todo_mon_future_2")["next_due_at"] == future_due

    # 4. Negative: cross-Todo native poll on sibling future monitor is STILL rejected.
    res_sibling = _native_adapter_monitor_poll(
        registry=registry,
        runtime=runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="manual-run-now.prop-run-future-1",
        todo_id="todo_mon_future_2",
        target_key="steward-future-2",
        result_hash="sha256:bbb",
    )
    assert res_sibling.get("ok") is False
    assert res_sibling.get("error_code") == "monitor_poll_admission_rejected"

    # 5. Positive: real native monitor-poll for todo_mon_future_1 commits cleanly and reschedules next_due_at into future.
    res_poll = _native_adapter_monitor_poll(
        registry=registry,
        runtime=runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="manual-run-now.prop-run-future-1",
        todo_id="todo_mon_future_1",
        target_key="steward-future-1",
        result_hash="sha256:fresh-1",
    )
    assert res_poll.get("ok") is True, res_poll
    rescheduled_due = parse_timestamp(str(read_todo("todo_mon_future_1")["next_due_at"]))
    assert rescheduled_due is not None and rescheduled_due > now_utc()

    # 6. Negative: subsequent fresh Turn cannot reuse prior run_now without a new run_now action.
    res_reuse = _native_adapter_monitor_poll(
        registry=registry,
        runtime=runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="fresh-unauthorized-turn-2",
        todo_id="todo_mon_future_1",
        target_key="steward-future-1",
        result_hash="sha256:fresh-2",
    )
    assert res_reuse.get("ok") is False
    assert res_reuse.get("error_code") == "monitor_poll_admission_rejected"


def test_run_now_advances_future_regular_goal_monitor_and_restores_on_submit_failure(
    tmp_path: Path,
) -> None:
    from monitor_poll_canonical_fixture import _cli
    from loopx.control_plane.runtime.time import now_utc, parse_timestamp
    from loopx.control_plane.todos.list_readback import list_goal_todos

    goal_id = "regular-monitor-goal"
    agent_id = "codex"
    future_due = "2099-01-01T06:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_reg_adv_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Active regular goal advancement task",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "advancement_task",
                "action_kind": "implement",
                "claimed_by": agent_id,
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_reg_future_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch regular goal CI signal",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 2,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "regular-future-1",
                "cadence": "2h",
                "next_due_at": future_due,
                "watch_only": "true",
            }
        ],
    )

    fail_submit = {"fail": True}

    class _RegularController:
        project_contexts = SimpleNamespace(conversation_bindings=None)

        def open_session(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            return {"session_id": "sess-reg-1"}, True

        def submit_turn(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            if fail_submit["fail"]:
                raise RuntimeError("transient submit error")
            return {"turn_id": "turn-reg-future-1", "status": "queued"}, True

    class _RegularHost(ChatMonitorActionMixin):
        def __init__(self) -> None:
            self.registry_path = registry
            self.runtime_root = runtime
            self.runtime_controller = _RegularController()
            self.chat_store = object()
            self.store = _StubActionStore()

        def _goal_state_fingerprint(self, gid: str) -> str:
            return f"fp-{gid}"

        def _goal(self, gid: str) -> dict[str, object]:
            return {"id": gid, "repo": str(project), "domain": "loopx-platform"}

        def _agent_eligibility(self, _agent_id: str, *, project: Path) -> None:
            _ = project

    def read_due() -> str:
        rows = list_goal_todos(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            limit=None,
        )["todos"]
        return str(next(r for r in rows if r["todo_id"] == "todo_reg_future_1")["next_due_at"])

    host = _RegularHost()

    # 1. Submit failure restores future next_due_at cleanly.
    with pytest.raises(RuntimeError, match="transient submit error"):
        host._apply_monitor_update(
            "prop-reg-fail",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_reg_future_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert read_due() == future_due

    # 2. Successful run_now advances next_due_at to <= now so real quota monitor-poll commits and reschedules.
    fail_submit["fail"] = False
    applied = host._apply_monitor_update(
        "prop-reg-ok",
        {"expected_state_fingerprint": f"fp-{goal_id}"},
        {
            "goal_id": goal_id,
            "todo_id": "todo_reg_future_1",
            "agent_id": agent_id,
            "operation": "run_now",
        },
    )
    assert applied["turn"]["turn_id"] == "turn-reg-future-1"
    due_now = parse_timestamp(read_due())
    assert due_now is not None and due_now <= now_utc()

    code_poll, res_poll = _cli(
        registry,
        runtime,
        "quota",
        "monitor-poll",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--runtime-profile",
        "generic_cli",
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
        "--todo-id",
        "todo_reg_future_1",
        "--target-key",
        "regular-future-1",
        "--result-hash",
        "sha256:reg-1",
        "--execute",
    )
    assert code_poll == 0, res_poll
    assert isinstance(res_poll, dict) and res_poll.get("ok") is True
    rescheduled = parse_timestamp(read_due())
    assert rescheduled is not None and rescheduled > now_utc()

    # 3. Negative: subsequent CLI poll after rescheduling is rejected by monitor_poll_admission.
    code_deny, res_deny = _cli(
        registry,
        runtime,
        "quota",
        "monitor-poll",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--runtime-profile",
        "generic_cli",
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
        "--todo-id",
        "todo_reg_future_1",
        "--target-key",
        "regular-future-1",
        "--result-hash",
        "sha256:reg-2",
        "--execute",
    )
    assert code_deny != 0
    assert isinstance(res_deny, dict)
    assert res_deny.get("error_code") == "monitor_poll_admission_rejected"


def test_run_now_failed_submit_preserves_concurrent_reschedule_and_same_date_revision(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.runtime.time import now_utc, parse_timestamp
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from loopx.control_plane.todos.mutation_api import update_goal_todo

    binding_id = "bindinterleave01"
    goal_id = f"steward-agent-{binding_id}"
    agent_id = "steward"
    initial_due = "2099-02-01T06:00:00Z"
    rescheduled_due = "2099-01-01T09:00:00Z"
    sibling_initial_due = "2099-03-01T06:00:00Z"
    sibling_rescheduled_due = "2099-04-01T12:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_adv_interleave_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Active advancement work alongside monitor",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "advancement_task",
                "action_kind": "implement",
                "claimed_by": agent_id,
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_mon_interleave_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch release gate status",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 2,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "steward-interleave-1",
                "cadence": "6h",
                "next_due_at": initial_due,
                "watch_only": "true",
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_mon_interleave_2",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch unrelated sibling monitor in same Goal",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 3,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "steward-interleave-2",
                "cadence": "12h",
                "next_due_at": sibling_initial_due,
                "watch_only": "true",
            },
        ],
    )

    def read_monitor_and_revision(
        todo_id: str = "todo_mon_interleave_1",
    ) -> tuple[dict[str, object], str]:
        snapshot = list_goal_todos(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            limit=None,
        )
        todo = next(row for row in snapshot["todos"] if row["todo_id"] == todo_id)
        revision = str(snapshot["authority_read"]["provider_revision"])
        return todo, revision

    class _FakeBindings:
        def read(self) -> dict[str, object]:
            return {
                "bindings": [
                    {
                        "binding_id": binding_id,
                        "enabled": True,
                        "managed_actor": {
                            "goal_id": goal_id,
                            "agent_id": agent_id,
                            "session_id": "steward-fg-interleave",
                        },
                    }
                ]
            }

    class _FakeStore:
        def load_session(self, session_id: str) -> dict[str, object]:
            return {"session_id": session_id, "status": "ready", "active_turn_id": None}

        def queued_turns(self, _session_id: str) -> list[dict[str, object]]:
            return []

    class _FakeController:
        project_contexts = SimpleNamespace(conversation_bindings=_FakeBindings())

        def recover_exited_turn(self, _session_id: str) -> None:
            pass

    class _RealTodoHost(ChatMonitorActionMixin):
        def __init__(self) -> None:
            self.registry_path = registry
            self.runtime_root = runtime
            self.runtime_controller = _FakeController()
            self.chat_store = _FakeStore()
            self.store = _StubActionStore()

        def _goal_state_fingerprint(self, gid: str) -> str:
            return f"fp-{gid}"

        def _goal(self, gid: str) -> dict[str, object]:
            return {"id": gid, "repo": str(project), "domain": "loopx-platform"}

        def _agent_eligibility(self, _agent_id: str, *, project: Path) -> None:
            _ = project

    monkeypatch.setattr(
        steward_turn_common,
        "steward_monitor_for",
        lambda _ctrl: SimpleNamespace(
            todos=lambda _actor: list_goal_todos(
                registry_path=registry,
                goal_id=goal_id,
                runtime_root_arg=str(runtime),
                limit=None,
            )["todos"]
        ),
    )
    monkeypatch.setattr(
        steward_monitor_pump,
        "clear_steward_monitor_check_hints",
        lambda _ctrl, _owner_key: None,
    )

    submit_hook: dict[str, object] = {"fn": None}

    class _InterleavingStewardTurnHost:
        def __init__(self, _ctrl: object) -> None:
            pass

        @staticmethod
        def background_session_id(bid: str) -> str:
            return f"steward.background.{bid}"

        def submit(
            self,
            bid: str,
            *,
            turn_instance_id: str,
            todo_id: str | None = None,
            work_kind: str = "native_turn",
            monitor_deadline: str | None = None,
        ) -> tuple[dict[str, object], bool]:
            _ = (bid, turn_instance_id, todo_id, work_kind)
            hook = submit_hook["fn"]
            assert callable(hook)
            hook(monitor_deadline)
            raise AssertionError("interleaving submit hook must raise")

    monkeypatch.setattr(steward_turn, "StewardTurnHost", _InterleavingStewardTurnHost)
    host = _RealTodoHost()

    # 1. Advance -> concurrent reschedule via real canonical Todo writer -> submit failure:
    #    rollback must see the newer revision and preserve the rescheduled next_due_at.
    recorded: dict[str, str] = {}

    def _concurrent_reschedule_then_fail(monitor_deadline: str | None) -> None:
        advanced_todo, advanced_rev = read_monitor_and_revision()
        parsed_advanced = parse_timestamp(str(advanced_todo["next_due_at"]))
        assert parsed_advanced is not None and parsed_advanced <= now_utc()
        assert monitor_deadline == advanced_todo["next_due_at"]
        rescheduled = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_mon_interleave_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": rescheduled_due},
            update_operation_id="concurrent-reschedule-1",
            update_expected_provider_revision=advanced_rev,
            dry_run=False,
        )
        assert rescheduled.get("ok") is True
        after_todo, after_rev = read_monitor_and_revision()
        assert after_todo["next_due_at"] == rescheduled_due
        assert after_rev != advanced_rev
        recorded["rescheduled_rev"] = after_rev
        raise EffectRuntimeRejected("steward background watch carrier raced to busy")

    submit_hook["fn"] = _concurrent_reschedule_then_fail
    with pytest.raises(ProtectedActionGate) as lost_update_err:
        host._apply_monitor_update(
            "prop-interleave-reschedule",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_mon_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert lost_update_err.value.gate["kind"] == "monitor_carrier_busy"
    final_todo, final_rev = read_monitor_and_revision()
    assert final_todo["next_due_at"] == rescheduled_due
    assert final_rev == recorded["rescheduled_rev"]

    # 2. Same-date newer-revision guard: even when a concurrent canonical edit lands back
    #    on the exact same timestamp written by advance, its newer revision blocks rollback.
    reset_res = update_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        todo_id="todo_mon_interleave_1",
        agent_id=agent_id,
        authority_reason="owner-confirmed typed Chat action",
        monitor_metadata={"next_due_at": initial_due},
        update_operation_id="reset-before-same-date-guard",
        update_expected_provider_revision=final_rev,
        dry_run=False,
    )
    assert reset_res.get("ok") is True

    def _same_date_newer_revision_then_fail(monitor_deadline: str | None) -> None:
        advanced_todo, advanced_rev = read_monitor_and_revision()
        advanced_due = str(advanced_todo["next_due_at"])
        assert monitor_deadline == advanced_due
        step_one = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_mon_interleave_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": rescheduled_due},
            update_operation_id="same-date-guard-step-1",
            update_expected_provider_revision=advanced_rev,
            dry_run=False,
        )
        assert step_one.get("ok") is True
        step_two = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_mon_interleave_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": advanced_due},
            update_operation_id="same-date-guard-step-2",
            update_expected_provider_revision=str(step_one["provider_revision"]),
            dry_run=False,
        )
        assert step_two.get("ok") is True
        same_date_todo, same_date_rev = read_monitor_and_revision()
        assert same_date_todo["next_due_at"] == advanced_due
        assert same_date_rev != advanced_rev
        recorded["same_date_due"] = advanced_due
        recorded["same_date_rev"] = same_date_rev
        raise ValueError("steward background watch carrier rejected")

    submit_hook["fn"] = _same_date_newer_revision_then_fail
    with pytest.raises(ProtectedActionGate) as same_date_err:
        host._apply_monitor_update(
            "prop-interleave-same-date",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_mon_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert same_date_err.value.gate["kind"] == "monitor_carrier_busy"
    after_same_date_todo, after_same_date_rev = read_monitor_and_revision()
    assert after_same_date_todo["next_due_at"] == recorded["same_date_due"]
    assert after_same_date_rev == recorded["same_date_rev"]

    # 3. Unrelated sibling monitor reschedule in the same Goal: Goal-wide provider_revision
    #    advances, but A still holds our exact temporary advance commit so rollback MUST
    #    restore A to initial_due (rejecting later native monitor-poll) while preserving B.
    reset_for_sibling = update_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        todo_id="todo_mon_interleave_1",
        agent_id=agent_id,
        authority_reason="owner-confirmed typed Chat action",
        monitor_metadata={"next_due_at": initial_due},
        update_operation_id="reset-before-unrelated-sibling",
        update_expected_provider_revision=after_same_date_rev,
        dry_run=False,
    )
    assert reset_for_sibling.get("ok") is True

    def _unrelated_sibling_reschedule_then_fail(monitor_deadline: str | None) -> None:
        advanced_todo, advanced_rev = read_monitor_and_revision("todo_mon_interleave_1")
        assert monitor_deadline == advanced_todo["next_due_at"]
        sibling_update = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_mon_interleave_2",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": sibling_rescheduled_due},
            update_operation_id="concurrent-sibling-reschedule-1",
            update_expected_provider_revision=advanced_rev,
            dry_run=False,
        )
        assert sibling_update.get("ok") is True
        sibling_after, after_sibling_rev = read_monitor_and_revision("todo_mon_interleave_2")
        assert sibling_after["next_due_at"] == sibling_rescheduled_due
        assert after_sibling_rev != advanced_rev
        raise EffectRuntimeRejected("steward background watch carrier raced to busy")

    submit_hook["fn"] = _unrelated_sibling_reschedule_then_fail
    with pytest.raises(ProtectedActionGate) as sibling_err:
        host._apply_monitor_update(
            "prop-interleave-unrelated-sibling",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_mon_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert sibling_err.value.gate["kind"] == "monitor_carrier_busy"
    after_sibling_a, _ = read_monitor_and_revision("todo_mon_interleave_1")
    after_sibling_b, _ = read_monitor_and_revision("todo_mon_interleave_2")
    assert after_sibling_a["next_due_at"] == initial_due
    assert after_sibling_b["next_due_at"] == sibling_rescheduled_due
    rejected_after_rollback = _native_adapter_monitor_poll(
        registry=registry,
        runtime=runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id="manual-run-now.prop-interleave-unrelated-sibling",
        todo_id="todo_mon_interleave_1",
        target_key="steward-interleave-1",
        result_hash="sha256:after-sibling-rollback",
    )
    assert rejected_after_rollback.get("ok") is False
    assert rejected_after_rollback.get("error_code") == "monitor_poll_admission_rejected"

    # 4. Control: without any concurrent edit after advance, rollback still restores initial_due.
    def _plain_submit_failure(_monitor_deadline: str | None) -> None:
        raise EffectRuntimeRejected("carrier busy without concurrent edit")

    submit_hook["fn"] = _plain_submit_failure
    with pytest.raises(ProtectedActionGate) as control_err:
        host._apply_monitor_update(
            "prop-interleave-control",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_mon_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    assert control_err.value.gate["kind"] == "monitor_carrier_busy"
    restored_todo, _ = read_monitor_and_revision("todo_mon_interleave_1")
    assert restored_todo["next_due_at"] == initial_due


def test_run_now_regular_goal_failed_submit_preserves_concurrent_reschedule(
    tmp_path: Path,
) -> None:
    from monitor_poll_canonical_fixture import _cli
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from loopx.control_plane.todos.mutation_api import update_goal_todo

    goal_id = "regular-interleave-goal"
    agent_id = "codex"
    initial_due = "2099-02-01T06:00:00Z"
    rescheduled_due = "2099-01-01T09:00:00Z"
    sibling_initial_due = "2099-03-01T06:00:00Z"
    sibling_rescheduled_due = "2099-04-01T12:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_reg_adv_interleave",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Active regular goal task",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "advancement_task",
                "action_kind": "implement",
                "claimed_by": agent_id,
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_reg_interleave_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch regular goal CI signal",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 2,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "regular-interleave-1",
                "cadence": "2h",
                "next_due_at": initial_due,
                "watch_only": "true",
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_reg_interleave_2",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch unrelated regular goal sibling monitor",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 3,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "regular-interleave-2",
                "cadence": "4h",
                "next_due_at": sibling_initial_due,
                "watch_only": "true",
            },
        ],
    )

    def read_monitor_and_revision(
        todo_id: str = "todo_reg_interleave_1",
    ) -> tuple[dict[str, object], str]:
        snapshot = list_goal_todos(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            limit=None,
        )
        todo = next(row for row in snapshot["todos"] if row["todo_id"] == todo_id)
        return todo, str(snapshot["authority_read"]["provider_revision"])

    recorded: dict[str, str] = {}
    submit_hook: dict[str, object] = {"fn": None}

    class _RegularInterleavingController:
        project_contexts = SimpleNamespace(conversation_bindings=None)

        def open_session(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            return {"session_id": "sess-reg-interleave"}, True

        def submit_turn(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            hook = submit_hook["fn"]
            if callable(hook):
                hook()
            raise RuntimeError("transient submit error")

    class _RegularHost(ChatMonitorActionMixin):
        def __init__(self) -> None:
            self.registry_path = registry
            self.runtime_root = runtime
            self.runtime_controller = _RegularInterleavingController()
            self.chat_store = object()
            self.store = _StubActionStore()

        def _goal_state_fingerprint(self, gid: str) -> str:
            return f"fp-{gid}"

        def _goal(self, gid: str) -> dict[str, object]:
            return {"id": gid, "repo": str(project), "domain": "loopx-platform"}

        def _agent_eligibility(self, _agent_id: str, *, project: Path) -> None:
            _ = project

    host = _RegularHost()

    # 1. Concurrent reschedule of target A between advance and failed submit_turn is preserved.
    def _reg_reschedule_a() -> None:
        _, advanced_rev = read_monitor_and_revision("todo_reg_interleave_1")
        rescheduled = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_reg_interleave_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": rescheduled_due},
            update_operation_id="reg-concurrent-reschedule-1",
            update_expected_provider_revision=advanced_rev,
            dry_run=False,
        )
        assert rescheduled.get("ok") is True
        _, after_rev = read_monitor_and_revision("todo_reg_interleave_1")
        recorded["rescheduled_rev"] = after_rev

    submit_hook["fn"] = _reg_reschedule_a
    with pytest.raises(RuntimeError, match="transient submit error"):
        host._apply_monitor_update(
            "prop-reg-interleave-1",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_reg_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    after_todo, after_rev = read_monitor_and_revision("todo_reg_interleave_1")
    assert after_todo["next_due_at"] == rescheduled_due
    assert after_rev == recorded["rescheduled_rev"]

    # 2. Same-date newer write to target A is also preserved (never rolled back).
    reset_reg = update_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        todo_id="todo_reg_interleave_1",
        agent_id=agent_id,
        authority_reason="owner-confirmed typed Chat action",
        monitor_metadata={"next_due_at": initial_due},
        update_operation_id="reg-reset-before-same-date",
        update_expected_provider_revision=after_rev,
        dry_run=False,
    )
    assert reset_reg.get("ok") is True

    def _reg_same_date_newer_write_a() -> None:
        advanced_todo, advanced_rev = read_monitor_and_revision("todo_reg_interleave_1")
        advanced_due = str(advanced_todo["next_due_at"])
        step_one = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_reg_interleave_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": rescheduled_due},
            update_operation_id="reg-same-date-step-1",
            update_expected_provider_revision=advanced_rev,
            dry_run=False,
        )
        assert step_one.get("ok") is True
        step_two = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_reg_interleave_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": advanced_due},
            update_operation_id="reg-same-date-step-2",
            update_expected_provider_revision=str(step_one["provider_revision"]),
            dry_run=False,
        )
        assert step_two.get("ok") is True
        same_date_todo, same_date_rev = read_monitor_and_revision("todo_reg_interleave_1")
        assert same_date_todo["next_due_at"] == advanced_due
        assert same_date_rev != advanced_rev
        recorded["reg_same_date_due"] = advanced_due
        recorded["reg_same_date_rev"] = same_date_rev

    submit_hook["fn"] = _reg_same_date_newer_write_a
    with pytest.raises(RuntimeError, match="transient submit error"):
        host._apply_monitor_update(
            "prop-reg-interleave-same-date",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_reg_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    after_same_date_a, after_same_date_rev = read_monitor_and_revision("todo_reg_interleave_1")
    assert after_same_date_a["next_due_at"] == recorded["reg_same_date_due"]
    assert after_same_date_rev == recorded["reg_same_date_rev"]

    # 3. Unrelated monitor B reschedule in same Goal: A still rolls back to initial_due
    #    (and real monitor-poll on A is rejected), while B keeps its new schedule.
    reset_for_sibling = update_goal_todo(
        registry_path=registry,
        runtime_root_arg=str(runtime),
        goal_id=goal_id,
        todo_id="todo_reg_interleave_1",
        agent_id=agent_id,
        authority_reason="owner-confirmed typed Chat action",
        monitor_metadata={"next_due_at": initial_due},
        update_operation_id="reg-reset-before-sibling",
        update_expected_provider_revision=after_same_date_rev,
        dry_run=False,
    )
    assert reset_for_sibling.get("ok") is True

    def _reg_unrelated_sibling_reschedule() -> None:
        _, advanced_rev = read_monitor_and_revision("todo_reg_interleave_1")
        sibling_res = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_reg_interleave_2",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": sibling_rescheduled_due},
            update_operation_id="reg-unrelated-sibling-reschedule-1",
            update_expected_provider_revision=advanced_rev,
            dry_run=False,
        )
        assert sibling_res.get("ok") is True

    submit_hook["fn"] = _reg_unrelated_sibling_reschedule
    with pytest.raises(RuntimeError, match="transient submit error"):
        host._apply_monitor_update(
            "prop-reg-interleave-sibling",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_reg_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    after_sibling_a, _ = read_monitor_and_revision("todo_reg_interleave_1")
    after_sibling_b, _ = read_monitor_and_revision("todo_reg_interleave_2")
    assert after_sibling_a["next_due_at"] == initial_due
    assert after_sibling_b["next_due_at"] == sibling_rescheduled_due
    code_deny, res_deny = _cli(
        registry,
        runtime,
        "quota",
        "monitor-poll",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--runtime-profile",
        "generic_cli",
        "--available-capability",
        "network",
        "--available-capability",
        "external_evidence_poll",
        "--todo-id",
        "todo_reg_interleave_1",
        "--target-key",
        "regular-interleave-1",
        "--result-hash",
        "sha256:reg-after-sibling-rollback",
        "--execute",
    )
    assert code_deny != 0
    assert isinstance(res_deny, dict)
    assert res_deny.get("error_code") == "monitor_poll_admission_rejected"

    # 4. Control: without a concurrent edit, failed submit_turn restores initial_due cleanly.
    submit_hook["fn"] = None
    with pytest.raises(RuntimeError, match="transient submit error"):
        host._apply_monitor_update(
            "prop-reg-interleave-2",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_reg_interleave_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )
    restored_todo, _ = read_monitor_and_revision("todo_reg_interleave_1")
    assert restored_todo["next_due_at"] == initial_due


def test_run_now_advances_and_rolls_back_hard_lease_monitor_todo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import Any

    from loopx.capabilities.native_chat import (
        steward_monitor_pump,
        steward_turn,
        steward_turn_common,
    )
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from loopx.control_plane.work_items.task_lease import (
        acquire_task_lease,
        inspect_task_lease,
        release_task_lease,
    )

    goal_id = "steward-hard-lease-run-now"
    agent_id = "steward"
    initial_due = "2099-02-01T06:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_hl_mon_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch hard-lease Steward monitor",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "steward-hl-watch-1",
                "cadence": "6h",
                "next_due_at": initial_due,
                "watch_only": "true",
            },
        ],
        handoff_mode="hard_lease",
    )

    seeded = acquire_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id=goal_id,
        todo_id="todo_hl_mon_1",
        owner=agent_id,
        idempotency_key="prior-poll-1",
        expected_version=0,
    )
    release_task_lease(
        registry_path=registry,
        runtime_root=runtime,
        goal_id=goal_id,
        todo_id="todo_hl_mon_1",
        owner=agent_id,
        idempotency_key="prior-poll-1",
        expected_version=int(seeded["lease"]["version"]),
    )

    def read_todo() -> dict[str, Any]:
        snap = list_goal_todos(registry_path=registry, goal_id=goal_id, runtime_root_arg=str(runtime), limit=None)
        return dict(next(t for t in snap["todos"] if t["todo_id"] == "todo_hl_mon_1"))

    def read_due() -> str:
        return str(read_todo()["next_due_at"])

    submit_calls: list[dict[str, Any]] = []
    fail_submit: dict[str, Any] = {"flag": False, "hook": None}

    class _FakeStewardTurnHost:
        def __init__(self, _controller: Any) -> None:
            pass

        @staticmethod
        def background_session_id(binding_id: str) -> str:
            return f"steward.background.{binding_id}"

        def submit(self, binding_id: str, **kwargs: Any):
            submit_calls.append({"binding_id": binding_id, **kwargs})
            hook = fail_submit["hook"]
            if callable(hook):
                hook()
            if fail_submit["flag"]:
                raise ValueError("transient hard_lease submit busy")
            return {"turn_id": "turn-hl-1", "session_id": f"steward.background.{binding_id}"}, True

    class _FakeStore:
        def load_session(self, _sid: str) -> dict[str, object]:
            return {"status": "ready", "active_turn_id": None}

        def queued_turns(self, _sid: str) -> list[object]:
            return []

    class _FakeController:
        def __init__(self) -> None:
            self.project_contexts = SimpleNamespace(
                conversation_bindings=SimpleNamespace(
                    read=lambda: {
                        "bindings": [
                            {
                                "binding_id": "bind-hl",
                                "enabled": True,
                                "managed_actor": {"goal_id": goal_id, "agent_id": agent_id},
                            }
                        ]
                    }
                )
            )

        def recover_exited_turn(self, _sid: str) -> None:
            return None

    class _HardLeaseHost(ChatMonitorActionMixin):
        def __init__(self) -> None:
            self.registry_path = registry
            self.runtime_root = runtime
            self.runtime_controller = _FakeController()
            self.chat_store = _FakeStore()
            self.store = _StubActionStore()

        def _goal_state_fingerprint(self, gid: str) -> str:
            return f"fp-{gid}"

        def _goal(self, gid: str) -> dict[str, object]:
            return {"id": gid, "repo": str(project), "domain": "loopx-platform"}

        def _agent_eligibility(self, _agent_id: str, *, project: Path) -> None:
            _ = project

    monkeypatch.setattr(steward_turn, "StewardTurnHost", _FakeStewardTurnHost)
    monkeypatch.setattr(steward_monitor_pump, "clear_steward_monitor_check_hints", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        steward_turn_common,
        "steward_monitor_for",
        lambda _ctrl: SimpleNamespace(
            todos=lambda _actor: list_goal_todos(
                registry_path=registry, goal_id=goal_id, runtime_root_arg=str(runtime), limit=None
            )["todos"]
        ),
    )

    host = _HardLeaseHost()

    # 1. Failed submit advances due under hard_lease, then cleanly restores initial_due & releases lease.
    fail_submit["flag"] = True
    with pytest.raises(ProtectedActionGate) as err:
        host._apply_monitor_update(
            "prop-hl-fail",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {"goal_id": goal_id, "todo_id": "todo_hl_mon_1", "agent_id": agent_id, "operation": "run_now"},
        )
    assert err.value.gate["kind"] == "monitor_carrier_busy"
    assert read_due() == initial_due
    assert inspect_task_lease(registry_path=registry, runtime_root=runtime, goal_id=goal_id, todo_id="todo_hl_mon_1")["active"] is False

    # 1b. Concurrent note-only edit under hard_lease + failed submit rolls back next_due_at AND preserves note.
    from loopx.control_plane.todos.mutation_api import update_goal_todo

    def _hard_lease_note_only_edit() -> None:
        snap = list_goal_todos(registry_path=registry, goal_id=goal_id, runtime_root_arg=str(runtime), limit=None)
        rev = str(snap["authority_read"]["provider_revision"])
        note_res = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_hl_mon_1",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            note="Hard lease owner note preserved",
            update_operation_id="hl-concurrent-note-only",
            update_expected_provider_revision=rev,
            dry_run=False,
        )
        assert note_res.get("ok") is True

    fail_submit["hook"] = _hard_lease_note_only_edit
    with pytest.raises(ProtectedActionGate) as note_err:
        host._apply_monitor_update(
            "prop-hl-note-fail",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {"goal_id": goal_id, "todo_id": "todo_hl_mon_1", "agent_id": agent_id, "operation": "run_now"},
        )
    fail_submit["hook"] = None
    assert note_err.value.gate["kind"] == "monitor_carrier_busy"
    after_hl_note = read_todo()
    assert after_hl_note["next_due_at"] == initial_due
    assert after_hl_note.get("note") == "Hard lease owner note preserved"
    assert inspect_task_lease(registry_path=registry, runtime_root=runtime, goal_id=goal_id, todo_id="todo_hl_mon_1")["active"] is False

    # 2. Successful submit advances next_due_at to now under hard_lease and leaves lease released for the poll turn.
    fail_submit["flag"] = False
    applied = host._apply_monitor_update(
        "prop-hl-ok",
        {"expected_state_fingerprint": f"fp-{goal_id}"},
        {"goal_id": goal_id, "todo_id": "todo_hl_mon_1", "agent_id": agent_id, "operation": "run_now"},
    )
    assert applied["proposal"]["status"] == "applied"
    assert read_due() != initial_due
    assert submit_calls[-1]["monitor_deadline"] == read_due()
    assert inspect_task_lease(registry_path=registry, runtime_root=runtime, goal_id=goal_id, todo_id="todo_hl_mon_1")["active"] is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_http_run_now_scoped_compensation_for_file_and_sqlite(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    import json
    from http.client import HTTPConnection
    from threading import Thread

    from canonical_authority_fixture import isolate_sqlite_runtime
    from loopx.control_plane.collaboration.action_store import ChatActionStore
    from loopx.chat.actions import ChatActionService
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane.runtime.time import now_utc, parse_timestamp
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from loopx.control_plane.todos.mutation_api import update_goal_todo

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    goal_id = f"http-run-now-scoped-{provider}"
    agent_id = "codex"
    initial_due = "2099-02-01T06:00:00Z"
    rescheduled_due = "2099-06-15T12:00:00Z"
    sibling_initial_due = "2099-03-01T06:00:00Z"
    sibling_rescheduled_due = "2099-07-20T15:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_http_adv_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Active advancement work alongside monitor",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "advancement_task",
                "action_kind": "implement",
                "claimed_by": agent_id,
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_http_mon_a",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch release gate signal A",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 2,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "http-mon-a",
                "cadence": "6h",
                "next_due_at": initial_due,
                "watch_only": "true",
            },
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_http_mon_b",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch unrelated sibling signal B",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 3,
                "task_class": "continuous_monitor",
                "claimed_by": agent_id,
                "target_key": "http-mon-b",
                "cadence": "12h",
                "next_due_at": sibling_initial_due,
                "watch_only": "true",
            },
        ],
        provider=provider,
    )

    chat_store = ChatSessionStore(runtime / "chat")
    action_store = ChatActionStore(runtime / "chat" / "actions")
    session = chat_store.create_session(
        goal_id=goal_id,
        agent_id=agent_id,
        adapter_kind="codex",
        upstream_thread_id="thread-http-mon-a",
        channel_id="task.todo_http_mon_a",
    )
    session_id = str(session["session_id"])

    submit_hook: dict[str, object] = {"fn": None}
    hook_state: dict[str, object] = {"completed": False, "error": None}

    class _RejectingController:
        project_contexts = SimpleNamespace(conversation_bindings=None)

        def open_session(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            return {"session_id": session_id}, True

        def submit_turn(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            hook_state["completed"] = False
            hook_state["error"] = None
            hook = submit_hook["fn"]
            if callable(hook):
                try:
                    hook()
                    hook_state["completed"] = True
                except BaseException as exc:
                    hook_state["error"] = exc
                    raise
            raise RuntimeError("carrier rejected monitor run_now submission")

    action_service = ChatActionService(
        store=action_store,
        registry_path=registry,
        runtime_root_override=str(runtime),
        chat_store=chat_store,
        runtime_controller=_RejectingController(),
    )
    monkeypatch.setattr(action_service, "_agent_eligibility", lambda *_a, **_kw: None)

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.registry_path = registry
    server.runtime_root_override = str(runtime)
    server.verbose = False
    server.chat_store = chat_store
    server.action_store = action_store
    server.action_service = action_service
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    conn = HTTPConnection(*server.server_address, timeout=30)

    def http_json(method: str, path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, object]]:
        conn.request(
            method,
            path,
            None if body is None else json.dumps(body),
            {"Content-Type": "application/json"},
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())

    def read_todo_and_rev(todo_id: str = "todo_http_mon_a") -> tuple[dict[str, object], str]:
        snap = list_goal_todos(
            registry_path=registry,
            goal_id=goal_id,
            runtime_root_arg=str(runtime),
            limit=None,
        )
        assert snap["authority_read"]["source_authority"] == f"{provider}_v0"
        row = dict(next(t for t in snap["todos"] if t["todo_id"] == todo_id))
        return row, str(snap["authority_read"]["provider_revision"])

    def trigger_rejected_run_now(key: str) -> dict[str, object]:
        code, preview = http_json(
            "POST",
            "/api/actions/preview",
            {
                "action_kind": "monitor.update",
                "summary": "Run monitor now",
                "normalized_parameters": {
                    "goal_id": goal_id,
                    "todo_id": "todo_http_mon_a",
                    "agent_id": agent_id,
                    "operation": "run_now",
                    "session_id": session_id,
                },
                "context": {"kind": "goal", "goal_id": goal_id},
                "idempotency_key": key,
            },
        )
        assert code == 201, preview
        proposal_id = str(preview["proposal"]["proposal_id"])
        apply_code, apply_payload = http_json("POST", f"/api/actions/{proposal_id}/apply", {})
        assert hook_state["error"] is None, f"interleaving hook raised: {hook_state['error']!r}"
        assert hook_state["completed"] is True
        assert apply_code == 424, apply_payload
        assert apply_payload.get("error_code") == "canonical_action_failed", apply_payload
        stored = action_store.load(proposal_id)
        assert stored["status"] == "failed", stored
        loaded_session = chat_store.load_session(session_id)
        assert loaded_session is not None
        assert loaded_session.get("active_turn_id") is None
        assert loaded_session.get("latest_turn_id") is None
        return stored

    try:
        # 1. Concurrent note-only edit on the SAME monitor + carrier 424 rejection:
        #    next_due_at MUST roll back to initial_due AND the new note MUST be preserved.
        def _concurrent_note_only_edit() -> None:
            advanced_todo, _ = read_todo_and_rev("todo_http_mon_a")
            parsed_due = parse_timestamp(str(advanced_todo["next_due_at"]))
            assert parsed_due is not None and parsed_due <= now_utc()
            note_preview = action_service.preview(
                {
                    "action_kind": "todo.update",
                    "summary": "Save monitor note",
                    "normalized_parameters": {
                        "goal_id": goal_id,
                        "todo_id": "todo_http_mon_a",
                        "agent_id": agent_id,
                        "operation": "edit",
                        "note": "Operator noted release window details",
                    },
                    "context": {"kind": "goal", "goal_id": goal_id},
                    "idempotency_key": f"note-only-{provider}",
                }
            )
            note_applied = action_service.apply(str(note_preview["proposal_id"]))
            assert note_applied["proposal"]["status"] == "applied", note_applied

        submit_hook["fn"] = _concurrent_note_only_edit
        trigger_rejected_run_now(f"run-now-note-only-{provider}")
        after_note_a, rev_after_note = read_todo_and_rev("todo_http_mon_a")
        assert after_note_a["next_due_at"] == initial_due
        assert after_note_a.get("note") == "Operator noted release window details"

        # 2. Concurrent explicit reschedule (next_due_at changed) on the SAME monitor + 424:
        #    new schedule MUST be preserved (rollback skipped).
        recorded: dict[str, str] = {}

        def _concurrent_explicit_reschedule() -> None:
            _, advanced_rev = read_todo_and_rev("todo_http_mon_a")
            res = update_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id=goal_id,
                todo_id="todo_http_mon_a",
                agent_id=agent_id,
                authority_reason="owner-confirmed typed Chat action",
                monitor_metadata={"next_due_at": rescheduled_due},
                update_operation_id=f"http-explicit-resched-{provider}",
                update_expected_provider_revision=advanced_rev,
                dry_run=False,
            )
            assert res.get("ok") is True
            _, after_rev = read_todo_and_rev("todo_http_mon_a")
            recorded["resched_rev"] = after_rev

        submit_hook["fn"] = _concurrent_explicit_reschedule
        trigger_rejected_run_now(f"run-now-resched-{provider}")
        after_resched_a, rev_after_resched = read_todo_and_rev("todo_http_mon_a")
        assert after_resched_a["next_due_at"] == rescheduled_due
        assert rev_after_resched == recorded["resched_rev"]

        # 3a. Concurrent single-commit same-timestamp explicit next_due_at rewrite on SAME monitor + 424:
        #     explicit schedule takeover MUST be preserved (rollback skipped).
        reset_1 = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_http_mon_a",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": initial_due},
            update_operation_id=f"http-reset-same-ts-{provider}",
            update_expected_provider_revision=rev_after_resched,
            dry_run=False,
        )
        assert reset_1.get("ok") is True

        def _concurrent_same_timestamp_rewrite() -> None:
            advanced_todo, advanced_rev = read_todo_and_rev("todo_http_mon_a")
            same_ts = str(advanced_todo["next_due_at"])
            rewrite = update_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id=goal_id,
                todo_id="todo_http_mon_a",
                agent_id=agent_id,
                authority_reason="owner-confirmed typed Chat action",
                monitor_metadata={"next_due_at": same_ts},
                update_operation_id=f"http-same-ts-rewrite-{provider}",
                update_expected_provider_revision=advanced_rev,
                dry_run=False,
            )
            assert rewrite.get("ok") is True
            _, after_rev = read_todo_and_rev("todo_http_mon_a")
            assert after_rev != advanced_rev
            recorded["same_ts_due"] = same_ts
            recorded["same_ts_rev"] = after_rev

        submit_hook["fn"] = _concurrent_same_timestamp_rewrite
        trigger_rejected_run_now(f"run-now-same-ts-{provider}")
        after_same_ts_a, rev_after_same_ts = read_todo_and_rev("todo_http_mon_a")
        assert after_same_ts_a["next_due_at"] == recorded["same_ts_due"]
        assert rev_after_same_ts == recorded["same_ts_rev"]

        # 3b. Combined note edit + same-timestamp explicit next_due_at rewrite in one commit + 424:
        #     explicit schedule takeover AND new note MUST both be preserved.
        reset_2 = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_http_mon_a",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": initial_due},
            update_operation_id=f"http-reset-note-same-ts-{provider}",
            update_expected_provider_revision=rev_after_same_ts,
            dry_run=False,
        )
        assert reset_2.get("ok") is True

        def _concurrent_note_plus_same_timestamp_rewrite() -> None:
            advanced_todo, advanced_rev = read_todo_and_rev("todo_http_mon_a")
            same_ts = str(advanced_todo["next_due_at"])
            rewrite = update_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id=goal_id,
                todo_id="todo_http_mon_a",
                agent_id=agent_id,
                authority_reason="owner-confirmed typed Chat action",
                note="Explicit due takeover with note",
                monitor_metadata={"next_due_at": same_ts},
                update_operation_id=f"http-note-and-same-ts-rewrite-{provider}",
                update_expected_provider_revision=advanced_rev,
                dry_run=False,
            )
            assert rewrite.get("ok") is True
            _, after_rev = read_todo_and_rev("todo_http_mon_a")
            recorded["note_same_ts_due"] = same_ts
            recorded["note_same_ts_rev"] = after_rev

        submit_hook["fn"] = _concurrent_note_plus_same_timestamp_rewrite
        trigger_rejected_run_now(f"run-now-note-same-ts-{provider}")
        after_note_same_ts_a, rev_after_note_same_ts = read_todo_and_rev("todo_http_mon_a")
        assert after_note_same_ts_a["next_due_at"] == recorded["note_same_ts_due"]
        assert after_note_same_ts_a.get("note") == "Explicit due takeover with note"
        assert rev_after_note_same_ts == recorded["note_same_ts_rev"]

        # 4. Concurrent reschedule on ANOTHER monitor (todo_http_mon_b) + 424:
        #    THIS monitor's next_due_at MUST roll back to initial_due while sibling keeps new schedule.
        reset_3 = update_goal_todo(
            registry_path=registry,
            runtime_root_arg=str(runtime),
            goal_id=goal_id,
            todo_id="todo_http_mon_a",
            agent_id=agent_id,
            authority_reason="owner-confirmed typed Chat action",
            monitor_metadata={"next_due_at": initial_due},
            update_operation_id=f"http-reset-sibling-{provider}",
            update_expected_provider_revision=rev_after_note_same_ts,
            dry_run=False,
        )
        assert reset_3.get("ok") is True

        def _concurrent_sibling_reschedule() -> None:
            _, advanced_rev = read_todo_and_rev("todo_http_mon_a")
            sib = update_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id=goal_id,
                todo_id="todo_http_mon_b",
                agent_id=agent_id,
                authority_reason="owner-confirmed typed Chat action",
                monitor_metadata={"next_due_at": sibling_rescheduled_due},
                update_operation_id=f"http-sibling-resched-{provider}",
                update_expected_provider_revision=advanced_rev,
                dry_run=False,
            )
            assert sib.get("ok") is True

        submit_hook["fn"] = _concurrent_sibling_reschedule
        trigger_rejected_run_now(f"run-now-sibling-{provider}")
        after_sib_a, _ = read_todo_and_rev("todo_http_mon_a")
        after_sib_b, _ = read_todo_and_rev("todo_http_mon_b")
        assert after_sib_a["next_due_at"] == initial_due
        assert after_sib_b["next_due_at"] == sibling_rescheduled_due
    finally:
        conn.close()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_run_now_failed_submit_rolls_back_after_concurrent_todo_claim(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    from canonical_authority_fixture import isolate_sqlite_runtime
    from loopx.control_plane.todos.list_readback import list_goal_todos
    from loopx.control_plane.todos.mutation_api import update_goal_todo

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    goal_id = f"regular-claim-rollback-{provider}"
    agent_id = "codex"
    initial_due = "2099-02-01T06:00:00Z"
    project, runtime, registry = _seed_future_monitors_fixture(
        tmp_path,
        goal_id=goal_id,
        agent_id=agent_id,
        monitors=[
            {
                "schema_version": "todo_item_v0",
                "todo_id": "todo_claim_mon_1",
                "role": "agent",
                "status": "open",
                "done": False,
                "text": "Watch signal while claim commits",
                "archive_state": "active",
                "source_section": "Agent Todo",
                "index": 1,
                "task_class": "continuous_monitor",
                "target_key": "claim-mon-1",
                "cadence": "6h",
                "next_due_at": initial_due,
                "watch_only": "true",
            },
        ],
        provider=provider,
    )

    class _ClaimInterleavingController:
        project_contexts = SimpleNamespace(conversation_bindings=None)

        def open_session(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            return {"session_id": "sess-claim-rollback"}, True

        def submit_turn(self, **_kwargs: object) -> tuple[dict[str, object], bool]:
            claimed = update_goal_todo(
                registry_path=registry,
                runtime_root_arg=str(runtime),
                goal_id=goal_id,
                todo_id="todo_claim_mon_1",
                claim_only=True,
                claimed_by=agent_id,
                agent_id=agent_id,
                claim_operation_id=f"concurrent-claim-{provider}",
                dry_run=False,
            )
            assert claimed.get("ok") is True, claimed
            raise RuntimeError("transient submit error after claim")

    class _Host(ChatMonitorActionMixin):
        def __init__(self) -> None:
            self.registry_path = registry
            self.runtime_root = runtime
            self.runtime_controller = _ClaimInterleavingController()
            self.chat_store = object()
            self.store = _StubActionStore()

        def _goal_state_fingerprint(self, gid: str) -> str:
            return f"fp-{gid}"

        def _goal(self, gid: str) -> dict[str, object]:
            return {"id": gid, "repo": str(project), "domain": "loopx-platform"}

        def _agent_eligibility(self, _agent_id: str, *, project: Path) -> None:
            _ = project

    host = _Host()
    with pytest.raises(RuntimeError, match="transient submit error after claim"):
        host._apply_monitor_update(
            f"prop-claim-rollback-{provider}",
            {"expected_state_fingerprint": f"fp-{goal_id}"},
            {
                "goal_id": goal_id,
                "todo_id": "todo_claim_mon_1",
                "agent_id": agent_id,
                "operation": "run_now",
            },
        )

    snap = list_goal_todos(
        registry_path=registry,
        goal_id=goal_id,
        runtime_root_arg=str(runtime),
        limit=None,
    )
    assert snap["authority_read"]["source_authority"] == f"{provider}_v0"
    todo = next(row for row in snap["todos"] if row["todo_id"] == "todo_claim_mon_1")
    assert todo["next_due_at"] == initial_due
    assert todo["claimed_by"] == agent_id
