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

    # Another retry in the same slot cannot stand in for the indexed attempt.
    stale = managed_history(store, sid, initial)
    last = stale.last[task, initial[task]]
    stale.last[task, initial[task]] = {**last, "client": last["client"] + ".precommit-retry"}
    seen.clear()
    assert routes.persisted_revisions(store, None, actor, initial, index=stale) == {other: initial[other]}
    assert not seen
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
    assert list(index.earlier_choices(store, sid, changed)) == [stop]
    # A later replan cannot grant another segment after a human stop or
    # retroactively qualify a use if the original replan loses its binding.
    later = replan(task)
    refreshed = managed_history(store, sid, initial)
    assert refreshed.replans[-1]["id"] == later["turn_id"]
    assert refreshed.latest_stop_superseder is None
    assert current() == changed
    targets[linked["turn_id"]] = set()
    assert current() == {other: initial[other]}

    # Only the legacy stop survives in the conservative wait lookup.
    # It is never proof of a new segment. Explicit submissions stay manual.
    path = store._turn_path(sid, stop["turn_id"])
    stop.pop("_automatic_continuation")
    path.write_text(json.dumps(stop))
    index = managed_history(store, sid, initial)
    assert list(index.earlier_choices(store, sid, changed)) == [stop]
    assert (task, changed[task]) not in index.first
    assert (task, changed[task]) not in index.last
    path.write_text(json.dumps({**stop, "_automatic_continuation": False}))
    assert list(managed_history(store, sid, initial).earlier_choices(store, sid, changed)) == []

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


def test_cold_choice_index_retains_unresolved_stops_across_pages(tmp_path):
    sid = "original"
    store = ChatSessionStore(tmp_path)
    revisions = {f"todo_{i}": f"advancement.{i:040x}" for i in range(65)}
    for i, (task, revision) in enumerate(revisions.items()):
        choices = {task: revision}
        path = store._turn_path(sid, f"t{i}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": sid, "turn_id": path.stem,
            "_automatic_continuation": True, "loopx_execution": True, "origin": "native_loopx",
            "client_turn_id": "managed." + choice_operation(choices), "status": "completed",
            "created_at": f"2025-01-01T00:{i // 60:02}:{i % 60:02}Z",
            "loopx_request": {"advancement_choices": choices},
            "response": {"native_loopx": {"status": "stopped", "result_kind": "wait",
                         "agent_selection": {"todo_id": task, "host_invoked": True}}},
        }))
    store = ChatSessionStore(tmp_path, startup_maintenance=False)
    index = managed_history(store, sid, revisions)
    assert [t["turn_id"] for t in index.earlier_choices(store, sid, revisions)] == [f"t{i}" for i in range(65)]
    store._turn_path(sid, "t0").unlink()
    with pytest.raises(ValueError, match="unavailable"):
        list(index.earlier_choices(store, sid, revisions))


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
        assert reads == ["managed." + base + ".progress.31", "managed." + base + ".progress.32"]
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


