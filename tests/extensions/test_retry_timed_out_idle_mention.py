from __future__ import annotations

import json
import re
from types import SimpleNamespace
from pathlib import Path
from typing import Any

import pytest

from loopx.chat_store import ChatSessionStore
from loopx.extensions.lark import managed_inbox_steering as steering_mod
from loopx.extensions.lark.event_inbox import (
    external_event_ref,
    ingest_lark_event_inbox,
    is_lark_event_inbox_processed,
    load_lark_event_inbox_config,
    project_lark_event_inbox_urgency,
)
from loopx.extensions.lark.inbox_reply import (
    REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
    record_verified_reply_receipt,
)
from tests.extensions.test_lark_conversation_interaction import (
    _FakeLarkRunner,
    _write_multi_route_collector,
)

_INBOX_TURN_ID_RE = re.compile(r"^inbox\.[0-9a-f]{64}$")


def _setup_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    message_id: str,
    material_review_enabled: bool = True,
) -> tuple[Path, Path, Path, ChatSessionStore, dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    collector, inbox_a, _, _ = _write_multi_route_collector(project)
    if not material_review_enabled:
        doc = json.loads(inbox_a.read_text(encoding="utf-8"))
        doc["material_review"] = {"enabled": False}
        inbox_a.write_text(json.dumps(doc, indent=2), encoding="utf-8")

    ingest_lark_event_inbox(
        project=project,
        config_path=inbox_a,
        events=[
            {
                "schema_version": "lark_event_inbox_event_v0",
                "event_id": f"evt_{message_id}",
                "message_id": message_id,
                "route_key": "group_a",
                "chat_type": "group",
                "thread_id": f"omt_{message_id}",
                "sender_type": "user",
                "content": "@Context Bot please answer this question",
                "mentions": [{"name": "Context Bot", "id": {"open_id": "cli_test"}}],
            }
        ],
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
        upstream_thread_id="thr-retry-idle-mention",
        channel_id="agent.codex",
    )
    store.update_session(
        session["session_id"],
        continue_goal=True,
        continuation_reply_route="group_a",
        continuation_reply_routes=["group_a"],
    )
    enqueued: list[dict[str, Any]] = []

    def _enqueue_turn(**kwargs: Any) -> tuple[dict[str, Any], bool]:
        turn, created = store.create_turn(
            kwargs["session_id"],
            client_turn_id=kwargs["client_turn_id"],
            message=kwargs["message"],
            origin=kwargs.get("origin", "lark"),
        )
        enqueued.append(turn)
        return turn, created

    controller = SimpleNamespace(
        coordination_runtime_root=runtime,
        store=store,
        adapters={},
        enqueue_turn=_enqueue_turn,
    )
    service = SimpleNamespace(
        controller=controller,
        store=store,
        _request=lambda sid, aid, kind: {"session_id": sid, "agent_id": aid, "kind": kind},
        admit=lambda _req: None,
    )
    actor = {
        "session_id": session["session_id"],
        "goal_id": "demo",
        "agent_id": "codex",
        "workspace_path": str(project),
    }
    return project, runtime, inbox_a, store, service, actor, enqueued


def test_timed_out_idle_mention_without_reply_retries_exactly_once_then_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An idle_mention that times out with zero reply receipt retries once via a valid inbox.<sha256> ID."""
    mid = "om_retry_once_01"
    project, runtime, inbox_a, store, service, actor, enqueued = _setup_env(
        tmp_path, monkeypatch, message_id=mid
    )
    runner = _FakeLarkRunner()

    # Initial attempt dispatched and times out before sending any reply.
    turn1 = steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn1 is not None and len(enqueued) == 1
    assert _INBOX_TURN_ID_RE.fullmatch(str(turn1["client_turn_id"]))
    store.update_turn(
        actor["session_id"],
        turn1["turn_id"],
        expected_statuses={"queued", "starting", "running"},
        status="timed_out",
        error_code="host_gate",
    )
    store.release_active_turn(actor["session_id"], turn1["turn_id"])

    # Next idle scan dispatches exactly one bounded retry turn with a distinct valid inbox.<sha256> ID.
    turn2 = steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn2 is not None and len(enqueued) == 2
    assert turn2["turn_id"] != turn1["turn_id"]
    assert turn2["client_turn_id"] != turn1["client_turn_id"]
    assert _INBOX_TURN_ID_RE.fullmatch(str(turn2["client_turn_id"]))

    # If the retry turn ALSO times out with no reply, subsequent scans must NOT spawn a second retry.
    store.update_turn(
        actor["session_id"],
        turn2["turn_id"],
        expected_statuses={"queued", "starting", "running"},
        status="timed_out",
        error_code="host_gate",
    )
    store.release_active_turn(actor["session_id"], turn2["turn_id"])
    assert steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner) is None
    assert len(enqueued) == 2
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is False

    # If the retry turn did record a verified final_answer receipt before timing out, re-scan ACKs cleanly.
    cfg = load_lark_event_inbox_config(project=project, config_path=inbox_a)
    assert record_verified_reply_receipt(
        cfg,
        mid,
        event_id=f"evt_{mid}",
        provider_receipt="sha256:" + "a" * 64,
        reply_message_id="om_retry_reply_01",
    ) is True
    assert steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner) is None
    assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is True
    assert project_lark_event_inbox_urgency(project=project, config_path=inbox_a)["reply_due"] is False
    assert len(enqueued) == 2


@pytest.mark.parametrize("reason", [
    "final_answer_receipt",
    "legacy_untagged_receipt",
    "material_review_disabled",
    "non_empty_response",
    "status_failed",
    "status_interrupted",
    "live_steer_receipt",
    "corrupt_binding",
    "corrupt_binding_entries_dict",
    "corrupt_binding_malformed_entry",
])
def test_timed_out_idle_mention_retry_fails_closed_when_safety_guards_disallow(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
) -> None:
    """Bounded retry must fail closed whenever prior reply evidence, config, status, or binding is unsafe."""
    mid = f"om_failclosed_{reason[:8]}"
    project, runtime, inbox_a, store, service, actor, enqueued = _setup_env(
        tmp_path,
        monkeypatch,
        message_id=mid,
        material_review_enabled=(reason != "material_review_disabled"),
    )
    runner = _FakeLarkRunner()

    if reason == "live_steer_receipt":
        ingress = steering_mod._mention_ingress_id("group_a", mid)
        ordinary_turn, _ = store.create_turn(
            actor["session_id"],
            client_turn_id="ordinary-turn-1",
            message="ordinary work",
            origin="native_loopx",
        )
        store.update_turn(
            actor["session_id"],
            ordinary_turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="timed_out",
        )
        store.release_active_turn(actor["session_id"], ordinary_turn["turn_id"])
        store.create_ingress_receipt(
            actor["session_id"],
            client_ingress_id=ingress,
            mode="live_steer",
            message="steered",
            expected_turn_id=ordinary_turn["turn_id"],
        )
        store.update_ingress_receipt(
            actor["session_id"],
            ingress,
            status="delivered",
            active_turn_id=ordinary_turn["turn_id"],
        )
        assert steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner) is None
        assert len(enqueued) == 0
        return

    turn1 = steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner)
    assert turn1 is not None and len(enqueued) == 1
    target_status = (
        "failed"
        if reason == "status_failed"
        else "interrupted"
        if reason == "status_interrupted"
        else "timed_out"
    )
    update_kwargs: dict[str, Any] = {
        "expected_statuses": {"queued", "starting", "running"},
        "status": target_status,
    }
    if reason == "non_empty_response":
        update_kwargs["response"] = {"schema_version": "loopx_chat_agent_response_v0", "message": "Draft answer"}
    store.update_turn(actor["session_id"], turn1["turn_id"], **update_kwargs)
    store.release_active_turn(actor["session_id"], turn1["turn_id"])

    cfg = load_lark_event_inbox_config(project=project, config_path=inbox_a)
    if reason == "final_answer_receipt":
        assert record_verified_reply_receipt(
            cfg,
            mid,
            event_id=f"evt_{mid}",
            provider_receipt="sha256:" + "b" * 64,
            reply_message_id="om_already_replied_01",
        ) is True
    elif reason == "legacy_untagged_receipt":
        ledger_path = cfg["inbox_path"] / "replies" / "receipts.json"
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        ledger_path.write_text(
            json.dumps(
                {
                    "schema_version": REPLY_RECEIPT_LEDGER_SCHEMA_VERSION,
                    "receipts": {
                        mid: {
                            "event_ref": external_event_ref(f"evt_{mid}"),
                            "provider_receipt": "sha256:" + "c" * 64,
                            "status": "sent_verified",
                            "message_ref": "om_legacy_01",
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
    elif reason == "corrupt_binding":
        bpath = steering_mod._delivery_binding_path(runtime, actor["session_id"], turn1["turn_id"])
        corrupt_raw = "{not-valid-json"
        bpath.write_text(corrupt_raw, encoding="utf-8")
    elif reason == "corrupt_binding_entries_dict":
        bpath = steering_mod._delivery_binding_path(runtime, actor["session_id"], turn1["turn_id"])
        existing = json.loads(bpath.read_text(encoding="utf-8"))
        entry = dict(existing["entries"][0])
        entry["status"] = "delivered"
        existing["entries"] = {mid: entry}
        corrupt_raw = json.dumps(existing, indent=2)
        bpath.write_text(corrupt_raw, encoding="utf-8")
    elif reason == "corrupt_binding_malformed_entry":
        bpath = steering_mod._delivery_binding_path(runtime, actor["session_id"], turn1["turn_id"])
        existing = json.loads(bpath.read_text(encoding="utf-8"))
        existing["entries"] = [{"route": "group_a", "status": "delivered"}]
        corrupt_raw = json.dumps(existing, indent=2)
        bpath.write_text(corrupt_raw, encoding="utf-8")

    assert steering_mod.deliver_idle_mention(service, actor, "group_a", runner=runner) is None
    assert len(enqueued) == 1
    if reason.startswith("corrupt_binding"):
        assert bpath.read_text(encoding="utf-8") == corrupt_raw
    if reason == "final_answer_receipt":
        assert is_lark_event_inbox_processed(project=project, config_path=inbox_a, message_id=mid) is True
