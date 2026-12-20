"""Persisted pre-migration revisions survive paging. A new replan cannot issue one."""
from __future__ import annotations

import json

import pytest

from loopx.capabilities.native_chat import managed_route as routes
from loopx.capabilities.native_chat.managed_history import ManagedHistory, managed_history
from loopx.capabilities.native_chat.managed_retry import choice_operation
from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore
from test_managed_goal_continuation import _qualified_progress_execution


@pytest.mark.parametrize("suffix", ["", ".precommit-retry", ".admission-retry", ".admission-retry.precommit-retry"])
def test_progress_identity_has_no_eighth_slot_special_case(suffix):
    from loopx.capabilities.native_chat.managed_retry import advancement_operation

    base = "advancement.choice.example"
    for step in ("", ".progress.7", ".progress.8", ".progress.123456"):
        assert advancement_operation("managed." + base + step + suffix, base) == base + step
    for step in (".progress.", ".progress.01", ".progress.0", ".progress.-1", ".progress.٢", ".progress.1.extra"):
        assert advancement_operation("managed." + base + step + suffix, base) is None
    assert advancement_operation("managed." + base + "other" + suffix, base) is None


@pytest.mark.parametrize("choice", [False, True])
def test_segment_requires_the_last_slot_then_a_linked_replan_and_survives_paging(tmp_path, monkeypatch, choice):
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

    def replan(todo):
        turn = save(f"replan.{len(turns)}", {"result_kind": "replan_required", "status": "committed"})
        targets[turn["turn_id"]] = {todo}
        return turn

    def links(_controller, _actor, turn, *, target):
        seen.append(turn["turn_id"])
        return targets[turn["turn_id"]]

    def current():
        return routes.persisted_revisions(store, None, actor, initial)

    monkeypatch.setattr(routes, "_reviewed_work", links)
    base = choice_operation(initial) if choice else initial[task]
    for step in range(8):
        if step == 6:
            replan(task)
        receipt = _qualified_progress_execution(effect_id=f"effect-{step}", turn_key="sha256:" + str(step) * 64)
        save(f"{base}.progress.{step}" if step else base, receipt, selected=task, choices=initial if choice else None)
    assert current() == initial and seen == []
    replan(other)
    assert current() == initial
    linked = replan(task)
    # Even a settled, linked replan no longer changes the identity.
    assert current() == initial
    changed = {**initial, task: routes._legacy_successor(initial[task])}
    stop = save(choice_operation(changed), {"result_kind": "user_action_required", "status": "stopped"},
                selected=task, choices=changed)
    assert current() == changed
    middle = store._turn_path(sid, "t3")
    prior = middle.read_bytes()
    broken = json.loads(prior)
    broken["response"]["native_loopx"]["scheduler"]["completed"] = False
    middle.write_text(json.dumps(broken))
    assert current() == {other: initial[other]}
    middle.write_bytes(prior)
    assert current() == changed

    # The new choice and replan both fall outside the message window.
    # Cold discovery must recover the original request and its exact segment.
    store = ChatSessionStore(tmp_path, startup_maintenance=False)
    assert current() == changed
    index = managed_history(store, sid, initial)
    assert index.earlier_choices(store, sid, changed, []) == [stop]
    assert index.earlier_choices(store, sid, changed, [stop]) == []
    # A later replan cannot grant another segment after a human stop or
    # retroactively qualify a use if the original replan loses its binding.
    replan(task)
    assert current() == changed
    targets[linked["turn_id"]] = set()
    assert current() == {other: initial[other]}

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
    # A selected task locates a manual submission even without a request
    # binding. The locator is not proof of progress, and a later unselected
    # submission must not displace the last task-specific observation.
    def explicit(status, *, bound, selection=task):
        result = {"status": status, "receipt": {"lineage": {"todo_id": task}},
                  "agent_selection": {"todo_id": selection, "host_invoked": True}}
        turn = save(f"explicit-{len(turns)}", result, selected=task if bound else None)
        turn["_automatic_continuation"] = False
        store._turn_path(sid, turn["turn_id"]).write_text(json.dumps(turn))
        return turn

    earlier = explicit("committed", bound=True)
    boundary = explicit("committed", bound=False)
    later = explicit("stopped", bound=False)
    explicit("stopped", bound=False, selection=None)
    index = managed_history(store, sid, initial)
    assert index.explicit_before(task, boundary) == earlier["turn_id"]
    assert index.explicit_before(task, later) == boundary["turn_id"]
    assert index.explicit_before(task, None) == later["turn_id"]
    assert index.explicit_before(other, None) is None
    assert index.explicit_before(task, {"created_at": "invalid"}) is None


