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
from loopx.chat_actions import ProtectedActionGate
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
