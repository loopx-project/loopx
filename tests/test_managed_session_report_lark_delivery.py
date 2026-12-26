"""Verify idempotent, lock-safe Lark group delivery for ManagedSessionReports."""
from __future__ import annotations

import json
from pathlib import Path
import threading
from typing import Any

import pytest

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

    for field, invalid in (("project", None), ("config_path", False), ("route_key", "  ")):
        with pytest.raises(ValueError):
            deliver_managed_session_report_to_lark(
                folder=folder, target={**target, field: invalid}, window_id="win-2026-12-11",
                generation_id="gen-001", body="example", sender=fake_sender,
            )
    assert not calls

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
            "reply": {
                "enabled": True,
                "sender_profile": "bot-profile",
                "sender_identity": "bot",
                "bot_display_name": "Bot",
                "chat_id": "oc_updates",
            },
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
        "loopx.extensions.runtime.resolve_extension_activation",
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
        "loopx.extensions.lark.inbox_reply.send_lark_inbox_message",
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

    # Health is a readback of this generation, even if an old receipt survives a retry.
    from loopx.capabilities.native_chat import steward_reports

    monkeypatch.setattr(steward_reports, "configuration_summary", lambda _: {"route_ref": "managed-session:s1"})
    monkeypatch.setattr(steward_reports, "read_cadence_journal", lambda **_: {"window": window})
    monkeypatch.setattr(reports, "subscription", lambda _: {})
    monkeypatch.setattr(reports, "_execution_failed", lambda *_: False)
    monkeypatch.setattr(reports, "_published_window", lambda _: True)
    generation = folder / "private-generation.json"
    generation.write_text(json.dumps({"window_id": "win-1", "generation_id": "gen-1", "generation_complete": True}))
    path = folder / LARK_DELIVERY_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    assert reports.health("s1")["lark_delivery_verified"] is True
    for field in ("schema_version", "status", "window_id", "generation_id", "delivery_id", "route_key"):
        path.write_text(json.dumps({**receipt, field: "" if field == "route_key" else "stale"}))
        health = reports.health("s1")
        assert health["publication_verified"] is True
        assert health["lark_delivery_verified"] is False, field
    path.write_text(json.dumps(receipt))
    for key, value in (("generation_id", "gen-2"), ("window_id", "win-2"), ("generation_complete", False)):
        generation.write_text(json.dumps({
            "window_id": "win-1", "generation_id": "gen-1", "generation_complete": True, key: value,
        }))
        health = reports.health("s1")
        assert health["generation_complete"] is (key == "generation_id")
        assert health["lark_delivery_verified"] is False, key
    generation.write_text("{")
    assert reports.health("s1")["generation_complete"] is False
    assert reports.health("s1")["lark_delivery_verified"] is False
    generation.unlink()
    assert reports.health("s1")["lark_delivery_verified"] is False
    assert sender_calls["count"] == 2


@pytest.fixture
def _load_projector_consumers() -> None:
    # These lazy imports bind commands and the projector by name. If first
    # imported under monkeypatch, they keep the fakes after the test ends.
    from importlib import import_module

    import_module("loopx.capabilities.native_chat.managed_retry")
    import_module("loopx.capabilities.native_chat.managed_route")
    import_module("loopx.capabilities.native_chat.steward_reports")
    import_module("loopx.capabilities.native_chat.managed_goal_continuation")
    import_module("loopx.cli_commands.turn_decision")