def test_long_reopened_chain_rechecks_changed_receipts_and_only_loads_the_frontier(tmp_path):
    from loopx.capabilities.native_chat.managed_goal_continuation import _next_advancement

    sid, task, base = "original", "todo_1", "advancement." + "b" * 40
    actor = {"schema_version": "loopx_managed_session_actor_v0", "session_id": sid, "agent_id": "worker", "goal_id": "g1"}
    store = ChatSessionStore(tmp_path)
    paths = {}
    for step in range(32):
        op = f"{base}.progress.{step}" if step else base
        client = "managed." + op
        request = {"operation": "native_turn", "work_kind": "native_turn", "actor": actor, "todo_id": task,
                   "turn_instance_id": "managed-session." + op}
        result = _qualified_progress_execution(turn_key=f"turn-{step}", effect_id=f"effect-{step}")
        row = {"schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": sid, "turn_id": f"t{step}",
               "_automatic_continuation": True, "loopx_execution": True, "origin": "native_loopx",
               "client_turn_id": client, "status": "completed", "created_at": f"2025-01-01T00:{step:02}:00Z",
               "completed_at": f"2025-01-01T00:{step:02}:05Z", "loopx_request": request,
               "response": {"native_loopx": result}}
        path = paths[client] = store._turn_path(sid, row["turn_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row))

    reads, decisions = [], []
    store = ChatSessionStore(tmp_path, startup_maintenance=False)

    def lookup(session, client):
        reads.append(client)
        assert session == sid
        return json.loads(paths[client].read_bytes()) if client in paths else None

    store.turn_for_client = lookup

    def check():
        reads.clear()
        decisions.clear()
        # No fresh grant. Even a fully proven prefix cannot allow another dispatch.
        assert _next_advancement(store, actor, base=base, todo_ids={task},
                                 decision_for=lambda _, op: decisions.append(op)) is None
        return decisions

    for _ in range(2):
        assert check() == ["managed-session." + base + ".progress.32"]
        # Probe the next numbered Quota retry at the frontier before
        # advancing. No reads of any of the prior 31 slots are allowed.
        frontier = "managed." + base + ".progress.31"
        assert reads == [frontier, frontier + ".quota-retry.1", "managed." + base + ".progress.32"]
    middle = paths["managed." + base + ".progress.13"]
    original = middle.read_bytes()
    for invalid in ({"scheduler_completed": False}, {"turn_key": "turn-0"}, {"effect_id": "effect-31"}):
        broken = json.loads(original)
        broken["response"]["native_loopx"] = _qualified_progress_execution(**invalid)
        middle.write_text(json.dumps(broken))
        assert check() == []
    middle.write_bytes(original)
    assert check() == ["managed-session." + base + ".progress.32"]

    for step in (0, 13, 30):
        client = "managed." + base + (f".progress.{step}" if step else "")
        missing = paths.pop(client)
        saved = missing.read_bytes()
        missing.unlink()
        assert check() == []
        missing.write_bytes(saved)
        paths[client] = missing
        assert check() == ["managed-session." + base + ".progress.32"]


@pytest.mark.parametrize("base", ["advancement.example", "advancement.choice.example"])
def test_only_canonical_attempts_for_the_same_revision_block_a_gap(base):
    history = ManagedHistory()
    candidate = base + ".progress.8"
    history.observe_attempt("managed." + base + ".progress.09", None)
    history.observe_attempt("managed." + base + "other.progress.9", None)
    assert not history.missing_attempt_is_gap(base, 8, candidate)

    # A retry can outlive the missing primary without proving progress.
    history.observe_attempt("managed." + candidate + ".admission-retry", None)
    assert history.missing_attempt_is_gap(base, 8, candidate)
    assert not history.missing_attempt_is_gap(base, 8, candidate + ".admission-retry.precommit-retry")
    assert not history.missing_attempt_is_gap(base, 9, base + ".progress.9")

    history.observe_attempt("managed." + base + ".progress." + "9" * 5000 + ".precommit-retry", None)
    assert history.missing_attempt_is_gap(base, 8, candidate + ".admission-retry.precommit-retry")
    assert history.prior_progress({}, base, set()) == {}
