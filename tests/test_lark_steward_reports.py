"""Independent original-audience and partial/unknown-send report recovery."""
import json

import pytest

from test_native_steward_private import steward as steward_fixture, finish
from test_native_steward_reports import configured, install_model
from loopx.capabilities.native_chat.steward_monitor import pump_steward_monitors
from loopx.capabilities.periodic_report.cadence_journal import read_cadence_journal
from loopx.capabilities.periodic_report.private_generation import attempt_directory
from loopx.capabilities.periodic_report.incremental import read_periodic_report_publication_cursor
from loopx.extensions.lark.steward_reports import LarkStewardReports
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime

steward = steward_fixture


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "lark-steward-reports-runtime"):
        yield


def admit_historical_threaded_lobby(steward, monkeypatch, text):
    from loopx.extensions.lark import private_conversations, private_topic_lanes
    from loopx.extensions.lark.conversation_identity import identity_ref

    store, runtime, provider, transport, binding, _, _ = steward
    parent = provider.event("steward-app", "earlier-question", "An unrelated earlier question")
    event = provider.event("steward-app", "original", text)
    thread = dict(root_id=parent["message_id"], parent_id=parent["message_id"], thread_id="omt_earlier")
    event.update(thread)
    provider.messages[event["message_id"]].update(thread)
    # Keep the provider thread in the original record and restore the Lobby
    # as its saved Session, as it was before topic lanes were introduced.
    resolve_lane = private_conversations.resolve_private_steward_lane

    def resolve_historical_lane(**kwargs):
        lane_event = {key: value for key, value in kwargs["event"].items() if key not in thread}
        return resolve_lane(**{**kwargs, "event": lane_event})

    with monkeypatch.context() as historical:
        historical.setattr(private_conversations, "resolve_private_steward_lane", resolve_historical_lane)
        historical.setattr(private_topic_lanes, "resolve_private_steward_lane", resolve_historical_lane)
        transport.admit("steward-app", event)
    row = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    assert finish(runtime, row)["status"] == "completed"
    session = store.load_session(row["session_id"])
    assert not session["steward_context"].get("topic_ref")
    return row["session_id"], transport.managed_steward


@pytest.mark.parametrize(
    ("provider_kind", "legacy"),
    [("file", False), ("sqlite", False), ("sqlite", True)],
    ids=["file-new-report", "sqlite-new-report", "sqlite-retained-attempt"],
)
def test_periodic_result_has_its_own_private_message_without_retargeting_history(
    steward, tmp_path, monkeypatch, provider_kind, legacy,
):
    _, _, provider, transport, _, capture, _ = steward

    def threaded_original(fixture):
        return admit_historical_threaded_lobby(fixture, monkeypatch, "Retain the original private conversation")

    monkeypatch.setattr("test_native_steward_reports.original", threaded_original)
    actor, reports, window, folder, _ = generated(steward, tmp_path, monkeypatch, provider_kind)
    calls = capture.read_bytes()
    frozen = tuple((folder / name).read_bytes() for name in ["report.md", "editorial-request.json", "source.json"])
    path = folder / "private-delivery.json"
    if legacy:
        # Seed the previous persisted representation before any provider write.
        # Its absent placement keeps the original source-context intent on upgrade.
        with monkeypatch.context() as pending:
            pending.setattr(transport, "_deliver", lambda *_a, **_kw: False)
            assert transport.steward_reports.reconcile() == 0
        record = json.loads(path.read_text())
        record.pop("reply_placement", None)
        path.write_text(json.dumps(record))
    before = len(provider.writes), len(provider.topic_writes)
    provider.verify_replies = False
    assert transport.steward_reports.reconcile() == 0
    assert len(provider.writes) == before[0] + 1
    first = list(provider.writes)
    provider.verify_replies = True
    assert LarkStewardReports(transport).reconcile() == 1
    assert provider.writes[:len(first)] == first
    assert len(provider.writes) > len(first)  # Full report resumes its unsent rich parts.
    sent = provider.writes[before[0]:]
    assert bool(provider.topic_writes[before[1]:]) is legacy
    for index, (_, body) in enumerate(sent, before[0]):
        message = provider.messages[f"om_out_{index}"]
        assert message["chat_id"] == "oc_steward_app"
        assert bool(message.get("parent_id")) is legacy
        assert body in json.loads(message["body"]["content"])["zh_cn"]["content"][0][0]["text"]
    writes = list(provider.writes)
    assert LarkStewardReports(transport).reconcile() == 0 and provider.writes == writes
    assert capture.read_bytes() == calls
    assert frozen == tuple((folder / name).read_bytes() for name in ["report.md", "editorial-request.json", "source.json"])
    assert read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"])["covered_until"] == window["due_at"]


