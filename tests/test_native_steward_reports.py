"""Original Chat + real calendar/Todo/Turn/report owners; synthetic model/Lark.

These tests certify mechanics and original-audience readback, not the quality
of a live Agent's report or a natural production deadline.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import inspect
import json
from pathlib import Path

import pytest

from test_native_steward_managed_mode import original, storage
from test_native_steward_private import steward as steward_fixture, finish
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from loopx.capabilities.native_chat.steward_monitor import pump_steward_monitors
from loopx.capabilities.native_chat.steward_reports import ManagedSessionReports, StewardReports
from loopx.capabilities.periodic_report.cadence_journal import read_cadence_journal
from loopx.capabilities.periodic_report.private_generation import attempt_directory, validate_private_generation
from loopx.capabilities.periodic_report.incremental import read_periodic_report_publication_cursor

steward = steward_fixture


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    """Share one disposable SQLite-enabled Effect runtime across this module."""
    with managed_module_sqlite_runtime(tmp_path_factory, "native-steward-reports-runtime"):
        yield


def configured_local_report(steward, tmp_path, monkeypatch, provider="sqlite", start_date="2001-01-01", *, review_required=False):
    """An ordinary local Goal/Agent Session, with no report-enabled private binding."""
    from loopx.agent_registry import load_goal_from_registry
    from loopx.configure_goal import configure_goal
    from test_native_steward_turn_host import cli
    store, runtime, _, _, binding, capture, _ = steward
    sid, managed = original(steward)
    storage(runtime, provider)
    plan = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=plan["plan_id"], execute=True)["actor"]
    workspace = Path(load_goal_from_registry(runtime.registry_path, actor["goal_id"])["repo"])
    session, _ = runtime.open_session(goal_id=actor["goal_id"], agent_id="codex", work_dir=workspace,
        objective="Report this Goal's original evidence", channel_id=f"goal.{actor['goal_id']}",
        mode="new", managed_agent_id=actor["agent_id"])
    task = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
        "--claimed-by", actor["agent_id"], "--text", "Keep this original work and its evidence visible.",
        "--action-kind", "inspect", "--execute")
    schedule = {"schema_version": "periodic_report_schedule_v0", "schedule_id": "local-report",
        "timezone": "UTC", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "start_date": start_date}
    config = {"enabled": True, "profile_preset": "weekly-progress", "route_ref": "managed-session:" + session["session_id"],
        "timezone": "UTC", "schedule": schedule}
    if review_required:
        config.update(review_required=True, timezone="Asia/Shanghai")
        schedule.update(timezone="Asia/Shanghai", rrule="FREQ=DAILY;BYHOUR=8;BYMINUTE=30")
    assert configure_goal(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        periodic_report_configuration=config, execute=True)["ok"]
    return session, ManagedSessionReports(runtime), config, task["todo_id"]


@pytest.mark.parametrize(("provider", "route"), [
    ("file", "reviewed"), ("sqlite", "reviewed"), ("sqlite", "direct"),
])
def test_report_publication_recovery(steward, tmp_path, monkeypatch, provider, route):
    """Recover one generation through successive interruptions without repeating effects."""
    from loopx.capabilities.periodic_report import incremental, review
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore
    from tests.control_plane.test_quota_settlement_cli import _spend_run_count

    expected = json.loads((Path(__file__).parent / "verify_tree/steward_publication.json").read_text())[route]
    queued = route == "reviewed"
    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch, provider, review_required=queued)
    store, runtime, bot, _, _, capture, _ = steward
    sid, goal = session["session_id"], session["goal_id"]
    scope = dict(runtime_root=reports.root, goal_id=goal)
    install_model(steward, tmp_path, sid)
    runtime.project_contexts.conversation_bindings = None
    before = capture.read_bytes()
    spend = _spend_run_count(reports.root, goal_id=goal)
    writes = list(bot.writes)

    @contextmanager
    def interrupt(stage):
        if stage == "review_reply_lost":
            module, name = review, "request_report_review"
        else:
            module, name = incremental, "commit_periodic_report_publication_cursor"
        commit = getattr(module, name)
        attempts = 0

        def interrupted(**kwargs):
            nonlocal attempts
            attempts += 1
            if stage != "before_cursor":
                commit(**kwargs)
            raise OSError("Synthetic report publication interrupted")

        with monkeypatch.context() as failure:
            failure.setattr(module, name, interrupted)
            yield
        assert attempts == 1, stage

    initial = "review_reply_lost" if queued else "cursor_reply_lost"
    with interrupt(initial):
        turns = pump_steward_monitors(runtime)
        assert len(turns) == 1
        first = finish(runtime, turns[0])
    assert first["status"] == "failed"
    turn = store.load_turn(sid, first["turn_id"])
    calls = capture.read_bytes()
    assert calls.startswith(before)
    requests = calls[len(before):].splitlines()
    assert sum(json.loads(line)["method"] == "turn/start" for line in requests) == 1
    window = read_cadence_journal(**scope)["window"]
    folder = attempt_directory(reports.root, window)
    generation = validate_private_generation(folder)["generation_id"]
    body = (folder / "report.md").read_text(encoding="utf-8")
    assert turn and body.strip()
    persisted = {}

    def check(current, stage):
        assert validate_private_generation(folder)["generation_id"] == generation
        assert current.load_turn(sid, first["turn_id"]) == turn
        assert capture.read_bytes() == calls and bot.writes == writes
        reviews = review.report_review_inventory(**scope, registry_path=runtime.registry_path)
        messages = [row for row in current.messages(sid) if row["text"] == body]
        cursor = read_periodic_report_publication_cursor(**scope, agent_id=session["managed_agent_id"])
        assert {
            "reviews": len(reviews), "messages": len(messages), "cursor": cursor is not None,
            "debits": _spend_run_count(reports.root, goal_id=goal) - spend,
        } == expected[stage]
        if reviews:
            item = reviews[0]
            assert item["status"] == "open"
            readback = review.read_report_review(**scope, registry_path=runtime.registry_path, todo_id=item["todo_id"])
            assert readback["generation_id"] == generation and readback["source_session_id"] == sid
        if messages:
            message = messages[0]
            assert message["role"] == "agent" and message["turn_id"] == first["turn_id"]
        if cursor is not None:
            assert cursor["generation_id"] == generation and cursor["covered_until"] == window["due_at"]
        identities = {
            "review": reviews[0]["todo_id"] if reviews else None,
            "message": messages[0]["message_id"] if messages else None,
            "cursor": cursor,
        }
        for key, value in identities.items():
            if value is not None:
                persisted.setdefault(key, value)
                assert value and persisted[key] == value, (stage, key)

    check(store, initial)
    runtime.close()

    def restart():
        return closing(ChatRuntimeController(store=ChatSessionStore(store.root.parent), codex_bin=runtime.codex_bin,
            registry_path=runtime.registry_path, project_contexts=runtime.project_contexts))

    if queued:
        for stage in ("before_cursor", "cursor_reply_lost"):
            with restart() as restarted:
                with interrupt(stage):
                    assert not pump_steward_monitors(restarted)
                check(restarted.store, stage)
    with restart() as restarted:
        for _ in range(2):
            assert not pump_steward_monitors(restarted)
            check(restarted.store, "recovered")
            health = ManagedSessionReports(restarted).health(sid)
            assert health["publication_verified"] and health["report_message_id"] == persisted["message"]


def test_window_lookup_uses_the_goal_of_each_resolved_subscription(steward, monkeypatch):
    from datetime import timezone
    from loopx.capabilities.native_chat import steward_reports
    from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window

    _, runtime, _, _, binding, _, _ = steward
    reports = StewardReports(runtime)
    owner = binding["binding_id"]
    schedule = {"schema_version": "periodic_report_schedule_v0", "schedule_id": "daily-report",
        "timezone": "UTC", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "start_date": "2001-01-01"}
    actor = {"goal_id": "first", "source_ref": "a" * 24}
    config = {"enabled": True, "profile_preset": "portfolio-progress", "schedule": schedule,
        "route_ref": reports.route_ref(binding, actor), "timezone": "UTC"}

    # Simulate a different selection becoming visible during the registry read.
    def load_and_rebind(_path, goal_id):
        actor["goal_id"] = "second"
        return {"id": goal_id, "control_plane": {"periodic_report": config}}

    monkeypatch.setattr(reports, "selected", lambda _: {"binding": binding, "actor": dict(actor)})
    monkeypatch.setattr(steward_reports, "load_goal_from_registry", load_and_rebind)
    for goal_id in ("first", "second"):
        actor["goal_id"] = goal_id
        admit_cadence_window(runtime_root=reports.root, goal_id=goal_id, agent_id="reporter",
            subscription=reports.subscription(owner), now=datetime.now(timezone.utc))

    actor["goal_id"] = "first"
    for expected in ("first", "second"):
        subscription, window = reports.current_window(owner)
        assert subscription["goal_id"] == window["goal_id"] == expected
        assert subscription["effective_revision"] == window["subscription_revision"]


def test_local_report_rejects_source_substitution_before_original_model(steward, tmp_path, monkeypatch):
    from datetime import timezone

    from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window
    from loopx.capabilities.periodic_report.pending_intent import _canonical_digest
    from loopx.chat.manager import session_reporting_text
    from loopx.registry import atomic_write_json

    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch)
    store, _, bot, _, _, capture, _ = steward
    sid = session["session_id"]
    # Admit the real window without launching a competing report Turn.
    messages, calls, writes = store.messages(sid), capture.read_bytes(), list(bot.writes)
    actor = reports.selected(sid)["actor"]
    window = admit_cadence_window(
        runtime_root=reports.goal_runtime_root(actor["goal_id"]),
        goal_id=actor["goal_id"], agent_id=actor["agent_id"],
        subscription=reports.subscription(sid), now=datetime.now(timezone.utc),
    )["window"]
    request = {"actor": actor, "report_window_id": window["window_id"]}
    # The local Session must fall back to its shipped rules without a workspace override.
    workspace = Path(actor["workspace_path"]).resolve()
    assert workspace.is_relative_to(tmp_path.resolve())
    (workspace / "REPORTING.md").unlink(missing_ok=True)
    reports.prepare(request, None)
    folder = attempt_directory(reports.root, window)
    original_source = (folder / "source.json").read_bytes()
    editorial = json.loads((folder / "editorial-request.json").read_text())
    assert editorial["reporting"] == session_reporting_text()
    editorial["facts"][0]["source_ref"] = "https://example.org/not-in-the-original-goal"
    editorial["request_digest"] = _canonical_digest({k: v for k, v in editorial.items() if k != "request_digest"})
    atomic_write_json(folder / "editorial-request.json", editorial)
    with pytest.raises(ValueError, match="facts do not match"):
        reports.prepare(request, None)
    assert (folder / "source.json").read_bytes() == original_source
    assert not (folder / "private-generation.json").exists()
    assert store.messages(sid) == messages and capture.read_bytes() == calls and bot.writes == writes


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_local_agent_calendar_report_uses_original_worker_and_verified_core_return(steward, tmp_path, monkeypatch, provider):
    from test_native_steward_turn_host import cli
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    session, reports, _, task_id = configured_local_report(steward, tmp_path, monkeypatch, provider)
    store, runtime, bot, _, _, capture, _ = steward
    sid = session["session_id"]
    # One selection must never pair the original Session with an actor from
    # a replacement Goal. The next selection must observe the change.
    load = store.load_session
    original = load(sid)
    replacement = {**original, "goal_instance_id": "ginst_" + "a" * 32}
    versions = iter([original])

    def changing_session(session_id):
        return next(versions, replacement) if session_id == sid else load(session_id)

    with monkeypatch.context() as change:
        change.setattr(store, "load_session", changing_session)
        selected = reports.selected(sid)
        assert selected["session"] == original
        assert selected["actor"]["goal_instance_id"] == original.get("goal_instance_id")
        with pytest.raises(ValueError, match="Session identity"):
            reports.selected(sid)

    recorded_reference = "https://example.org/review/42"
    cli(runtime, "todo", "update", "--goal-id", session["goal_id"], "--todo-id", task_id,
        "--agent-id", session["managed_agent_id"], "--evidence", recorded_reference)
    with monkeypatch.context() as changed_source:
        changed_source.setattr(inspect, "getsource", lambda *_: "not the imported model callable")
        install_model(steward, tmp_path, sid)
    helper = tmp_path / "report_model.py"
    helper.write_text(helper.read_text().replace('ref = request["facts"][0]["source_ref"]',
        "ref = " + repr(recorded_reference)))
    # A host's default codec must not decide how frozen Chinese artifacts read.
    real_read_text = Path.read_text
    def host_codec_read_text(path, *args, **kwargs):
        if path.name in {"editorial-request.json", "publication-candidate.json", "source.json", "report.md"} and not args and "encoding" not in kwargs:
            kwargs["encoding"] = "ascii"
        return real_read_text(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_text", host_codec_read_text)
    # This local report neither consumes nor borrows the private provider.
    runtime.project_contexts.conversation_bindings = None
    before, calls, writes = store.messages(sid), capture.read_bytes(), list(bot.writes)
    turns = pump_steward_monitors(runtime)
    assert len(turns) == 1
    result = finish(runtime, turns[0])
    assert result["status"] == "completed", result
    native = result["response"]["native_loopx"]
    assert native["status"] == "committed", native
    assert result["response"]["periodic_report"]["delivery_verified"]
    window = read_cadence_journal(runtime_root=reports.root, goal_id=session["goal_id"])["window"]
    folder = attempt_directory(reports.root, window)
    frozen = json.loads((folder / "editorial-request.json").read_text(encoding="utf-8"))
    source = json.loads((folder / "source.json").read_text(encoding="utf-8"))
    assert frozen["destination"] == "original_managed_session_full_body"
    assert source["goal_id"] == session["goal_id"] and source["complete_native_task_read"]
    assert task_id in {row["todo_id"] for row in source["rows"]}
    citation = next(fact for fact in frozen["facts"] if fact["source_ref"] == recorded_reference)
    assert citation["status"] == "unverified" and "todo:" + task_id in citation["summary"]
    assert frozen["actual_work_window"]["end_at"] == window["due_at"]
    assert datetime.fromisoformat(window["due_at"]) - datetime.fromisoformat(window["start_at"]) == timedelta(days=1)
    body = (folder / "report.md").read_text(encoding="utf-8")
    assert f"]({recorded_reference})" in body
    bundle = json.loads((folder / "generation-bundle.json").read_text(encoding="utf-8"))
    assert all(recorded_reference in artifact["content"] for artifact in bundle["artifacts"])
    messages = store.messages(sid)
    assert messages[:len(before)] == before
    returned = [row for row in messages if row["role"] == "agent" and row["text"] == body]
    assert len(returned) == 1 and returned[0]["turn_id"] == result["turn_id"]
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=session["goal_id"], agent_id=session["managed_agent_id"])
    assert cursor["generation_id"] == validate_private_generation(folder)["generation_id"]
    assert cursor["covered_until"] == window["due_at"] and reports.health(sid)["publication_verified"]
    rows = StewardMonitor(runtime).todos(result["loopx_request"]["actor"])
    assert next(row for row in rows if row["todo_id"] == result["loopx_request"]["todo_id"])["status"] == "done"
    assert next(row for row in rows if row["todo_id"] == task_id)["status"] == "open"
    assert bot.writes == writes
    after_calls = capture.read_bytes()
    assert sum(json.loads(line).get("method") == "turn/start" for line in after_calls[len(calls):].splitlines()) == 1
    assert not pump_steward_monitors(runtime)
    assert reports.publish(sid, window)
    assert store.messages(sid) == messages and capture.read_bytes() == after_calls
    inspected = ManagedSessionTurn(runtime).inspect(sid)
    assert inspected["report"]["publication_verified"] and inspected["available"]
    assert inspected["report"]["report_message_id"] == returned[0]["message_id"]
    # A publication cursor alone cannot offer a body that is no longer readable.
    with monkeypatch.context() as unreadable_body:
        unreadable_body.setattr(store, "messages", lambda *_: [row for row in messages
            if row["message_id"] != returned[0]["message_id"]])
        unavailable = reports.health(sid)
        assert not unavailable["publication_verified"] and unavailable["report_message_id"] is None


def test_local_cancel_retires_only_a_known_failed_window_after_verified_apply(steward, tmp_path, monkeypatch):
    from datetime import timezone
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.capabilities.native_chat.steward_reports import session_report_configuration_guard
    from loopx.capabilities.periodic_report import cadence_runtime
    from loopx.configure_goal import configure_goal
    import loopx.capabilities.native_chat.steward_reports as report_host
    session, reports, config, _ = configured_local_report(steward, tmp_path, monkeypatch)
    store, runtime, bot, _, _, capture, _ = steward
    sid, goal_id = session["session_id"], session["goal_id"]
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)
    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    install_model(steward, tmp_path, sid)
    model = tmp_path / "report_model.py"
    valid = model.read_text()
    model.write_text(valid.replace('"request_digest": request["request_digest"]', '"request_digest": "known-invalid"'))
    failed = finish(runtime, pump_steward_monitors(runtime)[0])
    assert failed["response"]["native_loopx"]["status"] == "failed"
    journal = read_cadence_journal(runtime_root=reports.root, goal_id=goal_id)
    folder = attempt_directory(reports.root, journal["window"])
    artifacts = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    calls, writes, registry = capture.read_bytes(), list(bot.writes), runtime.registry_path.read_bytes()
    assert not (folder / "private-generation.json").exists()
    # Preview and an apply that fails before verified readback cannot cancel.
    with session_report_configuration_guard(runtime, goal_id, None) as after_apply:
        assert callable(after_apply)
        with pytest.raises(ValueError, match="not cleared"):
            after_apply()
    with pytest.raises(OSError, match="write unavailable"):
        with session_report_configuration_guard(runtime, goal_id, None):
            raise OSError("Synthetic settings write unavailable")
    assert read_cadence_journal(runtime_root=reports.root, goal_id=goal_id) == journal
    assert runtime.registry_path.read_bytes() == registry
    # Existing generation/unknown-delivery evidence must still prevent clear.
    for name in ["private-generation.json", "private-delivery.json"]:
        retained = folder / name
        retained.write_text("{}")
        with pytest.raises(ValueError, match="requires verified delivery"):
            with session_report_configuration_guard(runtime, goal_id, None):
                pytest.fail("an existing effect must not be cancelled as a generation failure")
        retained.unlink()
    with session_report_configuration_guard(runtime, goal_id, None) as after_apply:
        assert callable(after_apply)
        assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
            clear_periodic_report_configuration=True, execute=True)["ok"]
        after_apply()
    retired = read_cadence_journal(runtime_root=reports.root, goal_id=goal_id)
    assert retired["retirement"]["source_receipt_id"] == failed["turn_id"]
    assert retired["publication"] is None
    task = next(row for row in StewardMonitor(runtime).todos(failed["loopx_request"]["actor"])
        if row["todo_id"] == failed["loopx_request"]["todo_id"])
    assert task["status"] == "blocked" and not task.get("done")
    assert capture.read_bytes() == calls and bot.writes == writes
    assert store.load_turn(sid, failed["turn_id"]) == failed
    assert {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()} == artifacts
    assert read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=goal_id,
        agent_id=session["managed_agent_id"]) is None
    with session_report_configuration_guard(runtime, goal_id, None) as after_apply:
        assert after_apply is None
    # The old failed attempt stays retired; a new independent period works.
    with session_report_configuration_guard(runtime, goal_id, config) as after_apply:
        assert after_apply is None
        assert configure_goal(registry_path=runtime.registry_path, goal_id=goal_id,
            periodic_report_configuration=config, execute=True)["ok"]
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert capture.read_bytes() == calls
    model.write_text(valid)
    point += timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    completed = finish(runtime, pump_steward_monitors(runtime)[0])
    assert completed["turn_id"] != failed["turn_id"]
    assert completed["response"]["native_loopx"]["status"] == "committed"
    assert reports.health(sid)["publication_verified"]
    assert store.load_turn(sid, failed["turn_id"]) == failed
    assert bot.writes == writes


@pytest.mark.parametrize("phase,expected_status", [
    ("preview", 201), ("stale", 409), ("write_failure", 500), ("readback_failure", 500), ("applied", 200),
])
def test_settings_retirement_runs_after_verified_apply_before_the_http_receipt(monkeypatch, phase, expected_status):
    from contextlib import contextmanager
    from test_chat_goal_configuration_api import _PeriodicClearHandler
    import loopx.capabilities.native_chat.steward_reports as report_host
    body = {"goal_id": "goal-example", "capability_id": "periodic_report", "configuration": None}
    preview = _PeriodicClearHandler(body)
    preview._goal_configuration_update(execute=False)
    revision = preview.responses[0]["plan_revision"]
    handler = _PeriodicClearHandler(body if phase == "preview" else
        {**body, "expected_plan_revision": "stale" if phase == "stale" else revision})
    handler.server.runtime_controller = object()
    calls = []

    @contextmanager
    def guarded_clear(_controller, goal_id, proposed):
        assert goal_id == "goal-example" and proposed is None
        def retire():
            assert not handler.override_present and not handler.responses
            calls.append("retired")
        yield retire
    monkeypatch.setattr(report_host, "session_report_configuration_guard", guarded_clear)
    if phase == "write_failure":
        writer = handler._goal_configuration_writer()
        monkeypatch.setattr(handler, "_goal_configuration_writer", lambda: lambda **kwargs:
            {**writer(**kwargs), **({"ok": False} if kwargs["execute"] else {})})
    if phase == "readback_failure":
        monkeypatch.setattr(handler, "_goal_configuration_readback_matches", lambda *_: False)
    handler._goal_configuration_update(execute=phase != "preview")
    assert handler.responses[0]["status_code"] == expected_status
    assert calls == (["retired"] if phase == "applied" else [])


def configured(steward, tmp_path, monkeypatch, provider="sqlite", start_date="2001-01-01"):
    store, runtime, _, transport, binding, capture, _ = steward
    sid, managed = original(steward)
    storage(runtime, provider)
    preview = managed.prepare(binding["binding_id"], session_id=sid)["plan"]
    actor = managed.prepare(binding["binding_id"], session_id=sid, execute=True,
        expected_plan_id=preview["plan_id"])["actor"]
    transport.reconcile()
    reports = StewardReports(runtime)
    schedule = {"schema_version": "periodic_report_schedule_v0", "schedule_id": "daily-report",
        "timezone": "UTC", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "start_date": start_date}
    before = runtime.registry_path.read_bytes(), store.messages(sid), capture.read_bytes()
    preview = reports.configure(binding["binding_id"], operation="enable", schedule=schedule)
    assert before == (runtime.registry_path.read_bytes(), store.messages(sid), capture.read_bytes())
    assert not preview["applied"] and preview["plan"]["configuration"]["schedule"] == schedule
    result = reports.configure(binding["binding_id"], operation="enable", schedule=schedule,
        execute=True, expected_plan_id=preview["plan"]["plan_id"])
    assert result["applied"] and result["report"]["enabled"] and not result["model_invoked"]
    return sid, actor, reports, schedule


def fake_report_model(params):
    """A transport-only oracle returns one substantive synthetic Chinese report."""
    import json
    import re
    from pathlib import Path
    prompt = "\n".join(row.get("text", "") for row in params.get("input", []) if isinstance(row, dict))
    match = re.search(r'"editorial_request_path":\s*"([^"\n]+)"', prompt)
    request = json.loads(Path(match[1]).read_text())
    ref = request["facts"][0]["source_ref"]
    sections = [("overview", "全景判断"), ("problem_map", "问题版图"),
        ("causal_analysis", "重点因果下钻"), ("coverage_and_actions", "版本覆盖与处置"), ("next_actions", "下一步")]
    narrative = "本期授权工作已完成来源核查，当前记录仍需区分实际成果、来源缺口和后续行动。任务状态与消息送达分别验证，不能根据一次观察宣告业务完成。"
    response = {"schema_version": "periodic_report_editorial_response_v0",
        "request_digest": request["request_digest"], "language": "zh-CN", "title": "本期授权工作详细汇报",
        "highlights": [{"highlight_id": "coverage", "label": "读取范围", "value": "已核查", "detail": "保留来源缺口", "tone": "neutral"},
            {"highlight_id": "delivery", "label": "送达情况", "value": "待核验", "detail": "生成不代表送达", "tone": "attention"}],
        "sections": [{"section_id": key, "title": title, "items": [
            {"title": title + "与证据边界", "summary": narrative * 4, "source_ref": ref,
                "details": [{"label": "来源", "text": narrative * 4},
                    {"label": "边界", "text": narrative * 4}]}
            for _ in range(6)]} for key, title in sections]}
    return json.dumps({"result_kind": "validated_completion", "classification": "periodic_report_generation",
        "summary": "The original report generation was frozen and independently validated; private delivery remains separate.",
        "next_action": "Retain monitoring and future report windows; verify original private delivery.",
        "delivery_batch_scale": "single_surface", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The original monitoring and reporting route remains active.",
        "work_evidence": ["Frozen report generation and complete report body"],
        "validation_evidence": ["The independent native report validator checks editorial lineage and artifact digests"],
        "editorial_response": response}, ensure_ascii=False)


# Keep the imported oracle stable if a developer edits this file during a run.
# A late inspect.getsource can resolve its old line number into unrelated text.
_REPORT_MODEL_SOURCE = inspect.getsource(fake_report_model)


def install_model(steward, tmp_path, sid, *, result_kind="validated_completion"):
    _, runtime, _, _, _, _, _ = steward
    helper = tmp_path / "report_model.py"
    helper.write_text(_REPORT_MODEL_SOURCE.replace(
        '"result_kind": "validated_completion"', '"result_kind": ' + repr(result_kind)))
    fake = Path(runtime.codex_bin)
    source = fake.read_text().replace('"message": "Runtime response."',
        '"message": __import__("runpy").run_path(' + repr(str(helper)) + ')["fake_report_model"](request["params"])')
    fake.write_text(source)
    runtime.adapters.pop(sid).close_session()  # Resume the same native thread with the synthetic response.


@pytest.fixture
def advance_report_day(monkeypatch):
    from datetime import timezone
    from loopx.capabilities.periodic_report import cadence_runtime
    import loopx.capabilities.native_chat.steward_reports as report_host

    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    def advance(*, days=1):
        nonlocal point
        point += timedelta(days=days)
        return point

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    return advance


def report_recovery_case(route, scenario):
    path = Path(__file__).with_name("verify_tree") / "steward_report_recovery.json"
    return json.loads(path.read_text(encoding="utf-8"))[route][scenario]


@pytest.mark.parametrize("retry", ["refused", "accepted"])
def test_report_quota_failure_continues_once_after_native_no_effects_and_available_allowance(
        steward, tmp_path, monkeypatch, advance_report_day, retry):
    import copy
    import time
    from loopx.chat.agent import CodexChatAgentError
    from loopx.capabilities.native_chat import steward_turn
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    expected = report_recovery_case("quota", retry)
    store, runtime, _, _, _, capture, _ = steward
    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch)
    sid = session["session_id"]
    actor = reports.selected(sid)["actor"]
    install_model(steward, tmp_path, sid)
    calls = []
    real_start = CodexAppServerAdapter.start_turn

    def start(adapter, prompt, event_sink, **usage):
        calls.append(adapter.upstream_thread_id)
        if len(calls) > 1 and retry == "accepted":
            return real_start(adapter, prompt, event_sink, **usage)
        event_sink("turn.started", {"upstream_turn_id": "quota-refused-native-turn"})
        raise CodexChatAgentError("The provider allowance was exhausted.")

    monkeypatch.setattr(CodexAppServerAdapter, "start_turn", start)
    original = finish(runtime, pump_steward_monitors(runtime)[0])
    native = original["response"]["native_loopx"]
    assert native["status"] == "failed" and native["result_kind"] == "host_failure"
    assert native["host_failure"]["kind"] == "unknown"
    original_path = store._turn_path(sid, original["turn_id"])
    journal_path = turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=native["resume_turn_key"])
    frozen = original_path.read_bytes(), journal_path.read_bytes()
    _, window = reports.current_window(sid)
    failed_health = reports.health(sid)
    assert failed_health["execution_failed"] and not failed_health["publication_verified"]
    assert reports._known_generation_failure(actor, window) is None
    # Check the common refusal once, before the two retry paths diverge.
    if retry == "refused":
        for field, value in [("actor", {**actor, "agent_id": "another-agent"}),
                ("work_kind", "monitor"), ("report_window_id", "another-window"),
                ("report_subscription_revision", "another-revision")]:
            foreign = copy.deepcopy(original)
            foreign["loopx_request"][field] = value
            with monkeypatch.context() as changed:
                changed.setattr(steward_turn, "report_turn", lambda *_: foreign)
                assert not reports.health(sid)["execution_failed"]
    assert frozen == (original_path.read_bytes(), journal_path.read_bytes())
    observations = []
    refused_thread = store.load_session(sid)["upstream_thread_id"]
    proof = {"thread_id": refused_thread,
        "turn_id": original["upstream_turn_id"], "only_original_user_item": True,
        "codex_error_info": "usageLimitExceeded", "quota_available": False,
        "quota_observed_at": time.time()}

    def observe(**kwargs):
        observations.append(kwargs)
        return dict(proof) if refused_thread in kwargs["thread_ids"] else None

    monkeypatch.setattr(CodexAppServerAdapter, "failed_request_observation", staticmethod(observe))
    runtime._steward_monitor_next_check.clear()
    assert pump_steward_monitors(runtime) == []  # Reset time alone is not usable quota.
    assert calls == [refused_thread]
    assert observations and not reports.health(sid)["publication_verified"]
    proof.update(quota_available=True, quota_observed_at=time.time())
    runtime._steward_monitor_next_check.clear()
    old_adapter = runtime.adapters[sid]
    continued = pump_steward_monitors(runtime)
    assert len(continued) == 1, ("the original report must not remain stranded after proven quota recovery; "
        f"native contexts observed: {[row['thread_ids'] for row in observations]}")
    result = finish(runtime, continued[0])
    assert runtime.adapters[sid] is not old_adapter
    assert old_adapter.session.process.poll() is not None
    assert store.load_session(sid)["upstream_thread_id"] == refused_thread
    assert result["turn_id"] != original["turn_id"]
    request = result["loopx_request"]
    assert request["report_window_id"] == window["window_id"]
    assert request["todo_id"] == original["loopx_request"]["todo_id"]
    assert request["actor"] == original["loopx_request"]["actor"]
    assert request["turn_instance_id"] == original["loopx_request"]["turn_instance_id"] + ".quota-recovery"
    assert request["report_quota_recovery"]["original_turn_id"] == original["turn_id"]
    assert result["response"]["native_loopx"]["status"] == expected["status"]
    health = reports.health(sid)
    assert health["execution_failed"] is expected["failed"]
    assert health["publication_verified"] is expected["published"]
    assert frozen == (original_path.read_bytes(), journal_path.read_bytes())
    assert observations and all(x["turn_id"] == original["upstream_turn_id"] for x in observations)
    assert all(x["thread_ids"] == [refused_thread] for x in observations)
    assert calls == [refused_thread] * expected["attempts"]
    before = capture.read_bytes(), len(observations), store.messages(sid), list(calls)
    runtime._steward_monitor_next_check.clear()
    assert pump_steward_monitors(runtime) == []
    assert before == (capture.read_bytes(), len(observations), store.messages(sid), calls)
    assert frozen == (original_path.read_bytes(), journal_path.read_bytes())
    if retry == "accepted":
        advance_report_day()
        runtime._steward_monitor_next_check.clear()
        following = pump_steward_monitors(runtime)
        assert len(following) == 1
        next_result = finish(runtime, following[0])
        assert next_result["response"]["native_loopx"]["status"] == "committed", next_result
        assert "report_quota_recovery" not in next_result["loopx_request"]
        assert next_result["loopx_request"]["report_window_id"] != window["window_id"]
        assert len(observations) == before[1]  # A new window does not inherit old recovery.
        assert len(calls) == expected["attempts"] + 1
        assert reports.health(sid)["publication_verified"]
        assert frozen == (original_path.read_bytes(), journal_path.read_bytes())


@pytest.mark.parametrize("replan_outcome", ["settled", "missing_evidence"])
def test_report_pump_replans_only_proven_refusals_and_retains_unknown_work(
        steward, tmp_path, monkeypatch, advance_report_day, replan_outcome):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.configure_goal import configure_goal

    expected = report_recovery_case("replan", replan_outcome)
    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch)
    owner = binding["binding_id"]
    assert configure_goal(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        execution_replan_after_turns=1, execute=True)["ok"]
    install_model(steward, tmp_path, sid)
    assert finish(runtime, pump_steward_monitors(runtime)[0])["response"]["native_loopx"]["status"] == "committed"
    assert transport.steward_reports.reconcile() == 1
    assert reports.health(owner)["publication_verified"]
    _, first_window = reports.current_window(owner)
    first_folder = attempt_directory(reports.root, first_window)
    first_body = (first_folder / "report.md").read_bytes()
    advance_report_day()
    runtime._steward_monitor_next_check.clear()
    rejected = finish(runtime, pump_steward_monitors(runtime)[0])
    refusal = rejected["response"]["native_loopx"]
    assert refusal["error_code"] == "turn_todo_selection_deferred", refusal
    assert refusal["selection_rejection"]["reason_code"] == "autonomous_replan"
    assert refusal["effects"] == {"host_invoked": False, "state_written": False,
        "quota_spent": False, "scheduler_acknowledged": False}
    original_bytes = store._turn_path(sid, rejected["turn_id"]).read_bytes()
    _, second_window = reports.current_window(owner)
    assert second_window["window_id"] != first_window["window_id"]
    # The model is a transport oracle only. Native admission, the persisted
    # missing-baseline trigger, semantic validation and settlement stay real.
    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
        "vision_patch": {"vision_summary": "Maintain the original monitoring and reporting work.",
            "acceptance_summary": "Independently validate each report and its full original private delivery; retain source gaps."},
        "path_delta": {"outcome": "replan", "prior_assumption": "The first report could keep an absent Agent vision unchanged.",
            "observed_reality": "The first report was independently validated and delivered; native governance now requires a persisted baseline.",
            "retained": ["The same subscriptions, report window, original actor and all native tasks."],
            "changed": ["Record the original Agent's evidence-linked continuation before resuming the retained report."],
            "evidence_refs": ["fixture:validated-original-report-and-provider-delivery"]}}
    if replan_outcome == "missing_evidence":
        vision["path_delta"]["evidence_refs"] = []
    replan = {"result_kind": "replan_required", "classification": "original_report_native_replan",
        "summary": "The original reporting route remains active with an evidence-linked baseline.",
        "next_action": "Resume the retained native report task under a fresh exact selection.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "work_evidence": ["The original report generation and independently read original private delivery."],
        "validation_evidence": ["Native semantic validation checks the persisted baseline and current obligation."],
        "path_delta_mode": "material_replan", "agent_vision_json": json.dumps(vision)}
    helper = tmp_path / "report_model.py"
    helper.write_text(_REPORT_MODEL_SOURCE.replace("def fake_report_model(", "def report_only(") +
        "\ndef fake_report_model(params):\n"
        "    import json\n"
        "    prompt = '\\n'.join(row.get('text', '') for row in params.get('input', []) if isinstance(row, dict))\n"
        "    request = json.JSONDecoder().raw_decode(prompt.split('Turn request:', 1)[1].lstrip())[0]\n"
        "    if request.get('detail_ref', {}).get('replan_action_packet'):\n"
        "        result = json.loads(" + repr(json.dumps(replan)) + ")\n"
        "        context = json.JSONDecoder().raw_decode(prompt.split('Steward governance replan context (data):', 1)[1].lstrip())[0]\n"
        "        stride = context['writeback']['stride_control']\n"
        "        if stride['required_on_periodic_review']:\n"
        "            vision = json.loads(result['agent_vision_json'])\n"
        "            vision['stride_decision'] = stride['minimal_example']\n"
        "            result['agent_vision_json'] = json.dumps(vision)\n"
        "        return json.dumps(result)\n"
        "    return report_only(params)\n")
    calls, writes = capture.read_bytes(), list(bot.writes)
    runtime._steward_monitor_next_check.clear()
    resumed = pump_steward_monitors(runtime)
    assert len(resumed) == 1, "The original idle producer must recover its proven pre-execution refusal"
    done = finish(runtime, resumed[0])
    replans = [row["payload"] for row in store.events_after(sid, done["turn_id"], None)
        if row["kind"] == "native_loopx.replan_result"]
    assert len(replans) == 1
    replan_result = replans[0]
    assert done["loopx_request"] == rejected["loopx_request"]
    assert done["turn_id"] != rejected["turn_id"]
    folder = attempt_directory(reports.root, second_window)
    assert replan_result["status"] == expected["status"]
    assert replan_result["result_kind"] == expected["result_kind"]
    assert replan_result["effects"]["state_written"] is expected["state_written"]
    assert replan_result["effects"]["quota_spent"] is expected["quota_spent"]

    def assert_report_state():
        assert store._turn_path(sid, rejected["turn_id"]).read_bytes() == original_bytes
        assert (first_folder / "report.md").read_bytes() == first_body
        assert reports.current_window(owner)[1] == second_window
        task = next(row for row in StewardMonitor(runtime).todos(actor)
            if row["todo_id"] == rejected["loopx_request"]["todo_id"])
        assert task["status"] == expected["todo"]

    assert_report_state()
    if replan_outcome == "missing_evidence":
        assert replan_result["validation_stage"] == "host_result_contract"
        assert not (folder / "private-generation.json").exists()
        assert bot.writes == writes
    else:
        assert done["response"]["native_loopx"]["status"] == "committed"
        assert replan_result["validation"]["summary"] == "independent native semantic replan preview passed"
        assert replan_result["receipt"]["lineage"]["todo_id"] == ""
        assert replan_result["receipt"]["lineage"]["replan_obligation_id"]
        # Attach the commit to the original return reader before delivery.
        runtime._steward_monitor_next_check.clear()
        assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == expected["publications"]
    if replan_outcome == "settled":
        assert reports.health(owner)["publication_verified"]
        body = (folder / "report.md").read_text()
        proof = json.loads((folder / "private-delivery.json").read_text())["deliveries"]["periodic_report." + second_window["window_id"]]
        assert proof["verified"] and proof["text"] == body.strip()
        assert len(bot.writes) > len(writes)  # A full report may span multiple messages.
    else:
        assert bot.writes == writes
    tail = [json.loads(line) for line in capture.read_bytes()[len(calls):].splitlines()]
    assert sum(row.get("method") == "turn/start" for row in tail) == expected["model_calls"]
    assert not any(row.get("method") == "thread/start" for row in tail)
    after = capture.read_bytes(), list(bot.writes)
    for _ in range(2 if replan_outcome == "missing_evidence" else 1):
        runtime._steward_monitor_next_check.clear()
        assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == 0
    assert (capture.read_bytes(), bot.writes) == after
    assert_report_state()


def embedded_report_python(tmp_path, monkeypatch):
    """A real child interpreter without the embedding host's LoopX bootstrap."""
    import subprocess
    import sys
    import os
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import steward_reports
    # A checkout-wide source bootstrap would make this empty child import
    # LoopX even though the real embedding host has not installed it.
    monkeypatch.delenv("PYTHONPATH", raising=False)
    folder = tmp_path / "embedded-python"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(folder)], check=True)
    python = folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    missing = subprocess.run([str(python), "-c", "import loopx"],
        cwd=tmp_path, capture_output=True, text=True)
    assert missing.returncode != 0 and "ModuleNotFoundError" in missing.stderr
    monkeypatch.setattr(steward_reports, "sys", SimpleNamespace(executable=str(python)))