@pytest.mark.usefixtures("_load_projector_consumers")
@pytest.mark.parametrize("work_kind", ["report", "scheduled_task"])
def test_report_and_scheduled_turns_install_non_preempting_inbox_projector(
    tmp_path: Path, monkeypatch, work_kind: str
) -> None:
    """Frozen periodic reports and scheduled tasks must not be preempted by blocking_work_lane inbox items."""
    import inspect
    from loopx.capabilities.native_chat import steward_turn_execution as ste

    # Verify the execution wiring directly passes allowed_reply_routes=() and
    # defer_material_review_preemption=True for report and scheduled_task work kinds.
    captured_projector_kwargs: list[dict[str, Any]] = []
    captured_turn_call_kwargs: list[dict[str, Any]] = []
    sentinel_projector = object()

    def fake_build_projector(**kwargs: Any):
        captured_projector_kwargs.append(dict(kwargs))
        return sentinel_projector

    def fake_handle_turn_command(_args, **kwargs: Any):
        captured_turn_call_kwargs.append(dict(kwargs))
        kwargs["print_payload"](
            {
                "ok": True,
                "status": "stopped",
                "result_kind": "wait",
                "effects": {"host_invoked": False, "state_written": False, "quota_spent": False},
            }
        )

    monkeypatch.setattr(
        "loopx.cli_commands.lark_inbox.build_lark_operator_inbox_urgency_projector",
        fake_build_projector,
    )
    monkeypatch.setattr("loopx.cli_commands.turn.handle_turn_command", fake_handle_turn_command)
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_commands.native_goal_source",
        lambda _ctrl, _gid: (tmp_path / "registry.json", tmp_path / "runtime"),
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_commands.native_command",
        lambda *_a, **_kw: {"ok": True, "todo": {"todo_id": "todo_report_1", "status": "open"}},
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.report_service",
        lambda _ctrl, _actor: (
            type(
                "_Reports",
                (),
                {
                    "prepare": lambda self, *_a, **_kw: "",
                    "freeze": lambda self, *_a, **_kw: None,
                    "current_window": lambda self, *_a, **_kw: (None, None),
                    "publish": lambda self, *_a, **_kw: False,
                },
            )(),
            "s1",
        ),
    )

    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    class _FakeAdapter(CodexAppServerAdapter):
        def __init__(self):
            self.session = type(
                "_Sess",
                (),
                {"thread_id": "th-1", "context_generation": "gen-1", "_launch_guard": None},
            )()

    req = {
        "work_kind": work_kind,
        "host": "codex-app-server",
        "turn_instance_id": f"managed-session.{work_kind}.1",
        "todo_id": "todo_report_1",
        "actor": {
            "schema_version": "loopx_managed_session_actor_v0",
            "goal_id": "g1",
            "agent_id": "worker-1",
            "session_id": "s1",
            "workspace_path": str(tmp_path),
        },
    }

    class _FakeStore:
        def load_turn(self, _sid: str, _tid: str):
            return {"turn_id": "t1", "loopx_request": req}

        def load_session(self, _sid: str):
            return {"session_id": "s1", "continue_goal": False}

        def append_event(self, *_a, **_kw):
            pass

        def turn_for_client(self, *_a, **_kw):
            return None

    class _FakeHost:
        store = _FakeStore()
        controller = type("_Ctrl", (), {"registry_path": tmp_path / "registry.json", "store": store})()
        bindings = None

        def _admit(self, *_a, **_kw):
            return {"actor": req["actor"], "observation_only": False, "workspace_path": str(tmp_path)}

        def _report_validator(self, *_a, **_kw):
            return lambda *_va, **_vkw: {"status": "passed"}

        def _task_execution_lease(self, *_a, **_kw):
            from contextlib import nullcontext

            return nullcontext({})

        def _task_lease_proof(self, *_a, **_kw):
            return {}

    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_turn_context.finalize_steward_execution_response",
        lambda *_a, **_kw: {"ok": True},
    )

    assert "work_kind" in inspect.getsource(ste.execute_steward_turn)
    ste.execute_steward_turn(
        _FakeHost(),  # type: ignore[arg-type]
        session_id="s1",
        turn_id="t1",
        adapter=_FakeAdapter(),
        event_sink=None,
        context={},
        normalize_advancement=lambda x: dict(x),
        normalize_report=lambda x: dict(x),
        is_replan_deferral=lambda _res: False,
    )
    assert len(captured_projector_kwargs) == 1
    assert captured_projector_kwargs[0]["allowed_reply_routes"] == ()
    assert captured_projector_kwargs[0]["defer_material_review_preemption"] is True
    assert len(captured_turn_call_kwargs) == 1
    assert captured_turn_call_kwargs[0]["native_operator_inbox_urgency_projector"] is sentinel_projector


