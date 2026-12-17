from __future__ import annotations

import json
import subprocess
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
from loopx.extensions.lark.inbox_reply import record_verified_reply_receipt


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