def test_original_frozen_report_recovers_validation_without_repeating_model_or_business(steward, tmp_path, monkeypatch):
    from loopx.cli_commands import turn as turn_command
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.control_plane.turn_driver.journal_store import find_loopx_turn_key_by_settlement_identity, turn_journal_path
    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch)
    install_model(steward, tmp_path, sid)
    embedded_report_python(tmp_path, monkeypatch)
    command = turn_command.handle_turn_command

    def legacy_validator(*args, **kwargs):
        # Seed the exact historical command failure, not a fabricated journal.
        kwargs.pop("native_task_validator", None)
        return command(*args, **kwargs)

    with monkeypatch.context() as historical:
        historical.setattr(turn_command, "handle_turn_command", legacy_validator)
        original = pump_steward_monitors(runtime)[0]
        failed = finish(runtime, original)
    native = failed["response"]["native_loopx"]
    assert native["result_kind"] == "validation_failed" and native["receipt"]["next_phase"] == "validation"
    todo = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == original["loopx_request"]["todo_id"])
    assert todo["status"] == "open"
    key = find_loopx_turn_key_by_settlement_identity(reports.root, goal_id=actor["goal_id"],
        agent_id=actor["agent_id"], todo_id=todo["todo_id"], turn_instance_id=original["loopx_request"]["turn_instance_id"])
    path = turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=key)
    journal = json.loads(path.read_text())
    assert journal["completed_phases"] == ["host_execute", "typed_result"]
    window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    folder = attempt_directory(reports.root, window)
    generation = validate_private_generation(folder)
    body, history, calls, writes = (folder / "report.md").read_bytes(), store.load_turn(sid, original["turn_id"]), capture.read_bytes(), list(bot.writes)
    assert transport.steward_reports.reconcile() == 0
    # The same failed validation must stay pending while its input is corrupt,
    # then recover from the original bytes without generating another report.
    report = folder / "report.md"
    report.write_bytes(body + b"altered")
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == 0
    assert capture.read_bytes() == calls and bot.writes == writes
    assert json.loads(path.read_text()) == journal
    assert not (folder / "private-delivery.json").exists()

    report.write_bytes(body)
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert capture.read_bytes() == calls and bot.writes == writes
    recovered = json.loads(path.read_text())
    assert recovered["status"] == "committed", recovered
    assert recovered["turn_key"] == key and recovered["host_attempt_count"] == journal["host_attempt_count"]
    assert store.load_turn(sid, original["turn_id"]) == history
    task = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == todo["todo_id"])
    assert task["status"] == "done" and task["completion_turn_key"] == original["loopx_request"]["turn_instance_id"]
    events = [row["payload"] for row in store.events_after(sid, original["turn_id"], None)
        if row["kind"] == "native_loopx.result" and row["payload"].get("status") == "committed"]
    assert len(events) == 1 and events[0]["recovery"]["actual"]["host_invoked"] is False
    assert transport.steward_reports.reconcile() == 1
    assert (folder / "report.md").read_bytes() == body
    delivery = json.loads((folder / "private-delivery.json").read_text())
    proof = delivery["deliveries"]["periodic_report." + window["window_id"]]
    assert proof["verified"] and proof["text"] == body.decode().strip()
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    assert cursor["generation_id"] == generation["generation_id"] and cursor["covered_until"] == window["due_at"]
    sent = list(bot.writes)
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime) and transport.steward_reports.reconcile() == 0
    assert capture.read_bytes() == calls and bot.writes == sent