def generated(steward, tmp_path, monkeypatch, provider="sqlite"):
    _, runtime, _, _, binding, _, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
    install_model(steward, tmp_path, sid)
    turns = pump_steward_monitors(runtime)
    assert len(turns) == 1
    done = finish(runtime, turns[0])
    assert done["status"] == "completed" and done["response"]["native_loopx"]["status"] == "committed", done
    window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    return actor, reports, window, attempt_directory(reports.root, window), binding


@pytest.mark.parametrize("provider_kind", ["file", "sqlite"])
def test_original_audience_delivery_requires_a_qualified_native_receipt(
    steward, tmp_path, monkeypatch, provider_kind,
):
    from copy import deepcopy
    from loopx.capabilities.native_chat.steward_turn import report_turn
    from loopx.control_plane.turn_driver.loop_controller import ValidatedTurnReceipt
    from loopx.control_plane.turn_driver.transaction import build_loopx_turn_transaction_plan

    store, _, provider, transport, _, capture, _ = steward
    actor, reports, window, folder, _ = generated(steward, tmp_path, monkeypatch, provider_kind)
    original = report_turn(store, actor, window)
    assert original is not None
    turn_id = original["turn_id"]
    native = original["response"]["native_loopx"]
    assert native["ok"] is True and native["status"] == "committed"
    wrong_actor = deepcopy(native)
    wrong_actor["receipt"]["lineage"]["agent_id"] = "another-agent"
    other_plan = build_loopx_turn_transaction_plan(
        planned=True, lineage=native["receipt"]["lineage"], host="codex-app-server",
        execution_mode="execute", session_action="resume", turn_instance_id="report.other-instance",
    )
    other_effect = other_plan["settlement_plan"]["identity"]["effect_id"]
    other_turn = deepcopy(native)
    other_turn["resume_turn_key"] = other_plan["turn_key"]
    other_turn["receipt"].update(turn_key=other_plan["turn_key"], settlement_effect_id=other_effect)
    for step in other_turn["settlement_result"]["receipts"]:
        step["effect_id"] = other_effect
    assert ValidatedTurnReceipt.from_execution(other_turn).settlement_effect_id == other_effect
    without_settlement = {key: value for key, value in native.items() if key != "settlement_result"}
    invalid = {
        "unknown schema": {**native, "schema_version": "unknown-execution-version"},
        "unknown receipt schema": {**native, "receipt": {**native["receipt"], "schema_version": "unknown-receipt-version"}},
        "unqualified settlement": without_settlement,
        "different actor": wrong_actor,
        "different Turn key": {**native, "resume_turn_key": "sha256:" + "0" * 64},
        "qualified receipt from another Turn": other_turn,
    }

    read_turn, read_events = store.turn_for_client, store.events_after
    writes, calls = list(provider.writes), capture.read_bytes()
    for source in ("response", "event"):
        for case, value in invalid.items():
            def projected_turn(*args):
                row = read_turn(*args)
                if row is None or row["turn_id"] != turn_id:
                    return row
                response = {**row["response"], "native_loopx": value if source == "response" else None}
                return {**row, "response": response}

            def projected_events(session_id, requested_turn_id, event_id):
                rows = read_events(session_id, requested_turn_id, event_id)
                if requested_turn_id != turn_id:
                    return rows
                return [
                    row if row["kind"] != "native_loopx.result" else {**row, "payload": value}
                    for row in rows if source == "event" or row["kind"] != "native_loopx.result"
                ]

            with monkeypatch.context() as projection:
                projection.setattr(store, "turn_for_client", projected_turn)
                projection.setattr(store, "events_after", projected_events)
                assert transport.steward_reports.reconcile() == 0, (source, case)
            assert provider.writes == writes and capture.read_bytes() == calls
            assert not (folder / "private-delivery.json").exists()

    # The original event can prove the same result after a lost response.
    def without_response(*args):
        row = read_turn(*args)
        return {**row, "response": None} if row and row["turn_id"] == turn_id else row

    with monkeypatch.context() as projection:
        projection.setattr(store, "turn_for_client", without_response)
        assert transport.steward_reports.reconcile() == 1
    assert capture.read_bytes() == calls
    assert (folder / "private-delivery.json").exists()
    assert read_periodic_report_publication_cursor(
        runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"],
    )["covered_until"] == window["due_at"]