@pytest.mark.parametrize("nested", [False, True])
def test_reopened_quota_retry_does_not_reissue_a_missing_precommit_attempt(tmp_path, monkeypatch, nested):
    from loopx.capabilities.native_chat import steward_monitor_turns
    from loopx.capabilities.native_chat.managed_goal_continuation import _next_advancement

    sid, task, base = "original", "todo_1", "advancement." + "b" * 40
    actor = {"schema_version": "loopx_managed_session_actor_v0", "session_id": sid, "agent_id": "worker", "goal_id": "g1"}
    store = ChatSessionStore(tmp_path)

    def save(step, suffix, result):
        operation = base + suffix
        request = {"operation": "native_turn", "work_kind": "native_turn", "actor": actor, "todo_id": task,
                   "turn_instance_id": "managed-session." + operation}
        row = {"schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": sid, "turn_id": f"t{step}",
               "_automatic_continuation": True, "loopx_execution": True, "origin": "native_loopx",
               "client_turn_id": "managed." + operation, "status": "completed", "created_at": f"2025-01-01T00:0{step}:00Z",
               "completed_at": f"2025-01-01T00:0{step}:05Z", "loopx_request": request,
               "response": {"native_loopx": result}}
        path = store._turn_path(sid, row["turn_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row))
        return path

    def reopen(snapshot=None):
        reopened = ChatSessionStore(tmp_path, startup_maintenance=False)
        return _next_advancement(reopened, actor, base=base, todo_ids={task}, index=snapshot,
                                 quota_recover=lambda _, op, turn: probes.append(op),
                                 decision_for=lambda _, op: decisions.append(op))

    decisions, probes = [], []
    failed = {"ok": False, "status": "failed", "result_kind": "host_failure", "error_code": "quota_exhausted",
              "effects": {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False}}
    save(0, "", failed)
    assert reopen() is None and probes == [base] and not decisions
    probes.clear()
    # Only the later retry hit quota in this mixed chain. Its parent must
    # independently qualify for precommit before testing missing ancestors.
    primary = save(0, "", {**failed, "error_code": "transport_disconnected"})
    assert reopen() == base + ".precommit-retry"
    retry = save(1, ".precommit-retry", {"ok": False, "error_code": "action_selection_required"} if nested else failed)
    parents = [primary, retry]
    if nested:
        parents.append(save(2, ".precommit-retry.admission-retry", failed))
    # Occupied attempts still belong to this slot even when none succeeded.
    # The next (numbered) retry needs its own fresh recovery decision.
    with monkeypatch.context() as patch:
        patch.setattr(steward_monitor_turns, "terminal_followup_outcome",
                      lambda *a, **kw: pytest.fail("reopened an occupied precommit retry"))
        assert reopen() is None
        assert not decisions and probes == [base + (".precommit-retry.admission-retry" if nested else ".precommit-retry")]
        probes.clear()
        original = retry.read_bytes()
        wrong = json.loads(original)
        wrong["loopx_request"]["todo_id"] = "todo_2"
        retry.write_text(json.dumps(wrong))
        assert reopen() is None and not decisions and not probes
        retry.write_bytes(original)
    if nested:
        # A vacant admission requires both proofs. A rejected parent
        # suppresses the selector check even though its retry exists.
        parents[-1].unlink()
        checked = []

        def offer(verdict):
            with monkeypatch.context() as patch:
                patch.setattr(steward_monitor_turns, "terminal_followup_outcome",
                              lambda *a, **kw: checked.append(a[2]) or verdict)
                return steward_monitor_turns.resolve_advancement_attempt_id(
                    store, actor, base, cache={}, recheck=lambda op, _: checked.append(op) or True,
                )

        assert offer("unknown") is None and checked == [base]
        checked.clear()
        assert offer("zero_write") == base + ".precommit-retry.admission-retry"
        assert checked == [base, base + ".precommit-retry"]
        save(2, ".precommit-retry.admission-retry", failed)
    first_wave = save(3, ".quota-retry.1", failed)
    final = save(4, ".quota-retry.2", _qualified_progress_execution())
    snapshot = managed_history(store, sid, {task: base})
    # A committed retry needs fresh readback, not a journal search to retry its parent.
    monkeypatch.setattr(steward_monitor_turns, "terminal_followup_outcome",
                        lambda *a, **kw: pytest.fail("reconciled an already occupied attempt"))
    assert reopen() is None
    assert decisions == ["managed-session." + base + ".progress.1"]
    decisions.clear()
    probes.clear()

    for path in (*parents, first_wave, final):
        original = path.read_bytes()
        path.unlink()
        assert reopen(snapshot) is None
        assert not decisions and not probes
        row = json.loads(original)
        row["loopx_request"]["actor"]["agent_id"] = "other"
        path.write_text(json.dumps(row))
        assert reopen(snapshot) is None
        assert not decisions and not probes
        path.write_bytes(original)
    save(4, ".quota-retry.2", _qualified_progress_execution(effect_id="changed"))
    assert reopen(snapshot) is None
    assert not decisions and not probes

    monkeypatch.undo()
    retry.unlink()
    assert reopen() is None
    assert not decisions
    save(1, ".precommit-retry", failed)
    assert reopen() is None
    assert decisions == ["managed-session." + base + ".progress.1"]

    first_wave.unlink()
    decisions.clear()
    probes.clear()
    assert reopen() is None
    assert not decisions and not probes


@pytest.mark.parametrize("base", ["advancement.example", "advancement.choice.example"])
def test_quota_retry_order_is_scoped_to_the_exact_progress_slot(base):
    history = ManagedHistory()
    slot = base + ".progress.8"
    history.observe_attempt("managed." + slot + ".quota-retry.01", None)
    history.observe_attempt("managed." + base + "other.progress.8.quota-retry.1", None)
    assert not history.missing_attempt_is_gap(base, 8, slot + ".admission-retry")
    for ordinal in ("10", "2"):
        history.observe_attempt("managed." + slot + ".quota-retry." + ordinal, None)
    for suffix in (".admission-retry", ".precommit-retry.admission-retry", ".quota-retry.9", ".quota-retry.10"):
        assert history.missing_attempt_is_gap(base, 8, slot + suffix)
    assert not history.missing_attempt_is_gap(base, 8, slot + ".quota-retry.11")
    assert not history.missing_attempt_is_gap(base, 9, base + ".progress.9")
    history.observe_attempt("managed." + slot + ".quota-retry." + "9" * 5000, None)
    assert history.missing_attempt_is_gap(base, 8, slot + ".quota-retry.11")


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
