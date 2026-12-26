from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from loopx.extensions.lark import managed_inbox_steering as steering_mod
from loopx.extensions.lark.event_inbox import (
    ingest_lark_event_inbox,
    is_lark_event_inbox_processed,
    load_lark_event_inbox_config,
    project_lark_event_inbox_urgency,
)
from loopx.extensions.lark.inbox_reply import read_verified_reply_receipt, record_verified_reply_receipt


def _init_inbox(tmp_path: Path) -> tuple[Path, Path, Path]:
    project = tmp_path / "repo"
    project.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    (project / ".gitignore").write_text(".loopx/\n", encoding="utf-8")
    (project / ".loopx" / "inbox" / "primary").mkdir(parents=True, exist_ok=True)
    cfg_path = project / ".loopx" / "config" / "primary.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "lark_event_inbox_config_v0",
                "enabled": True,
                "inbox_dir": ".loopx/inbox/primary",
                "capture_scope": "configured_chat_all",
                "material_review": {"enabled": True, "drain_limit": 20},
                "reply": {
                    "enabled": True,
                    "sender_identity": "bot",
                    "sender_profile": "synthetic-bot",
                    "chat_id": "oc_ackfail0000001",
                    "bot_app_id": "cli_ackfail00001",
                    "bot_open_id": "ou_ackfail000001",
                    "bot_display_name": "SyntheticBot",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    return project, cfg_path, runtime_root


def _ingest_mention(project: Path, cfg_path: Path, message_id: str) -> None:
    now_ms = int(time.time() * 1000) - 1000
    ingest_lark_event_inbox(
        project=project,
        config_path=cfg_path,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{message_id}",
                "message_id": message_id,
                "create_time": str(now_ms),
                "sender_type": "user",
                "sender_id": "ou_owner_ack0001",
                "content": "@SyntheticBot please check status",
                "route_key": "primary-route",
                "attachment_count": 0,
                "mentions": [{"id": {"open_id": "ou_ackfail000001"}, "name": "SyntheticBot"}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )


def test_cleanup_failed_turn_acks_message_when_sent_verified_reply_receipt_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A timed-out Turn whose reply already has a sent_verified receipt must ACK so reply_due clears."""
    project, cfg_path, runtime_root = _init_inbox(tmp_path)
    msg_id = "om_ackfail_replied01"
    _ingest_mention(project, cfg_path, msg_id)
    inbox_cfg = load_lark_event_inbox_config(project=project, config_path=cfg_path)
    assert record_verified_reply_receipt(
        inbox_cfg,
        msg_id,
        event_id=f"evt_{msg_id}",
        provider_receipt="sha256:" + "a" * 64,
        reply_message_id="om_reply_verified01",
    ) is True
    ledger = inbox_cfg["inbox_path"] / "replies" / "receipts.json"
    if sys.platform != "win32":
        assert ledger.stat().st_mode & 0o777 == 0o600
    readback = read_verified_reply_receipt(inbox_cfg, msg_id)
    assert readback["status"] == "sent_verified" and readback["acknowledged"] is False
    assert project_lark_event_inbox_urgency(project=project, config_path=cfg_path)["reply_due"] is True

    sid = "a" * 32
    tid = "b" * 32
    steering_mod._record_managed_delivery_binding(
        runtime_root=runtime_root,
        session_id=sid,
        turn_id=tid,
        goal_id="g-ackfail",
        agent_id="worker-1",
        kind="idle_mention",
        route="primary-route",
        message_id=msg_id,
        client_ingress_id=steering_mod._mention_ingress_id("primary-route", msg_id),
        project=project,
        config_path=cfg_path,
    )
    monkeypatch.setattr(
        steering_mod,
        "finalize_feedback",
        lambda **_kw: {"ok": True, "removed_count": 1, "remaining_count": 0},
    )

    class _StubController:
        coordination_runtime_root = runtime_root
        store = type("_S", (), {"root": runtime_root / "chat"})()

    results = steering_mod.cleanup_failed_managed_inbox_mention_turn(
        _StubController(),
        session={"session_id": sid},
        turn={"turn_id": tid, "status": "timed_out"},
    )
    assert len(results) == 1
    assert results[0]["acknowledged_verified_reply"] is True
    assert results[0]["status"] == "failed_cleaned"
    assert is_lark_event_inbox_processed(project=project, config_path=cfg_path, message_id=msg_id) is True
    assert project_lark_event_inbox_urgency(project=project, config_path=cfg_path)["reply_due"] is False


def test_live_steer_verified_reply_recovers_after_first_ack_oserror_across_store_reopen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When live_steer has only a delivery receipt (turn_for_client is None) and first ACK fails, re-scan ACKs."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from loopx.chat.store import ChatSessionStore
    from loopx.extensions.lark.conversation_interaction import deliver_lark_markdown_reply
    from tests.extensions.test_lark_conversation_interaction import (
        _FakeLarkRunner,
        _write_multi_route_collector,
    )

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, _, _ = _write_multi_route_collector(project)
    started = datetime.now(timezone.utc) - timedelta(seconds=30)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    mid = "om_live_steer_retry01"
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{mid}",
                "message_id": mid,
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_ls_retry",
                "sender_type": "user",
                "content": "@Context Bot summarize status",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )
    monkeypatch.setattr(steering_mod, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering_mod,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    store = ChatSessionStore(runtime)
    session = store.create_session(
        goal_id="demo",
        managed_agent_id="codex",
        managed_workspace_path=str(project),
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thr-live-steer-retry",
        channel_id="agent.codex",
    )
    store.update_session(
        session["session_id"],
        continue_goal=True,
        continuation_reply_route="group_a",
        continuation_reply_routes=["group_a"],
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="ordinary-advancement-turn-1",
        message="continue ordinary work",
        origin="native_loopx",
    )
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        expected_statuses={"queued", "starting", "running"},
        status="running",
        started_at=started.isoformat(),
    )
    ingress = steering_mod._mention_ingress_id("group_a", mid)
    store.create_ingress_receipt(
        session["session_id"],
        client_ingress_id=ingress,
        mode="live_steer",
        message="@Context Bot summarize status",
        expected_turn_id=turn["turn_id"],
    )
    store.update_ingress_receipt(
        session["session_id"],
        ingress,
        status="delivered",
        active_turn_id=turn["turn_id"],
    )
    assert store.turn_for_client(session["session_id"], ingress) is None

    runner = _FakeLarkRunner()
    # Step 1: Interim steering notice (does not write a final_answer receipt) + binding.
    steering_mod._record_managed_delivery_binding(
        runtime_root=runtime,
        session_id=session["session_id"],
        turn_id=turn["turn_id"],
        goal_id="demo",
        agent_id="codex",
        kind="live_steer",
        route="group_a",
        message_id=mid,
        client_ingress_id=ingress,
        project=project,
        config_path=inbox_a,
    )
    deliver_lark_markdown_reply(
        project=project,
        config_path=inbox_a,
        message_id=mid,
        text="已送达当前回合。",
        finalize_reactions=False,
        acknowledge=False,
        record_event_receipt=False,
        delivery_id=f"steer-receipt:{ingress}",
        runner=runner,
    )
    # Step 2: Real final answer delivered before timeout writes receipt_purpose="final_answer".
    ans_res = deliver_lark_markdown_reply(
        project=project,
        config_path=inbox_a,
        message_id=mid,
        text="Final verified answer for live steer.",
        finalize_reactions=True,
        acknowledge=False,
        record_event_receipt=True,
        delivery_id="final-live-steer-answer",
        runner=runner,
    )
    assert ans_res["reply_verified"] is True
    assert len(runner.sent_replies) == 2

    # Step 3: Turn times out and releases active_turn_id; first ACK raises OSError, marking binding failed_cleaned.
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        expected_statuses={"running"},
        status="timed_out",
    )
    store.release_active_turn(session["session_id"], turn["turn_id"])
    timed_out_turn = store.load_turn(session["session_id"], turn["turn_id"])
    assert timed_out_turn is not None

    real_ack = steering_mod.acknowledge_lark_event_inbox

    def _fail_ack_once(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise OSError("transient disk error")

    monkeypatch.setattr(steering_mod, "acknowledge_lark_event_inbox", _fail_ack_once)
    controller1 = SimpleNamespace(coordination_runtime_root=runtime, store=store)
    steering_mod.cleanup_failed_managed_inbox_mention_turn(
        controller1,
        session=store.load_session(session["session_id"]) or {},
        turn=timed_out_turn,
        runner=runner,
    )
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is False
    assert project_lark_event_inbox_urgency(project=project, config_path=inbox_a)["reply_due"] is True

    # Step 4: Restore ACK, reopen store, and run deliver_idle_mention twice.
    monkeypatch.setattr(steering_mod, "acknowledge_lark_event_inbox", real_ack)
    reopened = ChatSessionStore(runtime)
    controller2 = SimpleNamespace(coordination_runtime_root=runtime, store=reopened)
    service2 = SimpleNamespace(controller=controller2, store=reopened)
    actor = {"session_id": session["session_id"], "goal_id": "demo", "agent_id": "codex"}

    assert steering_mod.deliver_idle_mention(service2, actor, "group_a", runner=runner) is None
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is True
    assert project_lark_event_inbox_urgency(project=project, config_path=inbox_a)["reply_due"] is False
    assert steering_mod.deliver_idle_mention(service2, actor, "group_a", runner=runner) is None
    # Exactly 1 steering notice + 1 final answer; zero duplicate replies sent on recovery.
    assert len(runner.sent_replies) == 2


@pytest.mark.parametrize("failed_status", ["failed", "timed_out", "interrupted"])
def test_steering_feedback_alone_preserves_unanswered_mentions_across_failed_statuses(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failed_status: str,
) -> None:
    """Interim steering notices must not record final-answer receipts or ACK unanswered mentions on failure."""
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    from loopx.extensions.lark.inbox_reply import read_verified_reply_receipt
    from tests.extensions.test_lark_conversation_interaction import (
        _FakeLarkRunner,
        _write_multi_route_collector,
    )

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, inbox_b, _ = _write_multi_route_collector(project)
    started = datetime.now(timezone.utc) - timedelta(seconds=30)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    for inbox_cfg_path, route_key, mid in [
        (inbox_a, "group_a", "om_steer_only_a"),
        (inbox_b, "group_b", "om_steer_only_b"),
    ]:
        ingest_lark_event_inbox(
            project=project,
            config_path=inbox_cfg_path,
            events=[
                {
                    "schema_version": "lark_event_inbox_event_v0",
                    "event_id": f"evt_{mid}",
                    "message_id": mid,
                    "route_key": route_key,
                    "chat_type": "group",
                    "thread_id": f"omt_{mid}",
                    "sender_type": "user",
                    "content": "@Context Bot please answer",
                    "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
                }
            ],
            live_received_at_ms=now_ms,
            execute=True,
        )
    monkeypatch.setattr(steering_mod, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering_mod,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    session = {
        "session_id": "sess-steer-fail",
        "continue_goal": True,
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "active_turn_id": "turn-steer-fail",
        "continuation_reply_route": "group_a",
        "continuation_reply_routes": ["group_a", "group_b"],
    }
    turn = {
        "turn_id": "turn-steer-fail",
        "status": "running",
        "upstream_turn_id": "up-steer-fail",
        "started_at": started.isoformat(),
        "loopx_request": {
            "work_kind": "native_turn",
            "actor": {"session_id": "sess-steer-fail", "agent_id": "codex", "goal_id": "demo"},
        },
    }
    receipts: set[str] = set()
    service = Mock()
    service.store.load_session.return_value = session
    service.store.turn_for_client.return_value = None
    service.store.steering_receipt.side_effect = lambda _sid, cid: (
        {"status": "delivered", "active_turn_id": "turn-steer-fail"} if cid in receipts else None
    )
    service.controller.coordination_runtime_root = runtime
    service.controller.store = service.store

    def _fake_steer(**kwargs: Any) -> tuple[dict[str, Any], bool]:
        cid = kwargs["client_ingress_id"]
        if cid in receipts:
            return turn, False
        receipts.add(cid)
        return turn, True

    service.controller.steer_active_turn.side_effect = _fake_steer
    runner = _FakeLarkRunner()
    observations: dict[str, tuple[str, float, Any]] = {}

    steering_mod.steer_running_inbox(service, session, turn, observations, runner=runner)
    assert len(runner.sent_replies) == 2
    assert all(r["text"] == "已送达当前回合。" for r in runner.sent_replies)

    # Neither route should have a final-answer receipt recorded from the interim steering notice.
    for inbox_cfg_path, mid in [(inbox_a, "om_steer_only_a"), (inbox_b, "om_steer_only_b")]:
        cfg = load_lark_event_inbox_config(project=project, config_path=inbox_cfg_path)
        assert read_verified_reply_receipt(cfg, mid)["status"] == "pending"

    # Turn ends in failed/timed_out/interrupted without sending any final answer.
    failed_turn = {**turn, "status": failed_status}
    service.store.load_turn.return_value = failed_turn
    steering_mod.cleanup_failed_managed_inbox_mention_turn(
        service.controller,
        session=session,
        turn=failed_turn,
        runner=runner,
    )
    for inbox_cfg_path, route_key, mid in [
        (inbox_a, "group_a", "om_steer_only_a"),
        (inbox_b, "group_b", "om_steer_only_b"),
    ]:
        assert is_lark_event_inbox_processed(project=project, config_path=inbox_cfg_path, message_id=mid) is False
        assert project_lark_event_inbox_urgency(project=project, config_path=inbox_cfg_path)["reply_due"] is True
        # Re-scanning the existing failed turn must also preserve the unanswered mention.
        steering_mod._reconcile_existing_ingress_if_settled(
            service,
            delivery_root=runtime,
            session=session,
            actor={"session_id": "sess-steer-fail", "goal_id": "demo", "agent_id": "codex"},
            route=route_key,
            message_id=mid,
            ingress=steering_mod._mention_ingress_id(route_key, mid),
            project=project,
            config_path=inbox_cfg_path,
            existing_turn=failed_turn,
            existing_receipt={"status": "delivered", "active_turn_id": "turn-steer-fail"},
            runner=runner,
        )
        assert is_lark_event_inbox_processed(project=project, config_path=inbox_cfg_path, message_id=mid) is False
        assert project_lark_event_inbox_urgency(project=project, config_path=inbox_cfg_path)["reply_due"] is True


def test_steering_feedback_followed_by_final_answer_then_timeout_acks_cleanly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When steering notice runs first and a real final answer is later sent before timeout, cleanup ACKs."""
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    from loopx.extensions.lark.conversation_interaction import deliver_lark_markdown_reply
    from loopx.extensions.lark.inbox_reply import (
        REPLY_RECEIPT_PURPOSE_FINAL_ANSWER,
        read_verified_reply_receipt,
    )
    from tests.extensions.test_lark_conversation_interaction import (
        _FakeLarkRunner,
        _write_multi_route_collector,
    )

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, _, _ = _write_multi_route_collector(project)
    started = datetime.now(timezone.utc) - timedelta(seconds=30)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    mid = "om_steer_then_ans"
    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{mid}",
                "message_id": mid,
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": "omt_steer_ans",
                "sender_type": "user",
                "content": "@Context Bot summarize findings",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
        live_received_at_ms=now_ms,
        execute=True,
    )
    monkeypatch.setattr(steering_mod, "native_goal_source", lambda _c, _g: (tmp_path / "reg.json", runtime))
    monkeypatch.setattr(
        steering_mod,
        "resolve_goal_project_route",
        lambda **_kw: (
            {"control_plane": {"lark_event_inbox": {"enabled": True, "config_path": str(collector)}}},
            project,
            None,
        ),
    )
    monkeypatch.setattr(steering_mod, "_resolve_lark_activation", lambda *_a, **_kw: {"ok": True})

    session = {
        "session_id": "sess-steer-ans",
        "continue_goal": True,
        "managed_agent_id": "codex",
        "goal_id": "demo",
        "active_turn_id": "turn-steer-ans",
        "continuation_reply_route": "group_a",
        "continuation_reply_routes": ["group_a"],
    }
    turn = {
        "turn_id": "turn-steer-ans",
        "status": "running",
        "upstream_turn_id": "up-steer-ans",
        "started_at": started.isoformat(),
        "loopx_request": {
            "work_kind": "native_turn",
            "actor": {"session_id": "sess-steer-ans", "agent_id": "codex", "goal_id": "demo"},
        },
    }
    service = Mock()
    service.store.load_session.return_value = session
    service.store.turn_for_client.return_value = None
    service.store.steering_receipt.return_value = None
    service.controller.coordination_runtime_root = runtime
    service.controller.store = service.store
    service.controller.steer_active_turn.return_value = (turn, True)
    runner = _FakeLarkRunner()

    # Step 1: Steering notice delivered first without writing an event receipt.
    steering_mod.steer_running_inbox(service, session, turn, {}, runner=runner)
    cfg = load_lark_event_inbox_config(project=project, config_path=inbox_a)
    assert read_verified_reply_receipt(cfg, mid)["status"] == "pending"

    # Step 2: Real final answer delivered (e.g. direct reply before ACK) writes a final_answer receipt.
    ans_res = deliver_lark_markdown_reply(
        project=project,
        config_path=inbox_a,
        message_id=mid,
        text="Final verified answer body.",
        finalize_reactions=True,
        acknowledge=False,
        record_event_receipt=True,
        delivery_id="final-answer-before-timeout",
        runner=runner,
    )
    assert ans_res["reply_verified"] is True
    obs = read_verified_reply_receipt(cfg, mid)
    assert obs["status"] == "sent_verified"
    assert obs["receipt"]["receipt_purpose"] == REPLY_RECEIPT_PURPOSE_FINAL_ANSWER
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is False

    # Step 3: Turn times out before explicit ACK -> cleanup sees final_answer receipt and ACKs cleanly.
    timed_out = {**turn, "status": "timed_out"}
    service.store.load_turn.return_value = timed_out
    steering_mod.cleanup_failed_managed_inbox_mention_turn(
        service.controller,
        session=session,
        turn=timed_out,
        runner=runner,
    )
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is True
    assert project_lark_event_inbox_urgency(project=project, config_path=inbox_a)["reply_due"] is False


def test_legacy_untagged_receipt_fails_closed_until_final_answer_upgrades_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pre-existing receipts lacking receipt_purpose stay pending on failure until a final answer upgrades them."""
    from loopx.extensions.lark.event_inbox import external_event_ref
    from loopx.extensions.lark.inbox_reply import (
        REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
        REPLY_RECEIPT_PURPOSE_FINAL_ANSWER,
        read_verified_reply_receipt,
    )

    project, cfg_path, runtime_root = _init_inbox(tmp_path)
    msg_id = "om_legacy_untagged01"
    _ingest_mention(project, cfg_path, msg_id)
    inbox_cfg = load_lark_event_inbox_config(project=project, config_path=cfg_path)
    ledger_path = inbox_cfg["inbox_path"] / "replies" / "receipts.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text(
        json.dumps(
            {
                "schema_version": REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
                "receipts": {
                    msg_id: {
                        "event_ref": external_event_ref(f"evt_{msg_id}"),
                        "provider_receipt": "sha256:" + "d" * 64,
                        "status": "sent_verified",
                        "message_ref": "om_reply_ambiguous01",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    # Legacy receipt without receipt_purpose must NOT auto-ACK on failed-turn cleanup.
    assert steering_mod._ack_if_verified_reply_exists(
        project=project,
        config_path=cfg_path,
        message_id=msg_id,
    ) is False
    assert is_lark_event_inbox_processed(project=project, config_path=cfg_path, message_id=msg_id) is False
    assert project_lark_event_inbox_urgency(project=project, config_path=cfg_path)["reply_due"] is True

    # Once a verified final answer records receipt_purpose="final_answer", it supersedes the legacy entry.
    assert record_verified_reply_receipt(
        inbox_cfg,
        msg_id,
        event_id=f"evt_{msg_id}",
        provider_receipt="sha256:" + "e" * 64,
        reply_message_id="om_reply_final_upgrade01",
    ) is True
    obs = read_verified_reply_receipt(inbox_cfg, msg_id)
    assert obs["status"] == "sent_verified"
    assert obs["receipt"]["receipt_purpose"] == REPLY_RECEIPT_PURPOSE_FINAL_ANSWER
    assert obs["receipt"]["message_ref"] == "om_reply_final_upgrade01"
    assert steering_mod._ack_if_verified_reply_exists(
        project=project,
        config_path=cfg_path,
        message_id=msg_id,
    ) is True
    assert is_lark_event_inbox_processed(project=project, config_path=cfg_path, message_id=msg_id) is True
    assert project_lark_event_inbox_urgency(project=project, config_path=cfg_path)["reply_due"] is False


def test_cleanup_failed_turn_does_not_ack_when_no_verified_reply_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed/timed-out Turn without a verified reply receipt must clean reactions without ACKing."""
    project, cfg_path, runtime_root = _init_inbox(tmp_path)
    msg_id = "om_ackfail_unreplied1"
    _ingest_mention(project, cfg_path, msg_id)

    sid = "c" * 32
    tid = "d" * 32
    steering_mod._record_managed_delivery_binding(
        runtime_root=runtime_root,
        session_id=sid,
        turn_id=tid,
        goal_id="g-ackfail",
        agent_id="worker-1",
        kind="idle_mention",
        route="primary-route",
        message_id=msg_id,
        client_ingress_id=steering_mod._mention_ingress_id("primary-route", msg_id),
        project=project,
        config_path=cfg_path,
    )
    monkeypatch.setattr(
        steering_mod,
        "finalize_feedback",
        lambda **_kw: {"ok": True, "removed_count": 1, "remaining_count": 0},
    )

    class _StubController:
        coordination_runtime_root = runtime_root
        store = type("_S", (), {"root": runtime_root / "chat"})()

    results = steering_mod.cleanup_failed_managed_inbox_mention_turn(
        _StubController(),
        session={"session_id": sid},
        turn={"turn_id": tid, "status": "timed_out"},
    )
    assert len(results) == 1
    assert results[0]["acknowledged_verified_reply"] is False
    assert results[0]["status"] == "failed_cleaned"
    assert is_lark_event_inbox_processed(project=project, config_path=cfg_path, message_id=msg_id) is False
    assert project_lark_event_inbox_urgency(project=project, config_path=cfg_path)["reply_due"] is True


def test_reconcile_existing_failed_ingress_recovers_legacy_unacked_verified_reply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Legacy failed_cleaned bindings whose message already has a sent_verified receipt still self-heal on rescan."""
    project, cfg_path, runtime_root = _init_inbox(tmp_path)
    msg_id = "om_ackfail_legacy001"
    _ingest_mention(project, cfg_path, msg_id)
    inbox_cfg = load_lark_event_inbox_config(project=project, config_path=cfg_path)
    assert record_verified_reply_receipt(
        inbox_cfg,
        msg_id,
        event_id=f"evt_{msg_id}",
        provider_receipt="sha256:" + "b" * 64,
        reply_message_id="om_reply_legacy001",
    ) is True
    sid = "e" * 32
    tid = "f" * 32
    ingress = steering_mod._mention_ingress_id("primary-route", msg_id)
    binding_path = steering_mod._delivery_binding_path(runtime_root, sid, tid)
    binding_path.parent.mkdir(parents=True, exist_ok=True)
    binding_path.write_text(
        json.dumps(
            {
                "schema_version": steering_mod._DELIVERY_BINDING_SCHEMA_VERSION,
                "session_id": sid,
                "turn_id": tid,
                "entries": [
                    {
                        "kind": "idle_mention",
                        "route": "primary-route",
                        "message_id": msg_id,
                        "client_ingress_id": ingress,
                        "project": str(project),
                        "config_path": str(cfg_path),
                        "status": "failed_cleaned",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    class _StubStore:
        root = runtime_root / "chat"

        def load_turn(self, _sid: str, _tid: str) -> dict[str, Any]:
            return {"turn_id": tid, "status": "timed_out"}

        def load_session(self, _sid: str) -> dict[str, Any]:
            return {"session_id": sid}

    class _StubController:
        coordination_runtime_root = runtime_root
        store = _StubStore()

    class _StubService:
        controller = _StubController()

    steering_mod._reconcile_existing_ingress_if_settled(
        _StubService(),
        delivery_root=runtime_root,
        session={"session_id": sid},
        actor={"session_id": sid, "goal_id": "g-ackfail", "agent_id": "worker-1"},
        route="primary-route",
        message_id=msg_id,
        ingress=ingress,
        project=project,
        config_path=cfg_path,
        existing_turn={"turn_id": tid, "status": "timed_out"},
        existing_receipt=None,
    )
    assert is_lark_event_inbox_processed(project=project, config_path=cfg_path, message_id=msg_id) is True
    assert project_lark_event_inbox_urgency(project=project, config_path=cfg_path)["reply_due"] is False