@pytest.mark.parametrize("fault", [None, "missing-chat", "foreign-chat", "thread", "group"])
def test_private_result_verifies_placement_and_keeps_the_source_authority(steward, tmp_path, fault):
    from tests.extensions.test_lark_inbox_reactions import _fixture
    from loopx.extensions.lark.inbox_reply import reply_lark_event_inbox, verify_lark_inbox_reply

    _, _, provider, transport, _, _, _ = steward
    config, inbox, project = _fixture(tmp_path / "private-result", lifecycle=False)
    settings = json.loads(config.read_text())
    settings["reply"].update(sender_profile="steward-app", bot_display_name="steward-app", chat_id="oc_steward_app")
    config.write_text(json.dumps(settings))
    source = inbox / "om_reaction_fixture.json"
    event = json.loads(source.read_text())
    event.update(chat_type="group" if fault == "group" else "p2p",
        parent_id="om_earlier_question", root_id="om_earlier_question")
    source.write_text(json.dumps(event))
    attempts = []

    def runner(args):
        result = provider(args)
        if "+messages-send" in args and "--dry-run" not in args:
            ref = json.loads(result["stdout"])["data"]["message_id"]
            message = provider.messages[ref]
            if fault == "missing-chat":
                message.pop("chat_id")
            elif fault == "foreign-chat":
                message["chat_id"] = "oc_another_audience"
            elif fault == "thread":
                message.update(parent_id="om_earlier_question", root_id="om_earlier_question")
        return result

    args = dict(project=project, config_path=config, message_id=event["message_id"],
        text="# Complete result\n\n" + "完整正文与来源边界。" * 300,
        reply_placement="chat_root", runner=runner, finalize_reactions=False,
        source_authority_verifier=lambda *_: ("steward-app", True))
    if fault == "group":
        with pytest.raises(ValueError, match="captured private source"):
            transport._deliver(tmp_path / "group-result.json", {"event": event, "source": {}},
                "periodic_report.fixture", args["text"], reply_placement="chat_root",
                inbox=lambda: pytest.fail("group override reached delivery"))
        assert not provider.writes
        return
    sent = reply_lark_event_inbox(**args, content_format="markdown", execute=True,
        delivery_attempt_recorder=lambda value: attempts.append(dict(value)))
    assert len(provider.writes) == 1 and provider.writes[0][1] == args["text"]
    assert sent["reply_verified"] is (fault is None)
    assert len(attempts) == 1
    retained = list(provider.writes)
    assert verify_lark_inbox_reply(**args, attempt=attempts[0])["reply_verified"] is (fault is None)
    # Visibility correction only: the original locator is read, never resent.
    provider.messages[attempts[0]["message_ref"]].update(chat_id="oc_steward_app", parent_id=None, root_id=None)
    assert verify_lark_inbox_reply(**args, attempt=attempts[0])["reply_verified"]
    assert provider.writes == retained


