from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from loopx.capabilities.native_chat import managed_history, managed_route


def _actor() -> dict[str, Any]:
    return {
        "schema_version": "loopx_managed_session_actor_v0",
        "session_id": "sess-1",
        "goal_id": "goal-1",
        "agent_id": "agent-1",
        "goal_instance_id": None,
    }


def _report_turn(
    *,
    turn_id: str = "turn-report-1",
    client_turn_id: str | None = None,
    status: str = "completed",
    work_kind: str = "report",
    actor: dict[str, Any] | None = None,
    turn_instance_id: str | None = None,
) -> dict[str, Any]:
    window_id = "cadence_" + "a" * 64
    return {
        "turn_id": turn_id,
        "session_id": "sess-1",
        "client_turn_id": client_turn_id or f"managed.report.{window_id}.admission-retry",
        "origin": "native_loopx",
        "loopx_execution": True,
        "status": status,
        "created_at": "2026-12-24T13:52:37Z",
        "completed_at": "2026-12-24T14:19:37Z",
        "loopx_request": {
            "work_kind": work_kind,
            "actor": _actor() if actor is None else actor,
            "turn_instance_id": turn_instance_id or f"managed-session.report.{window_id}",
        },
    }


def _committed_replan_event(turn_key: str = "sha256:" + "b" * 64) -> dict[str, Any]:
    return {
        "kind": "native_loopx.replan_result",
        "payload": {
            "status": "committed",
            "result_kind": "replan_required",
            "resume_turn_key": turn_key,
        },
    }


def test_inline_report_replan_reference_indexes_unique_committed_replan_and_fails_closed(
    tmp_path: Path,
) -> None:
    turn_path = tmp_path / "turn-report-1.json"
    events_path = tmp_path / "turn-report-1.events.jsonl"
    turn = _report_turn()
    turn_path.write_text(json.dumps(turn), encoding="utf-8")

    # Missing events file -> ignored.
    assert managed_history._attempt_reference(turn_path, turn) == {}

    # Unique committed inline replan -> indexed with inline_replan=True.
    events_path.write_text(json.dumps(_committed_replan_event()) + "\n", encoding="utf-8")
    ref = managed_history._attempt_reference(turn_path, turn)
    assert ref["id"] == "turn-report-1"
    assert ref["inline_replan"] is True
    assert ref["start"] == datetime(2026, 12, 24, 13, 52, 37, tzinfo=timezone.utc)

    # Unfinished turn -> fail closed.
    assert managed_history._attempt_reference(turn_path, _report_turn(status="running")) == {}

    # Non-report client ID -> fail closed.
    assert managed_history._attempt_reference(
        turn_path, _report_turn(client_turn_id="managed.other.123")
    ) == {}

    # Ambiguous two distinct replan keys -> fail closed.
    events_path.write_text(
        json.dumps(_committed_replan_event("sha256:" + "b" * 64))
        + "\n"
        + json.dumps(_committed_replan_event("sha256:" + "c" * 64))
        + "\n",
        encoding="utf-8",
    )
    assert managed_history._attempt_reference(turn_path, turn) == {}

    # Non-committed replan event -> fail closed.
    events_path.write_text(
        json.dumps(
            {
                "kind": "native_loopx.replan_result",
                "payload": {
                    "status": "failed",
                    "result_kind": "replan_required",
                    "resume_turn_key": "sha256:" + "b" * 64,
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    assert managed_history._attempt_reference(turn_path, turn) == {}


def test_inline_replan_execution_covers_report_and_advancement_turns_fail_closed(
    tmp_path: Path,
) -> None:
    actor = _actor()
    turn = _report_turn()
    event = _committed_replan_event()

    class _Store:
        def __init__(self, events: list[dict[str, Any]]) -> None:
            self._events = events

        def events_after(self, session_id: str, turn_id: str, cursor: object) -> list[dict[str, Any]]:
            assert session_id == "sess-1" and turn_id in ("turn-report-1", "turn-adv-1") and cursor is None
            return list(self._events)

    extracted = managed_route._inline_replan_execution(_Store([event]), actor, turn)
    assert extracted is not None
    payload, turn_instance_id = extracted
    assert payload == event["payload"]
    assert turn_instance_id == turn["loopx_request"]["turn_instance_id"] + ".replan"

    # Advancement Turn with committed inline replan is indexed with BOTH todo and inline_replan=True.
    adv_rev = "advancement." + "a" * 40
    adv_turn = {
        "turn_id": "turn-adv-1",
        "session_id": "sess-1",
        "client_turn_id": f"managed.{adv_rev}",
        "origin": "native_loopx",
        "loopx_execution": True,
        "_automatic_continuation": True,
        "status": "completed",
        "created_at": "2026-12-24T14:00:00Z",
        "completed_at": "2026-12-24T14:10:00Z",
        "loopx_request": {
            "work_kind": "native_turn",
            "actor": actor,
            "todo_id": "todo_alpha",
            "turn_instance_id": f"managed-session.{adv_rev}",
        },
    }
    adv_path = tmp_path / "turn-adv-1.json"
    adv_events = tmp_path / "turn-adv-1.events.jsonl"
    adv_path.write_text(json.dumps(adv_turn), encoding="utf-8")
    adv_events.write_text(json.dumps(event) + "\n", encoding="utf-8")
    adv_ref = managed_history._attempt_reference(adv_path, adv_turn)
    assert adv_ref["todo"] == "todo_alpha"
    assert adv_ref["revision"] == adv_rev
    assert adv_ref["inline_replan"] is True

    adv_extracted = managed_route._inline_replan_execution(_Store([event]), actor, adv_turn)
    assert adv_extracted is not None
    assert adv_extracted[1] == f"managed-session.{adv_rev}.replan"

    # Fail closed on wrong work_kind, mismatched actor, non-report turn_instance_id, or ambiguous events.
    assert managed_route._inline_replan_execution(
        _Store([event]), actor, _report_turn(work_kind="native_turn")
    ) is None
    assert managed_route._inline_replan_execution(
        _Store([event]), actor, {**adv_turn, "_automatic_continuation": False}
    ) is None
    assert managed_route._inline_replan_execution(
        _Store([event]), actor, _report_turn(actor={**actor, "agent_id": "other-agent"})
    ) is None
    assert managed_route._inline_replan_execution(
        _Store([event]), actor, _report_turn(turn_instance_id="managed-session.advancement.1")
    ) is None
    assert managed_route._inline_replan_execution(
        _Store([_committed_replan_event("sha256:" + "b" * 64), _committed_replan_event("sha256:" + "c" * 64)]),
        actor,
        turn,
    ) is None