@pytest.mark.parametrize("change", ["removal", "replacement"])
def test_partial_read_coverage_is_not_the_original_report_authorization(steward, tmp_path, monkeypatch, change):
    from loopx.bootstrap import bootstrap_project
    from loopx.capabilities.manager_context import report_source
    from loopx.control_plane.turn_driver.journal_store import find_loopx_turn_key_by_settlement_identity, turn_journal_path
    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch)

    def add_goal(gid):
        project = tmp_path / gid
        project.mkdir()
        assert bootstrap_project(project=project, registry_path=runtime.registry_path,
            runtime_root=runtime.coordination_runtime_root, goal_id=gid,
            objective="Retain this independently authorized synthetic work.", domain="test", role="primary",
            parent_goal_id=None, state_file=None, goal_doc=None, adapter_kind="generic_project_goal_v0",
            adapter_status="connected", next_probe=None, spawn_allowed=False, max_children=0,
            allowed_domains=[], write_scope=[], preserve_todos=True, force=False, dry_run=False,
            sync_global=False)["ok"]

    unread = "unread-authorized-goal"
    add_goal(unread)
    collect = report_source.collect_manager_report_source

    def partial(read, query):
        def source_io(arguments):
            page = read(arguments)
            if arguments["view"] == "portfolio":
                # The actual scoped reader remains authoritative; simulate an
                # oversized/unreadable row, not an authorization or success.
                return {**page, "rows": [r for r in page["rows"] if r.get("goal_id") != unread], "unknown": True}
            return page
        return collect(source_io, query)

    monkeypatch.setattr(report_source, "collect_manager_report_source", partial)
    install_model(steward, tmp_path, sid)
    original = pump_steward_monitors(runtime)[0]
    done = finish(runtime, original)
    assert done["status"] == "completed"
    window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    folder = attempt_directory(reports.root, window)
    source = json.loads((folder / "source.json").read_text())
    request = json.loads((folder / "editorial-request.json").read_text())
    assert unread not in source["goal_ids"] and not source["coverage"]["complete"]
    assert request["authorization_goal_ids"] == sorted([actor["goal_id"], unread])
    frozen = [(folder / name).read_bytes() for name in ["report.md", "source.json", "editorial-request.json"]]
    key = find_loopx_turn_key_by_settlement_identity(reports.root, goal_id=actor["goal_id"],
        agent_id=actor["agent_id"], todo_id=original["loopx_request"]["todo_id"],
        turn_instance_id=original["loopx_request"]["turn_instance_id"])
    path = turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=key)
    journal, history = path.read_bytes(), store.load_turn(sid, original["turn_id"])
    calls, writes = capture.read_bytes(), list(bot.writes)
    contract = Path(__file__).parent / "verify_tree" / "steward_report_grants.json"
    expected = json.loads(contract.read_text(encoding="utf-8"))[change]
    if expected["extend_scope"]:
        add_goal("later-authorized-goal")
    assert reports.delivery_current(binding["binding_id"], window) is expected["before_change"]

    # An unread Goal still belongs to the frozen grant. Neither losing it
    # nor substituting another instance under its name permits delivery.
    before = runtime.registry_path.read_bytes()
    registry = json.loads(before)
    if change == "removal":
        registry["goals"] = [row for row in registry["goals"] if row["id"] != unread]
    else:
        replaced = next(row for row in registry["goals"] if row["id"] == unread)
        replaced["goal_instance_id"] = "ginst_" + "a" * 32
    # Count physical requests before the synthetic provider deduplicates them.
    attempts = []
    changed = json.dumps(registry).encode()
    stop_after = expected["revoke_after_part"]

    def send(args, *a, **kw):
        posting = ("+messages-send" in args or "+messages-reply" in args) and "--dry-run" not in args
        if posting:
            attempts.append(args[args.index("--idempotency-key") + 1])
        result = bot(args, *a, **kw)
        if posting and len(attempts) == stop_after:
            runtime.registry_path.write_bytes(changed)
        return result

    monkeypatch.setattr(transport, "runner", send)
    runtime.registry_path.write_bytes(changed)
    try:
        assert reports.delivery_current(binding["binding_id"], window) is expected["during_change"]
        assert transport.steward_reports.reconcile() == expected["blocked_publications"]
        assert not attempts and bot.writes == writes and capture.read_bytes() == calls
        assert not (folder / "private-delivery.json").exists()
        assert path.read_bytes() == journal
    finally:
        runtime.registry_path.write_bytes(before)

    assert reports.delivery_current(binding["binding_id"], window) is expected["after_restore"]
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert capture.read_bytes() == calls and store.load_turn(sid, original["turn_id"]) == history
    assert [(folder / name).read_bytes() for name in ["report.md", "source.json", "editorial-request.json"]] == frozen
    recovered = json.loads(path.read_text())
    assert recovered["status"] == "committed" and recovered["turn_key"] == key
    scope = dict(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    if stop_after is not None:
        try:
            # Lose the grant just after a successful part. A poll while it
            # remains revoked cannot dispatch a suffix or advance the cursor.
            for _ in range(2):
                assert transport.steward_reports.reconcile() == expected["blocked_publications"]
                assert len(attempts) == len(bot.writes) - len(writes) == stop_after
                assert read_periodic_report_publication_cursor(**scope) is None
                assert path.read_bytes() == journal and capture.read_bytes() == calls
        finally:
            runtime.registry_path.write_bytes(before)

    assert transport.steward_reports.reconcile() == expected["publications"]
    cursor = read_periodic_report_publication_cursor(**scope)
    assert cursor["generation_id"] == validate_private_generation(folder)["generation_id"]
    assert cursor["covered_until"] == window["due_at"]
    assert reports.health(binding["binding_id"])["publication_verified"]
    sent = list(bot.writes)
    assert len(sent) - len(writes) > (stop_after or 0)
    assert transport.steward_reports.reconcile() == expected["replay_publications"]
    assert bot.writes == sent and capture.read_bytes() == calls
    assert len(attempts) == len(set(attempts)) == len(sent) - len(writes)
    assert read_periodic_report_publication_cursor(**scope) == cursor


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("result_kind", ["validated_completion"])
def test_original_due_report_freezes_once_and_returns_full_body_after_native_settlement(steward, tmp_path, monkeypatch, provider, result_kind):
    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
    install_model(steward, tmp_path, sid, result_kind=result_kind)
    calls, writes, history = capture.read_bytes(), list(bot.writes), store.messages(sid)
    assert transport.ingress.observe() == []
    assert transport.ingress.health(binding["binding_id"])["status"] == "verified"
    assert (capture.read_bytes(), bot.writes) == (calls, writes)
    thread = store.load_session(sid)["upstream_thread_id"]
    turns = pump_steward_monitors(runtime)
    assert len(turns) == 1 and turns[0]["session_id"] == sid
    done = finish(runtime, turns[0])
    assert done["status"] == "completed", done
    assert done["response"]["native_loopx"]["status"] == "committed", done
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    task = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == turns[0]["loopx_request"]["todo_id"])
    assert task["status"] == "done"  # Completed generation is not left as tomorrow's backlog.
    journal = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
    window = journal["window"]
    assert datetime.fromisoformat(window["due_at"].replace("Z", "+00:00")) - datetime.fromisoformat(window["start_at"].replace("Z", "+00:00")) == timedelta(hours=24)
    folder = attempt_directory(reports.root, window)
    snapshot = json.loads((folder / "source.json").read_text())
    assert snapshot["coverage"]["goals_in_inventory"] == 1 and snapshot["goal_ids"] == [actor["goal_id"]]
    generation = validate_private_generation(folder)
    assert journal["publication"] is None and read_periodic_report_publication_cursor(
        runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"]) is None
    assert bot.writes == writes  # A frozen generation is not a send.
    assert store.messages(sid)[:len(history)] == history
    assert store.load_session(sid)["upstream_thread_id"] == thread
    native_calls = [json.loads(line) for line in capture.read_bytes()[len(calls):].splitlines()]
    assert sum(call.get("method") == "turn/start" for call in native_calls) == 1
    assert not any(call.get("method") == "thread/start" for call in native_calls)
    # A fresh selection before sending must still match both the Goal and the
    # original source, even when the frozen window and read scope still match.
    owner = binding["binding_id"]
    pair = reports.current_window(owner)
    selected = reports.selected(owner)
    with monkeypatch.context() as patch:
        patch.setattr(reports, "current_window", lambda _: pair)
        for change in ({"source_ref": "b" * 24}, {"goal_id": "other"}):
            replaced = {**selected, "actor": {**selected["actor"], **change}}
            patch.setattr(reports, "selected", lambda _, row=replaced: row)
            assert not reports.delivery_current(owner, window)
    assert reports.delivery_current(owner, window)
    assert bot.writes == writes
    assert transport.steward_reports.reconcile() == 1
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    assert cursor["generation_id"] == generation["generation_id"] and cursor["covered_until"] == window["due_at"]
    body = (folder / "report.md").read_text()
    assert done["response"]["message"] == body and "全景判断" in body and "重点因果下钻" in body
    delivery = json.loads((folder / "private-delivery.json").read_text())
    assert delivery["delivery_status"] == "delivered"
    proof = delivery["deliveries"]["periodic_report." + window["window_id"]]
    assert proof["verified"] and proof["text"] == body.strip()
    assert len(body.encode()) > 40000  # Exercise the original multipart full-body sender.
    after = capture.read_bytes(), list(bot.writes)
    assert transport.ingress.observe() == []
    assert transport.ingress.health(binding["binding_id"])["status"] == "verified"
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == 0
    assert after == (capture.read_bytes(), bot.writes)


@pytest.mark.parametrize("provider", ["sqlite"])
def test_report_source_revoked_during_collection_never_enters_native_execution(steward, tmp_path, monkeypatch, provider):
    _, runtime, bot, _, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
    install_model(steward, tmp_path, sid)
    prepare = StewardReports.prepare

    def revoked(self, *args, **kwargs):
        result = prepare(self, *args, **kwargs)
        bot.owner_ready = False
        return result

    monkeypatch.setattr(StewardReports, "prepare", revoked)
    before = capture.read_bytes()
    done = finish(runtime, pump_steward_monitors(runtime)[0])
    assert done["status"] == "failed", done
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert not any(row.get("method") == "turn/start" for row in calls)
    assert not list((reports.root / "goals" / actor["goal_id"] / "turns").glob("*.json"))
    assert not reports.health(binding["binding_id"]).get("publication_verified")


def test_report_configuration_fails_closed_on_original_source_changes(steward, tmp_path, monkeypatch):
    _, runtime, provider, transport, binding, capture, _ = steward
    _, _, reports, _ = configured(steward, tmp_path, monkeypatch, start_date="2099-05-01")
    binding_id = binding["binding_id"]
    preview = reports.configure(binding_id, operation="pause")
    plan_id = preview["plan"]["plan_id"]
    before, calls, writes = runtime.registry_path.read_bytes(), capture.read_bytes(), list(provider.writes)

    def refused(expected_plan_id):
        with pytest.raises((ValueError, StopIteration)):
            reports.configure(binding_id, operation="pause", execute=True, expected_plan_id=expected_plan_id)
        assert runtime.registry_path.read_bytes() == before and capture.read_bytes() == calls
        assert provider.writes == writes

    refused("stale")
    provider.owner_ready = False
    refused(plan_id)
    provider.owner_ready = True
    assert reports.configure(binding_id, operation="pause")["plan"]["plan_id"] == plan_id
    transport.bindings.disconnect(binding_id, expected_revision=transport.bindings.read()["revision"])
    refused(plan_id)


def test_finite_completion_is_opt_in_and_other_host_prompts_and_results_are_unchanged():
    from loopx.control_plane.turn_driver.host_candidate import render_prompt, build_result
    authority = {"primary_action": "Inspect an authorized bounded artifact.", "write_scope": []}
    assert render_prompt(authority) == render_prompt(authority, allow_completion=False)
    assert "validated_completion |" not in render_prompt(authority)
    assert "validated_completion |" in render_prompt(authority, allow_completion=True)
    request = {"turn_key": "opaque-original-turn"}
    candidate = {"result_kind": "validated_progress", "classification": "bounded_observation",
        "summary": "A bounded source was independently read.", "next_action": "Retain the original task."}
    assert build_result(request, candidate) == build_result(request, candidate, allow_completion=True)
    completion = {**candidate, "result_kind": "validated_completion"}
    assert build_result(request, completion)["result_kind"] == "wait"
    assert build_result(request, completion, allow_completion=True)["result_kind"] == "validated_completion"


def _setup_missed_report_failure(steward, tmp_path, monkeypatch, provider, local_session, native_status="failed"):
    from datetime import timezone
    from loopx.capabilities.native_chat import steward_reports as report_host
    from loopx.capabilities.periodic_report.cadence_journal import cadence_journal_path
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path

    clock = {"now": datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=5)}

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            point = clock["now"]
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    store, runtime, bot, transport, binding, capture, _ = steward
    if local_session:
        session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch, provider)
        sid = owner = session["session_id"]
        actor = reports.selected(sid)["actor"]
    else:
        sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
        owner = binding["binding_id"]
    install_model(steward, tmp_path, sid)
    # An actual stdio peer acknowledges the report Turn, then either sends a
    # typed terminal failure or loses its connection while still running.
    # Its persisted inventory is served by the later read-only control peer.
    fake = Path(runtime.codex_bin)
    source = fake.read_text()
    fail_once = tmp_path / "fail-next-report"
    history_unavailable = tmp_path / "report-history-unavailable"
    history_rpc_error = tmp_path / "report-history-rpc-error"
    items_unavailable = tmp_path / "report-items-unavailable"
    contradicted_items = tmp_path / "report-contradicted-items"
    other_turn_active = tmp_path / "report-other-turn-active"
    fail_once.touch()
    probe = f"""
    if method == "turn/start" and __import__("pathlib").Path({str(fail_once)!r}).exists():
        print(json.dumps({{"id": request["id"], "result": {{"turn": {{"id": "report-failed-after-launch", "status": "running"}}}}}}), flush=True)
        if {native_status!r} == "failed":
            print(json.dumps({{"method": "turn/completed", "params": {{"threadId": "durable-thread", "turn": {{"id": "report-failed-after-launch", "status": "failed", "error": {{"codexErrorInfo": "other", "message": "Synthetic terminal failure"}}}}}}}}), flush=True)
            continue
        sys.exit(0)
    if method in {{"thread/turns/list", "thread/items/list"}} and __import__("pathlib").Path({str(history_rpc_error)!r}).exists():
        print(json.dumps({{"id": request["id"], "error": {{"code": -32000, "message": "Synthetic provider history unavailable"}}}}), flush=True)
        continue
    if method == "thread/turns/list" and __import__("pathlib").Path({str(history_unavailable)!r}).exists():
        print(json.dumps({{"id": request["id"], "result": {{"data": []}}}}), flush=True)
        continue
    if method == "thread/turns/list":
        rows = [{{"id": "report-failed-after-launch", "status": {native_status!r}, "error": {{"codexErrorInfo": "other"}}}}]
        if __import__("pathlib").Path({str(other_turn_active)!r}).exists():
            rows.insert(0, {{"id": "unrelated-active-turn", "status": "inProgress"}})
        print(json.dumps({{"id": request["id"], "result": {{"data": rows}}}}), flush=True)
        continue
    if method == "thread/items/list":
        if __import__("pathlib").Path({str(items_unavailable)!r}).exists():
            print(json.dumps({{"id": request["id"], "result": {{"data": []}}}}), flush=True)
            continue
        items = [{{"turnId": "report-failed-after-launch", "item": {{"id": "original-user", "type": "userMessage"}}}}]
        if __import__("pathlib").Path({str(contradicted_items)!r}).exists():
            items.append({{"turnId": "report-failed-after-launch", "item": {{"id": "extra-agent", "type": "agentMessage"}}}})
        print(json.dumps({{"id": request["id"], "result": {{"data": items}}}}), flush=True)
        continue
"""
    fake.write_text(source.replace('    method = request.get("method")', '    method = request.get("method")' + probe, 1))
    original = finish(runtime, pump_steward_monitors(runtime)[0])
    native = original["response"]["native_loopx"]
    assert native["status"] == "failed" and native["receipt"]["failed_phase"] == "host_execute"
    assert reports.health(owner)["execution_failed"]
    _, old = reports.current_window(owner)
    old_folder = attempt_directory(reports.root, old)
    cadence = cadence_journal_path(reports.root, actor["goal_id"])
    previous = json.loads(cadence.read_text())
    native_path = turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=native["resume_turn_key"])
    old_artifacts = (store._turn_path(sid, original["turn_id"]),
        store._event_path(sid, original["turn_id"]), native_path,
        old_folder / "source.json", old_folder / "editorial-request.json")
    original_bytes = [path.read_bytes() for path in old_artifacts]
    sent = list(bot.writes)
    calls_before = capture.read_bytes()
    fail_once.unlink()
    Path(store.load_session(sid)["codex_home"]).mkdir(parents=True, exist_ok=True)
    runtime.adapters.pop(sid).close_session()
    return {
        "clock": clock, "sid": sid, "owner": owner, "actor": actor, "reports": reports,
        "original": original, "old": old, "old_folder": old_folder,
        "cadence": cadence, "previous": previous, "native_path": native_path,
        "old_artifacts": old_artifacts, "original_bytes": original_bytes,
        "sent": sent, "calls_before": calls_before,
        "history_unavailable": history_unavailable, "history_rpc_error": history_rpc_error,
        "items_unavailable": items_unavailable,
        "contradicted_items": contradicted_items, "other_turn_active": other_turn_active,
    }