def test_report_candidate_normalization_and_prompt_rules_reject_surface_only_settlement() -> None:
    """Verified frozen reports normalize surface_only/empty delivery_outcome; prompt aligns with settlement_plan."""
    from loopx.capabilities.native_chat.steward_turn_common import normalize_report_kernel_candidate
    from loopx.control_plane.quota.execution_prompt_rules import build_structured_result_schema_rules

    rules = build_structured_result_schema_rules(allow_completion=True, has_execution_profile=False)
    assert "outcome_gap | outcome_progress | primary_goal_outcome (surface_only cannot settle)" in rules
    assert "delivery_outcome (material results): surface_only" not in rules

    normalized = normalize_report_kernel_candidate(
        {
            "result_kind": "validated_progress",
            "delivery_outcome": "surface_only",
            "delivery_batch_scale": "multi_surface_or_implementation",
            "editorial_response": {"title": "Should be stripped"},
        }
    )
    assert normalized["result_kind"] == "validated_completion"
    assert normalized["delivery_outcome"] == "outcome_progress"
    assert normalized["delivery_batch_scale"] == "multi_surface"
    assert "editorial_response" not in normalized

    omitted = normalize_report_kernel_candidate({"result_kind": "validated_progress"})
    assert "delivery_outcome" not in omitted

    preserved = normalize_report_kernel_candidate(
        {"result_kind": "validated_completion", "delivery_outcome": "primary_goal_outcome"}
    )
    assert preserved["delivery_outcome"] == "primary_goal_outcome"