@pytest.mark.parametrize(
    ("provider_kind", "phase"),
    [("sqlite", "before_send"), ("sqlite", "after_partial"), ("file", "after_partial")],
)
def test_added_authorized_goal_does_not_strand_an_existing_frozen_report(steward, tmp_path, monkeypatch, provider_kind, phase):
    from datetime import datetime, timedelta, timezone
    from loopx.bootstrap import bootstrap_project
    from loopx.capabilities.native_chat import steward_reports as report_module
    from loopx.capabilities.periodic_report import cadence_runtime

    _, runtime, provider, transport, _, capture, _ = steward
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=3)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_module, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    actor, reports, window, folder, binding = generated(steward, tmp_path, monkeypatch, provider_kind)
    frozen = (folder / "source.json").read_bytes(), (folder / "editorial-request.json").read_bytes()
    calls = capture.read_bytes()
    if phase == "after_partial":
        provider.verify_replies = False
        assert transport.steward_reports.reconcile() == 0
        assert provider.writes
        provider.verify_replies = True
    sent = list(provider.writes)
    project = tmp_path / "new-authorized-goal"
    project.mkdir()
    bootstrap_project(project=project, registry_path=runtime.registry_path,
        runtime_root=runtime.coordination_runtime_root, goal_id="new-authorized-goal",
        objective="Keep the independently authorized new work.", domain="test", role="primary",
        parent_goal_id=None, state_file=None, goal_doc=None, adapter_kind="generic_project_goal_v0",
        adapter_status="connected", next_probe=None, spawn_allowed=False, max_children=0,
        allowed_domains=[], write_scope=[], preserve_todos=True, force=False, dry_run=False, sync_global=False)
    assert reports.delivery_current(binding["binding_id"], window)
    assert transport.steward_reports.reconcile() == 1
    assert provider.writes[:len(sent)] == sent
    assert capture.read_bytes() == calls
    assert ((folder / "source.json").read_bytes(), (folder / "editorial-request.json").read_bytes()) == frozen
    assert read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"])["covered_until"] == window["due_at"]
    after = list(provider.writes)
    assert transport.steward_reports.reconcile() == 0 and provider.writes == after
    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    following = pump_steward_monitors(runtime)
    assert len(following) == 1
    done = finish(runtime, following[0])
    assert done["status"] == "completed" and done["response"]["native_loopx"].get("status") == "committed", done
    assert transport.steward_reports.reconcile() == 1
    next_window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    assert next_window["window_id"] != window["window_id"]
    next_source = json.loads((attempt_directory(reports.root, next_window) / "source.json").read_text())
    assert "new-authorized-goal" in next_source["goal_ids"]


@pytest.mark.parametrize("provider_kind", ["file", "sqlite"])
def test_frozen_report_evidence_must_match_before_delivery(steward, tmp_path, monkeypatch, provider_kind):
    from loopx.capabilities.periodic_report.incremental import build_periodic_report_publication_candidate

    _, runtime, provider, transport, _, capture, _ = steward
    actor, reports, window, folder, binding = generated(steward, tmp_path, monkeypatch, provider_kind)
    calls, writes = capture.read_bytes(), list(provider.writes)
    source = folder / "source.json"
    frozen = source.read_bytes()
    cursor = dict(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])

    def blocked(case):
        assert transport.steward_reports.reconcile() == 0, case
        assert provider.writes == writes and capture.read_bytes() == calls, case
        assert read_periodic_report_publication_cursor(**cursor) is None, case

    registry = json.loads(runtime.registry_path.read_bytes())
    goal = next(row for row in registry["goals"] if row["id"] == actor["goal_id"])
    goal["creation_operation_id"] += ".replacement"
    # A valid cursor candidate for another Goal must still fail the original report check.
    candidate = build_periodic_report_publication_candidate(
        goal_id="foreign-reporting-goal", agent_id=actor["agent_id"],
        generation_id=json.loads((folder / "private-generation.json").read_bytes())["generation_id"],
        trigger_receipt={"coalesced_trigger_ids": []}, facts=[], baseline=None,
    )
    for path, changed in (
        (runtime.registry_path, json.dumps(registry)),
        (folder / "report.md", "篡改后的不完整结果"),
        (source, json.dumps({**json.loads(frozen), "rows": []})),
        (folder / "publication-candidate.json", json.dumps(candidate)),
    ):
        original = path.read_bytes()
        try:
            path.write_text(changed, encoding="utf-8")
            assert changed.encode() != original
            blocked(path.name)
            assert path.read_bytes() == changed.encode(), path.name
            if path != source:
                assert source.read_bytes() == frozen, path.name
        finally:
            path.write_bytes(original)

    with monkeypatch.context() as replaced:
        replaced.setitem(provider.profile_apps, "steward-app", "cli_replaced_application")
        blocked("provider")

    # A permanently stranded report would also pass all the negative checks.
    assert reports.delivery_current(binding["binding_id"], window)
    assert transport.steward_reports.reconcile() == 1
    assert len(provider.writes) > len(writes) and capture.read_bytes() == calls
    assert read_periodic_report_publication_cursor(**cursor)["covered_until"] == window["due_at"]
    sent = list(provider.writes)
    assert transport.steward_reports.reconcile() == 0 and provider.writes == sent


