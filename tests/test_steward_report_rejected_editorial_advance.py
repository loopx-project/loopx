"""Regressions for rejected editorial-response cadence advancement and null-state host failures."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from loopx.capabilities.native_chat.steward_monitor import pump_steward_monitors
import loopx.capabilities.native_chat.steward_reports as report_host
from loopx.capabilities.periodic_report import cadence_runtime
from loopx.capabilities.periodic_report.cadence_journal import read_cadence_journal
from loopx.capabilities.periodic_report.private_generation import attempt_directory
from test_native_steward_private import finish, steward as steward_fixture
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from test_native_steward_reports import (
    _REPORT_MODEL_SOURCE,
    configured,
    configured_local_report,
    fake_report_model,
)

steward = steward_fixture


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "steward-report-rejected-editorial-runtime"):
        yield


def _install_rejected_once_model(steward_ctx, tmp_path: Path, sid: str) -> None:
    _, runtime, _, _, _, _, _ = steward_ctx
    helper = tmp_path / "rejected_once_report_model.py"
    marker = tmp_path / "rejected_once_called.flag"
    helper.write_text(
        _REPORT_MODEL_SOURCE.replace("def fake_report_model(", "def _base_report_model(")
        + "\ndef fake_report_model(params):\n"
        + "    import json\n"
        + "    from pathlib import Path\n"
        + f"    flag = Path({str(marker)!r})\n"
        + "    payload = json.loads(_base_report_model(params))\n"
        + "    if not flag.exists():\n"
        + "        flag.write_text('called', encoding='utf-8')\n"
        + "        payload['editorial_response']['sections'][-1]['items'][0]['source_ref'] = 'todo:missing_fact_id'\n"
        + "    return json.dumps(payload, ensure_ascii=False)\n",
        encoding="utf-8",
    )
    fake = Path(runtime.codex_bin)
    source = fake.read_text(encoding="utf-8").replace(
        '"message": "Runtime response."',
        '"message": __import__("runpy").run_path(' + repr(str(helper)) + ')["fake_report_model"](request["params"])',
    )
    fake.write_text(source, encoding="utf-8")
    runtime.adapters.pop(sid).close_session()


@pytest.mark.parametrize("route_kind", ["steward", "managed"])
def test_rejected_editorial_response_preserves_counterevidence_and_advances_on_next_cadence(
    steward, tmp_path, monkeypatch, route_kind,
):
    """An editorial validation failure must stay counterevidence for its own window yet advance at the next boundary."""
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)

    store, runtime, _, transport, binding, _, _ = steward
    if route_kind == "steward":
        sid, actor, reports, _ = configured(steward, tmp_path, monkeypatch, "sqlite")
        owner = binding["binding_id"]
    else:
        session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch, "sqlite")
        sid = session["session_id"]
        actor = reports.selected(sid)["actor"]
        owner = sid
    _install_rejected_once_model(steward, tmp_path, sid)

    first = finish(runtime, pump_steward_monitors(runtime)[0])
    native = first["response"]["native_loopx"]
    assert first["status"] == "completed"
    assert native["status"] == "failed"
    assert native["result_kind"] == "host_failure"
    assert native["host_failure"]["retryable"] is False

    old_journal = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
    assert old_journal is not None
    old_window = old_journal["window"]
    old_folder = attempt_directory(reports.root, old_window)
    rejected_path = old_folder / "editorial-response.json"
    assert rejected_path.is_file()
    rejected_bytes = rejected_path.read_bytes()
    assert not (old_folder / "private-generation.json").exists()
    assert not (old_folder / "private-delivery.json").exists()

    # Same-day pump must NOT regenerate or retry the failed window.
    assert reports._known_generation_failure(actor, old_window) == {
        "turn_id": first["turn_id"],
        "todo_id": first["loopx_request"]["todo_id"],
    }
    runtime._steward_monitor_next_check.clear()
    assert pump_steward_monitors(runtime) == []

    # Fail-closed guard 1: a valid editorial-response.json (e.g. crash before freeze) must NOT be replaced.
    valid_payload = json.loads(
        fake_report_model({"input": [{"text": f'"editorial_request_path": "{old_folder / "editorial-request.json"}"'}]})
    )["editorial_response"]
    rejected_path.write_text(json.dumps(valid_payload, ensure_ascii=False), encoding="utf-8")
    try:
        assert reports._failed_without_generation(actor, old_window, require_recovery_exhausted=True) is False
    finally:
        rejected_path.write_bytes(rejected_bytes)

    # Fail-closed guard 2: any downstream delivery or generation artifact must block replacement.
    delivery_path = old_folder / "private-delivery.json"
    delivery_path.write_text('{"delivery_status": "unconfirmed"}', encoding="utf-8")
    try:
        assert reports._failed_without_generation(actor, old_window, require_recovery_exhausted=True) is False
    finally:
        delivery_path.unlink()

    # Fail-closed guard 3: tampered source.json fails _verify_source_facts and must block replacement.
    source_path = old_folder / "source.json"
    source_bytes = source_path.read_bytes()
    tampered_source = json.loads(source_bytes)
    tampered_source["rows"] = []
    source_path.write_text(json.dumps(tampered_source, ensure_ascii=False), encoding="utf-8")
    try:
        assert reports._failed_without_generation(actor, old_window, require_recovery_exhausted=True) is False
    finally:
        source_path.write_bytes(source_bytes)

    # With original counterevidence intact, the rejected attempt is already recovery-exhausted.
    assert reports._failed_without_generation(actor, old_window, require_recovery_exhausted=True) is True

    # Advance to the very next scheduled cadence boundary; the failed window archives cleanly and reports resume.
    point = point + timedelta(days=1)
    runtime._steward_monitor_next_check.clear()
    dispatched = pump_steward_monitors(runtime)
    assert len(dispatched) == 1
    recovered = finish(runtime, dispatched[0])
    assert recovered["response"]["native_loopx"]["status"] == "committed", recovered

    _, latest_window = reports.current_window(owner)
    assert latest_window is not None
    assert latest_window["window_id"] != old_window["window_id"]
    assert latest_window["due_at"] == old_window["next_due_at"]

    # Old counterevidence and predecessor cadence journal remain intact.
    assert rejected_path.read_bytes() == rejected_bytes
    latest_journal = read_cadence_journal(runtime_root=reports.root, goal_id=actor["goal_id"])
    assert latest_journal is not None and latest_journal.get("supersedes")
    archive = reports.root / "goals" / actor["goal_id"] / "periodic_reports/superseded-cadence" / f"{latest_journal['supersedes']}.json"
    assert json.loads(archive.read_text(encoding="utf-8")) == old_journal

    # The new report discloses the missed window honestly.
    latest_folder = attempt_directory(reports.root, latest_window)
    body = (latest_folder / "report.md").read_text(encoding="utf-8")
    expected_due = old_window["due_at"][:16].replace("T", " ") + "+00:00"
    assert "缺报区间" in body and expected_due in body
    if route_kind == "steward":
        assert transport.steward_reports.reconcile() == 1
        assert reports.health(owner)["publication_verified"] is True


def test_zero_write_host_failure_with_null_top_level_state_written_is_cancellable_and_replaceable(
    steward, tmp_path, monkeypatch,
):
    """Host failures with top-level effects.state_written=None qualify iff journal proves zero writeback."""
    point = datetime.now(timezone.utc).replace(hour=9, minute=1, second=0, microsecond=0) - timedelta(days=2)

    class CalendarClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return point.astimezone(tz) if tz else point.replace(tzinfo=None)

    monkeypatch.setattr(report_host, "datetime", CalendarClock)
    monkeypatch.setattr(cadence_runtime, "datetime", CalendarClock)

    store, runtime, _, _, _, _, _ = steward
    session, reports, _, _ = configured_local_report(steward, tmp_path, monkeypatch, "sqlite")
    sid = session["session_id"]
    actor = reports.selected(sid)["actor"]
    _install_rejected_once_model(steward, tmp_path, sid)

    first = finish(runtime, pump_steward_monitors(runtime)[0])
    _, window = reports.current_window(sid)
    assert window is not None

    # Rewrite the persisted turn + event log to mirror real host_failure envelopes where top-level
    # effects.state_written is None while journal_observation.recorded_effects.state_written is False.
    turn_path = store._turn_path(sid, first["turn_id"])
    event_path = store._event_path(sid, first["turn_id"])
    turn = json.loads(turn_path.read_text(encoding="utf-8"))
    native = turn["response"]["native_loopx"]
    native["effects"]["state_written"] = None
    native["journal_observation"] = {
        "scope": "original_turn",
        "status": "observed",
        "journal_consistent": True,
        "journal_status": "failed",
        "completed_phases": [],
        "recorded_effects": {
            "host_invoked": None,
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
    }

    def _persist(updated_turn: dict[str, object]) -> None:
        turn_path.write_text(json.dumps(updated_turn, ensure_ascii=False), encoding="utf-8")
        updated_events = []
        for raw_line in event_path.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            ev = json.loads(raw_line)
            if ev.get("kind") == "native_loopx.result":
                ev["payload"] = updated_turn["response"]["native_loopx"]
            updated_events.append(json.dumps(ev, ensure_ascii=False))
        event_path.write_text("\n".join(updated_events) + "\n", encoding="utf-8")

    _persist(turn)
    assert reports._has_zero_write_host_failure_effects(native) is True
    assert reports._failed_without_generation(actor, window, require_recovery_exhausted=True) is True

    # Source-only cancellable check also accepts journal-verified state_written=None, and rejects unproven None.
    folder = attempt_directory(reports.root, window)
    rejected_path = folder / "editorial-response.json"
    saved_bytes = rejected_path.read_bytes()
    rejected_path.unlink()
    try:
        assert reports._cancellable_failed_window(actor, window) == {
            "turn_id": first["turn_id"],
            "todo_id": first["loopx_request"]["todo_id"],
        }
        native["journal_observation"]["recorded_effects"]["state_written"] = None
        _persist(turn)
        assert reports._has_zero_write_host_failure_effects(native) is False
        assert reports._cancellable_failed_window(actor, window) is None
        assert reports._failed_without_generation(actor, window, require_recovery_exhausted=False) is False

        native["journal_observation"]["recorded_effects"]["state_written"] = False
        native["journal_observation"]["completed_phases"] = ["writeback"]
        _persist(turn)
        assert reports._has_zero_write_host_failure_effects(native) is False
        assert reports._cancellable_failed_window(actor, window) is None
    finally:
        rejected_path.write_bytes(saved_bytes)

    # Downstream _report_sources rejection (e.g. >4 details items where _load_editorial_response
    # succeeds) must still qualify _has_rejected_editorial_response_only as True.
    from loopx.capabilities.periodic_report.pending_intent import _load_editorial_response

    req_doc = json.loads((folder / "editorial-request.json").read_text(encoding="utf-8"))
    valid_resp = json.loads(saved_bytes.decode("utf-8"))
    # Restore valid source_ref on the last section item, then add 5 detail bullets (>4 cap).
    first_valid_ref = valid_resp["sections"][0]["items"][0]["source_ref"]
    valid_resp["sections"][-1]["items"][0]["source_ref"] = first_valid_ref
    valid_resp["sections"][-1]["items"][0]["details"] = [f"detail {idx}" for idx in range(5)]
    rejected_path.write_text(json.dumps(valid_resp, ensure_ascii=False), encoding="utf-8")
    try:
        # Confirm _load_editorial_response itself accepts the file, while _has_rejected_editorial_response_only
        # still rejects it via downstream _report_sources validation.
        _load_editorial_response(request=req_doc, response_path=rejected_path)
        assert reports._has_rejected_editorial_response_only(folder) is True
    finally:
        rejected_path.write_bytes(saved_bytes)


def test_rejected_editorial_advance_covers_hook_state_write_and_admission_retry() -> None:
    from types import SimpleNamespace
    from loopx.capabilities.native_chat.steward_reports import _StewardReportsBase
    from loopx.capabilities.native_chat.steward_turn_common import native_steward_client_id

    # 1. Hook-only state_written=True host_failure checks
    base_native: dict[str, object] = {
        "status": "failed",
        "result_kind": "host_failure",
        "effects": {
            "host_invoked": True,
            "state_written": True,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "receipt": {
            "ok": True,
            "commit_eligibility": {
                "writeback": False,
                "quota_spend": False,
                "scheduler_ack": False,
            },
        },
        "journal_observation": {
            "journal_consistent": True,
            "journal_status": "failed",
            "completed_phases": [],
            "recorded_effects": {
                "state_written": False,
                "quota_spent": False,
                "scheduler_acknowledged": False,
            },
        },
    }
    # Unproven state_written=True MUST fail closed.
    assert _StewardReportsBase._has_zero_write_host_failure_effects(base_native) is False

    # Proven turn_start hook state write + journal zero-write MUST pass.
    hook_dispatch = {
        "schema_version": "loopx_turn_start_capability_hook_dispatch_v1",
        "phase": "turn_start",
        "registered_count": 1,
        "invoked_count": 1,
        "results": [
            {"hook_id": "lark.turn_start_inbox_sync", "status": "observed", "local_private_state_mutated": True},
        ],
    }
    hook_native = {**base_native, "turn_start_capability_hook_dispatch": hook_dispatch}
    assert _StewardReportsBase._has_zero_write_host_failure_effects(hook_native) is True

    # Uncertain local effects or all-false hooks MUST still fail closed.
    assert _StewardReportsBase._has_zero_write_host_failure_effects(
        {**base_native, "turn_start_capability_hook_dispatch": {**hook_dispatch, "uncertain_local_effects": True}}
    ) is False
    assert _StewardReportsBase._has_zero_write_host_failure_effects(
        {
            **base_native,
            "turn_start_capability_hook_dispatch": {
                **hook_dispatch,
                "results": [{"hook_id": "h1", "status": "observed", "local_private_state_mutated": False}],
            },
        }
    ) is False

    # 2. _latest_report_turn resolves .admission-retry when original was deferred,
    #    and fails closed if continuation loopx_request differs.
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "goal-demo",
        "agent_id": "agent-demo",
        "session_id": "s" * 32,
    }
    window = {"window_id": "cadence_demo"}
    req = {"work_kind": "report", "report_window_id": "cadence_demo", "todo_id": "todo_1", "actor": actor}
    orig_cid = native_steward_client_id(actor, "report.cadence_demo")
    retry_cid = native_steward_client_id(actor, "report.cadence_demo.admission-retry")
    turns_by_cid = {
        orig_cid: {"turn_id": "t_orig", "loopx_request": req},
        retry_cid: {"turn_id": "t_retry", "loopx_request": req},
    }
    fake_store = SimpleNamespace(turn_for_client=lambda _sid, cid: turns_by_cid.get(cid))
    resolved = _StewardReportsBase._latest_report_turn(fake_store, actor, window)
    assert resolved is not None and resolved["turn_id"] == "t_retry"

    turns_by_cid[retry_cid] = {"turn_id": "t_retry", "loopx_request": {**req, "todo_id": "todo_other"}}
    with pytest.raises(ValueError, match="changed its original identity"):
        _StewardReportsBase._latest_report_turn(fake_store, actor, window)
