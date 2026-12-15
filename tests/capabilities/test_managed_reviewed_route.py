"""A plan may renew exhausted work, but message pagination cannot reset a stop."""
from __future__ import annotations

import json

import pytest

from loopx.capabilities.native_chat import managed_route as routes
from loopx.capabilities.native_chat.managed_history import managed_history
from loopx.capabilities.native_chat.managed_retry import choice_operation
from loopx.chat_store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore
from test_managed_goal_continuation import _qualified_progress_execution


def test_only_a_bounded_review_requires_a_work_link_before_ack(monkeypatch):
    def work(todo, **kwargs):
        return {"todo_id": todo, "status": "open", "task_class": "advancement_task", "claimed_by": "worker", **kwargs}

    monkeypatch.setattr(routes, "native_agent_todos", lambda *_: [
        work("alternative"), work("archived", status="done"), work("peer", claimed_by="other"),
        work("check", task_class="continuous_monitor"), work("open", claimed_by=None), work("empty", claimed_by=""),
        work("dependent", depends_on=["alternative"]), work("paused", resume_ready=False),
        work("blocked"), work("restricted", goal_acceptance_guard={"allowed": False}),
    ])
    actor = {"agent_id": "worker"}
    trigger = {"kind": "periodic_review_due"}
    authority = {"autonomous_replan_obligation": {"triggers": [trigger]},
                 "agent_todo_summary": {"blocker_items": [{"todo_id": "blocked"}]}}

    def missing(*entries, path="replan", **changes):
        result = {"result_kind": "replan_required", "agent_vision_json": json.dumps({
            "state": "vision_patch_proposed", "path_delta": {"outcome": path}, "todo_delta": entries,
        }), **changes}
        return routes.unlinked_segment_review(None, actor, authority, result)

    assert missing() is None
    trigger["todo_id"] = "current"
    assert missing() == "current"
    assert missing("Continue current") == "current"
    assert missing("retain:absent", "retain:peer", "retain:archived", "retain:check") == "current"
    for unavailable in ("open", "empty", "dependent", "paused", "restricted", "blocked"):
        assert missing("retain:" + unavailable) == "current"
    assert missing("retain:current", path="continue") is None
    assert missing("retain:alternative") is None
    assert missing(path="stop") is None
    assert missing(result_kind="wait") is None
    assert missing(result_kind="user_action_required") is None
    assert missing(replan_successor_json=json.dumps({"mode": "create_successor"})) is None


