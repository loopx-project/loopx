"""Read-only Steward cards on the original, authenticated Lark conversation."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from importlib import import_module
import json
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .private_conversations import LarkPrivateConversations

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "StewardFastPathError": ("loopx.capabilities.native_chat.steward_triage", "StewardFastPathError"),
    "StewardFastPathIntent": ("loopx.capabilities.native_chat.steward_triage", "StewardFastPathIntent"),
    "parse_steward_fast_path_intent": ("loopx.capabilities.native_chat.steward_triage", "parse_steward_fast_path_intent"),
    "project_steward_triage": ("loopx.capabilities.native_chat.steward_triage", "project_steward_triage"),
    "RESUMABLE_SESSION_STATES": ("loopx.chat.store", "RESUMABLE_SESSION_STATES"),
    "_atomic_write_json": ("loopx.chat.store", "_atomic_write_json"),
    "_read_json": ("loopx.chat.store", "_read_json"),
    "exclusive_file_lock": ("loopx.file_lock", "exclusive_file_lock"),
    "callback_timestamp": ("loopx.extensions.lark.card_callback", "callback_timestamp"),
    "verify_callback_card": ("loopx.extensions.lark.card_callback", "verify_callback_card"),
    "identity_ref": ("loopx.extensions.lark.conversation_identity", "identity_ref"),
    "call": ("loopx.extensions.lark.goal_channel_transport", "call"),
    "find_first_string": ("loopx.extensions.lark.goal_channel_transport", "find_first_string"),
    "json_payload": ("loopx.extensions.lark.goal_channel_transport", "json_payload"),
    "lark_args": ("loopx.extensions.lark.goal_channel_transport", "lark_args"),
    "LARK_MESSAGE_ID_PATTERN": ("loopx.extensions.lark.identity_shapes", "LARK_MESSAGE_ID_PATTERN"),
    "require_card_callback_identity": ("loopx.extensions.lark.identity_shapes", "require_card_callback_identity"),
    "build_lark_markdown_reply_card": ("loopx.extensions.lark.ts_bridge", "build_lark_markdown_reply_card"),
    "build_steward_triage_card": ("loopx.extensions.lark.ts_bridge", "build_steward_triage_card"),
    "steward_triage_without_buttons": ("loopx.extensions.lark.ts_bridge", "steward_triage_without_buttons"),
    "private_source_text": ("loopx.extensions.lark.private_ingress", "private_source_text"),
}


def _lazy_resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _lazy_resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))

TRIAGE_CARD_ACTION = "loopx_private_steward_triage_v0"
_ROW_ID = re.compile(r"^[0-9a-f]{24}$")
_CARD_LIFETIME = timedelta(days=1)
# Lark's send UUID is time-bounded. Keep a smaller retry window and retain an
# ambiguous receipt after it expires instead of resending a possibly sent card.
_SEND_RETRY_WINDOW = timedelta(minutes=20)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def private_steward(binding: Mapping[str, Any]) -> bool:
    return (
        binding.get("enabled") is True and binding.get("context_kind") == "steward"
        and binding.get("audience", "owner") == "owner"
    )


def _message_action(text: str) -> dict[str, str] | None:
    # Only documented, explicit shortcuts are intercepted. Legacy aliases and
    # sentences containing the words keep the ordinary conversation behavior.
    tokens = text.split(maxsplit=1)
    if not tokens or tokens[0].casefold() not in {"/triage", "/gates", "/todos"}:
        return None
    try:
        intent = _lazy_resolve("parse_steward_fast_path_intent")(text)
    except _lazy_resolve("StewardFastPathError"):
        return {"operation": "invalid"}
    if intent is None:
        return None
    if text.casefold() == "/triage":
        return {"operation": "menu"}
    return {
        "operation": "query", "focus": intent.focus,
        "goals": " ".join(intent.requested_goal_ids),
    }


def profile_supports_cards(profile: Mapping[str, object]) -> bool:
    return profile.get("audience") == "owner" and profile.get("context_kind") == "steward"


def _selected_session(transport: LarkPrivateConversations, channel: str) -> dict[str, Any] | None:
    resumable_states = _lazy_resolve("RESUMABLE_SESSION_STATES")
    store = transport.core.controller.store
    rows = store.list_sessions(channel_id=channel)
    active = [row for row in rows if row.get("status") in resumable_states]
    current = max(active, key=lambda row: str(row.get("created_at") or ""), default=None)
    if current is None:
        return None
    if sum(row["session_id"] == current["session_id"] for row in active) != 1:
        raise ValueError("ambiguous Steward Session")
    session = store.load_session(current["session_id"])
    if not isinstance(session, dict) or session.get("status") not in resumable_states:
        raise ValueError("Steward Session changed")
    return session


def _resolve(
    transport: LarkPrivateConversations, record: dict[str, Any], selected: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str | None]:
    binding_id, source = record["binding_id"], record["source"]
    if record["event"].get("chat_type") != "p2p" or source.get("private_human_message") is not True:
        raise ValueError("triage requires a private owner source")
    if selected is None:
        selected = transport.bindings.resolve(binding_id=binding_id, include_observation=True, **source)
    binding = selected["binding"]
    if not private_steward(binding) or binding["transport_ref"] != record["profile"]:
        raise ValueError("triage source is unavailable")
    session = _selected_session(transport, selected["channel_id"])
    if session is not None:
        if not isinstance(session.get("steward_context"), dict):
            raise ValueError("Steward Session has no bound context")
        selected = transport.bindings.resolve(
            binding_id=binding_id, session=session, session_context=session["steward_context"],
            include_observation=True, **source,
        )
    sid = session["session_id"] if session is not None else None
    stamp = record.get("triage")
    if stamp is not None and (stamp["session"] != sid or stamp["channel"] != selected["channel_id"]):
        raise ValueError("triage card belongs to another Session")
    return selected, sid


def capture_message(
    transport: LarkPrivateConversations, path: Path, record: dict[str, Any],
    selected: dict[str, Any], text: str, *, history_review: bool,
) -> dict[str, Any] | None:
    if not private_steward(selected["binding"]) or record["source"].get("private_human_message") is not True:
        return None
    action = _message_action(text.strip())
    if action is None:
        return None
    if history_review:
        return {"status": "history_answer_held"}
    if "triage" not in record:
        if (record["status"] != "captured" or
                (transport.core.root / f"{record['request_ref']}.json").exists()):
            return None  # A previously admitted request keeps its original owner on replay.
        try:
            selected, session = _resolve(transport, record, selected)
        except (KeyError, ValueError):
            return {"status": "triage_binding_unavailable"}
        record["triage"] = {
            "action": action, "channel": selected["channel_id"], "session": session,
            "source_text": text, "captured_at": _now().isoformat(),
        }
        _lazy_resolve("_atomic_write_json")(path, record)
    if record["triage"]["source_text"] != text:
        return {"status": "source_conflict"}
    return {"status": "triage_queued"}


def _buttons(card: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [button["value"] for element in card.get("elements", [])
            if element.get("tag") == "action" for button in element["actions"]]


def _read_exact_card(
    transport: LarkPrivateConversations, record: dict[str, Any], selected: dict[str, Any],
) -> bool:
    stamp = record["triage"]
    return _lazy_resolve("verify_callback_card")(
        expected=stamp["card"], steward=True,
        runner=transport.runner, cli_bin=transport.cli_bin, profile=record["profile"],
        message_id=stamp["message_id"], chat_id=record["event"]["chat_id"],
        app_id=selected["observation"]["bot_app_id"],
    ) is True


def capture_callback(
    transport: LarkPrivateConversations, profile: str, event: Mapping[str, Any], action: Mapping[str, Any],
) -> dict[str, Any]:
    read_json = _lazy_resolve("_read_json")
    write_json = _lazy_resolve("_atomic_write_json")
    _lazy_resolve("require_card_callback_identity")(event, error_prefix="Steward callback")
    if (
        event.get("type") != "card.action.trigger" or event.get("action_tag") != "button"
        or event.get("host") != "im_message" or action.get("schema_version") != TRIAGE_CARD_ACTION
    ):
        raise ValueError("unsupported Steward card callback")
    parent_ref = str(action.get("request") or "")
    if not _ROW_ID.fullmatch(parent_ref):
        raise ValueError("invalid Steward card reference")
    parent = read_json(transport.root / f"{parent_ref}.json")
    stamp = parent.get("triage")
    # A card can be visible as soon as Send returns an ID. Let the click use
    # its own exact provider readback while the delivery worker verifies Send.
    if (not isinstance(stamp, dict) or stamp.get("retired")
            or parent["status"] not in {"captured", "delivered"} or not stamp.get("message_id")):
        raise ValueError("Steward card receipt is unavailable")
    if (
        parent["profile"] != profile or parent["event"]["chat_id"] != event["chat_id"]
        or parent["event"]["sender_id"] != event["operator_id"]
        or stamp.get("message_id") != event["message_id"] or action not in _buttons(stamp["card"])
    ):
        raise ValueError("callback does not match the original Steward card")
    clicked_at = datetime.fromisoformat(_lazy_resolve("callback_timestamp")(event.get("timestamp"), subject="Steward"))
    issued_at = datetime.fromisoformat(stamp["captured_at"])
    now = _now()
    if not (now <= issued_at + _CARD_LIFETIME
            and issued_at - timedelta(seconds=1) <= clicked_at <= issued_at + _CARD_LIFETIME
            and now - _CARD_LIFETIME <= clicked_at <= now + timedelta(minutes=1)):
        raise ValueError("Steward card expired")
    selected, _ = _resolve(transport, parent)
    if event.get("app_id") not in (None, "", selected["observation"]["bot_app_id"]):
        raise ValueError("callback App does not match the binding")
    if not _read_exact_card(transport, parent, selected):
        raise ValueError("original Steward card could not be verified")
    if action.get("goal") and action["goal"] not in selected["context"]["goal_ids"]:
        raise ValueError("selected project is no longer available")
    ref = _lazy_resolve("identity_ref")(parent_ref, str(event["event_id"]))
    path = transport.root / f"{ref}.json"
    payload = {
        "action": {k: v for k, v in action.items() if k not in {"request", "schema_version"}},
        "channel": stamp["channel"], "session": stamp["session"], "source_text": stamp["source_text"],
        "parent": parent_ref, "clicked_at": clicked_at.isoformat(),
    }
    with _lazy_resolve("exclusive_file_lock")(path, operation="capture_private_steward_callback"):
        if path.exists():
            previous = read_json(path)["triage"]
            # Provider redelivery can have a new delivery timestamp.
            if any(previous.get(k) != v for k, v in payload.items() if k != "clicked_at"):
                raise ValueError("callback identity was reused for another action")
            return {"ok": True, "status": "triage_callback_already_captured"}
        record = {key: parent[key] for key in ("schema_version", "binding_id", "profile", "source", "event")}
        write_json(path, {
            **record, "request_ref": ref, "status": "captured", "deliveries": {},
            "triage": {**payload, "captured_at": now.isoformat()},
        })
    return {"ok": True, "status": "triage_callback_queued"}


def _render(
    transport: LarkPrivateConversations, record: dict[str, Any], selected: dict[str, Any],
) -> dict[str, Any]:
    action = record["triage"]["action"]
    operation = action["operation"]
    focus = action.get("focus", "")
    goal = action.get("goal", "")
    projection = None
    projects = []
    if operation == "query":
        goals = tuple(action.get("goals", goal).split())
        controller = transport.core.controller
        projection = _lazy_resolve("project_steward_triage")(
            _lazy_resolve("StewardFastPathIntent")("triage", focus, goals), selected, registry_path=controller.registry_path,
            runtime_root_arg=str(controller.coordination_runtime_root),
        )
        goal = goals[0] if len(goals) == 1 else "" if not goals else None
    elif operation == "projects":
        projects = sorted(selected["context"]["goal_ids"])
    elif operation not in ("menu", "invalid"):
        raise ValueError("unsupported query operation")
    return _lazy_resolve("build_steward_triage_card")(
        projection, operation=operation, focus=focus, goal=goal, projects=projects,
        offset=action.get("offset", "0"),
        callback={"schema_version": TRIAGE_CARD_ACTION, "request": record["request_ref"]},
    )


def pending(record: dict[str, Any]) -> bool:
    return not record.get("triage", {}).get("retired")


def reconcile(transport: LarkPrivateConversations, path: Path) -> int:
    lock_file = _lazy_resolve("exclusive_file_lock")
    read_json = _lazy_resolve("_read_json")
    write_json = _lazy_resolve("_atomic_write_json")
    source_text_fn = _lazy_resolve("private_source_text")
    with lock_file(path, operation="deliver_private_steward_card"):
        record = read_json(path)
        stamp = record["triage"]
        if record["status"] == "delivered" or not pending(record):
            return 0

        def retire(reason: str) -> int:
            stamp["retired"] = reason
            write_json(path, record)
            return 0

        now = _now()
        if now - datetime.fromisoformat(stamp["captured_at"]) > _CARD_LIFETIME:
            return retire("card_delivery_expired")
        try:
            selected, _ = _resolve(transport, record)
        except ValueError:
            # A transient identity/read failure remains recoverable without
            # changing the source or invoking the model.
            return 0
        source = transport._source_message(record, selected=selected, report_private_recall=True)
        if source is None:
            return 0
        if source.get("deleted") is True or source_text_fn(source) != stamp["source_text"]:
            return retire("original_source_changed")
        if "parent" in stamp:
            parent = read_json(transport.root / f"{stamp['parent']}.json")
            if (now - datetime.fromisoformat(parent["triage"]["captured_at"]) > _CARD_LIFETIME
                    or not _read_exact_card(transport, parent, selected)):
                return 0

        scope = selected["context"]["goal_ids"]
        if "card" not in stamp:
            try:
                stamp["card"] = _render(transport, record, selected)
            except _lazy_resolve("StewardFastPathError") as exc:
                if exc.code != "goal_outside_authorized_scope":
                    raise
                stamp["card"] = _lazy_resolve("build_lark_markdown_reply_card")(
                    "该项目不在当前可查看范围。请重新输入 /triage。",
                    title="暂无法查询", template="orange",
                )
                stamp["card"]["config"]["enable_forward"] = False
            stamp["scope"] = scope
            write_json(path, record)
        # Revalidate immediately before publishing. A scope change after the
        # read cannot release the already prepared payload to the old audience.
        try:
            current, _ = _resolve(transport, record)
        except ValueError:
            return 0
        if stamp["scope"] != current["context"]["goal_ids"]:
            return retire("scope_changed_after_projection")
        if "message_id" not in stamp:
            fresh_source = transport._source_message(record, selected=current, report_private_recall=True)
            if fresh_source is None:
                return 0
            if fresh_source.get("deleted") is True or source_text_fn(fresh_source) != stamp["source_text"]:
                return retire("original_source_changed")
            with lock_file(transport.bindings.path, operation="deliver_bound_steward_card"):
                binding = next((row for row in transport.bindings.read()["bindings"]
                                if row["binding_id"] == record["binding_id"]), None)
                if binding != current["binding"]:
                    return 0
                session = _selected_session(transport, stamp["channel"])
                if stamp["session"] != (session["session_id"] if session else None):
                    return retire("original_session_changed")
                now = _now()
                previous = stamp.get("send_started_at")
                if previous and now - datetime.fromisoformat(previous) >= _SEND_RETRY_WINDOW:
                    return retire("provider_delivery_receipt_unknown")
                if not previous and _buttons(stamp["card"]):
                    key = (record["profile"], current["observation"]["bot_app_id"])
                    stream = transport.steward_callback_streams.get(key)
                    if stream is None or not stream.ready():
                        stamp["card"] = _lazy_resolve("steward_triage_without_buttons")(
                            stamp["card"], query_result=stamp["action"]["operation"] == "query",
                        )
                # After a send starts, keep the exact payload for UUID retries.
                stamp.setdefault("send_started_at", now.isoformat())
                write_json(path, record)
                sent = _lazy_resolve("call")(transport.runner, _lazy_resolve("lark_args")(cli_bin=transport.cli_bin, profile=record["profile"], tail=[
                    "im", "+messages-send", "--chat-id", record["event"]["chat_id"], "--msg-type", "interactive",
                    "--content", json.dumps(stamp["card"], ensure_ascii=False, separators=(",", ":")),
                    "--idempotency-key", f"loopx-{record['request_ref']}", "--as", "bot", "--format", "json",
                ]))
            message = _lazy_resolve("find_first_string")(
                _lazy_resolve("json_payload")(sent), {"message_id"}, _lazy_resolve("LARK_MESSAGE_ID_PATTERN"),
            )
            if sent.get("returncode") != 0 or not message:
                return 0
            stamp["message_id"] = message
            write_json(path, record)
        if not _read_exact_card(transport, record, current):
            return 0
        record["status"] = "delivered"
        write_json(path, record)
        return 1