def _restart_steward_runtime(store, runtime):
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.store import ChatSessionStore

    runtime.close()
    restarted = ChatRuntimeController(
        store=ChatSessionStore(store.root.parent),
        codex_bin=runtime.codex_bin,
        registry_path=runtime.registry_path,
        project_contexts=runtime.project_contexts,
    )
    restarted.manager_scope_resolver = runtime.manager_scope_resolver
    if hasattr(runtime, "steward_report_provider"):
        restarted.steward_report_provider = runtime.steward_report_provider
    return restarted


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("local_session", [False])
@pytest.mark.parametrize("native_status", ["failed"])
def test_missed_report_keeps_failed_turn_and_returns_only_the_latest_window(
        steward, tmp_path, monkeypatch, provider, local_session, native_status):
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
    from loopx.capabilities.periodic_report.private_generation import freeze_private_report
    from loopx.file_lock import exclusive_file_lock, exclusive_mutation_file_lock

    store, runtime, bot, transport, _, capture, _ = steward
    ctx = _setup_missed_report_failure(steward, tmp_path, monkeypatch, provider, local_session, native_status)
    clock, sid, owner, actor, reports = ctx["clock"], ctx["sid"], ctx["owner"], ctx["actor"], ctx["reports"]
    original, old, old_folder = ctx["original"], ctx["old"], ctx["old_folder"]
    cadence, previous, native_path = ctx["cadence"], ctx["previous"], ctx["native_path"]
    old_artifacts, original_bytes = ctx["old_artifacts"], ctx["original_bytes"]
    sent, calls_before = ctx["sent"], ctx["calls_before"]
    history_unavailable = ctx["history_unavailable"]

    def wake():
        runtime._steward_monitor_next_check.clear()
        return pump_steward_monitors(runtime)

    assert wake() == []
    failure_proof = old_folder / "native-terminal-failure.json"
    assert failure_proof.is_file() is (native_status == "failed")
    clock["now"] += timedelta(days=1)
    assert wake() == []  # Keep the normal recovery opportunity at the next boundary.
    clock["now"] += timedelta(days=2)
    uncertain = old_folder / "private-delivery.json"
    try:
        uncertain.symlink_to("unreadable-delivery-target")
    except OSError:  # Windows test environments may not grant symlink creation.
        uncertain.write_text("unreadable delivery record")
    assert wake() == []  # A malformed or dangling delivery record is still present.
    uncertain.unlink()
    original_native = native_path.rename(native_path.with_suffix(".held"))
    try:
        assert wake() == []  # The outer failure cannot replace its native receipt.
    finally:
        original_native.rename(native_path)
    with exclusive_file_lock(old_folder / "generation.lock", operation="in-flight-report"):
        assert wake() == []
    assert json.loads(cadence.read_text()) == previous
    assert bot.writes == sent
    def starts():
        return [row for row in map(json.loads, capture.read_text().splitlines()) if row.get("method") == "turn/start"]
    original_starts = [row for row in map(json.loads, calls_before.splitlines()) if row.get("method") == "turn/start"]
    assert starts() == original_starts

    host = StewardTurnHost(runtime)
    native_proof = host.report_failure_observation(original)
    assert bool(native_proof) is (native_status == "failed"), native_proof
    with exclusive_mutation_file_lock(store.turn_execution_lock_path(sid, original["turn_id"]), timeout_seconds=0):
        assert not reports._failed_without_generation(actor, old)
    assert reports._failed_without_generation(actor, old) is (native_status == "failed")
    if native_status == "failed":
        retained_bytes = failure_proof.read_bytes()
        retained = json.loads(retained_bytes)
        assert set(retained) == {"binding", "provider_thread_id", "only_original_user_item"}
        assert retained["provider_thread_id"] == native_proof["thread_id"]
        assert retained["binding"]["provider_turn_id"] == native_proof["turn_id"]
        history_unavailable.touch()
        assert host.report_failure_observation(original) is None
        assert host.report_quota_request(original, report_window=old) is None
        retained["binding"]["native_result_sha256"] = "0" * 64
        failure_proof.write_text(json.dumps(retained), encoding="utf-8")
        try:
            assert wake() == [] and starts() == original_starts
            assert json.loads(cadence.read_text()) == previous
        finally:
            failure_proof.write_bytes(retained_bytes)
    pending = wake()
    if native_status != "failed":
        assert pending == [] and starts() == original_starts
        assert json.loads(cadence.read_text()) == previous
        assert [path.read_bytes() for path in old_artifacts] == original_bytes
        observed = [row["method"] for row in map(json.loads, capture.read_text().splitlines())]
        assert "thread/turns/list" in observed
        return
    assert len(pending) == 1, "the retained failure must not suppress every later deadline"
    done = finish(runtime, pending[0])
    assert done["response"]["native_loopx"]["status"] == "committed", done
    _, latest = reports.current_window(owner)
    assert latest["due_at"] == clock["now"].replace(minute=0).isoformat().replace("+00:00", "Z")
    assert latest["subscription_revision"] == old["subscription_revision"]
    assert done["loopx_request"]["actor"] == original["loopx_request"]["actor"]
    assert done["loopx_request"]["todo_id"] != original["loopx_request"]["todo_id"]
    assert done["loopx_request"]["report_window_id"] == latest["window_id"]
    assert "report_quota_recovery" not in done["loopx_request"]
    active = json.loads(cadence.read_text())
    predecessor = cadence.parent / "superseded-cadence" / f"{active['supersedes']}.json"
    assert json.loads(predecessor.read_text()) == previous
    assert [path.read_bytes() for path in old_artifacts] == original_bytes
    assert failure_proof.read_bytes() == retained_bytes
    assert reports.delivery_current(owner, old) is False
    with pytest.raises(ValueError, match="no longer the active window"):
        freeze_private_report(root=reports.root, window=old, response={}, require_current_window=True)
    assert not (old_folder / "editorial-response.json").exists()

    folder = attempt_directory(reports.root, latest)
    body = (folder / "report.md").read_text()
    first = old["due_at"][:16].replace("T", " ") + "+00:00"
    last = latest["start_at"][:16].replace("T", " ") + "+00:00"
    assert "缺报区间" in body and first in body and last in body
    bundle = json.loads((folder / "generation-bundle.json").read_text())
    html = next(item["content"] for item in bundle["artifacts"] if item["renderer_kind"] == "html")
    assert "缺报区间" in html and first in html and last in html
    if local_session:
        assert any(message["text"] == body and message["turn_id"] == done["turn_id"] for message in store.messages(sid))
    else:
        assert transport.steward_reports.reconcile() == 1
        assert all(bot.messages[f"om_out_{i}"]["chat_id"] == "oc_steward_app"
            for i in range(len(sent), len(bot.writes)))
        assert any("缺报区间" in text for _, text in bot.writes[len(sent):])
    assert read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"])["covered_until"] == latest["due_at"]
    assert wake() == [] and len(starts()) == len(original_starts) + 1
    assert transport.steward_reports.reconcile() == 0


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("local_session", [False])
def test_contradicted_report_failure_proof_stays_held_after_restart_and_history_outage(
        steward, tmp_path, monkeypatch, provider, local_session):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost

    store, runtime, bot, _, _, capture, _ = steward
    ctx = _setup_missed_report_failure(steward, tmp_path, monkeypatch, provider, local_session, "failed")
    clock, actor, reports = ctx["clock"], ctx["actor"], ctx["reports"]
    original, old, old_folder = ctx["original"], ctx["old"], ctx["old_folder"]
    cadence, previous = ctx["cadence"], ctx["previous"]
    old_artifacts, original_bytes = ctx["old_artifacts"], ctx["original_bytes"]
    sent, calls_before = ctx["sent"], ctx["calls_before"]
    history_unavailable, history_rpc_error = ctx["history_unavailable"], ctx["history_rpc_error"]
    contradicted_items = ctx["contradicted_items"]

    def wake(target_runtime=runtime):
        cache = getattr(target_runtime, "_steward_monitor_next_check", None)
        if cache is not None:
            cache.clear()
        return pump_steward_monitors(target_runtime)

    def starts():
        return [row for row in map(json.loads, capture.read_text().splitlines()) if row.get("method") == "turn/start"]

    original_starts = [row for row in map(json.loads, calls_before.splitlines()) if row.get("method") == "turn/start"]
    original_todos = StewardMonitor(runtime).todos(actor)

    # Phase 1: user-only failure proof is retained on the original window.
    assert wake() == []
    failure_proof = old_folder / "native-terminal-failure.json"
    retained = json.loads(failure_proof.read_text(encoding="utf-8"))
    assert set(retained) == {"binding", "provider_thread_id", "only_original_user_item"}
    assert retained["only_original_user_item"] is True

    # Phase 2: after >1 boundary, live Codex history for the same Turn reveals
    # an agentMessage; the window holds and persists the contradiction under generation.lock.
    clock["now"] += timedelta(days=3)
    contradicted_items.touch()
    assert wake() == []
    assert starts() == original_starts
    assert json.loads(cadence.read_text()) == previous
    assert reports.current_window(ctx["owner"])[1]["window_id"] == old["window_id"]
    contradicted = json.loads(failure_proof.read_text(encoding="utf-8"))
    assert contradicted["binding"] == retained["binding"]
    assert contradicted["only_original_user_item"] is False
    assert contradicted["contradicted"] is True

    # Phase 3: after process restart and subsequent Codex history outage (empty
    # list and RPC error), the invalidated record still rejects advancing.
    contradicted_items.unlink()
    history_unavailable.touch()
    restarted = _restart_steward_runtime(store, runtime)
    with closing(restarted):
        restarted_reports = ManagedSessionReports(restarted) if local_session else StewardReports(restarted)
        restarted_host = StewardTurnHost(restarted)
        assert wake(restarted) == []
        history_unavailable.unlink()
        history_rpc_error.touch()
        assert wake(restarted) == []
        # Even if live history later stops returning the agentMessage without
        # explaining the prior contradiction, the same Turn stays held.
        history_rpc_error.unlink()
        assert wake(restarted) == []
        assert restarted_host.report_quota_request(original, report_window=old) is None
        assert restarted_host.report_window_failure_verified(original, old) is False
        assert restarted_reports.current_window(ctx["owner"])[1]["window_id"] == old["window_id"]
        assert json.loads(cadence.read_text()) == previous
        assert starts() == original_starts
        assert StewardMonitor(restarted).todos(actor) == original_todos
        assert [path.read_bytes() for path in old_artifacts] == original_bytes
        assert bot.writes == sent


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_contradiction_write_failure_invalidates_prior_proof_across_restart(
        steward, tmp_path, monkeypatch, provider):
    import os
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost

    store, runtime, bot, _, _, capture, _ = steward
    ctx = _setup_missed_report_failure(steward, tmp_path, monkeypatch, provider, False, "failed")
    clock, reports = ctx["clock"], ctx["reports"]
    original, old, old_folder = ctx["original"], ctx["old"], ctx["old_folder"]
    cadence, previous = ctx["cadence"], ctx["previous"]
    old_artifacts, original_bytes = ctx["old_artifacts"], ctx["original_bytes"]
    sent, calls_before = ctx["sent"], ctx["calls_before"]
    history_unavailable, contradicted_items = ctx["history_unavailable"], ctx["contradicted_items"]

    def wake(target_runtime=runtime):
        cache = getattr(target_runtime, "_steward_monitor_next_check", None)
        if cache is not None:
            cache.clear()
        return pump_steward_monitors(target_runtime)

    def starts():
        return [row for row in map(json.loads, capture.read_text().splitlines()) if row.get("method") == "turn/start"]

    original_starts = [row for row in map(json.loads, calls_before.splitlines()) if row.get("method") == "turn/start"]

    # Phase 1: user-only failure proof is retained on the original window.
    assert wake() == []
    failure_proof = old_folder / "native-terminal-failure.json"
    retained = json.loads(failure_proof.read_text(encoding="utf-8"))
    assert retained["only_original_user_item"] is True

    # Phase 2: live contradiction encounters a write failure; the old positive
    # proof is removed before surfacing to the cadence recovery boundary.
    clock["now"] += timedelta(days=3)
    contradicted_items.touch()
    real_replace = os.replace
    with monkeypatch.context() as broken:
        def failing_replace(src, dst):
            if Path(dst).name == failure_proof.name:
                raise OSError("injected proof replace failure")
            return real_replace(src, dst)

        broken.setattr(os, "replace", failing_replace)
        assert wake() == []
    assert not failure_proof.exists()
    assert starts() == original_starts
    assert json.loads(cadence.read_text()) == previous
    assert reports.current_window(ctx["owner"])[1]["window_id"] == old["window_id"]

    # Phase 3: immediate restart with history offline still holds the original window.
    contradicted_items.unlink()
    history_unavailable.touch()
    restarted = _restart_steward_runtime(store, runtime)
    with closing(restarted):
        restarted_reports = StewardReports(restarted)
        restarted_host = StewardTurnHost(restarted)
        assert wake(restarted) == []
        assert starts() == original_starts
        assert json.loads(cadence.read_text()) == previous
        assert restarted_reports.current_window(ctx["owner"])[1]["window_id"] == old["window_id"]
        assert restarted_host.report_window_failure_verified(original, old) is False

        # Phase 4: once write succeeds on the next live contradicted tick, durable
        # contradiction is written, read back, and holds permanently.
        history_unavailable.unlink()
        contradicted_items.touch()
        assert wake(restarted) == []
        contradicted = json.loads(failure_proof.read_text(encoding="utf-8"))
        assert contradicted["binding"] == retained["binding"]
        assert contradicted["only_original_user_item"] is False
        assert contradicted["contradicted"] is True
        assert starts() == original_starts
        assert json.loads(cadence.read_text()) == previous
        assert [path.read_bytes() for path in old_artifacts] == original_bytes
        assert bot.writes == sent


