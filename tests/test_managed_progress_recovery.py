"""Managed settlement must not turn accepted evidence into another model call or debit."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import json
from datetime import datetime, timezone
import time

import pytest

from loopx.capabilities.native_chat import managed_progress as progress, steward_commands as commands
from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors
from loopx.cli_commands import turn_settlement_probes as probes
from loopx.control_plane.effect_program import SettlementIdentity
from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
from loopx.control_plane.quota import execution_preparation, spend_commit
from loopx.control_plane.work_items.task_lease import lease_expires_at
from test_native_steward_private import steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture

steward = steward_fixture


def _managed_progress(steward, tmp_path, monkeypatch, provider, *, checkpoint=False, kind="validated_progress"):
    candidate = {
        "result_kind": kind, "classification": "implementation",
        "summary": "Verified the original readiness signal.",
        "next_action": "Continue with the second readiness signal.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "The existing goal and its acceptance criteria still apply.",
        "work_evidence": ["managed-source.txt contains the original readiness signal."],
        "validation_evidence": ["The original readiness file was checked."],
    }
    if checkpoint:
        candidate.pop("vision_unchanged_reason")
        candidate.update(agent_vision_json=json.dumps({
            "schema_version": "goal_vision_replan_contract_v0", "state": "vision_patch_proposed",
            "vision_patch": {"acceptance_summary": "Validate the remaining readiness signals."},
            "path_delta": {
                "schema_version": "goal_path_delta_v0", "outcome": "continue",
                "prior_assumption": "The file needs checking.", "observed_reality": "The first signal was ready.",
                "retained": ["Check the outstanding source."], "evidence_refs": ["managed-source.txt"],
            },
        }))
    service, session, actor, tid, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=kind == "validated_completion", candidate=candidate,
    )
    sid = session["session_id"]
    store, runtime, *_ = steward
    cli(runtime, "configure-goal", "--goal-id", actor["goal_id"], "--write-scope", "**",
        "--boundary-authority-scope", "**", "--boundary-authority-source", "owner-approved-exercise",
        "--boundary-authority-decision-id", "fixture-workspace", "--execute")
    store.update_session(sid, continue_goal=True)
    return service, sid, actor, tid, capture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_managed_poll_recovers_only_the_accepted_unstarted_turn(steward, tmp_path, monkeypatch, provider, interrupted):
    from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == tid)
    with monkeypatch.context() as lost:
        lost.setattr(runtime, "_start_accepted_turn_worker", lambda **kwargs: True)
        turn, created = service.submit(sid, agent_id=actor["agent_id"], operation_id=advancement_turn_id(row),
                                       todo_id=tid, _automatic=True)
    assert created and turn["status"] == "queued"
    original = capture.read_bytes(), store.messages(sid)
    turn_id = turn["turn_id"]

    def poll():
        getattr(runtime, "_steward_monitor_next_check", {}).clear()
        pump_managed_session_monitors(runtime)

    store.update_session(sid, continue_goal=False)
    poll()
    assert store.load_turn(sid, turn_id)["status"] == "queued"
    store.update_session(sid, continue_goal=True)
    if interrupted:
        store.append_event(sid, turn_id, kind="agent.phase", payload={"phase": "manager_context"})
        poll()
        assert store.load_turn(sid, turn_id)["status"] == "queued"
        assert (capture.read_bytes(), store.messages(sid)) == original
        return
    poll()
    done = runtime.wait_for_turn(session_id=sid, turn_id=turn_id, timeout_sec=30)
    assert done["response"]["native_loopx"]["result_kind"] == "validated_progress"
    assert done["loopx_request"] == turn["loopx_request"]
    assert store.messages(sid)[:len(original[1])] == original[1]
    assert sum(e["kind"] == "turn.started" for e in store.events_after(sid, turn_id, None)) == 1


def _expired_turn(steward, tmp_path, monkeypatch, provider, *, automatic=False):
    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    _, runtime, *_ = steward
    return _expire_writeback(runtime, monkeypatch, service, sid, actor, tid, capture, automatic=automatic)


def _expire_writeback(runtime, monkeypatch, service, sid, actor, tid, capture, *, automatic):
    native = commands.native_command
    guard = execution_preparation._hard_lease_execution_bound

    def short_lease(owner, argv, **kwargs):
        if argv[:2] in (["task-lease", "acquire"], ["task-lease", "transfer"]):
            assert "--ttl-seconds" not in argv
            argv = [*argv, "--ttl-seconds", "6"]
        return native(owner, argv, **kwargs)

    def expire_before_writeback(**kwargs):
        expires = lease_expires_at(kwargs["snapshot"]["leases"][0])
        remaining = (expires - datetime.now(timezone.utc)).total_seconds()
        assert remaining <= 6
        if remaining > 0:
            time.sleep(remaining + 0.05)
        return guard(**kwargs)

    # Keep the native generation, clock and CAS, including the real refusal at writeback.
    with monkeypatch.context() as patch:
        patch.setattr(commands, "native_command", short_lease)
        patch.setattr(execution_preparation, "_hard_lease_execution_bound", expire_before_writeback)
        operation = "lease-test"
        if automatic:
            from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id
            row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == tid)
            operation = advancement_turn_id(row)
        accepted, created = service.submit(
            sid, agent_id=actor["agent_id"], operation_id=operation, todo_id=tid, _automatic=automatic,
        )
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    failure = turn["response"]["native_loopx"]
    assert failure["error_code"] == "refresh_task_lease_unavailable"
    return service, turn, failure, capture


def _assert_original_settlement_due(service, req, facts, *, persisted=False):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation

    actor = req["actor"]
    runtime = service.controller
    args = ("quota", "should-run", "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"])
    session = service.store.load_session(actor["session_id"])
    _, managed = continuation.check_continuation(service, actor, (), session=session)
    scheduler = cli(runtime, *args, "--scheduler-observation", "--runtime-profile", "generic_cli")
    heartbeat = cli(runtime, *args, "--runtime-profile", "codex_app_heartbeat",
                    "--context-delivery", "off", "--turn-instance-id", "next-wake", "--todo-id", req["todo_id"])
    for decision in (managed, scheduler, heartbeat):
        assert decision["effective_action"] == "unsettled_host_turn_recovery"
        assert not decision.get("selected_todo") and not decision.get("execution_preparation")
        debt = decision["unsettled_host_turn_recovery"]
        assert debt["repair"] == "resume_prior_turn"
        assert debt["prior_turn_instance_id"] == req["turn_instance_id"]
        if decision is not scheduler:
            assert debt["resume_turn_instance_id"] == req["turn_instance_id"]
        assert debt["binding_id"] == facts["identity"]["todo_id"]
        assert debt["settlement_effect_id"] == facts["identity"]["effect_id"]
        missing = [] if persisted else ["durable_writeback_receipt"]
        assert debt["missing_receipts"] == [*missing, "quota_spend_receipt"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("legacy_acquire", [False, True])
def test_expired_validated_writeback_resumes_once_in_original_turn(steward, tmp_path, monkeypatch, provider, legacy_acquire):
    service, turn, failure, capture = _expired_turn(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    saved = capture.read_bytes()
    req = turn["loopx_request"]
    actor, sid = req["actor"], turn["session_id"]
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    facts = progress._settlement_facts(service, turn, failure, root)
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    _assert_original_settlement_due(service, req, facts)
    for group, key, invalid in (
        ("todo", "content_revision", "sha256:" + "a" * 64),
        ("todo", "claimed_by", "other"),
        ("todo", "completion_validation_required", True),
        ("lease", "lease_epoch", facts["lease"]["lease_epoch"] + 1),
        ("lease", "version", facts["lease"]["version"] + 1),
        ("lease", "idempotency_key", "another-run"),
        ("journal", "host_attempt_count", 2),
        ("journal", "result_kind", "validated_completion"),
        ("inspection", "recovery_decision", {"action": "continue", "reinvoke_host": True}),
    ):
        changed = deepcopy(facts)
        changed[group][key] = invalid
        assert not service.admit(req, progress_settlement=changed)["resume_progress"], (group, key)

    # Make the old full-fence lease using the same operation and generation.
    old = {**facts, "progress_source": facts["writeback_source"]}
    legacy = service.admit(req, progress_settlement=old)["lease_key"]
    # Another writer can race admission. Never adopt an unexpected retired generation.
    stale = {**deepcopy(facts), **service.admit(req, progress_settlement=facts)}
    stale["lease"]["version"] -= 1
    registry, _ = commands.native_goal_source(runtime, actor["goal_id"])
    with pytest.raises(ValueError, match="original task lease changed"):
        progress._resume(service, turn, stale, registry, root)

    store.update_session(sid, continue_goal=False)
    assert not progress.settle_idle_progress(service, actor)
    store.update_session(sid, continue_goal=True)
    assert not progress.recovered_progress(store, turn)
    # The command can stop after checkout of the recovery lease. Only the
    # attempt bound to this Turn and this unchanged source can be continued.
    from loopx.cli_commands import turn as native_turn
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise OSError("settlement interrupted")
        if legacy_acquire:
            # Run the real acquisition using the pre-upgrade key derivation.
            original = progress._settlement_facts

            def prior_generation(*args, **kwargs):
                current = original(*args, **kwargs)
                return {**current, "progress_source": current["writeback_source"]}

            patch.setattr(progress, "_settlement_facts", prior_generation)
        patch.setattr(native_turn, "handle_turn_command", interrupted)
        with pytest.raises(OSError, match="settlement interrupted"):
            progress.settle_idle_progress(service, actor)
    # A different outcome changes the full write fence, not the interrupted
    # task. Retrying must still use the original host result and debit once.
    goal = ("--goal-id", actor["goal_id"])
    before = cli(runtime, "goal-acceptance", "inspect", *goal)
    document = tmp_path / "independent.json"
    document.write_text(json.dumps({
        "outcome_id": "independent", "owner_agent_id": actor["agent_id"],
        "objective": "Validate a separate export",
        "requirements": [{"id": "export", "description": "Preserve the exported content"}],
        "source": {"ref": "fixture:export", "summary": "Check the independent export"},
    }))
    cli(runtime, "goal-acceptance", "refine", *goal, "--agent-id", actor["agent_id"],
        "--document", str(document), "--expected-provider-revision", before["provider_revision"],
        "--operation-id", "independent-export", "--execute")
    retry = progress._settlement_facts(service, turn, failure, root)
    assert retry["lease"]["version"] > facts["lease"]["version"]
    assert retry["writeback_source"] != facts["writeback_source"]
    assert (retry["lease"]["idempotency_key"] == legacy) is legacy_acquire
    if legacy_acquire:
        assert retry["acquisition_source"]["writeback_source"] == facts["writeback_source"]
        wrong = deepcopy(retry)
        wrong["acquisition_source"]["writeback_source"] = retry["writeback_source"]
        assert not service.admit(req, progress_settlement=wrong)["resume_progress"]
    previous = deepcopy(retry)
    previous.pop("acquisition_source", None)
    previous["lease"]["idempotency_key"] = legacy
    assert not service.admit(req, progress_settlement=previous)["resume_progress"]
    previous["writeback_source"] = facts["writeback_source"]
    assert service.admit(req, progress_settlement=previous)["lease_key"] == service.admit(
        req, progress_settlement=retry)["lease_key"]
    previous["lease"].update(status="active")
    previous["lease_active"] = True
    assert service.admit(req, progress_settlement=previous)["lease_key"] == legacy
    assert retry["progress_source"] == facts["progress_source"]
    changed = {**retry, "progress_source": "a" * 64}
    assert not service.admit(req, progress_settlement=changed)["resume_progress"]
    assert service.admit(req, progress_settlement=retry)["resume_progress"]
    retry["lease"]["idempotency_key"] = "another-operation"
    assert not service.admit(req, progress_settlement=retry)["resume_progress"]
    if provider == "sqlite":
        # Simulate losing publication after commit. The next tick must use the receipt.
        with monkeypatch.context() as patch:
            def unavailable(*args, **kwargs):
                raise OSError("publication interrupted")
            patch.setattr(store, "append_event", unavailable)
            with pytest.raises(OSError, match="publication interrupted"):
                progress.settle_idle_progress(service, actor)
        assert not progress.recovered_progress(store, turn)

    pump_managed_session_monitors(runtime)
    result = progress.recovered_progress(store, turn)
    assert result and result["status"] == "committed"
    assert result["resume_turn_key"] == failure["resume_turn_key"]
    replay = provider == "sqlite"
    assert result.get("replayed", False) is replay
    # Republishing an already paid result must not cause an early admission check.
    assert (f"session.{sid}" in runtime._steward_monitor_next_check) is replay
    assert result["effects"]["host_invoked"] is False
    assert result["effects"]["state_written"] is not replay
    assert result["effects"]["quota_spent"] is not replay
    messages = store.messages(sid)
    assert sum(row["message_id"] == "settled." + turn["turn_id"] for row in messages) == 1
    assert result["quota_slot_spend_count"] == 1
    assert not progress.settle_idle_progress(service, actor)
    original = store.previous_reply_turn(sid)
    assert original["response"]["native_loopx"] == failure
    events = store.events_after(sid, turn["turn_id"], None)
    assert sum(e["kind"] == "native_loopx.result" and e["payload"].get("status") == "committed"
               for e in events) == 1
    assert capture.read_bytes() == saved


def _check_recovered_view(store, runtime, turn, *, independent=False):
    """The original turn and receipt stay intact across owner, registered and replay reads."""
    import http.client
    import hashlib
    import threading
    from urllib.parse import urlencode
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    sid, tid = turn["session_id"], turn["turn_id"]
    actor = turn["loopx_request"]["actor"]
    saved = store.messages(sid)
    events = store.events_after(sid, tid, None)
    terminal, = [e for e in events if e["kind"] == "turn.completed"]
    session = "/api/chat/sessions/" + sid
    with ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler) as server:
        server.chat_store, server.registry_path, server.runtime_controller = store, runtime.registry_path, runtime
        server.verbose, server.selected_goal_id, server.runtime_root_override = False, actor["goal_id"], None
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def get(path, headers=None):
            conn = http.client.HTTPConnection(*server.server_address, timeout=10)
            try:
                conn.request("GET", path, headers=headers or {})
                res = conn.getresponse()
                assert res.status == 200
                raw = res.read().decode()
                if res.getheader("Content-Type", "").startswith("text/event-stream"):
                    return [json.loads(row[5:]) for row in raw.splitlines() if row.startswith("data:")]
                return json.loads(raw)
            finally:
                conn.close()

        try:
            plain = get(session)
            registered = get("/api/chat/sessions?" + urlencode({
                "goal_id": actor["goal_id"], "managed_agent_id": actor["agent_id"], "session_id": sid,
            }), {"X-LoopX-Managed-History": json.dumps(actor.get("goal_instance_id"))})
            assert plain["messages"] == registered["history"]["messages"]
            assert [row["message_id"] for row in plain["messages"]] == [row["message_id"] for row in saved]
            old, *later = [row for row in plain["messages"] if row.get("turn_id") == tid and row["role"] == "agent"]
            assert old["message_id"] == f"managed.{tid}.completed" and old["progress_recovered"] is True
            assert "补写" in old["text"] and "失败" not in old["text"]
            answer = "Verified the original readiness signal."
            if independent:
                assert later == []
                assert old["progress_summary"] == answer and old["text"].startswith(answer + "\n\n")
                assert "next_action" not in old["text"] and "second readiness" not in old["text"]
            else:
                summary, = later
                assert summary["message_id"] == "settled." + tid and "progress_recovered" not in summary
                assert summary["text"] == answer and "progress_summary" not in old
            assert sum(row["text"].count(answer) for row in [old, *later]) == 1
            # A page cutoff can split the two answers. The original row must
            # qualify independently, including when no settlement message was appended.
            page = get(session + "?message_limit=2&turn_id=" + tid)
            assert page["messages"][-1] == old
            first = get(session + "?message_limit=1&turn_id=" + tid)
            cursor = first["message_page"]["next_cursor"]
            second = get(session + "?message_limit=1&turn_id=" + tid + "&message_cursor=" + cursor)
            assert second["messages"] == [old]
            tail = get(session + "?message_limit=1&message_order=tail&turn_id=" + tid)
            assert tail["messages"] == [old if independent else summary]
            full = get(session + "?message_limit=200")
            count = len(full["messages"])
            digest = full["message_page"]["visible_page_sha256"]
            suffix = get(session + f"?message_limit=200&known_history={count}:{digest}")
            assert suffix["messages"] == []
            stale = json.dumps([sid, 0, saved], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            proof = hashlib.sha256(stale.encode()).hexdigest()
            assert get(session + f"?message_limit=200&known_history={count}:{proof}")["status"] == "restart"
            replay, = get(session + "/turns/" + tid + "/events?after=2147483647&recover=terminal")
            assert replay["event_id"] == terminal["event_id"] and replay["replay_after"] == "2147483647"
            assert replay["payload"]["response"] == {**turn["response"], "message": old["text"]}
        finally:
            server.shutdown()
            thread.join()
    assert store.messages(sid) == saved and store.events_after(sid, tid, None) == events
    assert store.load_turn(sid, tid)["response"] == turn["response"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("interrupt,checkpoint", [(False, False), (True, True), (True, False)])
def test_expired_automatic_repair_keeps_original_effects(steward, tmp_path, monkeypatch, provider, interrupt, checkpoint):
    store, runtime, *_ = steward
    managed = _managed_progress(steward, tmp_path, monkeypatch, provider, kind="repair_required", checkpoint=checkpoint)
    service, turn, failure, capture = _expire_writeback(runtime, monkeypatch, *managed, automatic=True)
    req, sid = turn["loopx_request"], turn["session_id"]
    actor, saved = req["actor"], capture.read_bytes()
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    facts = progress._settlement_facts(service, turn, failure, root)
    effect = SettlementIdentity(actor["goal_id"], actor["agent_id"], req["todo_id"], req["turn_instance_id"]).effect_id
    assert facts["journal"]["host_result_kind"] == "repair_required"
    if not interrupt:
        _assert_original_settlement_due(service, req, facts)
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    for group, field, invalid in (
        ("prior", "_automatic_continuation", False), ("failure", "journal_observation", {}),
        ("writeback_attempt", "effect_ref", "unrelated"), ("observed_effects", "recorded", True),
        ("inspection", "recovery_decision", {"action": "continue", "reinvoke_host": True}),
        ("lease", "idempotency_key", "different"), ("todo", "content_revision", "sha256:" + "1" * 64),
        ("lease", "lease_epoch", facts["lease"]["lease_epoch"] + 1), ("lease", "owner", "another"),
        ("lease", "expires_at", "2099-01-01T00:00:00Z"), ("todo", "claimed_by", "other"),
        ("journal", "host_attempt_count", 2), ("journal", "result_kind", "validated_completion"),
    ):
        changed = deepcopy(facts)
        changed[group][field] = invalid
        assert not service.admit(req, progress_settlement=changed)["resume_progress"], (group, field)
    with monkeypatch.context() as patch:
        read = probes.read_original_settlement
        patch.setattr(probes, "read_original_settlement",
                      lambda **kw: replace(read(**kw), writeback_event={"effect_ref": "partial"}))
        assert not progress.settle_idle_progress(service, actor)
    assert progress._settlement_facts(service, turn, failure, root)["lease"] == facts["lease"]
    if interrupt:
        _interrupt_scheduler(service, actor, monkeypatch)
        retry = progress._settlement_facts(service, turn, failure, root)
        assert retry["inspection"]["recovery_decision"]["resume_from"] == "scheduler_apply"
        assert retry["settled"] is checkpoint
    pump_managed_session_monitors(runtime)
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    snapshot = index.read_bytes()
    assert not progress.settle_idle_progress(service, actor)
    assert index.read_bytes() == snapshot and capture.read_bytes() == saved
    work, spend = [row for row in map(json.loads, snapshot.splitlines())
                   if (row.get("settlement_identity") or {}).get("effect_id") == effect]
    assert work["classification"] == "implementation" and spend["effect_ref"] == effect + "#quota_spend"
    todo = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == req["todo_id"])
    assert todo["status"] == "open" and todo["claimed_by"] == actor["agent_id"]
    assert store.previous_reply_turn(sid)["response"]["native_loopx"] == failure
    committed = [e["payload"] for e in store.events_after(sid, turn["turn_id"], None)
                 if e["kind"] == "native_loopx.result" and e["payload"].get("status") == "committed"]
    if interrupt and not checkpoint:
        # A paid repair cannot fill in a missing semantic checkpoint on restart.
        assert not committed and work["vision_checkpoint"]["satisfied"] is False
        return
    result, = committed
    assert result["resume_turn_key"] == failure["resume_turn_key"]
    assert result["result_kind"] == result["receipt"]["result_kind"] == "repair_required"
    assert result["receipt"]["settlement_effect_id"] == effect
    assert result["effects"]["host_invoked"] is False and result["quota_slot_spend_count"] == 1


def _interrupt_scheduler(service, actor, monkeypatch):
    from loopx.control_plane.scheduler import scheduler_hint
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    def stale(context):
        raise StaleCanonicalQuotaSourceError("legacy scheduler snapshot invalidated")

    with monkeypatch.context() as patch:
        patch.setattr(scheduler_hint, "turn_execution_phase", stale)
        with pytest.raises(ValueError, match="no confirmed receipt"):
            progress.settle_idle_progress(service, actor)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("kind", ["validated_progress", "repair_required"])
def test_prepared_writeback_lock_timeout_uses_released_generation_once(steward, tmp_path, monkeypatch, provider, kind):
    from contextlib import contextmanager

    service, sid, actor, tid, capture = _managed_progress(
        steward, tmp_path, monkeypatch, provider, kind=kind, checkpoint=kind == "repair_required" and provider == "sqlite",
    )
    store, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    acquire = execution_preparation.exclusive_mutation_file_lock

    wait_budget = execution_preparation.CANONICAL_AUTHORITY_WRITE_TIMEOUT_SECONDS
    assert wait_budget > 0
    timeouts = []

    @contextmanager
    def contention(path, **kwargs):
        if kwargs.get("operation") == "refresh-state-execution":
            # Legacy spending takes maintenance before the run index. The
            # first writeback must still yield immediately to that writer.
            assert path == execution_preparation.shadow_maintenance_lock_target(root, actor["goal_id"])
            timeouts.append(kwargs.get("timeout_seconds"))
            if kwargs.get("timeout_seconds") == wait_budget:
                # The unlocked wait succeeds, but the writer wins again
                # when the original settlement retries admission.
                with acquire(path, **kwargs) as locked:
                    yield locked
                return
            assert kwargs["timeout_seconds"] == 0
            with acquire(path, operation="competing-writer"), acquire(path, **kwargs):
                pytest.fail("the conflicting writer entered")
        else:
            with acquire(path, **kwargs) as locked:
                yield locked

    with monkeypatch.context() as patch:
        patch.setattr(execution_preparation, "exclusive_mutation_file_lock", contention)
        from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id

        todo = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == tid)
        operation = advancement_turn_id(todo) if kind == "repair_required" else "contended"
        accepted, created = service.submit(
            sid, agent_id=actor["agent_id"], operation_id=operation, todo_id=tid, _automatic=kind == "repair_required",
        )
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    failed, req = turn["response"]["native_loopx"], turn["loopx_request"]
    actor = req["actor"]
    assert timeouts == [0, wait_budget, 0]
    assert failed["error_code"] == "lock_acquire_timeout"
    assert failed["journal_observation"]["recovery_decision"]["resume_from"] == "durable_writeback"
    saved = capture.read_bytes()
    facts = progress._settlement_facts(service, turn, failed, root)
    assert facts["lease"]["status"] == "released" and not facts["lease_active"]
    _assert_original_settlement_due(service, req, facts)
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    # Transport may fail before the acknowledgement. The original prepared
    # write and the current absence proof, never the error text, authorize repair.
    if kind == "validated_progress":
        for code in ("request_too_large", None):
            lost = deepcopy(turn)
            payload = lost["response"]["native_loopx"]
            payload.pop("error_code")
            if code:
                payload["error_code"] = code
            payload["error"] = "reply unavailable"
            assert progress._failure(lost) == payload
            evidence = progress._settlement_facts(service, lost, payload, root)
            assert service.admit(req, progress_settlement=evidence)["resume_progress"]
            evidence["observed_effects"]["recorded"] = True
            assert not service.admit(req, progress_settlement=evidence)["resume_progress"]
    for group, field, invalid in (
        ("failure", "error_code", "runtime_error"), ("failure", "status", "failed"),
        ("writeback_attempt", "status", "aborted"), ("writeback_attempt", "effect_ref", "another"),
        ("observed_effects", "writeback", "writeback_rejected"), ("observed_effects", "recorded", True),
        ("observed_effects", "spend", None), ("lease", "idempotency_key", "another"),
        ("lease", "status", "active"), ("lease", "released_at", facts["lease"]["expires_at"]),
        ("prior", "created_at", "invalid"), ("admitted", "content_revision", "another"),
        ("lease", "owner", "other"), ("lease", "lease_epoch", facts["lease"]["lease_epoch"] + 1),
        ("todo", "claimed_by", "other"), ("journal", "host_attempt_count", 2),
    ):
        altered = deepcopy(facts)
        altered[group][field] = invalid
        assert not service.admit(req, progress_settlement=altered)["resume_progress"], (group, field)
    for scope in ("failure", "inspection"):
        altered = deepcopy(facts)
        observation = altered["failure"]["journal_observation"] if scope == "failure" else altered["inspection"]
        observation["recorded_effects"]["state_written"] = True
        assert not service.admit(req, progress_settlement=altered)["resume_progress"]
    key = failed["resume_turn_key"]
    # A partial receipt is not absence, even when the writeback run is missing.
    with monkeypatch.context() as patch:
        original = probes.read_original_settlement
        patch.setattr(probes, "read_original_settlement",
                      lambda **kw: replace(original(**kw), writeback_event={"effect_ref": "partial"}))
        assert not progress.settle_idle_progress(service, actor)
    assert progress._settlement_facts(service, turn, failed, root)["lease"] == facts["lease"]
    from loopx.capabilities.native_chat.turn_feedback import project_native_turn_feedback

    raw = store.messages(sid)
    assert project_native_turn_feedback(raw, sid, store.load_turn, store=store, controller=runtime) == raw
    if kind == "repair_required":
        for invalid in ({"pending_writeback": False}, {"prior": {**facts["prior"], "_automatic_continuation": False}}):
            assert not service.admit(req, progress_settlement={**facts, **invalid})["resume_progress"]
        store.update_session(sid, continue_goal=False)
        assert not progress.settle_idle_progress(service, actor)
        store.update_session(sid, continue_goal=True)
        if provider == "sqlite":
            _interrupt_scheduler(service, actor, monkeypatch)
    pump_managed_session_monitors(runtime)
    if kind == "validated_progress":
        result = progress.recovered_progress(store, turn)
    else:
        assert progress.recovered_progress(store, turn) is None
        result, = [e["payload"] for e in store.events_after(sid, turn["turn_id"], None)
                   if e["kind"] == "native_loopx.result" and e["payload"].get("status") == "committed"]
        assert result["receipt"]["result_kind"] == kind
        assert next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == tid)["status"] == "open"
    assert result and result["resume_turn_key"] == key and result["status"] == "committed"
    assert result["effects"]["host_invoked"] is False and result["quota_slot_spend_count"] == 1
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    assert [row["effect_ref"] for line in index.read_text().splitlines()
            if (row := json.loads(line))["classification"] == "quota_slot_spent"] == [
                facts["identity"]["effect_id"] + "#quota_spend",
            ]
    assert not progress.settle_idle_progress(service, actor)
    assert store.previous_reply_turn(sid)["response"]["native_loopx"] == failed
    assert result["result_kind"] == kind
    assert capture.read_bytes() == saved
    if kind == "validated_progress":
        _check_recovered_view(store, runtime, turn)
    else:
        from test_managed_displaced_progress import _expect_fresh_task

        assert progress.recovered_progress(store, turn, controller=runtime) is None
        _expect_fresh_task(actor, turn, tid, runtime, capture, monkeypatch)


def _independent_progress(service, runtime, sid, actor, other, monkeypatch):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id

    launch = CodexAppServerAdapter.start_native_task_turn

    def advance(*args, **kwargs):
        answer = launch(*args, **kwargs)
        return {**answer, "message": json.dumps({**json.loads(answer["message"]), "result_kind": "validated_progress"})}

    row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == other)
    with monkeypatch.context() as patch:
        patch.setattr(CodexAppServerAdapter, "start_native_task_turn", advance)
        sibling, created = service.submit(sid, agent_id=actor["agent_id"], todo_id=other,
            operation_id=advancement_turn_id(row), _automatic=True)
        assert created
        later = runtime.wait_for_turn(session_id=sid, turn_id=sibling["turn_id"], timeout_sec=45)
    assert later["response"]["native_loopx"]["result_kind"] == "validated_progress"
    return later


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("kind,persisted,displaced", [
    ("validated_progress", False, False), ("validated_progress", True, False),
    ("validated_completion", None, False), ("validated_completion", None, True),
    ("validated_completion", False, False), ("validated_completion", True, False),
])
def test_managed_run_lost_refresh_ack_finishes_original_turn(
    steward, tmp_path, monkeypatch, provider, kind, persisted, displaced,
):
    from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id
    from loopx.cli_commands import turn_run_once

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, kind=kind)
    store, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    todo = next(row for row in commands.native_agent_todos(runtime, actor) if row["todo_id"] == tid)
    append = turn_run_once.append_turn_settlement_event

    choices = None
    operation = advancement_turn_id(todo)
    if persisted is None:
        from loopx.capabilities.native_chat.managed_retry import choice_operation
        from test_managed_displaced_progress import _active, _add_sibling, _select_task

        sibling = _add_sibling(runtime, actor)
        choices = _active(service, actor)
        assert set(choices) == {tid, sibling}
        calls = _select_task(monkeypatch, tid)
        operation = choice_operation(choices)

    def interrupt(*args, **kwargs):
        if persisted is None and kwargs["event_kind"] == "todo_complete":
            from loopx.file_lock import LockAcquireTimeoutError

            append(*args, **kwargs)
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="test")
        if kwargs["event_kind"] == "refresh_state":
            if persisted:
                append(*args, **kwargs)
            raise OSError("receipt unavailable")
        return append(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(turn_run_once, "append_turn_settlement_event", interrupt)
        accepted, created = service.submit(
            sid, agent_id=actor["agent_id"], operation_id=operation, todo_id=None if choices else tid,
            _automatic=True, _advancement_choices=choices,
        )
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    failed, req = turn["response"]["native_loopx"], turn["loopx_request"]
    saved = capture.read_bytes()
    facts = progress._settlement_facts(service, turn, failed, root)
    if kind == "validated_progress":
        _assert_original_settlement_due(service, req, facts, persisted=persisted)
    assert not facts["pending_writeback"]
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    assert facts["observed_effects"]["refresh"] is bool(persisted)
    if kind == "validated_completion":
        assert facts["todo"]["status"] == "done"
        for change in ({"completion_turn_key": "other"}, {"status": "open"}, {"claimed_by": "other"}):
            invalid = {**facts, "todo": {**facts["todo"], **change}}
            assert not service.admit(req, progress_settlement=invalid)["resume_progress"]
        event = facts["observed_effects"]["completion"]
        for other in (None, {**event, "todo_id": "other"}, {**event, "details": {}}, {**event, "status": "unknown"}):
            invalid = {**facts, "observed_effects": {**facts["observed_effects"], "completion": other}}
            assert not service.admit(req, progress_settlement=invalid)["resume_progress"]
        monkeypatch.setattr(turn_run_once, "write_turn_validated_completion",
                            lambda **kw: pytest.fail("repeated Todo completion"))
    for change in ({"refresh": not persisted}, {"pending_spend": not persisted},
                   {"run": None if persisted is not None else {"settlement_identity": facts["identity"]}},
                   {"run": {"settlement_identity": {**facts["identity"], "todo_id": "another"}}},
                   {"recorded": True}, {"phase": "settled"}, {"spend": None}):
        invalid = {**facts, "observed_effects": {**facts["observed_effects"], **change}}
        assert not service.admit(req, progress_settlement=invalid)["resume_progress"]

    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"

    def original_rows():
        return [row for row in map(json.loads, index.read_text().splitlines())
                if row.get("turn_instance_id") == req["turn_instance_id"]]

    original = original_rows() if index.exists() else []
    assert len(original) == int(persisted is not None)
    if displaced:
        latest = _independent_progress(service, runtime, sid, actor, sibling, monkeypatch)
        evidence = progress._settlement_facts(service, turn, failed, root, later=[latest])
        assert service.admit(req, progress_settlement=evidence)["resume_progress"]
        evidence["later"][0]["same_actor"] = False
        assert not service.admit(req, progress_settlement=evidence)["resume_progress"]
        saved = capture.read_bytes()
        messages = store.messages(sid)
    refreshes = []

    def observe(*args, **kwargs):
        if kwargs["event_kind"] == "refresh_state":
            refreshes.append(kwargs["settlement_identity"].effect_id)
        return append(*args, **kwargs)

    monkeypatch.setattr(turn_run_once, "append_turn_settlement_event", observe)
    if displaced:
        def unavailable(*args, **kwargs):
            raise OSError("lost publication")

        with monkeypatch.context() as patch:
            patch.setattr(progress, "append_native_result", unavailable)
            with pytest.raises(OSError, match="lost publication"):
                progress.settle_displaced_progress(service, req["actor"], {sibling: choices[sibling]}, [latest, turn])
        assert not progress.recovered_progress(store, turn)
        assert len(original_rows()) == 2
    pump_managed_session_monitors(runtime)
    if displaced:
        assert store.messages(sid) == messages
    result = progress.recovered_progress(store, turn)
    assert result and result["status"] == "committed" and result["resume_turn_key"] == failed["resume_turn_key"]
    assert result["effects"]["host_invoked"] is False and result["quota_slot_spend_count"] == 1
    assert not progress.settle_idle_progress(service, req["actor"])
    assert refreshes == ([] if persisted else [facts["identity"]["effect_id"]])
    write, spend = original_rows()
    assert result["result_kind"] == kind
    assert (not original or write == original[0]) and spend["effect_ref"] == facts["identity"]["effect_id"] + "#quota_spend"
    assert capture.read_bytes() == saved
    if choices:
        assert len(calls) == (3 if displaced else 2)
    _check_recovered_view(store, runtime, turn, independent=displaced)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_prepared_spend_lock_timeout_resumes_original_effect_once(steward, tmp_path, monkeypatch, provider):
    from loopx.file_lock import LockAcquireTimeoutError, exclusive_mutation_file_lock, lock_holder_liveness

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    commit = spend_commit.effect_runtime_result

    def locked(method, request, **kwargs):
        if method == "quota.spend.commit" and request.get("execute") is True:
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="test")
        return commit(method, request, **kwargs)

    # Losing the event acknowledgement must not hide the original debit failure.
    append = store.append_event
    published = []

    def lose_ack(*args, **kwargs):
        if kwargs.get("kind") != "native_loopx.result":
            return append(*args, **kwargs)
        published.append(kwargs["payload"])
        append(*args, **kwargs)
        raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)

    with monkeypatch.context() as patch:
        patch.setattr(store, "append_event", lose_ack)
        patch.setattr(spend_commit, "effect_runtime_result", locked)
        submitted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id="spend-lock", todo_id=tid)
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=submitted["turn_id"], timeout_sec=45)
    failed, req = turn["response"]["native_loopx"], turn["loopx_request"]
    assert failed["error_code"] == "lock_acquire_timeout"
    assert published == [failed]
    saved = capture.read_bytes()
    facts = progress._settlement_facts(service, turn, failed, root)
    assert facts["writeback_confirmed"] and not facts["spend_run"]
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    for group, field, invalid in (
        ("failure", "error_code", "runtime_error"), ("failure", "status", "failed"),
        ("attempt", "effect_ref", "foreign#quota_spend"), ("attempt", "status", "aborted"),
        ("spend_run", "agent_id", "another"), ("identity", "effect_id", "foreign"),
    ):
        altered = deepcopy(facts)
        altered[group][field] = invalid
        assert not service.admit(req, progress_settlement=altered)["resume_progress"], (group, field)
    for altered in ({"writeback_confirmed": False}, {"pending_spend": False}, {"later": []}):
        assert not service.admit(req, progress_settlement={**facts, **altered})["resume_progress"]
    path = store.turn_execution_lock_path(sid, turn["turn_id"])
    original = lock_holder_liveness(path)
    assert original[1]["operation"] == "execute_chat_turn"
    with exclusive_mutation_file_lock(path, timeout_seconds=0):
        assert progress.settle_idle_progress(service, req["actor"])  # reserve this check without dispatch
        assert not progress.recovered_progress(store, turn, controller=runtime)
        assert not progress._settlement_facts(service, turn, failed, root)["spend_run"]
    assert progress.settle_idle_progress(service, req["actor"])
    assert not progress.settle_idle_progress(service, req["actor"])
    assert progress.recovered_progress(store, turn, controller=runtime)
    assert lock_holder_liveness(path) == original
    journal = progress.load_turn_journal(progress.turn_journal_path(
        root, goal_id=actor["goal_id"], turn_key=failed["resume_turn_key"]))
    assert journal["status"] == "committed" and journal["host_attempt_count"] == 1
    assert saved == capture.read_bytes()
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    assert [row["effect_ref"] for row in rows if row["classification"] == "quota_slot_spent"] == [
        facts["identity"]["effect_id"] + "#quota_spend"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_progress_rechecks_current_todo_under_the_writeback_lock(steward, tmp_path, monkeypatch, provider):
    service, original, failure, capture = _expired_turn(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    saved = capture.read_bytes()
    req = original["loopx_request"]
    actor = req["actor"]
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    resume = progress._resume

    def edit_then_resume(service, turn, facts, registry, root):
        # Admission and acquisition are both valid. The Todo itself has changed.
        cli(runtime, "todo", "update", "--goal-id", actor["goal_id"], "--todo-id", facts["identity"]["todo_id"],
            "--agent-id", actor["agent_id"], "--update-operation-id", "revise-before-refresh",
            "--text", "Validate the replacement source instead.")
        return resume(service, turn, facts, registry, root)

    with monkeypatch.context() as patch:
        patch.setattr(progress, "_resume", edit_then_resume)
        with pytest.raises(ValueError, match="no confirmed receipt"):
            progress.settle_idle_progress(service, actor)
    assert not progress.settle_idle_progress(service, actor)
    assert not progress.recovered_progress(store, original)
    observed = progress._settlement_facts(service, original, failure, root)
    assert observed["todo"]["content_revision"] != observed["admitted"]["content_revision"]
    inspection = observed["inspection"]
    assert inspection["journal_status"] == "in_progress"
    assert not inspection["recorded_effects"]["quota_spent"]
    assert capture.read_bytes() == saved


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("loss", ["reply", "reply-and-probe", "unconfirmed", "implicit", "displaced", "portfolio", "interval"])
def test_lost_spend_response_uses_original_quota_run(steward, tmp_path, monkeypatch, provider, loss):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation

    displaced = loss in {"displaced", "portfolio", "interval"}
    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=displaced)
    store, runtime, *_ = steward
    registry, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    attempts = []
    commit, probe = spend_commit.effect_runtime_result, probes.read_original_settlement
    verifications = []

    def lose_response(method, request, **kwargs):
        if method != "quota.spend.commit" or request.get("execute") is not True:
            return commit(method, request, **kwargs)
        if request.get("operation") == "verify_committed":
            verifications.append(method)
            if loss in {"reply-and-probe", "implicit"} or displaced:
                raise OSError("readback temporarily unavailable")
            return commit(method, request, **kwargs)
        attempts.append(method)
        if loss != "unconfirmed":
            commit(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=10)

    def charges():
        return [row for line in index.read_text().splitlines()
                if (row := json.loads(line))["classification"] == "quota_slot_spent"]

    # The first release can lose the same writer fence as settlement. The
    # committed result must free its own slot before another dispatch.
    lost_release = loss in {"reply-and-probe", "interval"}
    native = commands.native_command

    def busy_release(controller, argv, **kwargs):
        if lost_release and argv[:2] == ["task-lease", "release"]:
            raise OSError("writer unavailable")
        return native(controller, argv, **kwargs)

    def held():
        return native(runtime, ["task-lease", "inspect", "--goal-id", actor["goal_id"], "--todo-id", tid])["active"]

    monkeypatch.setattr(commands, "native_command", busy_release)
    monkeypatch.setattr(spend_commit, "effect_runtime_result", lose_response)
    operation = "lost-response"
    choices = sibling = None
    if loss in {"portfolio", "interval"}:
        from loopx.capabilities.native_chat.managed_retry import choice_operation
        from test_managed_displaced_progress import _active, _add_sibling, _select_task

        sibling = _add_sibling(runtime, actor)
        choices = _active(service, actor)
        assert set(choices) == {tid, sibling}
        _select_task(monkeypatch, tid)
        operation = choice_operation(choices)
        if loss == "interval":
            cli(runtime, "automation-cadence", "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"],
                "--min-interval-minutes", "720", "--expected-revision", "0", "--owner-reference", "owner", "--execute")
    elif displaced or lost_release:
        row = next(item for item in commands.native_agent_todos(runtime, actor) if item["todo_id"] == tid)
        operation = continuation.advancement_turn_id(row)
    accepted, created = service.submit(
        sid, agent_id=actor["agent_id"], operation_id=operation, todo_id=None if loss == "implicit" or choices else tid,
        _automatic=displaced or lost_release, _advancement_choices=choices,
    )
    assert created
    turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    monkeypatch.setattr(commands, "native_command", native)
    if lost_release:
        assert held()
    original = turn["response"]["native_loopx"]
    assert attempts == verifications == ["quota.spend.commit"]
    saved = capture.read_bytes()
    req = turn["loopx_request"]
    actor = req["actor"]
    key = original["resume_turn_key"]
    path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=key)
    if displaced:
        from test_managed_displaced_progress import _add_sibling

        monkeypatch.setattr(spend_commit, "effect_runtime_result", commit)
        if choices:
            assert original["agent_selection"]["todo_id"] == tid
            assert original["effects"]["host_invoked"] is True
            assert original["effects"]["state_written"] is (True if loss == "interval" else None)
        if loss == "interval":
            before = index.read_bytes()
            _repair_failed_turn(registry, root, req, original)
            recovered = progress.recovered_progress(store, turn, controller=runtime)
            assert recovered and recovered["replayed"] and not any(recovered["effects"].values())
            assert progress.settle_idle_progress(service, actor)
            assert not held()
            assert continuation.advance_idle_session(service, actor) is None
            assert len(charges()) == 1 and index.read_bytes() == before and saved == capture.read_bytes()
            return
        other, _ = service.submit(
            sid, agent_id=actor["agent_id"], operation_id="independent", todo_id=sibling or _add_sibling(runtime, actor),
        )
        latest = runtime.wait_for_turn(session_id=sid, turn_id=other["turn_id"], timeout_sec=45)
        before = capture.read_bytes(), index.read_bytes()
        assert not progress.recovered_progress(store, turn, controller=runtime)
        _repair_failed_turn(registry, root, req, original)
        recovered = progress.recovered_progress(store, turn, controller=runtime)
        assert recovered and recovered["replayed"] and not any(recovered["effects"].values())
        from loopx.control_plane.turn_driver.loop_controller import ValidatedTurnReceipt

        if loss == "displaced":
            row = {"local_private_state_mutated": True, "external_writes_performed": False}
            hook = {"schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
                    "phase": "turn_start", "results": [row]}
            marked = {**original, "effects": {**original["effects"], "state_written": True}}
            def checked(dispatch):
                return ValidatedTurnReceipt.from_execution(recovered, interrupted={
                    **marked, "turn_start_capability_hook_dispatch": dispatch,
                })
            assert checked(hook).status == "committed"
            for invalid in (None, {**hook, "uncertain_local_effects": True},
                            {**hook, "results": [{**row, "local_private_state_mutated": False}]},
                            {**hook, "results": [{**row, "external_writes_performed": True}]},
                            {**hook, "results": [{"local_private_state_mutated": True}]}):
                with pytest.raises(ValueError):
                    checked(invalid)
        if choices:
            for rejected in (
                {"agent_selection": {"host_invoked": True, "todo_id": sibling}},
                {"agent_selection": {"host_invoked": False, "todo_id": tid}},
                {"effects": {**original["effects"], "quota_spent": True}},
            ):
                with pytest.raises(ValueError):
                    ValidatedTurnReceipt.from_execution(recovered, interrupted={**original, **rejected})
        assert store.previous_reply_turn(sid)["turn_id"] == latest["turn_id"]
        assert continuation._next_advancement(
            store, actor, base=operation, todo_ids=set(choices or [tid]), controller=runtime, choices=choices,
            decision_for=lambda task, token: continuation._bound_continuation_decision(
                runtime, actor=actor, session=store.load_session(sid), todo_id=task,
                turn_instance_id=token, allowed_reply_routes=(),
            ),
        ) == operation + ".progress.1"
        assert before == (capture.read_bytes(), index.read_bytes())
        return
    if loss == "reply":
        assert original["ok"] and original["status"] == "committed"
        assert not progress.settle_idle_progress(service, actor)
        result = original
    else:
        assert original["ok"] is False
        assert original["journal_observation"]["recovery_decision"]["resume_from"] == "quota_spend"
        ref = progress.load_turn_journal(path)["effect_attempts"]["quota_spend"]["effect_ref"]
        if loss == "unconfirmed":
            assert not progress.settle_idle_progress(service, actor)
            assert not progress.recovered_progress(store, turn)
            assert progress.load_turn_journal(path)["status"] == "in_progress"
            assert attempts == ["quota.spend.commit"] and not charges() and saved == capture.read_bytes()
            return
        assert [row["effect_ref"] for row in charges()] == [ref]
        facts = progress._settlement_facts(service, turn, original, root)
        assert service.admit(req, progress_settlement=facts)["resume_progress"]
        assert "lease" not in facts
        for group, key_name, invalid in (
            ("spend_run", "effect_ref", "foreign-effect"),
            ("spend_run", "agent_id", "someone-else"),
            ("attempt", "status", "aborted"),
            ("attempt", "effect_ref", "foreign-effect"),
            ("failure", "journal_observation", {}),
            ("inspection", "recorded_effects", {"host_invoked": True, "state_written": False}),
            ("identity", "turn_instance_id", "another-turn"),
        ):
            changed = deepcopy(facts)
            changed[group][key_name] = invalid
            assert not service.admit(req, progress_settlement=changed)["resume_progress"], (group, key_name)
        store.update_session(sid, continue_goal=False)
        assert not progress.settle_idle_progress(service, actor)
        store.update_session(sid, continue_goal=True)
        # The run disappears between eligibility and resume. An ordinary
        # resume could reissue an absent effect. Chat has no such authority.
        with monkeypatch.context() as patch:
            patch.setattr(probes, "read_original_settlement",
                          lambda **kw: replace(probe(**kw), spend_run=None, spend_event=None))
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress._resume(service, turn, facts, registry, root)
        assert progress.load_turn_journal(path)["status"] == "in_progress"
        # An index match must not bless a debit whose committed artifacts are
        # missing or no longer agree with the transaction. The account owner
        # must check again under the original Turn, even after admission.
        debit = Path(charges()[0]["json_path"])
        payload = debit.read_bytes()
        debit.unlink()
        try:
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress._resume(service, turn, facts, registry, root)
            assert not debit.exists()
        finally:
            debit.write_bytes(payload)
        assert progress.load_turn_journal(path)["status"] == "in_progress"
        # A valid debit alone does not prove delivery. Remove only this
        # Turn's writeback between initial admission and the locked recheck.
        prior = probe(
            runtime_root=root, registry_path=registry, goal_ref=progress.load_turn_journal(path)["plan"].get("goal_ref"),
            settlement_identity=SettlementIdentity(actor["goal_id"], actor["agent_id"], tid, req["turn_instance_id"]),
        )
        assert prior.delivery.failure is None
        for artifact, record in (
            (index, prior.writeback_run),
            (index.parent.parent / "rollout-event-log.jsonl", prior.writeback_event),
        ):
            snapshot = artifact.read_bytes()
            lines = snapshot.splitlines(keepends=True)
            kept = [line for line in lines if json.loads(line) != record]
            assert len(kept) == len(lines) - 1
            artifact.write_bytes(b"".join(kept))
            try:
                missing = progress._settlement_facts(service, turn, original, root)
                assert not service.admit(req, progress_settlement=missing)["resume_progress"]
                with pytest.raises(ValueError, match="no confirmed receipt"):
                    progress._resume(service, turn, facts, registry, root)
                assert progress.load_turn_journal(path)["status"] == "in_progress"
                assert not progress.recovered_progress(store, turn)
            finally:
                artifact.write_bytes(snapshot)
        if lost_release:
            with monkeypatch.context() as busy:
                busy.setattr(commands, "native_command", busy_release)
                assert progress.settle_idle_progress(service, actor)
            assert held()
            # A same-owner lease alone is not permission to displace a live
            # executor or a later generation.
            from loopx.control_plane.turn_driver.lane_fence import agent_lane_lock

            with agent_lane_lock(runtime_root=root, goal_id=actor["goal_id"], agent_id=actor["agent_id"]) as (_, lane):
                assert lane
                assert not progress.release_settled_holds(service, actor, {tid})
                assert held()
            observed = native(runtime, ["task-lease", "inspect", "--goal-id", actor["goal_id"], "--todo-id", tid])
            for field in ("version", "lease_epoch"):
                successor = {**observed["lease"], field: observed["lease"][field] + 1}
                with pytest.raises(ValueError, match="generation"):
                    progress._committed_progress(runtime, turn, original, held=successor)
            # A fresh scheduler pass must do this without a new execution or a debit.
            with monkeypatch.context() as guard:
                guard.setattr(service, "submit", lambda *a, **kw: (None, False))
                continuation.advance_idle_session(service, actor)
            assert not held()
        else:
            assert progress.settle_idle_progress(service, actor)
        result = progress.recovered_progress(store, turn)
        assert result and result["replayed"] and not any(result["effects"].values())
        assert not progress.settle_idle_progress(service, actor)
        assert sum(m["message_id"] == "settled." + turn["turn_id"] for m in store.messages(sid)) == 1
        assert store.previous_reply_turn(sid)["response"]["native_loopx"] == original
    assert result["resume_turn_key"] == key
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    journal = progress.load_turn_journal(path)
    assert journal["host_attempt_count"] == 1 and journal["status"] == "committed"
    assert [row["effect_ref"] for row in charges()] == [result["receipt"]["settlement_effect_id"] + "#quota_spend"]
    assert attempts == verifications == ["quota.spend.commit"] and saved == capture.read_bytes()


def _repair_failed_turn(registry, root, req, result, *, resolver=None):
    from loopx.cli_commands.turn import handle_turn_command
    from loopx.cli_runtime import _build_selected_parser

    actor = req["actor"]
    args = _build_selected_parser("turn").parse_args([
        "turn", "run-once", "--host", "generic-cli", "--execute",
        *(["--retry-failed-turn"] if result.get("status") == "failed" else []),
        "--project", req["actor"]["workspace_path"], "--goal-id", actor["goal_id"],
        "--agent-id", actor["agent_id"], "--resume-turn-key", result["resume_turn_key"],
    ])
    args.host, args.session_scope = req["host"], "agent"

    def forbidden(*_args, **_kwargs):
        pytest.fail("settlement must not dispatch or validate work again")

    repaired = {}
    assert handle_turn_command(
        args, registry_path=registry, runtime_root_arg=str(root),
        output_format=lambda *_a, **_kw: "json", print_payload=lambda value, *_a: repaired.update(value),
        native_completion_lease_resolver=resolver, native_host_runner=forbidden, native_task_validator=forbidden,
        native_session_binding_resolver=lambda _: {
            "schema_version": "loopx_turn_session_binding_v0", "goal_id": actor["goal_id"], "agent_id": actor["agent_id"],
        },
    ) == 0
    return repaired


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("conflicts,monitor,debit_race", [
    (1, True, False), (2, True, False), (2, False, False), pytest.param(2, True, True, id="dual-race"),
])
def test_stale_writeback_resumes_only_the_original(steward, tmp_path, monkeypatch, provider, conflicts, monitor, debit_race):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=True)
    store, runtime, *_ = steward
    registry, root = commands.native_goal_source(runtime, actor["goal_id"])
    row = next(item for item in commands.native_agent_todos(runtime, actor) if item["todo_id"] == tid)
    base = continuation.advancement_turn_id(row)
    refresh = turn_run_once.refresh_state_run
    attempts = []

    def stale(*args, **kwargs):
        if not kwargs.get("dry_run"):
            attempts.append((kwargs["turn_instance_id"], capture.read_bytes()))
            if len(attempts) <= conflicts:
                raise StaleCanonicalQuotaSourceError("A peer wrote another result.")
        return refresh(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(turn_run_once, "refresh_state_run", stale)
        accepted, created = service.submit(sid, agent_id=actor["agent_id"], operation_id=base, todo_id=tid, _automatic=True)
        assert created
        turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    req, original = turn["loopx_request"], turn["response"]["native_loopx"]
    assert attempts == [(req["turn_instance_id"], capture.read_bytes())] * 2
    if conflicts == 1:
        assert original["status"] == "committed" and original["result_kind"] == "validated_progress"
        assert original["quota_slot_spend_count"] == 1
        path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=original["resume_turn_key"])
        assert progress.load_turn_journal(path)["host_attempt_count"] == 1
        assert not progress.settle_idle_progress(service, req["actor"])
        return
    assert original["result_kind"] == "writeback_failed"
    assert original["error_code"] == StaleCanonicalQuotaSourceError.code
    assert not progress.recovered_progress(store, turn, controller=runtime)
    saved = capture.read_bytes()
    facts = progress._settlement_facts(service, turn, original, root)
    assert service.admit(req, progress_settlement=facts)["resume_progress"]
    if monitor:
        for field, key, value in (
            ("prior", "_automatic_continuation", False), ("inspection", "journal_consistent", False),
            ("failure", "error_code", None), ("journal", "host_result_kind", "validated_completion"),
            ("observed_effects", "recorded", True), ("inspection", "last_recovery", {}),
            ("todo", "content_revision", "sha256:" + "0" * 64), ("lease", "owner", "other"),
            ("inspection", "completed_phases", []), ("inspection", "replay_legal", False),
        ):
            changed = deepcopy(facts)
            changed[field][key] = value
            assert not service.admit(req, progress_settlement=changed)["resume_progress"], (field, key)
        for change in ({"pending_writeback": False}, {"writeback_attempt": {}}, {"later": []}):
            assert not service.admit(req, progress_settlement={**facts, **change})["resume_progress"]
        if debit_race:
            def stale_debit(*args, **kwargs):
                identity = SettlementIdentity(kwargs["goal_id"], kwargs["agent_id"], tid, kwargs["turn_instance_id"])
                return {"ok": False, "appended": False, "mode": "spend-slot", "dry_run": False,
                        "error_code": StaleCanonicalQuotaSourceError.code, "effect_ref": kwargs["effect_ref"],
                        "settlement_identity": identity.as_dict(), "reason": "stale preview"}

            with monkeypatch.context() as patch:
                patch.setattr(turn_run_once, "spend_quota_slot", stale_debit)
                assert progress.settle_idle_progress(service, req["actor"])
            current = progress._settlement_facts(service, turn, original, root)
            assert current["journal"]["result_kind"] == "quota_spend_failed"
            assert current["pending_spend"] and current["writeback_confirmed"]
            assert service.admit(req, progress_settlement=current)["retry_spend"]
            replayed = deepcopy(current)
            replayed["inspection"]["last_recovery"]["actual"]["host_invoked"] = True
            assert not service.admit(req, progress_settlement=replayed)["resume_progress"]
            for change in ({"spend_refusal": {**current["spend_refusal"], "effect_ref": "other"}},
                           {"pending_spend": False}, {"writeback_confirmed": False},
                           {"inspection": {**current["inspection"], "last_recovery": None}}):
                assert not service.admit(req, progress_settlement={**current, **change})["resume_progress"]
        # Recovery consumes this check. A fresh settlement should let the next
        # idle tick recheck admission without waiting out the polling interval.
        assert not pump_managed_session_monitors(runtime)
        assert f"session.{sid}" not in runtime._steward_monitor_next_check
    else:
        # Another receiver can finish the same journal before the monitor sees it.
        host = StewardTurnHost(service.controller)
        source = facts["writeback_source"]
        with host._task_execution_lease(req, turn["turn_id"], recovery=True) as lease:
            _repair_failed_turn(registry, root, req, original, resolver=lambda: {
                **host._task_lease_proof(req, lease), "expected_writeback_source": source,
            })
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    committed = index.read_bytes()
    assert not progress.settle_idle_progress(service, req["actor"])
    recovered = progress.recovered_progress(store, turn, controller=runtime)
    assert recovered
    if debit_race:
        # A debit-only recovery publishes the committed receipt as a replay.
        # Check actual writes and charges in the ledger below.
        assert recovered["replayed"] and not any(recovered["effects"].values())
    elif monitor:
        assert recovered["effects"]["host_invoked"] is False
        assert recovered["effects"]["state_written"] and recovered["effects"]["quota_spent"]
    else:
        assert recovered and recovered["replayed"] and not any(recovered["effects"].values())
        assert "summary" not in recovered
        _check_recovered_view(store, runtime, turn, independent=True)
        # Even if a distinct answer is already present outside the selected page,
        # falling back to journal proof must not duplicate that delivery.
        store.append_message(sid, role="agent", origin="native_loopx", turn_id=turn["turn_id"],
                             message_id="settled." + turn["turn_id"], text="Verified the original readiness signal.")
    _check_recovered_view(store, runtime, turn)
    effect = SettlementIdentity(actor["goal_id"], actor["agent_id"], tid, req["turn_instance_id"]).effect_id
    assert recovered["receipt"]["settlement_effect_id"] == effect
    rows = [json.loads(line) for line in committed.splitlines()]
    assert sum(row.get("effect_ref") == effect + "#quota_spend" for row in rows) == 1
    assert sum(row["classification"] != "quota_slot_spent" and (row.get("settlement_identity") or {}).get("effect_id")
               == effect for row in rows) == 1
    assert continuation._next_advancement(
        store, req["actor"], base=base, todo_ids={tid}, controller=runtime,
        decision_for=lambda task, token: continuation._bound_continuation_decision(
            runtime, actor=req["actor"], session=store.load_session(sid), todo_id=task,
            turn_instance_id=token, allowed_reply_routes=(),
        ),
    ) == base + ".progress.1"
    assert capture.read_bytes() == saved and index.read_bytes() == committed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("conflicts,checkpoint,automatic", [
    (1, False, False), (2, False, False), (2, True, False), (2, False, True), (2, True, True), (4, False, True),
])
def test_managed_spend_rechecks_a_competing_index_without_rerunning_work(
    steward, tmp_path, monkeypatch, provider, conflicts, checkpoint, automatic,
):
    _competing_index(steward, tmp_path, monkeypatch, provider, conflicts, checkpoint, automatic)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("displaced", [False, True])
def test_finished_work_recovers_only_its_missing_debit(steward, tmp_path, monkeypatch, provider, displaced):
    _competing_index(steward, tmp_path, monkeypatch, provider, 2, False, True,
                     kind="validated_completion", displaced=displaced)


def _lose_debit_reply(service, actor, monkeypatch, *, committed):
    commit = spend_commit.effect_runtime_result
    attempts = []

    def lose_reply(method, request, **kwargs):
        if method != "quota.spend.commit" or request.get("execute") is not True:
            return commit(method, request, **kwargs)
        if request.get("operation") == "verify_committed":
            raise OSError("readback temporarily unavailable")
        attempts.append(method)
        if committed:
            commit(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=10)

    with monkeypatch.context() as patch:
        patch.setattr(spend_commit, "effect_runtime_result", lose_reply)
        with pytest.raises(ValueError, match="no confirmed receipt"):
            progress.settle_idle_progress(service, actor)
    assert attempts == ["quota.spend.commit"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("interruption", ["before", "after", "scheduler", "twice"])
def test_debit_recovery_can_itself_be_interrupted(steward, tmp_path, monkeypatch, provider, interruption):
    _competing_index(steward, tmp_path, monkeypatch, provider, 2, True, True, interruption=interruption)


def _competing_index(steward, tmp_path, monkeypatch, provider, conflicts, checkpoint, automatic,
                     *, kind="validated_progress", displaced=False, interruption=None):
    from loopx.control_plane.quota import slot_accounting

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider, checkpoint=checkpoint, kind=kind)
    store, runtime, *_ = steward
    registry, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    record = slot_accounting.record_quota_slot_spend_from_preview
    attempts = []

    def race(preview, status, **kwargs):
        attempts.append((preview["effect_ref"], preview["expected_index_digest"]))
        if len(attempts) <= conflicts:
            with monkeypatch.context() as patch:
                patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", record)
                peer = cli(runtime, "quota", "spend-slot", "--execute", "--source", "controller",
                           "--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"])
                assert peer["appended"]
        return record(preview, status, **kwargs)

    monkeypatch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", race)
    from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id
    owner_row = next(row for row in commands.native_agent_todos(runtime, actor) if row["todo_id"] == tid)
    accepted, created = service.submit(
        sid, agent_id=actor["agent_id"], operation_id=advancement_turn_id(owner_row), todo_id=tid, _automatic=True,
    )
    assert created
    turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    result = turn["response"]["native_loopx"]
    req = turn["loopx_request"]
    ref = result["receipt"]["settlement_effect_id"] + "#quota_spend"
    assert [a[0] for a in attempts] == [ref, ref], result.get("reason")
    assert attempts[0][1] != attempts[1][1]
    path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"])
    journal = progress.load_turn_journal(path)
    assert journal["host_attempt_count"] == 1 and journal["writeback"]["appended"]
    charges = [row for line in index.read_text().splitlines()
               if (row := json.loads(line))["classification"] == "quota_slot_spent"]
    # An independent spend can be newer than the original writeback. Every
    # retry must keep the exact work, including the operator's later repair.
    def assert_accounted():
        rows = [json.loads(line) for line in index.read_text().splitlines()]
        owned = [row for row in rows if row.get("effect_ref") == ref]
        assert len(owned) == 1
        work = [row for row in rows if (row.get("settlement_identity") or {}).get("effect_id")
                == ref.removesuffix("#quota_spend") and row["classification"] != "quota_slot_spent"]
        assert len(work) == 1
        assert owned[0].get("settlement_identity") == work[0]["settlement_identity"]
        assert owned[0].get("turn_instance_id") == req["turn_instance_id"]
        assert owned[0].get("todo_id") == tid

    expected_debits = 1 if conflicts == 1 else 0
    assert len(charges) == min(conflicts, 2) + expected_debits
    assert sum(row.get("effect_ref") == ref for row in charges) == expected_debits
    if conflicts == 1:
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
        assert result["scheduler"]["completed"]
    else:
        assert result["result_kind"] == "quota_spend_failed" and result["quota_slot_spend_count"] == 0
        assert result.get("error_code") == "index_digest_conflict"
        assert len(attempts) == 2 and not progress.recovered_progress(store, turn)
        saved = capture.read_bytes()
        facts = progress._settlement_facts(service, turn, result, root)
        assert facts["pending_spend"] and service.admit(req, progress_settlement=facts)["retry_spend"]
        for change in ({"pending_spend": False}, {"attempt": {}}, {"later": []},
                       {"failure": {**facts["failure"], "error_code": "budget"}},
                       {"inspection": {**facts["inspection"], "last_recovery": {}}},
                       {"journal": {**facts["journal"], "host_result_kind": "wait"}}):
            assert not service.admit(req, progress_settlement={**facts, **change})["resume_progress"]
        if kind == "validated_completion":
            wrong = {**facts["journal"], "completion": {"todo_id": "another-task"}}
            assert not service.admit(req, progress_settlement={**facts, "journal": wrong})["resume_progress"]
        if displaced:
            from loopx.capabilities.native_chat import managed_goal_continuation as continuation

            # Another automatic task has replied. The completed Todo no
            # longer belongs to the runnable set, but its debit is still due.
            other = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                        "--text", "Check the next signal.", "--claimed-by", actor["agent_id"],
                        "--action-kind", "validate", "--continuation-policy", "same_agent_non_delivery", "--execute")["todo_id"]
            with monkeypatch.context() as patch:
                patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", record)
                later = _independent_progress(service, runtime, sid, actor, other, patch)
            saved = capture.read_bytes()
            messages = store.messages(sid)

            def unavailable(*args, **kwargs):
                raise OSError("publication interrupted")

            with monkeypatch.context() as patch:
                patch.setattr(progress, "append_native_result", unavailable)
                with pytest.raises(OSError, match="publication interrupted"):
                    continuation.advance_idle_session(service, req["actor"])
            assert_accounted()
            assert not progress.recovered_progress(store, turn)
            continuation.advance_idle_session(service, req["actor"])
            assert store.messages(sid) == messages and store.previous_reply_turn(sid)["turn_id"] == later["turn_id"]
        if interruption:
            if interruption == "scheduler":
                _interrupt_scheduler(service, req["actor"], monkeypatch)
                _interrupt_scheduler(service, req["actor"], monkeypatch)
            else:
                if interruption == "twice":
                    _lose_debit_reply(service, req["actor"], monkeypatch, committed=False)
                _lose_debit_reply(service, req["actor"], monkeypatch, committed=interruption == "after")
            current = progress._settlement_facts(service, turn, result, root)
            admission = service.admit(req, progress_settlement=current)
            assert admission["resume_progress"] and bool(admission.get("retry_spend")) == (interruption in ("before", "twice"))
            for change in ({"later": []}, {"inspection": {**current["inspection"], "last_recovery": None}},
                           {"failure": {**current["failure"], "error_code": "quota_exhausted"}},
                           {"spend_run": {"effect_ref": "other#quota_spend"}}):
                assert not service.admit(req, progress_settlement={**current, **change})["resume_progress"]
            if interruption != "scheduler":
                for field in ("attempt", "spend_refusal"):
                    wrong = {**current[field], "effect_ref": "other#quota_spend"}
                    assert not service.admit(req, progress_settlement={**current, field: wrong})["resume_progress"]
        if automatic:
            if conflicts == 4:
                assert progress.settle_idle_progress(service, req["actor"])
                assert len(attempts) == 4 and not progress.recovered_progress(store, turn)
            if not displaced:
                assert progress.settle_idle_progress(service, req["actor"])
            assert not progress.settle_idle_progress(service, req["actor"])
            recovered = progress.recovered_progress(store, turn)
            assert recovered and recovered["receipt"]["settlement_effect_id"] + "#quota_spend" == ref
            uncommitted = {"before": 1, "twice": 2}.get(interruption, 0)
            assert [a[0] for a in attempts] == [ref] * (conflicts + 1 + uncommitted)
            assert capture.read_bytes() == saved and progress.load_turn_journal(path)["writeback"] == journal["writeback"]
            assert recovered["result_kind"] == kind
            if kind == "validated_completion":
                assert next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == tid)["status"] == "done"
            assert store.load_turn(sid, turn["turn_id"])["response"]["native_loopx"] == result
            assert_accounted()
            return

        # An independent repair may win the race before the monitor.
        repaired = _repair_failed_turn(registry, root, req, result)
        assert repaired["status"] == "committed" and repaired["result_kind"] == "validated_progress"
        settled = index.read_bytes()
        events = list(store.events_after(sid, turn["turn_id"], None))
        restored = progress.recovered_progress(store, turn, controller=runtime)
        if checkpoint:
            assert restored and restored["replayed"] and not any(restored["effects"].values())
            assert restored["receipt"]["settlement_effect_id"] + "#quota_spend" == ref
        else:
            assert restored is None  # A missing semantic checkpoint still needs its own repair.
        assert not progress.recovered_progress(store, {**turn, "_automatic_continuation": False}, controller=runtime)
        for change in (
            {"turn_instance_id": "other"}, {"todo_id": "another-task"}, {"host": "another-host"},
            {"actor": {**req["actor"], "goal_instance_id": "other-instance"}},
        ):
            assert not progress.recovered_progress(store, {
                **turn, "loopx_request": {**req, **change},
            }, controller=runtime)

        # Admission must consult the current decision on the repaired chain,
        # without inserting a synthetic successful event into the conversation.
        from loopx.capabilities.native_chat import managed_goal_continuation as continuation
        base = advancement_turn_id(owner_row)
        successor = base + ".progress.1"
        successor_turn_id = "managed-session." + successor
        observed = []

        def next_step(decision_for):
            return continuation._next_advancement(
                store, req["actor"], base=base, todo_ids={tid}, controller=runtime, decision_for=decision_for,
            )

        def decision(task, operation):
            return continuation._bound_continuation_decision(
                runtime, actor=req["actor"], session=store.load_session(sid), todo_id=task,
                turn_instance_id=operation, allowed_reply_routes=[],
            )

        def current(task, operation):
            observed.append((task, operation))
            return decision(task, operation)

        assert next_step(lambda *_: None) is None
        assert next_step(current) == (successor if checkpoint else None)
        assert observed == ([(tid, successor_turn_id)] if checkpoint else [])
        foreign = decision("todo_foreign", successor_turn_id)
        assert foreign is not None
        assert next_step(lambda *_: foreign) is None
        assert not progress.recovered_progress(store, turn)
        assert list(store.events_after(sid, turn["turn_id"], None)) == events
        assert index.read_bytes() == settled and capture.read_bytes() == saved
        facts = progress._settlement_facts(service, turn, result, root)
        assert service.admit(req, progress_settlement=facts)["resume_progress"]
        for change in ({"turn_instance_id": "foreign"}, {"agent_id": "another-agent"}):
            wrong = {**facts, "identity": {**facts["identity"], **change}}
            assert not service.admit(req, progress_settlement=wrong)["resume_progress"]
        for change in ({"result_kind": "host_failure"}, {"status": "in_progress"}):
            wrong = {**facts, "failure": {**facts["failure"], **change}}
            assert not service.admit(req, progress_settlement=wrong)["resume_progress"]
        wrong = deepcopy(facts)
        wrong["failure"]["journal_observation"]["recorded_effects"]["quota_spent"] = None
        assert not service.admit(req, progress_settlement=wrong)["resume_progress"]
        # Another owner already paid. Publishing its receipt cannot wake this session.
        runtime._steward_monitor_next_check = {f"session.{sid}": 123.0}
        assert progress.settle_idle_progress(service, req["actor"])
        assert f"session.{sid}" in runtime._steward_monitor_next_check
        recovered = progress.recovered_progress(store, turn)
        assert recovered and recovered["replayed"] and not any(recovered["effects"].values())
        assert recovered["receipt"]["settlement_effect_id"] == result["receipt"]["settlement_effect_id"]
        assert not progress.settle_idle_progress(service, req["actor"])
        assert store.previous_reply_turn(sid)["response"]["native_loopx"] == result
        assert [a[0] for a in attempts] == [ref, ref, ref]
        assert capture.read_bytes() == saved and index.read_bytes() == settled
        assert sum(json.loads(line).get("effect_ref") == ref for line in settled.splitlines()) == 1
        assert progress.load_turn_journal(path)["writeback"] == journal["writeback"]
    assert_accounted()


@pytest.mark.parametrize("rejection", ["budget", "foreign", "untyped"])
def test_managed_spend_preserves_refusals_on_fresh_admission(steward, tmp_path, monkeypatch, rejection):
    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.quota.error_codes import QuotaRunIndexConflict

    service, sid, actor, tid, _ = _managed_progress(steward, tmp_path, monkeypatch, "file")
    store, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    attempts = []

    other = SettlementIdentity(actor["goal_id"], actor["agent_id"], tid, "another-turn")

    def refuse(status, **kwargs):
        attempts.append((status, kwargs["effect_ref"]))
        if rejection == "untyped":
            raise ValueError(QuotaRunIndexConflict.reason_code)
        if rejection == "foreign":
            raise QuotaRunIndexConflict("different Turn", settlement_identity=other)
        if len(attempts) == 1:
            raise QuotaRunIndexConflict("index advanced")
        return {"ok": False, "appended": False, "reason": "no slots available"}

    monkeypatch.setattr(turn_run_once, "spend_quota_slot", refuse)
    accepted, _ = service.submit(sid, agent_id=actor["agent_id"], operation_id="quota-refused", todo_id=tid)
    turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    result = turn["response"]["native_loopx"]
    assert result.get("error_code") != "index_digest_conflict"
    assert len(attempts) == (2 if rejection == "budget" else 1)
    if rejection == "budget":
        assert attempts[0][0] is not attempts[1][0] and attempts[0][1] == attempts[1][1]
    assert not result["ok"] and not result.get("effects", {}).get("quota_spent")
    assert not progress.settle_idle_progress(service, turn["loopx_request"]["actor"])
    assert not progress.recovered_progress(store, turn)
    path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"])
    assert progress.load_turn_journal(path)["host_attempt_count"] == 1


@pytest.mark.parametrize("provider,conflicts,refusal", [
    ("file", 2, None), ("sqlite", 2, None), ("file", 4, None), ("sqlite", 4, None),
    ("sqlite", 0, "identity"), ("file", 2, "budget"), ("sqlite", 2, "identity"),
])
def test_managed_spend_recovers_stale_canonical_source_preview_without_rerunning_work(
    steward, tmp_path, monkeypatch, provider, conflicts, refusal,
):
    from loopx import quota
    from loopx.cli_commands import turn_run_once
    from loopx.capabilities.native_chat.managed_goal_continuation import advancement_turn_id, advance_idle_session
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    service, sid, actor, tid, capture = _managed_progress(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    _, root = commands.native_goal_source(runtime, actor["goal_id"])
    index = root / "goals" / actor["goal_id"] / "runs" / "index.jsonl"
    attempts = []
    preview, spend = quota.build_quota_slot_preview, turn_run_once.spend_quota_slot

    def concurrent_edit(*args, **kwargs):
        if not kwargs.get("dry_run") and kwargs.get("effect_ref") and len(attempts) <= conflicts:
            cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                "--text", f"Check another source {len(attempts)}.", "--action-kind", "validate", "--execute")
        return preview(*args, **kwargs)

    def counted_spend(*args, **kwargs):
        attempts.append(kwargs["effect_ref"])
        if refusal and len(attempts) > conflicts:
            if refusal == "budget":
                return {"ok": False, "appended": False, "reason": "no slots available"}
            # Same reference, wrong actor. Neither immediate nor deferred recovery may retry.
            identity = SettlementIdentity(kwargs["goal_id"], kwargs["agent_id"], tid, kwargs["turn_instance_id"])
            return {"ok": False, "appended": False, "mode": "spend-slot", "dry_run": False,
                    "error_code": StaleCanonicalQuotaSourceError.code, "effect_ref": attempts[-1],
                    "settlement_identity": {**identity.as_dict(), "agent_id": "other"}, "reason": "refused"}
        return spend(*args, **kwargs)

    monkeypatch.setattr(quota, "build_quota_slot_preview", concurrent_edit)
    monkeypatch.setattr(turn_run_once, "spend_quota_slot", counted_spend)
    row = next(t for t in commands.native_agent_todos(runtime, actor) if t["todo_id"] == tid)
    service.configure_continuation(sid, agent_id=actor["agent_id"], continue_goal=True)
    accepted, created = service.submit(
        sid, agent_id=actor["agent_id"], operation_id=advancement_turn_id(row), todo_id=tid, _automatic=True,
    )
    assert created
    turn = runtime.wait_for_turn(session_id=sid, turn_id=accepted["turn_id"], timeout_sec=45)
    result = turn["response"]["native_loopx"]
    req = turn["loopx_request"]
    ref = result["receipt"]["settlement_effect_id"] + "#quota_spend"
    assert result["result_kind"] == "quota_spend_failed" and result["quota_slot_spend_count"] == 0
    assert len(attempts) == (2 if conflicts else 1)
    saved = capture.read_bytes()
    path = progress.turn_journal_path(root, goal_id=actor["goal_id"], turn_key=result["resume_turn_key"])
    written = progress.load_turn_journal(path)["writeback"]
    if conflicts:
        assert result["error_code"] == StaleCanonicalQuotaSourceError.code
        facts = progress._settlement_facts(service, turn, result, root)
        assert facts["pending_spend"] and service.admit(req, progress_settlement=facts)["retry_spend"]
        deadline = f"session.{sid}"
        backoff = f"failure.monitor.{sid}.task"
        runtime._steward_monitor_next_check = {deadline: 123.0, backoff: 456.0}
        if conflicts == 4:
            assert advance_idle_session(service, req["actor"]) is None
            assert deadline in runtime._steward_monitor_next_check
            assert len(attempts) == 4 and not progress.recovered_progress(store, turn)
            facts = progress._settlement_facts(service, turn, result, root)
            for change in ({"spend_refusal": {}}, {"pending_spend": False},
                           {"spend_refusal": {**facts["spend_refusal"], "effect_ref": "other"}},
                           {"inspection": {**facts["inspection"], "last_recovery": {}}}):
                assert not service.admit(req, progress_settlement={**facts, **change})["resume_progress"]
        if refusal:
            with pytest.raises(ValueError, match="no confirmed receipt"):
                progress.settle_idle_progress(service, req["actor"])
        else:
            assert progress.settle_idle_progress(service, req["actor"])
            assert runtime._steward_monitor_next_check == {backoff: 456.0}
            runtime._steward_monitor_next_check[deadline] = 789.0
    assert not progress.settle_idle_progress(service, req["actor"])
    assert not progress.settle_idle_progress(service, req["actor"])
    recovered = progress.recovered_progress(store, turn)
    if refusal:
        assert not recovered
    else:
        assert runtime._steward_monitor_next_check[deadline] == 789.0
        assert recovered and recovered["replayed"] and not any(recovered["effects"].values())
        assert recovered and recovered["receipt"]["settlement_effect_id"] + "#quota_spend" == ref
    assert attempts == [ref] * (conflicts + 1)
    assert capture.read_bytes() == saved
    journal = progress.load_turn_journal(path)
    assert journal["host_attempt_count"] == 1 and journal["writeback"] == written
    assert sum(json.loads(line).get("effect_ref") == ref for line in index.read_text().splitlines()) == int(not refusal)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_automatic_wake_keeps_attempt_until_prior_execution_lease_ends(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from scripts.external_scheduler_worker import parse_tick
    from test_native_steward_private import finish

    service, session, owner, task, _, capture = managed_fixture(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid, agent = session["session_id"], owner["agent_id"]
    target = ["--goal-id", owner["goal_id"], "--todo-id", task]
    cli(runtime, "handoff-mode", "set", "--goal-id", owner["goal_id"], "--mode", "hard_lease")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    original = cli(runtime, "task-lease", "acquire", *target, "--owner", agent,
                   "--idempotency-key", "managed-session.earlier")["lease"]

    def scheduler_wakes():
        # The shell worker consumes must_attempt, while the Stop hook reads
        # should_run. Neither supplies a Turn identity or a dry-run flag.
        args = ("quota", "should-run", "--goal-id", owner["goal_id"], "--agent-id", agent,
                "--scheduler-observation", "--runtime-profile")
        shell = cli(runtime, *args, "generic_cli")
        attached = cli(runtime, *args, "antigravity_app")
        return parse_tick(shell).should_run, attached["should_run"]

    index = Path(runtime.coordination_runtime_root) / "goals" / owner["goal_id"] / "runs" / "index.jsonl"
    prior_runs = index.read_bytes() if index.exists() else b""
    before = capture.read_bytes()
    for wake in range(2):
        # No explicit selection or receipt links this heartbeat to the prior
        # execution. It must wait just like the managed continuation.
        guard = cli(runtime, "quota", "should-run", "--goal-id", owner["goal_id"], "--agent-id", agent,
                    "--runtime-profile", "codex_app_heartbeat", "--context-delivery", "off",
                    "--turn-instance-id", f"independent-{wake}")
        dry_run = cli(runtime, "quota", "should-run", "--goal-id", owner["goal_id"], "--agent-id", agent,
                      "--context-delivery", "off", "--dry-run")
        _, preview = continuation.check_continuation(service, actor, (), session=store.load_session(sid))
        for decision in (guard, dry_run, preview):
            assert not decision["should_run"] and not decision["normal_delivery_allowed"]
            assert not decision["interaction_contract"]["agent_channel"]["delivery_allowed"]
            assert "lease_proof" not in (decision.get("execution_preparation") or {})
        assert scheduler_wakes() == (False, False)
        assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before
    assert cli(runtime, "task-lease", "inspect", *target)["lease"] == original
    cli(runtime, "task-lease", "release", *target, "--owner", agent, "--expected-version", str(original["version"]),
        "--idempotency-key", original["idempotency_key"])
    assert scheduler_wakes() == (True, True)
    assert (index.read_bytes() if index.exists() else b"") == prior_runs
    task_turn = continuation.advance_idle_session(service, actor)
    assert task_turn and not task_turn["client_turn_id"].endswith(".precommit-retry")
    result = finish(runtime, task_turn)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    starts = [json.loads(row)["method"] for row in capture.read_bytes()[len(before):].splitlines()]
    assert starts.count("turn/start") == 1
    effect = SettlementIdentity(owner["goal_id"], agent, task, task_turn["loopx_request"]["turn_instance_id"]).effect_id
    runs = [json.loads(line) for line in index.read_bytes().splitlines()]
    assert sum(row.get("effect_ref") == effect + "#quota_spend" for row in runs) == 1
    assert sum(row["classification"] != "quota_slot_spent" and (row.get("settlement_identity") or {}).get("effect_id")
               == effect for row in runs) == 1


@pytest.mark.parametrize("lane", ["turn", "heartbeat"])
@pytest.mark.parametrize("fault", ["once", "persistent", "untyped"])
def test_launch_quota_snapshot_reloads_only_typed_conflicts(tmp_path, monkeypatch, lane, fault):
    from argparse import Namespace
    from loopx.cli_commands import turn_decision as launch
    from loopx.control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

    reads, decisions = [], []
    registry = tmp_path / "registry.json"

    def collect(*args, **kwargs):
        reads.append(len(reads))
        return {"generation": len(reads)}

    def decide(status, **kwargs):
        decisions.append((status["generation"], kwargs["receipt_bound_todo_id"]))
        if fault == "untyped":
            raise ValueError(StaleCanonicalQuotaSourceError.code)
        if fault == "persistent" or status["generation"] == 1:
            raise StaleCanonicalQuotaSourceError("changed")
        return {"should_run": False, "effective_action": "wait"}

    monkeypatch.setattr(launch, "collect_turn_status_payload", collect)
    monkeypatch.setattr(launch, "build_live_quota_should_run_decision", decide)
    monkeypatch.setattr(launch, "read_quota_action_selection", lambda **kw: Namespace(
        receipt_bound_todo_id="work", receipt_bound_replan_obligation_id=None, retained_todo_id_for_decision=None,
    ))

    def inspect():
        if lane == "heartbeat":
            return launch.current_heartbeat_host_launch_decision(
                registry_path=registry, runtime_root=tmp_path, project=tmp_path,
                goal_id="goal", agent_id="agent", turn_instance_id="wake",
            )
        return launch.current_turn_host_launch_decision(
            Namespace(goal_id="goal", agent_id="agent", available_capabilities=[], project=str(tmp_path)),
            registry_path=registry, runtime_root=tmp_path, identity=SettlementIdentity("goal", "agent", "work", "wake"),
            planned_effective_action="advance", planned_selected_work_basis=None, scheduler_execution_context={},
            operator_inbox_urgency_projector=lambda **kw: {},
        )

    if fault == "once":
        assert inspect()["current"]["should_run"] is False
    else:
        with pytest.raises(ValueError if fault == "untyped" else StaleCanonicalQuotaSourceError):
            inspect()
    assert decisions == ([(1, "work")] if fault == "untyped" else [(1, "work"), (2, "work")])


def test_advance_idle_session_submits_unbound_advancement_choice_without_selected_todo(
    steward, tmp_path, monkeypatch,
):
    from loopx.capabilities.native_chat import managed_goal_continuation as continuation
    from test_managed_displaced_progress import _add_sibling

    service, session, owner, first_todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch, "sqlite")
    store, runtime, *_ = steward
    sid, agent = session["session_id"], owner["agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    second_todo = _add_sibling(runtime, actor)

    def unbound_guard(*args, **kwargs):
        return {
            "ok": True,
            "should_run": True,
            "effective_action": "normal_run",
            "agent_todo_summary": {"open_count": 2, "first_open_items": []},
            "action_portfolio": {
                "schema_version": "quota_action_portfolio_v2",
                "selection_policy": {
                    "decision_owner": "agent",
                    "mode": "explicit_turn_binding",
                    "recommendation_role": "none",
                    "requires_explicit_turn_binding": True,
                    "direct_delivery_before_selection": False,
                },
                "suggested_actions": [
                    {"todo_id": first_todo, "priority": "P1"},
                    {"todo_id": second_todo, "priority": "P2"},
                ],
            },
        }

    monkeypatch.setattr(continuation, "_should_run_guard", unbound_guard)
    submitted: list[dict] = []

    def fake_submit(session_id, **kwargs):
        submitted.append({"session_id": session_id, **kwargs})
        return {"turn_id": "turn-unbound-choice", "client_turn_id": kwargs["operation_id"]}, True

    monkeypatch.setattr(service, "submit", fake_submit)
    turn = continuation.advance_idle_session(service, actor)
    assert turn is not None
    assert len(submitted) == 1
    choices = submitted[0].get("_advancement_choices")
    assert isinstance(choices, dict) and set(choices) == {first_todo, second_todo}

    # Fail closed when selected_todo is absent without an unbound recommendation_role=none choice.
    monkeypatch.setattr(
        continuation,
        "_should_run_guard",
        lambda *a, **kw: {
            "ok": True,
            "should_run": True,
            "effective_action": "normal_run",
            "action_portfolio": {
                "selection_policy": {
                    "mode": "explicit_turn_binding",
                    "recommendation_role": "primary",
                    "requires_explicit_turn_binding": True,
                },
            },
        },
    )
    assert continuation.advance_idle_session(service, actor) is None

    # Fail closed on monitor_due even if action_portfolio sets recommendation_role=none.
    monkeypatch.setattr(
        continuation,
        "_should_run_guard",
        lambda *a, **kw: {**unbound_guard(), "effective_action": "monitor_due"},
    )
    assert continuation.advance_idle_session(service, actor) is None