@pytest.mark.usefixtures("_load_projector_consumers")
def test_correlated_report_replan_probe_governance_reuses_restricted_inbox_projector(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Correlated report replan recovery must pass the same restricted inbox projector into probe_governance."""
    from loopx.capabilities.native_chat import steward_turn_execution as ste
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.cli_commands import lark_inbox as lark_inbox_mod

    captured_projector_kwargs: list[dict[str, object]] = []
    captured_calls: list[dict[str, object]] = []
    sentinel_projector = object()

    def fake_build_projector(**kwargs):
        captured_projector_kwargs.append(dict(kwargs))
        return sentinel_projector

    def fake_handle_turn_command(args, **kwargs):
        captured_calls.append(
            {
                "todo_id": getattr(args, "todo_id", None),
                "turn_instance_id": getattr(args, "turn_instance_id", None),
                "projector": kwargs.get("native_operator_inbox_urgency_projector"),
            }
        )
        printer = kwargs["print_payload"]
        if len(captured_calls) == 1:
            printer({
                "error_code": "turn_todo_selection_deferred",
                "selection_rejection": {"reason_code": "autonomous_replan"},
            })
        elif len(captured_calls) == 2:
            printer({"status": "committed", "result_kind": "replan_required"})
        else:
            printer({"status": "committed", "result_kind": "validated_completion"})

    monkeypatch.setattr(lark_inbox_mod, "build_lark_operator_inbox_urgency_projector", fake_build_projector)
    monkeypatch.setattr("loopx.cli_commands.turn.handle_turn_command", fake_handle_turn_command)
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_commands.native_goal_source",
        lambda _ctrl, _gid: (tmp_path / "registry.json", tmp_path / "runtime"),
    )
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.report_service",
        lambda _ctrl, _actor: (
            type(
                "_FakeReports",
                (),
                {
                    "prepare": lambda self, *_a, **_kw: "report context",
                    "freeze": lambda self, *_a, **_kw: None,
                    "publish": lambda self, *_a, **_kw: True,
                    "current_window": lambda self, _key: (
                        {"window_id": "w1", "todo_id": "todo_report_1"},
                        {"report_id": "r1"},
                    ),
                },
            )(),
            "owner-key",
        ),
    )
    monkeypatch.setattr(
        ste,
        "_resolve_turn_selection_recovery",
        lambda _host, **_kw: (
            {"turn_id": "orig-turn-1", "response": {"native_loopx": {"status": "stopped"}}},
            {"original": {"turn_id": "orig-turn-1", "response": {"native_loopx": {"status": "stopped"}}}},
        ),
    )

    req = {
        "operation": "native_turn",
        "host": "codex-app-server",
        "work_kind": "report",
        "todo_id": "todo_report_1",
        "turn_instance_id": "turn-report-replan-1",
        "original_turn_id": "orig-turn-1",
        "actor": {"goal_id": "g1", "agent_id": "worker", "session_id": "s1"},
    }

    class _FakeAdapter(CodexAppServerAdapter):
        def __init__(self) -> None:
            pass

        adapter_kind = "codex_app_server"

    class _FakeStore:
        def load_turn(self, _sid, tid):
            if tid == "orig-turn-1":
                return {"turn_id": "orig-turn-1", "loopx_request": req, "response": {"native_loopx": {"status": "stopped"}}}
            return {"turn_id": tid, "loopx_request": req}

        def load_session(self, _sid):
            return {"session_id": "s1", "continue_goal": False}

        def append_event(self, *_a, **_kw):
            pass

        def turn_for_client(self, *_a, **_kw):
            return None

    class _FakeHost:
        store = _FakeStore()
        controller = type("_Ctrl", (), {"registry_path": tmp_path / "registry.json", "store": store})()
        bindings = None

        def report_selection_recovery(self, original_turn, **_kw):
            return {"original": original_turn}

        def _admit(self, *_a, **_kw):
            return {"actor": req["actor"], "observation_only": False, "workspace_path": str(tmp_path)}

        def _report_validator(self, *_a, **_kw):
            return lambda *_va, **_vkw: {"status": "passed"}

        def _task_execution_lease(self, *_a, **_kw):
            from contextlib import nullcontext

            return nullcontext({})

        def _task_lease_proof(self, *_a, **_kw):
            return {}

    monkeypatch.setattr(
        ste,
        "finalize_steward_execution_response",
        lambda *_a, **_kw: {"ok": True},
    )

    ste.execute_steward_turn(
        _FakeHost(),  # type: ignore[arg-type]
        session_id="s1",
        turn_id="t-replan",
        adapter=_FakeAdapter(),
        event_sink=None,
        context={},
        normalize_advancement=lambda x: dict(x),
        normalize_report=lambda x: dict(x),
        is_replan_deferral=lambda _res: False,
    )
    assert len(captured_projector_kwargs) == 1
    assert captured_projector_kwargs[0]["allowed_reply_routes"] == ()
    assert captured_projector_kwargs[0]["defer_material_review_preemption"] is True
    assert len(captured_calls) == 3
    assert captured_calls[0]["turn_instance_id"] == "turn-report-replan-1.replan"
    assert captured_calls[0]["todo_id"] == "todo_report_1"
    assert captured_calls[1]["turn_instance_id"] == "turn-report-replan-1.replan"
    assert captured_calls[1]["todo_id"] is None
    assert all(call["projector"] is sentinel_projector for call in captured_calls)
def test_resolve_managed_session_report_lark_target_real_extension_activation(
    tmp_path: Path,
) -> None:
    """Real resolve_extension_activation returns enabled+doctor_verified (not active) and must resolve."""
    from loopx.extensions import lark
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
            "reply": {
                "enabled": True,
                "sender_profile": "bot-profile",
                "sender_identity": "bot",
                "bot_display_name": "Bot",
                "chat_id": "oc_updates",
            },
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
    manifest = Path(lark.__file__).with_name("extension.toml")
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


def test_deliver_managed_session_report_degrades_unresolved_literal_mentions_without_failing(
    tmp_path: Path,
) -> None:
    """Frozen reports with incidental @mentions pass Lark outbound validation without granting mention authority."""
    from loopx.extensions.lark.outbound import LarkOutboundTextError, normalize_lark_outbound_text

    folder = tmp_path / "attempt-mention"
    folder.mkdir()
    target = {
        "project": tmp_path,
        "config_path": ".loopx/config/updates.json",
        "route_key": "updates",
    }
    raw_body = (
        "# Periodic Summary\\n- Waiting on @reviewer and <at broken> tag\n"
        "- CJK adjacent malformed tags: 本周请 <at张三> 与 <at 李四> 以及 <at>王五</at> 跟进\n"
        '- Verified owner: <at user_id="member_demo_1">Demo Owner</at>\n'
        "```text\n@inside_code\n```\n"
    )
    with pytest.raises(LarkOutboundTextError):
        normalize_lark_outbound_text(raw_body, limit=None, preserve_format=True)

    delivered_texts: list[str] = []

    def validating_sender(**kwargs: Any) -> dict[str, Any]:
        normalized = normalize_lark_outbound_text(
            kwargs["text"], limit=None, preserve_format=True
        )
        delivered_texts.append(normalized)
        return {
            "ok": True,
            "status": "sent_verified",
            "idempotency_key": "sha256:" + "b" * 64,
            "content_format": kwargs["content_format"],
            "delivery_part_count": 1,
        }

    res = deliver_managed_session_report_to_lark(
        folder=folder,
        target=target,
        window_id="win-2026-12-15",
        generation_id="gen-mention",
        body=raw_body,
        sender=validating_sender,
    )
    assert res["ok"] is True
    assert res["reused"] is False
    assert len(delivered_texts) == 1
    sent = delivered_texts[0]
    assert "＠reviewer" in sent
    assert "@reviewer" not in sent
    assert "‹at broken>" in sent
    assert "‹at张三>" in sent
    assert "‹at 李四>" in sent
    assert "‹at>王五‹/at>" in sent
    assert '<at user_id="member_demo_1">Demo Owner</at>' in sent
    assert "```text\n@inside_code\n```" in sent

    # Idempotent replay reuses verified receipt with zero duplicate sends.
    replay = deliver_managed_session_report_to_lark(
        folder=folder,
        target=target,
        window_id="win-2026-12-15",
        generation_id="gen-mention",
        body=raw_body,
        sender=validating_sender,
    )
    assert replay["ok"] is True and replay["reused"] is True
    assert len(delivered_texts) == 1

    # Clean report bodies remain unchanged aside from standard outbound normalization.
    clean_folder = tmp_path / "attempt-clean"
    clean_folder.mkdir()
    clean_body = "# Clean Report\n\n- All checks green."
    clean_res = deliver_managed_session_report_to_lark(
        folder=clean_folder,
        target=target,
        window_id="win-2026-12-15",
        generation_id="gen-clean",
        body=clean_body,
        sender=validating_sender,
    )
    assert clean_res["ok"] is True
    assert delivered_texts[-1] == clean_body


def test_resolve_managed_session_report_lark_target_skips_read_only_reply_disabled_route(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """A read-only inbox route with reply.enabled=False must return None instead of failing outbound mirror."""
    project = tmp_path / "project"
    cfg_dir = project / ".loopx" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "intake.json").write_text(
        json.dumps({
            "schema_version": "lark_event_inbox_config_v0",
            "enabled": True,
            "capture_scope": "configured_chat_all",
            "inbox_dir": ".loopx/inbox/intake",
            "reply": {"enabled": False, "received_reaction_emoji": "", "processing_reaction_emoji": ""},
        }),
        encoding="utf-8",
    )
    (cfg_dir / "collector.json").write_text(
        json.dumps({
            "schema_version": "lark_event_collector_config_v1",
            "enabled": True,
            "identity": "bot",
            "profile": "bot-profile",
            "supervisor": "systemd",
            "service_name": "loopx-test-collector",
            "routes": [
                {
                    "route_key": "intake",
                    "chat_id": "oc_intake",
                    "event_inbox_config": ".loopx/config/intake.json",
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
                            "a1": {"enabled": True, "config_path": ".loopx/config/collector.json"}
                        }
                    },
                }
            ],
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        "loopx.extensions.runtime.resolve_extension_activation",
        lambda *_a, **_kw: {
            "schema_version": "loopx_extension_activation_v0",
            "extension_id": "loopx-lark",
            "enabled": True,
            "doctor_verified": True,
            "required_permissions": ["lark.inbox.read", "lark.reply.send"],
        },
    )
    resolved = resolve_managed_session_report_lark_target(
        registry_path=registry_path,
        runtime_root=tmp_path / "runtime",
        goal_id="demo-goal",
        agent_id="a1",
        session={"session_id": "s1", "continuation_reply_route": "intake"},
    )
    assert resolved is None


def test_failed_lark_delivery_does_not_wedge_real_store_finalize_on_message_id_conflict(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Failed Lark mirroring must not pre-occupy managed.<turn_id>.completed in ChatSessionStore."""
    from contextlib import nullcontext
    from loopx.capabilities.native_chat.steward_reports import ManagedSessionReports
    from loopx.chat.store import ChatSessionStore

    store = ChatSessionStore(tmp_path / "runtime")
    session = store.create_session(
        goal_id="demo-goal",
        agent_id="codex",
        adapter_kind="codex",
        upstream_thread_id="thread-1",
    )
    sid = str(session["session_id"])
    accepted = store.accept_managed_turn(
        sid,
        client_turn_id="report-turn-1",
        message="generate report",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request={
            "actor": {"goal_id": "demo-goal", "agent_id": "a1", "session_id": sid},
            "report_window_id": "win-1",
            "report_subscription_revision": "rev-1",
        },
    )
    turn_id = str(accepted.turn["turn_id"])
    folder = tmp_path / "attempt"
    folder.mkdir()
    body = "# Periodic Report\n\n- Verified progress."
    (folder / "report.md").write_text(body, encoding="utf-8")
    (folder / "publication-candidate.json").write_text(json.dumps({"goal_id": "demo-goal"}), encoding="utf-8")

    class _Controller:
        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.store = store
            self.coordination_runtime_root = tmp_path / "runtime"
            self.registry_path = tmp_path / "registry.json"
            self.project_contexts = type("PC", (), {"conversation_bindings": object()})()

    class _FakeAdmission:
        def launch_lifetime(self, **_kw: Any):
            return nullcontext()

    actor = {"goal_id": "demo-goal", "agent_id": "a1", "session_id": sid}
    window = {
        "goal_id": "demo-goal",
        "agent_id": "a1",
        "window_id": "win-1",
        "due_at": "2026-12-21T10:00:00Z",
        "subscription_revision": "rev-1",
    }
    reports = ManagedSessionReports(_Controller())  # type: ignore[arg-type]
    committed_cursors: list[dict[str, object]] = []
    monkeypatch.setattr(reports, "selected", lambda _sid: {"actor": actor, "session": session})
    monkeypatch.setattr(reports, "delivery_current", lambda _sid, _win: True)
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.steward_reports.native_goal_source",
        lambda _ctrl, _gid: (tmp_path / "registry.json", tmp_path / "runtime"),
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
        lambda *_a, **_kw: store.load_turn(sid, turn_id),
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
        lambda _folder: {"generation_id": "gen-1", "body_sha256": "sha256:" + "d" * 64},
    )
    monkeypatch.setattr(
        "loopx.capabilities.periodic_report.incremental.commit_periodic_report_publication_cursor",
        lambda **kw: committed_cursors.append(kw),
    )
    monkeypatch.setattr(
        "loopx.extensions.lark.managed_session_reports.resolve_managed_session_report_lark_target",
        lambda **_kw: {"project": tmp_path, "config_path": "cfg.json", "route_key": "updates"},
    )
    attempts = {"count": 0}

    def fake_send(**_kw: Any) -> dict[str, Any]:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return {"ok": False, "status": "gate_required", "blocker": "lark_inbox_reply_sender_unconfigured"}
        return {"ok": True, "status": "sent_verified", "idempotency_key": "sha256:" + "e" * 64}

    monkeypatch.setattr("loopx.extensions.lark.inbox_reply.send_lark_inbox_message", fake_send)

    # First publish fails Lark send -> returns False without occupying managed.<turn_id>.completed.
    assert reports.publish(sid, window) is False
    assert committed_cursors == []
    assert [row for row in store.messages(sid) if row.get("role") == "agent"] == []

    # Outer turn completion with the fallback notice must NOT conflict on message_id or wedge the turn.
    fallback = "Report generated; original delivery pending verification."
    store.append_message(
        sid,
        role="agent",
        text=fallback,
        turn_id=turn_id,
        message_id=f"managed.{turn_id}.completed",
    )

    # Retry after Lark succeeds appends the full report cleanly under report.<window_id> and commits cursor.
    assert reports.publish(sid, window) is True
    assert len(committed_cursors) == 1
    ids = {row["message_id"]: row["text"] for row in store.messages(sid)}
    assert ids[f"managed.{turn_id}.completed"] == fallback
    assert ids["report.win-1"] == body