@pytest.mark.parametrize("previous_archive_uses_window_id", [False, True])
def test_consecutive_missed_windows_keep_the_first_unreported_deadline(tmp_path, previous_archive_uses_window_id):
    from datetime import timezone
    from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window, cadence_journal_path, missed_cadence_bounds

    schedule = {"schema_version": "periodic_report_schedule_v0", "schedule_id": "daily-report",
        "timezone": "Asia/Shanghai", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "start_date": "2001-01-01"}
    subscription = {"enabled": True, "profile_preset": "portfolio-progress",
        "schedule": schedule, "effective_revision": "sha256:" + "1" * 64}

    def admit(day):
        return admit_cadence_window(runtime_root=tmp_path, goal_id="example", agent_id="reporter",
            subscription=subscription, now=datetime(2026, 1, day, 3, tzinfo=timezone.utc),
            can_replace_failed_window=lambda _: True)["window"]

    first = admit(1)
    attempt_directory(tmp_path, first).mkdir(parents=True)
    middle = admit(3)
    journal = cadence_journal_path(tmp_path, "example")
    archives = journal.parent / "superseded-cadence"
    if previous_archive_uses_window_id:
        # The old writer named the predecessor file after its window.
        active = json.loads(journal.read_text())
        (archives / f"{active['supersedes']}.json").rename(archives / f"{first['window_id']}.json")
        active["supersedes"] = first["window_id"]
        journal.write_text(json.dumps(active))
    attempt_directory(tmp_path, middle).mkdir(parents=True)
    latest = admit(5)
    assert missed_cadence_bounds(runtime_root=tmp_path, window=latest) == {
        "first_due_at": "2026-01-01T01:00:00Z", "last_due_at": "2026-01-04T01:00:00Z"}

    active = json.loads(journal.read_text())
    predecessor = archives / f"{active['supersedes']}.json"
    archived = json.loads(predecessor.read_text())
    archived["admitted_at"] = "2026-01-03T03:01:00Z"
    predecessor.write_text(json.dumps(archived))
    with pytest.raises(ValueError, match="archive identity does not match"):
        missed_cadence_bounds(runtime_root=tmp_path, window=latest)