@pytest.mark.parametrize("choice", [False, True])
def test_segment_requires_the_last_slot_then_a_linked_review_and_survives_paging(tmp_path, monkeypatch, choice):
    sid, task, other = "original", "todo_1", "todo_2"
    actor = {"schema_version": "loopx_managed_session_actor_v0", "session_id": sid, "agent_id": "worker", "goal_id": "g1"}
    initial = {task: "advancement." + "a" * 40, other: "advancement." + "b" * 40}
    store = ChatSessionStore(tmp_path)
    turns = []
    targets = {}
    seen = []

    def save(operation, execution, *, selected=None, choices=None):
        order = len(turns)
        active = {"operation": "native_turn", "work_kind": "native_turn", "actor": actor,
                  "turn_instance_id": "managed-session." + operation}
        if choices:
            active["advancement_choices"] = choices
            execution["agent_selection"] = {"todo_id": selected, "host_invoked": True}
        else:
            active["todo_id"] = selected
        row = {"schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": sid, "turn_id": f"t{order}",
               "_automatic_continuation": True, "loopx_execution": True, "origin": "native_loopx",
               "client_turn_id": "managed." + operation, "status": "completed",
               "created_at": f"2025-01-01T00:{order:02}:00Z", "completed_at": f"2025-01-01T00:{order:02}:05Z",
               "loopx_request": active, "response": {"native_loopx": execution}}
        path = store._turn_path(sid, row["turn_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row))
        turns.insert(0, row)
        return row

    def review(todo):
        turn = save(f"replan.{len(turns)}", {"result_kind": "replan_required", "status": "committed"})
        targets[turn["turn_id"]] = {todo}
        return turn

    def links(_controller, _actor, turn, *, target):
        seen.append(turn["turn_id"])
        return targets[turn["turn_id"]]

    def current(window=None):
        return routes.reviewed_revisions(store, None, actor, initial, turns if window is None else window)

    monkeypatch.setattr(routes, "_reviewed_work", links)
    base = choice_operation(initial) if choice else initial[task]
    for step in range(8):
        if step == 6:
            review(task)
        receipt = _qualified_progress_execution(effect_id=f"effect-{step}", turn_key="sha256:" + str(step) * 64)
        save(f"{base}.progress.{step}" if step else base, receipt, selected=task, choices=initial if choice else None)
    assert current() == initial and seen == []
    review(other)
    assert current() == initial
    linked = review(task)
    changed = current()
    assert changed[task] != initial[task] and changed[other] == initial[other]
    assert current([linked]) == changed  # The cap itself can predate the reply window.
    review(other)
    assert current() == changed
    assert current([turns[0]]) == initial
    middle = store._turn_path(sid, "t3")
    prior = middle.read_bytes()
    broken = json.loads(prior)
    broken["response"]["native_loopx"]["scheduler"]["completed"] = False
    middle.write_text(json.dumps(broken))
    assert current() == initial
    middle.write_bytes(prior)
    assert current() == changed

    # The new choice and review both fall outside the message window.
    # Cold discovery must recover the original request and its exact segment.
    stop = save(choice_operation(changed), {"result_kind": "user_action_required", "status": "stopped"},
                selected=task, choices=changed)
    store = ChatSessionStore(tmp_path, startup_maintenance=False)
    assert current([]) == changed
    index = managed_history(store, sid, initial)
    assert index.earlier_choices(store, sid, changed, []) == [stop]
    assert index.earlier_choices(store, sid, changed, [stop]) == []
    # A later review cannot grant another segment after a human stop or
    # retroactively qualify a use if the original review loses its binding.
    review(task)
    assert current() == changed
    targets[linked["turn_id"]] = set()
    assert current() == {other: initial[other]}
    assert current([]) == {other: initial[other]}

    # Only the legacy stop survives in the conservative wait lookup.
    # It is never proof of a new segment. Explicit submissions stay manual.
    path = store._turn_path(sid, stop["turn_id"])
    stop.pop("_automatic_continuation")
    path.write_text(json.dumps(stop))
    index = managed_history(store, sid, initial)
    assert index.earlier_choices(store, sid, changed, []) == [stop]
    assert (task, changed[task]) not in index.first
    assert (task, changed[task]) not in index.last
    path.write_text(json.dumps({**stop, "_automatic_continuation": False}))
    assert managed_history(store, sid, initial).earlier_choices(store, sid, changed, []) == []

    # Slot reconstruction uses the last observation before that slot.
    # A later manual stop controls only current eligibility. A request
    # without a binding cannot supply positive evidence of manual progress.
    def explicit(status, *, bound):
        result = {"status": status, "receipt": {"lineage": {"todo_id": task}},
                  "agent_selection": {"todo_id": task, "host_invoked": True}}
        turn = save(f"explicit-{len(turns)}", result, selected=task if bound else None)
        turn["_automatic_continuation"] = False
        store._turn_path(sid, turn["turn_id"]).write_text(json.dumps(turn))
        return turn

    earlier = explicit("committed", bound=True)
    boundary = explicit("committed", bound=False)
    later = explicit("stopped", bound=False)
    index = managed_history(store, sid, initial)
    assert index.explicit_before(task, boundary) == earlier["turn_id"]
    assert index.explicit_before(task, later) == earlier["turn_id"]
    assert index.explicit_before(task, None) == later["turn_id"]
    assert index.explicit_before(other, None) is None
    assert index.explicit_before(task, {"created_at": "invalid"}) is None