@pytest.mark.parametrize("fault", ["cancel", "revoked", "scope"])
def test_late_report_never_escapes_changed_original_authority(steward, tmp_path, monkeypatch, fault):
    _, runtime, provider, transport, _, capture, _ = steward
    actor, reports, window, _, binding = generated(steward, tmp_path, monkeypatch)
    if fault == "cancel":
        preview = reports.configure(binding["binding_id"], operation=fault)["plan"]
        reports.configure(binding["binding_id"], operation=fault, execute=True, expected_plan_id=preview["plan_id"])
    elif fault == "revoked":
        transport.bindings.disconnect(binding["binding_id"], expected_revision=transport.bindings.read()["revision"])
    elif fault == "scope":
        transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
            executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
        assert not reports.delivery_current(binding["binding_id"], window)
    before = list(provider.writes), capture.read_bytes()
    assert transport.steward_reports.reconcile() == 0
    assert before == (provider.writes, capture.read_bytes())
    assert read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"]) is None


@pytest.mark.parametrize("provider_kind", ["file", "sqlite"])
def test_known_partial_reply_recovers_original_parts_after_provider_adapter_restart(steward, tmp_path, monkeypatch, provider_kind):
    _, _, provider, transport, _, capture, _ = steward
    actor, reports, window, folder, _ = generated(steward, tmp_path, monkeypatch, provider_kind)
    calls = capture.read_bytes()
    provider.verify_replies = False
    original_count = len(provider.writes)
    assert transport.steward_reports.reconcile() == 0
    assert len(provider.writes) > original_count
    sent = list(provider.writes)
    path = folder / "private-delivery.json"
    pending = json.loads(path.read_text())
    assert pending["delivery_status"] == "unconfirmed"
    assert read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"]) is None
    # Restoring visibility is a readback change, not authorization to replay
    # the model or already-created parts. Missing subsequent parts may proceed.
    provider.verify_replies = True
    restarted = LarkStewardReports(transport)
    assert restarted.reconcile() == 1
    assert provider.writes[:len(sent)] == sent
    assert len(provider.writes) > len(sent)  # Remaining full-body parts, rather than a truncated first part.
    writes = list(provider.writes)
    assert restarted.reconcile() == 0 and provider.writes == writes
    assert capture.read_bytes() == calls
    assert json.loads(path.read_text())["delivery_status"] == "delivered"


def test_unknown_send_without_locator_is_retained_without_second_create_or_model(steward, tmp_path, monkeypatch):
    _, _, provider, transport, _, capture, _ = steward
    actor, reports, _, folder, _ = generated(steward, tmp_path, monkeypatch)
    original = transport._reply_runner
    lost = False

    def lose_create_response(args):
        nonlocal lost
        result = original(args)
        if not lost and any(command in args for command in ["+messages-send", "+messages-reply"]) and "--dry-run" not in args:
            lost = True
            return {"returncode": 1, "stdout": "", "stderr": "synthetic unknown provider response"}
        return result

    monkeypatch.setattr(transport, "_reply_runner", lose_create_response)
    assert transport.steward_reports.reconcile() == 0 and lost
    sent, calls = list(provider.writes), capture.read_bytes()
    for _ in range(2):
        assert LarkStewardReports(transport).reconcile() == 0
    assert provider.writes == sent and capture.read_bytes() == calls
    assert json.loads((folder / "private-delivery.json").read_text())["delivery_status"] == "unconfirmed"
    assert read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"]) is None
    binding = reports.selected(actor["goal_id"].removeprefix("steward-agent-"))["binding"]
    plan = reports.configure(binding["binding_id"], operation="cancel")["plan"]
    assert not plan["retires_failed_window"]
    reports.configure(binding["binding_id"], operation="cancel", execute=True, expected_plan_id=plan["plan_id"])
    assert not read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"]).get("retirement")
    assert provider.writes == sent and capture.read_bytes() == calls