@pytest.mark.parametrize("provider", ["sqlite"])
@pytest.mark.parametrize("fault", ["spend_rejected", "writeback_response_lost"])
def test_original_report_resumes_remaining_native_spend_after_generation_done_without_model_replay(steward, tmp_path, monkeypatch, provider, fault):
    from loopx.cli_commands import turn_run_once
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
    install_model(steward, tmp_path, sid)
    if fault == "writeback_rejected":
        from datetime import timezone
        from loopx.capabilities.native_chat import steward_reports as report_host
        from loopx.capabilities.periodic_report import cadence_runtime
        # Keep both synthetic due windows in the past; the independent native
        # validator uses the real clock and must still reject future work.
        point = datetime.now(timezone.utc) - timedelta(days=2)
        class NextWindowClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return point.astimezone(tz) if tz else point.replace(tzinfo=None)
        monkeypatch.setattr(report_host, "datetime", NextWindowClock)
        monkeypatch.setattr(cadence_runtime, "datetime", NextWindowClock)
    method = "refresh_state_run" if fault.startswith("writeback") else "spend_quota_slot"
    owner = getattr(turn_run_once, method)
    attempts = []
    healthy = False
    if fault == "result_event_lost":
        append = store.append_event
        def lose_result(*args, **kwargs):
            if not healthy and kwargs.get("kind") == "native_loopx.result" and kwargs["payload"].get("status") == "committed":
                raise OSError("synthetic lost outer completion event after native commit")
            return append(*args, **kwargs)
        monkeypatch.setattr(store, "append_event", lose_result)
    else:
        def interrupted_owner(*args, **kwargs):
            attempts.append(kwargs.get("effect_ref"))
            if not healthy and fault.endswith("rejected"):
                return {"ok": False, "appended": False, "reason": "synthetic known absent native effect"}
            result = owner(*args, **kwargs)
            if not healthy:
                raise OSError("synthetic lost response after native effect committed")
            return result
        monkeypatch.setattr(turn_run_once, method, interrupted_owner)
    original = pump_steward_monitors(runtime)[0]
    failed = finish(runtime, original)
    if fault != "result_event_lost":
        # An interrupted callback can return the CLI's error envelope rather
        # than a final journal status. Neither shape authorizes delivery.
        assert failed["response"]["native_loopx"].get("status") != "committed"
    historical = store.load_turn(sid, original["turn_id"])
    todo = next(row for row in StewardMonitor(runtime).todos(actor)
        if row["todo_id"] == original["loopx_request"]["todo_id"])
    assert todo["status"] == "done" and todo["completion_turn_key"] == original["loopx_request"]["turn_instance_id"]
    from loopx.control_plane.turn_driver import journal_store
    from loopx.control_plane.turn_driver.journal_store import find_loopx_turn_key_by_settlement_identity
    original_key = find_loopx_turn_key_by_settlement_identity(reports.root, goal_id=actor["goal_id"],
        agent_id=actor["agent_id"], todo_id=todo["todo_id"], turn_instance_id=original["loopx_request"]["turn_instance_id"])
    assert original_key
    window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    folder = attempt_directory(reports.root, window)
    body = (folder / "report.md").read_bytes()
    assert validate_private_generation(folder)
    assert transport.steward_reports.reconcile() == 0
    calls, writes = capture.read_bytes(), list(bot.writes)
    healthy = True
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)  # Resume native effects, never a new Chat/model Turn.
    assert capture.read_bytes() == calls and bot.writes == writes
    if fault in {"spend_rejected", "spend_response_lost"}:
        path = journal_store.turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=original_key)
        read_journal = journal_store.load_turn_journal
        with monkeypatch.context() as unreadable:
            unreadable.setattr(journal_store, "load_turn_journal",
                lambda source: None if source == path else read_journal(source))
            assert transport.steward_reports.reconcile() == 0
        from loopx.capabilities.native_chat.steward_turn_common import has_committed_steward_result
        from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous
        from loopx.control_plane.turn_driver import turn_journal_runtime

        def journal_read_timed_out(*_args, **_kwargs):
            raise EffectRuntimeResponseAmbiguous("turn_journal.inspect", timeout=0.1)

        saved = store.load_turn(sid, original["turn_id"])
        assert has_committed_steward_result(store, saved, runtime_root=reports.root, include_response=True)
        with monkeypatch.context() as unavailable:
            unavailable.setattr(turn_journal_runtime, "interpret_turn_journal_projection", journal_read_timed_out)
            assert not has_committed_steward_result(store, saved, runtime_root=reports.root, include_response=True)
            assert transport.steward_reports.reconcile() == 0
        assert bot.writes == writes and capture.read_bytes() == calls
    assert transport.steward_reports.reconcile() == 1, json.dumps([{k: v for k, v in row["payload"].items()
        if k in {"status", "reason", "error", "error_code", "recovery", "receipt", "result_kind", "completed_phases"}}
        for row in store.events_after(sid, original["turn_id"], None) if row["kind"] == "native_loopx.result"])
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root,
        goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    assert cursor and cursor["covered_until"] == window["due_at"]
    assert body == (folder / "report.md").read_bytes()
    assert store.load_turn(sid, original["turn_id"])["response"] == historical["response"]
    recovered = [row["payload"] for row in store.events_after(sid, original["turn_id"], None)
        if row["kind"] == "native_loopx.result" and row["payload"].get("status") == "committed"]
    assert len(recovered) == 1 and recovered[0]["recovery"]["actual"]["host_invoked"] is False
    if fault != "result_event_lost":
        assert recovered[0]["resume_turn_key"] == original_key
        assert len(attempts) == (1 if fault.endswith("response_lost") else 2)
    sent = list(bot.writes)
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime) and transport.steward_reports.reconcile() == 0
    assert bot.writes == sent and capture.read_bytes() == calls
    if fault == "writeback_rejected":
        point = datetime.fromisoformat(window["next_due_at"].replace("Z", "+00:00")) + timedelta(minutes=1)
        runtime._steward_monitor_next_check.clear()
        next_turn = pump_steward_monitors(runtime)[0]
        assert next_turn["turn_id"] != original["turn_id"]
        next_result = finish(runtime, next_turn)["response"]["native_loopx"]
        assert next_result["status"] == "committed", {key: value for key, value in next_result.items()
            if key in {"reason", "error", "error_code", "status", "validation", "recovery"}}
        assert transport.steward_reports.reconcile() == 1
        next_calls = [json.loads(line) for line in capture.read_bytes()[len(calls):].splitlines()]
        assert sum(row.get("method") == "turn/start" for row in next_calls) == 1
        assert all(row.get("method") != "thread/start" for row in next_calls)
        assert body == (folder / "report.md").read_bytes()
        assert read_periodic_report_publication_cursor(runtime_root=reports.root,
            goal_id=actor["goal_id"], agent_id=actor["agent_id"])["covered_until"] == window["next_due_at"]


