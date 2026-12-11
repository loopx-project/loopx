"""Verify idempotent, lock-safe Lark group delivery for ManagedSessionReports."""
from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any

from loopx.extensions.lark.managed_session_reports import (
    LARK_DELIVERY_RECEIPT_FILENAME,
    deliver_managed_session_report_to_lark,
    read_managed_session_report_lark_receipt,
    resolve_managed_session_report_lark_target,
)


def test_deliver_managed_session_report_to_lark_retries_cleanly_and_is_idempotent(tmp_path: Path) -> None:
    folder = tmp_path / "attempt"
    folder.mkdir()
    target = {
        "project": tmp_path,
        "config_path": ".loopx/config/updates.json",
        "route_key": "updates",
    }
    calls: list[dict[str, Any]] = []
    fail_first = {"fail": True}

    def fake_sender(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        if fail_first["fail"]:
            fail_first["fail"] = False
            return {"ok": False, "status": "sent_unverified", "blocker": "transient_network"}
        return {
            "ok": True,
            "status": "sent_verified",
            "idempotency_key": "sha256:" + "a" * 64,
            "content_format": "markdown",
            "delivery_part_count": 2,
        }

    # 1. Transient failure returns ok=False and writes no verified receipt.
    first = deliver_managed_session_report_to_lark(
        folder=folder,
        target=target,
        window_id="win-2026-12-11",
        generation_id="gen-001",
        body="# 周期进展报告\n\n- 已完成核心验证",
        sender=fake_sender,
    )
    assert first["ok"] is False
    assert read_managed_session_report_lark_receipt(folder) is None

    # 2. Retry succeeds with identical deterministic delivery_id, markdown format, and unbounded report length.
    second = deliver_managed_session_report_to_lark(
        folder=folder,
        target=target,
        window_id="win-2026-12-11",
        generation_id="gen-001",
        body="# 周期进展报告\n\n- 已完成核心验证",
        sender=fake_sender,
    )
    assert second["ok"] is True
    assert second["reused"] is False
    assert len(calls) == 2
    assert calls[0]["delivery_id"] == calls[1]["delivery_id"] == "periodic-report:win-2026-12-11:gen-001"
    assert calls[1]["content_format"] == "markdown"
    assert calls[1]["short_message_limit"] is None
    assert calls[1]["execute"] is True
    saved = read_managed_session_report_lark_receipt(folder)
    assert saved is not None and saved["status"] == "sent_verified"
    assert saved["delivery_part_count"] == 2
    assert (folder / LARK_DELIVERY_RECEIPT_FILENAME).is_file()

    # 3. Third call reuses the verified receipt with zero additional provider sends.
    third = deliver_managed_session_report_to_lark(
        folder=folder,
        target=target,
        window_id="win-2026-12-11",
        generation_id="gen-001",
        body="# 周期进展报告\n\n- 已完成核心验证",
        sender=fake_sender,
    )
    assert third["ok"] is True and third["reused"] is True
    assert len(calls) == 2


def test_resolve_managed_session_report_lark_target_default_off_when_unenrolled(tmp_path: Path) -> None:
    assert (
        resolve_managed_session_report_lark_target(
            registry_path=tmp_path / "registry.json",
            runtime_root=tmp_path / "runtime",
            goal_id="g1",
            agent_id="a1",
            session={"session_id": "s1", "continuation_reply_route": None},
        )
        is None
    )
    assert (
        resolve_managed_session_report_lark_target(
            registry_path=tmp_path / "registry.json",
            runtime_root=tmp_path / "runtime",
            goal_id="g1",
            agent_id="a1",
            session=None,
        )
        is None
    )


def test_retired_optional_lark_route_returns_none_and_preserves_local_publish(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Removing a session's optional continuation_reply_route from a collector must not block local report publication."""
    project = tmp_path / "project"
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True)
    updates_inbox = cfg_dir / "updates.json"
    updates_inbox.write_text(
        json.dumps({
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "capture_scope": "configured_chat_all",
            "inbox_dir": ".loopx/inbox/updates",
            "chat_id": "oc_updates",
            "reply": {"sender_profile": "bot-profile", "bot_display_name": "Bot", "chat_id": "oc_updates"},
        }),
        encoding="utf-8",
    )
    collector_cfg = cfg_dir / "collector.json"
    collector_cfg.write_text(
        json.dumps({
            "schema_version": "lark_event_collector_config_v1",
            "enabled": True,
            "identity": "bot",
            "profile": "bot-profile",
            "supervisor": "systemd",
            "service_name": "loopx-test-collector",
            "routes": [
                {
                    "route_key": "updates",
                    "chat_id": "oc_updates",
                    "event_inbox_config": ".loopx/config/updates.json",
                }
            ],
        }),
        encoding="utf-8",
    )
    registry_path = project / ".loopx" / "registry.json"
    registry_path.write_text(
        json.dumps({
            "schema_version": "loopx_goal_registry_v1",
            "goals": [
                {
                    "id": "demo-goal",
                    "repo": str(project),
                    "control_plane": {
                        "lark_event_inboxes": {
                            "a1": {
                                "enabled": True,
                                "config_path": ".loopx/config/collector.json",
                            }
                        }
                    },
                }
            ],
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "loopx.extensions.lark.managed_session_reports.resolve_extension_activation",
        lambda *_a, **_kw: {
            "schema_version": "loopx_extension_activation_v0",
            "extension_id": "loopx-lark",
            "enabled": True,
            "doctor_verified": True,
            "required_permissions": ["lark.inbox.read", "lark.reply.send"],
        },
    )
    # Active route resolves cleanly.
    resolved = resolve_managed_session_report_lark_target(
        registry_path=registry_path,
        runtime_root=tmp_path / "runtime",
        goal_id="demo-goal",
        agent_id="a1",
        session={"session_id": "s1", "continuation_reply_route": "updates"},
    )
    assert resolved is not None and resolved["route_key"] == "updates"

    # Retired route no longer in collector returns None instead of raising ValueError.
    retired = resolve_managed_session_report_lark_target(
        registry_path=registry_path,
        runtime_root=tmp_path / "runtime",
        goal_id="demo-goal",
        agent_id="a1",
        session={"session_id": "s1", "continuation_reply_route": "retired-route"},
    )
    assert retired is None


def test_managed_session_reports_publish_delivers_to_lark_outside_controller_lock(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """ManagedSessionReports.publish releases controller.lock before Lark IO and retries cleanly."""
    from loopx.capabilities.native_chat.steward_reports import ManagedSessionReports

    folder = tmp_path / "attempt"
    folder.mkdir()
    body = "# 周期进展汇报\n\n- 项目进展正常。"
    (folder / "report.md").write_text(body, encoding="utf-8")
    (folder / "publication-candidate.json").write_text(json.dumps({"goal_id": "demo-goal"}), encoding="utf-8")

    lock = threading.Lock()
    messages: list[dict[str, object]] = []
    committed_cursors: list[dict[str, object]] = []
    lock_held_during_send: list[bool] = []
    sender_calls = {"count": 0}

    class _Store:
        def load_session(self, _sid: str) -> dict[str, object]:
            return {"session_id": "s1", "continuation_reply_route": "updates"}

        def messages(self, _sid: str) -> list[dict[str, object]]:
            return list(messages)

        def append_message(self, _sid: str, *, role: str, text: str, turn_id: str, message_id: str) -> None:
            if not any(m.get("message_id") == message_id for m in messages):
                messages.append({
                    "role": role,
                    "text": text,
                    "turn_id": turn_id,
                    "message_id": message_id,
                    "created_at": "2026-12-11T05:00:00Z",
                })

    class _Controller:
        def __init__(self) -> None:
            self.lock = lock
            self.store = _Store()
            self.coordination_runtime_root = tmp_path
            self.registry_path = tmp_path / "registry.json"
            self.project_contexts = type("PC", (), {"conversation_bindings": object()})()

    from contextlib import nullcontext

    class _FakeAdmission:
        def launch_lifetime(self, **_kw: Any):
            return nullcontext()

    window = {
        "goal_id": "demo-goal",
        "agent_id": "a1",
        "window_id": "win-1",
        "due_at": "2026-12-11T10:00:00Z",
        "subscription_revision": "rev-1",
    }
    actor = {"goal_id": "demo-goal", "agent_id": "a1", "session_id": "s1"}
    turn = {
        "turn_id": "turn-1",
        "loopx_request": {
            "actor": actor,
            "report_window_id": "win-1",
            "report_subscription_revision": "rev-1",
        },
    }

    reports = ManagedSessionReports(_Controller())  # type: ignore[arg-type]
    monkeypatch.setattr(reports, "selected", lambda _sid: {"actor": actor, "session": {"session_id": "s1"}})
    monkeypatch.setattr(reports, "delivery_current", lambda _sid, _win: True)
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.native_goal_source",
        lambda _ctrl, _gid: (tmp_path / "registry.json", tmp_path),
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.load_goal_from_registry",
        lambda _reg, _gid: {"id": "demo-goal", "control_plane": {}},
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.attempt_directory",
        lambda _root, _win: folder,
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.has_committed_steward_result",
        lambda *_a, **_kw: True,
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_turn.report_turn",
        lambda *_a, **_kw: turn,
    )
    monkeypatch.setattr(
        "loopx.control_plane.goals.first_party_host_admission.capture_first_party_host_goal_ref",
        lambda **_kw: {"goal_id": "demo-goal"},
    )
    monkeypatch.setattr(
        "loopx.control_plane.goals.first_party_host_admission.FirstPartyHostGoalAdmission.for_plan",
        classmethod(lambda cls, **_kw: _FakeAdmission()),
    )
    monkeypatch.setattr(
        "loopx.capabilities.periodic_report.private_generation.validate_private_generation",
        lambda _folder: {"generation_id": "gen-1", "body_sha256": "sha256:" + "b" * 64},
    )
    monkeypatch.setattr(
        "loopx.capabilities.periodic_report.incremental.commit_periodic_report_publication_cursor",
        lambda **kw: committed_cursors.append(kw),
    )
    monkeypatch.setattr(
        "loopx.extensions.lark.managed_session_reports.resolve_managed_session_report_lark_target",
        lambda **_kw: {"project": tmp_path, "config_path": "cfg.json", "route_key": "updates"},
    )

    def fake_send(**_kw: Any) -> dict[str, Any]:
        # Verify controller.lock is NOT held during Lark network IO.
        acquired = lock.acquire(blocking=False)
        lock_held_during_send.append(not acquired)
        if acquired:
            lock.release()
        sender_calls["count"] += 1
        if sender_calls["count"] == 1:
            return {"ok": False, "status": "sent_unverified"}
        return {"ok": True, "status": "sent_verified", "idempotency_key": "sha256:" + "c" * 64}

    monkeypatch.setattr(
        "loopx.extensions.lark.managed_session_reports.send_lark_inbox_message",
        fake_send,
    )

    # First publish fails Lark send -> returns False and does NOT commit publication cursor yet.
    assert reports.publish("s1", window) is False
    assert committed_cursors == []
    assert lock_held_during_send == [False]

    # Retry succeeds -> sends once more, writes lark-delivery.json, and commits publication cursor.
    assert reports.publish("s1", window) is True
    assert len(committed_cursors) == 1
    assert lock_held_during_send == [False, False]
    assert sender_calls["count"] == 2

    # Subsequent replay reuses lark-delivery.json with ZERO extra Lark sends.
    assert reports.publish("s1", window) is True
    assert sender_calls["count"] == 2


def test_resolve_managed_session_report_lark_target_real_extension_activation(
    tmp_path: Path,
) -> None:
    """Real resolve_extension_activation returns enabled+doctor_verified (not active) and must resolve."""
    from loopx.extensions.runtime import (
        default_extension_state_file,
        disable_extension,
        install_extension,
    )

    project = tmp_path / "project"
    config_dir = project / ".loopx" / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "updates.json").write_text(
        json.dumps({
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "capture_scope": "configured_chat_all",
            "inbox_dir": ".loopx/inbox/updates",
            "chat_id": "oc_updates",
            "reply": {"sender_profile": "bot-profile", "bot_display_name": "Bot", "chat_id": "oc_updates"},
        }),
        encoding="utf-8",
    )
    (config_dir / "collector.json").write_text(
        json.dumps({
            "schema_version": "lark_event_collector_config_v1",
            "enabled": True,
            "identity": "bot",
            "profile": "bot-profile",
            "supervisor": "systemd",
            "service_name": "loopx-test-collector",
            "routes": [
                {
                    "route_key": "updates",
                    "chat_id": "oc_updates",
                    "event_inbox_config": ".loopx/config/updates.json",
                }
            ],
        }),
        encoding="utf-8",
    )
    registry_path = project / ".loopx" / "registry.json"
    registry_path.write_text(
        json.dumps({
            "schema_version": "loopx_goal_registry_v1",
            "goals": [
                {
                    "id": "demo-goal",
                    "repo": str(project),
                    "control_plane": {
                        "lark_event_inboxes": {
                            "a1": {
                                "enabled": True,
                                "config_path": ".loopx/config/collector.json",
                            }
                        }
                    },
                }
            ],
        }),
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    state_file = default_extension_state_file(str(runtime_root))
    manifest = Path(__file__).resolve().parents[1] / "loopx/extensions/lark/extension.toml"
    install_extension(manifest, state_file=state_file, execute=True)

    resolved = resolve_managed_session_report_lark_target(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id="demo-goal",
        agent_id="a1",
        session={"session_id": "s1", "continuation_reply_route": "updates"},
    )
    assert resolved is not None
    assert resolved["route_key"] == "updates"
    assert resolved["config_path"] == ".loopx/config/updates.json"

    # Disabling the extension must return None (fail-closed without blocking local publish).
    disable_extension("loopx-lark", state_file=state_file, execute=True)
    assert (
        resolve_managed_session_report_lark_target(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id="demo-goal",
            agent_id="a1",
            session={"session_id": "s1", "continuation_reply_route": "updates"},
        )
        is None
    )


def test_report_prompt_directs_accountable_delivery_outcome(tmp_path: Path) -> None:
    """Report prompt explicitly forbids surface_only so generation turns do not fail host_result_contract."""
    from loopx.capabilities.periodic_report.private_generation import report_prompt

    prompt = report_prompt(
        {
            "destination": "original_managed_session_full_body",
            "reporting": "concise rules",
            "facts": [],
        },
        tmp_path,
    )
    assert "outcome_progress" in prompt
    assert "never surface_only" in prompt