def test_original_production_wake_and_outbound_loops_complete_the_report_without_manual_submit(steward, tmp_path, monkeypatch):
    import threading
    import time
    from loopx.chat.loopx_mode import DelegationWakeService
    from loopx.extensions.lark.goal_topic_runtime_service import LarkGoalTopicRuntimeService

    _, runtime, _, transport, _, _, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch)
    install_model(steward, tmp_path, sid)
    wake = DelegationWakeService(runtime, interval=.02).start()
    outbound = LarkGoalTopicRuntimeService(snapshot_provider=lambda: {}, runtime_root=reports.root,
        runtime_controller=runtime, private_conversations=transport)
    # A scan can precede generation. Keep the real retry loop without waiting a full production interval.
    monkeypatch.setattr(outbound, "_REPORT_POLL_SECONDS", 0.1)
    # Run the existing outbound producer, without starting any event listener.
    delivery = threading.Thread(target=outbound._reconcile_private)
    delivery.start()
    try:
        deadline = time.monotonic() + 35
        while read_periodic_report_publication_cursor(runtime_root=reports.root,
                goal_id=actor["goal_id"], agent_id=actor["agent_id"]) is None:
            assert time.monotonic() < deadline, "production wake/outbound hooks never completed the due report"
            time.sleep(.05)
        window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
        source = json.loads((attempt_directory(reports.root, window) / "source.json").read_text())
        assert source["coverage"]["goals_in_inventory"] == 1
        assert reports.health(transport.bindings.read()["bindings"][-1]["binding_id"])["available"]
    finally:
        wake.close()
        outbound.close()
        delivery.join(5)
    assert not delivery.is_alive()