@pytest.mark.parametrize("provider", ["sqlite"])
def test_stopped_no_typed_result_report_recovers_saved_editorial_candidate_without_model_replay(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from loopx.control_plane.turn_driver import host_candidate
    from loopx.control_plane.turn_driver.journal_store import find_loopx_turn_key_by_settlement_identity, load_turn_journal, turn_journal_path

    store, runtime, bot, transport, binding, capture, _ = steward
    sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, provider)
    install_model(steward, tmp_path, sid)

    # Simulate an older parser build failing on one trailing comma + stray outer
    # closer, leaving the Turn journal stopped with `no_typed_host_result` while
    # `answer.final` preserved the complete `editorial_response` text.
    helper = tmp_path / "report_model.py"
    raw_source = helper.read_text()
    helper.write_text(
        raw_source.replace(
            '    return json.dumps({"result_kind":',
            '    encoded = json.dumps({"result_kind":',
        ).replace(
            '"editorial_response": response}, ensure_ascii=False)',
            '"editorial_response": response}, ensure_ascii=False)\n'
            '    assert encoded.endswith("}]}}")\n'
            '    return encoded[:-3].replace(\'"tone": "neutral"}\', \'"tone": "neutral",}\', 1) + "}]}}"',
        )
    )

    real_parse = host_candidate.parse_model_json
    with monkeypatch.context() as old_parser:
        old_parser.setattr(host_candidate, "parse_model_json", lambda _text: None)
        first = finish(runtime, pump_steward_monitors(runtime)[0])

    native = first["response"]["native_loopx"]
    assert native["status"] == "stopped" and native["result_kind"] == "wait"
    orig_journal = load_turn_journal(turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=native["resume_turn_key"]))
    assert orig_journal["host_result"]["classification"] == "no_typed_host_result"
    window = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])["window"]
    folder = attempt_directory(reports.root, window)
    assert not (folder / "private-generation.json").exists()
    assert not (folder / "editorial-response.json").exists()
    todo = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == first["loopx_request"]["todo_id"])
    assert todo["status"] == "open"
    assert transport.steward_reports.reconcile() == 0

    calls, writes = capture.read_bytes(), list(bot.writes)
    runtime._steward_monitor_next_check.clear()
    assert real_parse('{"items": [{"ok": true,}]}}') == {"items": [{"ok": True}]}
    assert not pump_steward_monitors(runtime)
    assert capture.read_bytes() == calls
    assert bot.writes == writes

    assert validate_private_generation(folder)
    assert (folder / "report.md").is_file()
    todo_after = next(row for row in StewardMonitor(runtime).todos(actor) if row["todo_id"] == todo["todo_id"])
    assert todo_after["status"] == "done"
    assert todo_after["completion_turn_key"] == first["loopx_request"]["turn_instance_id"] + ".saved-candidate"
    saved_key = find_loopx_turn_key_by_settlement_identity(
        reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"],
        todo_id=todo["todo_id"], turn_instance_id=todo_after["completion_turn_key"],
    )
    assert saved_key and load_turn_journal(turn_journal_path(reports.root, goal_id=actor["goal_id"], turn_key=saved_key))["status"] == "committed"

    assert transport.steward_reports.reconcile() == 1
    assert len(bot.writes) > len(writes)
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=actor["goal_id"], agent_id=actor["agent_id"])
    assert cursor and cursor["covered_until"] == window["due_at"]
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert transport.steward_reports.reconcile() == 0
    assert capture.read_bytes() == calls


def _failed_local_report(steward, tmp_path, monkeypatch, *, partial=False):
    """Stop one real scheduled Turn before dispatch or after only source.json."""
    from loopx.capabilities.native_chat import steward_turn
    from loopx.capabilities.periodic_report import private_generation

    _, runtime, bot, _, _, capture, _ = steward
    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch)
    sid = session["session_id"]
    write = private_generation.atomic_write_json

    def fail_request(path, payload):
        if Path(path).name == "editorial-request.json":
            raise OSError("simulated disk error writing editorial-request.json")
        return write(path, payload)

    def fail_dispatch(*args, **kwargs):
        raise RuntimeError("simulated pre-dispatch runtime_error")

    if partial:
        install_model(steward, tmp_path, sid)
    calls, writes = capture.read_bytes(), list(bot.writes)
    with monkeypatch.context() as fault:
        if partial:
            fault.setattr(private_generation, "atomic_write_json", fail_request)
        else:
            fault.setattr(steward_turn, "execute_steward_turn", fail_dispatch)
        (queued,) = pump_steward_monitors(runtime)
        crashed = finish(runtime, queued)

    assert crashed["status"] == "failed" and crashed["upstream_turn_id"] is None
    assert crashed["response"] is None
    # Preparation may resume a thread, but it must not start a model Turn.
    requests = capture.read_bytes()
    assert requests.startswith(calls) and bot.writes == writes
    assert not any(json.loads(row)["method"] == "turn/start" for row in requests[len(calls):].splitlines())
    _, window = reports.current_window(sid)
    assert window is not None
    folder = attempt_directory(reports.root, window)
    if partial:
        assert (folder / "source.json").is_file()
        assert not (folder / "editorial-request.json").exists()
    else:
        assert not folder.exists()
    health = reports.health(sid)
    assert health["execution_failed"] and not health["generation_complete"] and not health["publication_verified"]
    return session, reports, crashed, window