def test_full_host_restart_recovers_frozen_delivery_without_a_second_native_model(steward, tmp_path, monkeypatch):
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.extensions.lark.private_conversations import LarkPrivateConversations

    store, runtime, provider, transport, _, capture, _ = steward
    actor, reports, _, folder, _ = generated(steward, tmp_path, monkeypatch)
    provider.verify_replies = False
    assert transport.steward_reports.reconcile() == 0
    sent, calls = list(provider.writes), capture.read_bytes()
    runtime.close()
    restored = ChatRuntimeController(store=store, codex_bin=runtime.codex_bin,
        project_contexts=runtime.project_contexts, registry_path=runtime.registry_path,
        manager_scope_resolver=runtime.manager_scope_resolver)
    try:
        replies = LarkPrivateConversations(controller=restored, runtime_root=reports.root,
            runner=provider, cli_bin="lark-cli")
        provider.verify_replies = True
        assert replies.steward_reports.reconcile() == 1
        assert provider.writes[:len(sent)] == sent and capture.read_bytes() == calls
        assert json.loads((folder / "private-delivery.json").read_text())["delivery_status"] == "delivered"
        assert not pump_steward_monitors(restored) and capture.read_bytes() == calls
        assert read_periodic_report_publication_cursor(runtime_root=reports.root,
            goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    finally:
        restored.close()


def test_schedule_change_cannot_strand_a_frozen_original_report(steward, tmp_path, monkeypatch):
    from loopx.capabilities.native_chat.steward_reports import PendingStewardReportError

    _, runtime, provider, transport, _, capture, _ = steward
    actor, reports, window, _, binding = generated(steward, tmp_path, monkeypatch)
    binding_id = binding["binding_id"]
    cursor = dict(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    schedule = reports.health(binding_id)["schedule"]
    changed = {**schedule, "start_date": "2099-05-01"}
    registry, calls, writes = runtime.registry_path.read_bytes(), capture.read_bytes(), list(provider.writes)
    with pytest.raises(PendingStewardReportError):
        reports.configure(binding_id, operation="enable", schedule=changed)
    assert runtime.registry_path.read_bytes() == registry and capture.read_bytes() == calls
    assert reports.delivery_current(binding_id, window)

    pause = reports.configure(binding_id, operation="pause")["plan"]
    reports.configure(binding_id, operation="pause", execute=True, expected_plan_id=pause["plan_id"])
    assert transport.steward_reports.reconcile() == 0
    assert provider.writes == writes and capture.read_bytes() == calls
    assert read_periodic_report_publication_cursor(**cursor) is None

    resume = reports.configure(binding_id, operation="enable", schedule=schedule)["plan"]
    reports.configure(binding_id, operation="enable", schedule=schedule, execute=True, expected_plan_id=resume["plan_id"])
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(binding_id)["publication_verified"]
    assert read_periodic_report_publication_cursor(**cursor)["covered_until"] == window["due_at"]
    sent = list(provider.writes)
    assert len(sent) > len(writes)
    assert transport.steward_reports.reconcile() == 0
    assert provider.writes == sent and capture.read_bytes() == calls

    # Publication changes the preview basis even though the schedule is identical again.
    with pytest.raises(ValueError):
        reports.configure(binding_id, operation="pause", execute=True, expected_plan_id=pause["plan_id"])
    assert reports.delivery_current(binding_id, window)
    preview = reports.configure(binding_id, operation="enable", schedule=changed)["plan"]
    result = reports.configure(binding_id, operation="enable", schedule=changed,
        execute=True, expected_plan_id=preview["plan_id"])
    assert result["applied"] and result["report"]["schedule"] == changed


@pytest.mark.parametrize("provider_kind, long_report", [("sqlite", False), ("file", True), ("sqlite", True)])
def test_monitor_report_reconciles_to_chat_root_without_periodic_subscription(
    steward, tmp_path, monkeypatch, provider_kind, long_report,
):
    from datetime import datetime, timedelta, timezone
    import loopx.capabilities.native_chat.steward_monitor as monitor_mod
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor, steward_monitor_delivery_dir
    from loopx.capabilities.native_chat.steward_reports import StewardReports
    from test_native_steward_managed_mode import storage
    from test_native_steward_monitor import edit_local_watch
    from test_steward_generic_monitor_todo import _configure_codex_response

    _, runtime, provider, transport, binding, _, _ = steward
    storage(runtime, provider_kind)

    sid, _ = admit_historical_threaded_lobby(steward, monkeypatch, "Keep steward monitor reports on chat root")

    plan = transport.managed_steward.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = transport.managed_steward.prepare(
        binding["binding_id"],
        session_id=sid,
        execute=True,
        expected_plan_id=plan["plan_id"],
    )["actor"]
    transport.reconcile()
    assert StewardReports(runtime).subscription(binding["binding_id"]) is None
    assert not transport.steward_reports.pending()

    monitor = StewardMonitor(runtime)
    enable_plan = monitor.configure(binding["binding_id"], operation="enable")["plan"]
    monitor.configure(binding["binding_id"], operation="enable", execute=True, expected_plan_id=enable_plan["plan_id"])
    default_watch = monitor.current(actor)
    edit_local_watch(
        runtime,
        actor,
        default_watch["todo_id"],
        "--next-due-at",
        (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat(),
    )

    actions = transport.core.actions
    preview = actions.preview({
        "action_kind": "monitor.create",
        "summary": "Scoped PR monitor for chat_root delivery",
        "normalized_parameters": {
            "goal_id": actor["goal_id"],
            "agent_id": actor["agent_id"],
            "target": "Report matching PRs directly to chat_root.",
            "target_key": "steward-chat-root-pr-monitor",
            "task_repository": "acme/widgets",
            "cadence": "every_hour",
            "timezone": "UTC",
            "stop_condition": "watch_only",
            "signal_scope": {
                "schema_version": "steward_signal_monitor_scope_v0",
                "include_portfolio": False,
                "include_inbox": False,
                "pr_filter": {"exclude_drafts": True},
            },
        },
        "context": {"kind": "goal", "goal_id": actor["goal_id"]},
        "idempotency_key": "create-chat-root-pr-monitor",
    })
    created_todo_id = actions.apply(preview["proposal_id"])["proposal"]["receipt"]["resource_ids"]["todo_id"]
    edit_local_watch(
        runtime,
        actor,
        created_todo_id,
        "--next-due-at",
        (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
    )

    monkeypatch.setattr(monitor_mod, "_observe_github_repository_prs", lambda repo: {
        "status": "ok",
        "repository": repo,
        "items": [{"number": 42, "title": "Ready PR", "isDraft": False, "updatedAt": "2026-11-20T00:00:00Z"}],
    })
    poll_turns = pump_steward_monitors(runtime)
    assert len(poll_turns) == 1
    assert finish(runtime, poll_turns[0])["status"] == "completed"

    report_md = "## 合并候选\n- PR #42 Ready PR"
    if long_report:
        rows = [
            f"- https://github.com/acme/widgets/pull/{i} — wave {i // 10}: " + "先核验依赖和冲突，再按顺序逐项合并。" * 5
            for i in range(1, 213)
        ]
        sections = ["\n".join(rows[:106]), "\n".join(rows[106:])]
        report_md = "\n".join(sections)
        assert len(report_md) > 24000
    _configure_codex_response(runtime, sid, {
        "result_kind": "validated_completion",
        "classification": "steward_scoped_pr_report",
        "summary": "Delivered aggregated report.",
        "next_action": "Wait for next poll.",
        "evidence": ["PR #42 ready"],
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "work_evidence": ["Aggregated PR #42"],
        "validation_evidence": ["Scoped snapshot confirmed"],
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Monitor report delivery.",
        "steward_owner_report": {"markdown_parts": sections} if long_report else report_md,
    })

    runtime._steward_monitor_next_check.clear()
    adv_turns = pump_steward_monitors(runtime)
    assert len(adv_turns) == 1
    adv_done = finish(runtime, adv_turns[0])
    assert adv_done["status"] == "completed", adv_done
    assert adv_done["response"]["steward_owner_report_queued"] is True

    assert transport.steward_reports.pending() is True
    before_writes = len(provider.writes)
    before_topic = len(provider.topic_writes)
    delivery_path = steward_monitor_delivery_dir(runtime.coordination_runtime_root, actor["goal_id"]) / f"{adv_turns[0]['turn_id']}.json"
    assert adv_done["response"]["message"] == report_md
    queued = json.loads(delivery_path.read_text())
    assert queued["markdown"] == report_md
    if long_report:
        for change in ({"markdown": "altered"}, {"turn_instance_id": "another-turn"}, {"session_id": "other"}):
            delivery_path.write_text(json.dumps({**queued, **change}))
            assert transport.steward_reports.reconcile() == 0
            assert len(provider.writes) == before_writes
        delivery_path.write_text(json.dumps(queued))
        provider.verify_replies = False
        assert transport.steward_reports.reconcile() == 0
        assert len(provider.writes) == before_writes + 1
        assert json.loads(delivery_path.read_text())["delivery_status"] == "unconfirmed"
        provider.verify_replies = True
        with monkeypatch.context() as paused:
            paused.setattr(transport.steward_reports.reports, "selected", lambda *_: {"binding": {"enabled": False}})
            assert transport.steward_reports.reconcile() == 0
            assert len(provider.writes) == before_writes + 1
        assert LarkStewardReports(transport).reconcile() == 1
        assert len(provider.writes) > before_writes + 1
    else:
        assert transport.steward_reports.reconcile() == 1
        assert len(provider.writes) == before_writes + 1
    assert len(provider.topic_writes) == before_topic
    received = []
    for n in range(before_writes, len(provider.writes)):
        sent_message = provider.messages[f"om_out_{n}"]
        assert sent_message["chat_id"] == "oc_steward_app"
        assert not sent_message.get("parent_id")
        text = json.loads(sent_message["body"]["content"])["zh_cn"]["content"][0][0]["text"]
        if long_report:
            header = f"（{n - before_writes + 1}/{len(provider.writes) - before_writes}）\n\n"
            assert text.startswith(header)
            text = text.removeprefix(header)
            assert text.startswith("- https://github.com/acme/widgets/pull/")
        received.append(text)
    # The provider strips the trailing newline at each message boundary.
    assert "\n".join(received) == report_md
    record = json.loads(delivery_path.read_text(encoding="utf-8"))
    assert record["delivery_status"] == "delivered"
    assert transport.steward_reports.pending() is False
    writes_snapshot = list(provider.writes)
    assert LarkStewardReports(transport).reconcile() == 0
    assert provider.writes == writes_snapshot

    if long_report:
        # A distinct committed Turn may legitimately produce identical Markdown.
        # Body-only deduplication would silently drop this second delivery.
        from test_steward_generic_monitor_todo import _mark_watch_due

        _mark_watch_due(runtime, actor, created_todo_id)
        monkeypatch.setattr(monitor_mod, "_observe_github_repository_prs", lambda repo: {
            "status": "ok", "repository": repo,
            "items": [{"number": 43, "title": "New PR", "isDraft": False, "updatedAt": "2026-11-21T00:00:00Z"}],
        })
        runtime._steward_monitor_next_check.clear()
        assert finish(runtime, pump_steward_monitors(runtime)[0])["status"] == "completed"
        runtime._steward_monitor_next_check.clear()
        next_turn, = pump_steward_monitors(runtime)
        assert next_turn["turn_id"] != adv_turns[0]["turn_id"]
        assert finish(runtime, next_turn)["response"]["message"] == report_md
        assert transport.steward_reports.reconcile() == 1
        assert len(provider.writes) - len(writes_snapshot) == len(received)
        assert transport.steward_reports.reconcile() == 0
        assert len(provider.writes) - len(writes_snapshot) == len(received)