def test_pre_dispatch_runtime_crash_report_window_is_cancellable_and_replaced_on_next_cadence(
    steward, tmp_path, monkeypatch, advance_report_day
):
    from loopx.capabilities.native_chat.steward_reports import session_report_configuration_guard

    from loopx.file_lock import exclusive_mutation_file_lock

    store, runtime, bot, _, _, capture, _ = steward
    session, reports, crashed, window = _failed_local_report(steward, tmp_path, monkeypatch)
    sid = session["session_id"]
    calls, writes = capture.read_bytes(), list(bot.writes)
    actor = reports.selected(sid)["actor"]
    assert reports._cancellable_failed_window(actor, window) == {
        "turn_id": crashed["turn_id"], "todo_id": crashed["loopx_request"]["todo_id"],
    }
    with exclusive_mutation_file_lock(store.turn_execution_lock_path(sid, crashed["turn_id"]), timeout_seconds=0):
        assert not reports._failed_without_generation(actor, window, require_recovery_exhausted=True)
    assert reports._failed_without_generation(actor, window, require_recovery_exhausted=True)
    with session_report_configuration_guard(runtime, session["goal_id"], None) as cancel:
        assert cancel is not None
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert capture.read_bytes() == calls and bot.writes == writes

    # A new window must freeze the workspace rules current at preparation.
    workspace = Path(crashed["loopx_request"]["actor"]["workspace_path"]).resolve()
    assert workspace.is_relative_to(tmp_path.resolve())
    override = "# Custom project reporting override\nKeep custom link rules."
    (workspace / "REPORTING.md").write_text(override, encoding="utf-8")
    next_date = advance_report_day(days=7)
    install_model(steward, tmp_path, sid)
    runtime._steward_monitor_next_check.clear()
    (queued,) = pump_steward_monitors(runtime)
    recovered = finish(runtime, queued)
    assert recovered["response"]["native_loopx"]["status"] == "committed"
    assert recovered["turn_id"] != crashed["turn_id"]
    requests = capture.read_bytes()[len(calls):].splitlines()
    assert sum(json.loads(row)["method"] == "turn/start" for row in requests) == 1
    _, latest = reports.current_window(sid)
    assert latest["window_id"] != window["window_id"]
    assert latest["due_at"] == next_date.replace(minute=0).isoformat().replace("+00:00", "Z")
    assert latest["subscription_revision"] == window["subscription_revision"]
    request = attempt_directory(reports.root, latest) / "editorial-request.json"
    assert json.loads(request.read_text(encoding="utf-8"))["reporting"] == override


@pytest.mark.parametrize("partial", [False, True], ids=["pre-dispatch", "source-only"])
def test_clearing_subscription_after_failed_preparation_retires_window_and_blocks_todo(
    steward, tmp_path, monkeypatch, advance_report_day, partial
):
    from loopx.capabilities.native_chat.steward_reports import (
        PendingStewardReportError,
        session_report_configuration_guard,
    )
    from loopx.configure_goal import configure_goal
    from loopx.control_plane.todos.list_readback import list_goal_todos

    _, runtime, bot, _, _, capture, _ = steward
    session, reports, crashed, window = _failed_local_report(steward, tmp_path, monkeypatch, partial=partial)
    goal_id = session["goal_id"]
    calls, writes = capture.read_bytes(), list(bot.writes)
    journal = read_cadence_journal(runtime_root=reports.root, goal_id=goal_id)
    assert journal["window"] == window and not journal.get("retirement")

    # Either ambiguous artifact must prevent cancellation before any settings change.
    folder = attempt_directory(reports.root, window)
    folder.mkdir(parents=True, exist_ok=True)
    artifact = folder / ("editorial-request.json" if partial else "editorial-response.json")
    artifact.write_text("{corrupt-json" if partial else "{}", encoding="utf-8")
    if not partial:
        actor = reports.selected(session["session_id"])["actor"]
        assert reports._pre_dispatch_failed_report(actor, window, crashed) is None
    with pytest.raises((PendingStewardReportError, ValueError)):
        with session_report_configuration_guard(runtime, goal_id, None):
            pass
    assert read_cadence_journal(runtime_root=reports.root, goal_id=goal_id) == journal
    artifact.unlink()
    if not partial:
        folder.rmdir()

    # Interrupt after settings commit but before the retirement callback runs.
    with session_report_configuration_guard(runtime, goal_id, None) as after_first:
        assert after_first is not None
        assert configure_goal(
            registry_path=runtime.registry_path, goal_id=goal_id,
            clear_periodic_report_configuration=True, execute=True,
        )["ok"] is True
    assert read_cadence_journal(runtime_root=reports.root, goal_id=goal_id) == journal
    with session_report_configuration_guard(runtime, goal_id, None) as after_retry:
        assert after_retry is not None
        after_retry()

    retired = read_cadence_journal(runtime_root=reports.root, goal_id=goal_id)
    assert retired["window"] == window
    assert retired["retirement"]["source_receipt_id"] == crashed["turn_id"]
    todo = list_goal_todos(
        registry_path=runtime.registry_path, runtime_root_arg=str(reports.root),
        goal_id=goal_id, role="agent", todo_id=crashed["loopx_request"]["todo_id"],
    )["todo"]
    assert todo["status"] == "blocked"
    with session_report_configuration_guard(runtime, goal_id, None) as replay:
        assert replay is None
    assert read_cadence_journal(runtime_root=reports.root, goal_id=goal_id) == retired
    assert capture.read_bytes() == calls and bot.writes == writes


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_recurring_session_review_titles_stay_distinct_per_window(steward, tmp_path, monkeypatch, provider):
    """A recurring Session report keeps one review Todo per window even when its editorial title repeats."""
    from datetime import timezone
    from loopx.capabilities.periodic_report import cadence_runtime, review
    from loopx.capabilities.periodic_report.incremental import read_periodic_report_publication_cursor
    import loopx.capabilities.native_chat.steward_reports as report_host

    point = datetime.now(timezone.utc).replace(hour=9, minute=31, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    store, runtime, _, _, _, _, _ = steward
    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch, provider, review_required=True)
    sid, goal_id = session["session_id"], session["goal_id"]
    agent_id = str(session["managed_agent_id"])
    scope = dict(runtime_root=reports.root, goal_id=goal_id, registry_path=runtime.registry_path)
    install_model(steward, tmp_path, sid)

    def advance(days):
        nonlocal point
        point += timedelta(days=days)
        runtime._steward_monitor_next_check.clear()

    def run_one_window():
        queued = pump_steward_monitors(runtime)
        assert len(queued) == 1
        assert finish(runtime, queued[0])["response"]["native_loopx"]["status"] == "committed"
        runtime._steward_monitor_next_check.clear()
        assert not pump_steward_monitors(runtime)  # the follow-up tick publishes review, message and cursor

    run_one_window()
    first_rows = review.report_review_inventory(**scope)
    assert len(first_rows) == 1
    assert review.read_report_review(**scope, todo_id=first_rows[0]["todo_id"])["source_session_id"] == sid
    _, first_window = reports.current_window(sid)
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=goal_id, agent_id=agent_id)
    assert cursor and cursor["covered_until"] == first_window["due_at"]

    advance(1)
    # The next edition reuses the same editorial title; only its local deadline differs.
    run_one_window()
    rows = review.report_review_inventory(**scope)
    assert len(rows) == 2 and len({row["todo_id"] for row in rows}) == 2
    titles = sorted(row["title"] for row in rows)
    assert len(titles) == 2, titles
    assert titles[0].rsplit(" · ", 1)[0] == titles[1].rsplit(" · ", 1)[0]
    assert all(title.endswith("+0800") for title in titles)
    generations = {review.read_report_review(**scope, todo_id=row["todo_id"])["generation_id"] for row in rows}
    assert len(generations) == 2
    _, second_window = reports.current_window(sid)
    assert second_window["window_id"] != first_window["window_id"]
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=goal_id, agent_id=agent_id)
    assert cursor and cursor["covered_until"] == second_window["due_at"] != first_window["due_at"]
    # Repeating the pump without a new boundary never creates another review or message.
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    assert len(review.report_review_inventory(**scope)) == 2


@pytest.mark.parametrize("provider", ["sqlite"])
def test_terminally_failed_report_turn_with_done_todo_advances_instead_of_wedging(steward, tmp_path, monkeypatch, provider):
    """A frozen generation whose failed Turn needs a model again must retire its window, not loop the pump."""
    from datetime import timezone
    from loopx.capabilities.native_chat import steward_turn as steward_turn_mod
    from loopx.capabilities.periodic_report import cadence_runtime
    from loopx.capabilities.periodic_report.incremental import read_periodic_report_publication_cursor
    from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
    import loopx.capabilities.native_chat.steward_reports as report_host

    point = datetime.now(timezone.utc).replace(hour=9, minute=31, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)
    store, runtime, _, _, _, _, _ = steward
    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch, provider)
    sid, goal_id = session["session_id"], session["goal_id"]
    agent_id = str(session["managed_agent_id"])
    install_model(steward, tmp_path, sid)

    def advance(days):
        nonlocal point
        point += timedelta(days=days)
        runtime._steward_monitor_next_check.clear()

    def run_committed_window():
        queued = pump_steward_monitors(runtime)
        assert len(queued) == 1
        assert finish(runtime, queued[0])["response"]["native_loopx"]["status"] == "committed"
        runtime._steward_monitor_next_check.clear()
        assert not pump_steward_monitors(runtime)

    run_committed_window()
    advance(1)
    run_committed_window()

    # Window 3: the frozen generation is complete, but the recorded host result
    # fails its contract and no saved candidate survives for a no-model replay.
    advance(1)
    helper = tmp_path / "report_model.py"
    helper.write_text(helper.read_text(encoding="utf-8").replace(
        '"delivery_batch_scale": "single_surface"',
        '"delivery_batch_scale": "multi_surface_or_implementation"',
    ), encoding="utf-8")
    with monkeypatch.context() as broken:
        # An older release build misses the profile-minimum scale shorthand repair.
        broken.setattr(steward_turn_mod, "_normalize_report_kernel_candidate",
            lambda candidate: {k: v for k, v in candidate.items() if k != "editorial_response"}
            | {"result_kind": "validated_completion"})
        failed = finish(runtime, pump_steward_monitors(runtime)[0])
    native = failed["response"]["native_loopx"]
    assert native["status"] == "failed" and native["result_kind"] == "validation_failed"
    assert native["validation_stage"] == "host_result_contract"
    failed_turn_id = str(failed["turn_id"])
    failed_todo_id = str(failed["loopx_request"]["todo_id"])
    failed_key = str(native["resume_turn_key"])
    failed_journal = load_turn_journal(turn_journal_path(reports.root, goal_id=goal_id, turn_key=failed_key))
    assert failed_journal["host_attempt_count"] == 1
    window3 = read_cadence_journal(runtime_root=reports.root, goal_id=goal_id)["window"]
    folder3 = attempt_directory(reports.root, window3)
    assert validate_private_generation(folder3)["generation_id"]
    events_path = store._event_path(sid, failed_turn_id)
    rows = [json.loads(line) for line in events_path.read_text(encoding="utf-8").splitlines()]
    kept = [row for row in rows if row.get("kind") != "answer.final"]
    assert len(kept) < len(rows)
    events_path.write_text("".join(json.dumps(row) + "\n" for row in kept), encoding="utf-8")

    # The generation task is closed, exactly like a previously settled or
    # owner-completed Todo; nobody will run the model for this window again.
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
    from loopx.control_plane.todos.mutation_api import complete_goal_todo

    failed_request = dict(store.load_turn(sid, failed_turn_id)["loopx_request"])
    host = StewardTurnHost(runtime)
    with host._task_execution_lease(failed_request, failed_turn_id, recovery=True) as lease:
        proof = host._task_lease_proof(failed_request, lease)
        completed = complete_goal_todo(
            registry_path=runtime.registry_path, runtime_root_arg=str(reports.root),
            goal_id=goal_id, todo_id=failed_todo_id, role="agent",
            evidence="The frozen generation was independently validated; only settlement recovery remains.",
            agent_id=agent_id,
            task_lease_idempotency_key=str(proof["task_lease_idempotency_key"]),
            task_lease_expected_version=int(proof["task_lease_expected_version"]),
        )
        assert completed.get("ok") is True, completed
    turn_before = store.load_turn(sid, failed_turn_id)
    events_before = events_path.read_bytes()

    # The very next pump must record the retirement instead of raising forever,
    # leave the failed Turn and its journal untouched, and keep the pump healthy.
    runtime._steward_monitor_next_check.clear()
    assert pump_steward_monitors(runtime) == []
    journal = read_cadence_journal(runtime_root=reports.root, goal_id=goal_id)
    retirement = journal.get("retirement") or {}
    assert retirement.get("reason") == "recovery_retired_failed_generation", journal
    assert retirement.get("source_receipt_id") == failed_turn_id
    assert journal["window"]["window_id"] == window3["window_id"] and journal["publication"] is None
    assert store.load_turn(sid, failed_turn_id) == turn_before
    assert events_path.read_bytes() == events_before
    assert load_turn_journal(turn_journal_path(reports.root, goal_id=goal_id, turn_key=failed_key))["host_attempt_count"] == 1

    # The next due boundary is admitted cleanly in place of the retired window.
    advance(1)
    queued = pump_steward_monitors(runtime)
    assert len(queued) == 1
    recovered = finish(runtime, queued[0])
    assert recovered["response"]["native_loopx"]["status"] == "committed"
    runtime._steward_monitor_next_check.clear()
    assert not pump_steward_monitors(runtime)
    _, current_window = reports.current_window(sid)
    assert current_window["window_id"] != window3["window_id"]
    cursor = read_periodic_report_publication_cursor(runtime_root=reports.root, goal_id=goal_id, agent_id=agent_id)
    assert cursor and cursor["covered_until"] == current_window["due_at"]
    assert reports.health(sid)["publication_verified"] is True
