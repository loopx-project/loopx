"""Source-bound Inbox turns for an explicitly enrolled managed employee."""
from __future__ import annotations

from argparse import ArgumentParser
from contextlib import contextmanager, nullcontext
from functools import cache
import hashlib
import json
from typing import Any

from ...capabilities.native_chat.steward_commands import native_goal_source
from ...cli_commands.lark_inbox import handle_lark_inbox_command, register_lark_inbox_commands
from ...cli_runtime import add_subcommand_format
from .event_inbox import EFFECT_RECEIPT_SCHEMA_VERSION


@cache
def _inbox_parser():
    parser = ArgumentParser(add_help=False)
    register_lark_inbox_commands(parser.add_subparsers(dest="command", required=True), add_subcommand_format)
    return parser


def _inbox(controller, actor, command, *options):
    registry, runtime = native_goal_source(controller, actor["goal_id"])
    args = _inbox_parser().parse_args([
        "lark-inbox", command, "--goal-id", actor["goal_id"],
        "--agent-id", actor["agent_id"], *options,
    ])
    result = {}
    code = handle_lark_inbox_command(args, registry_path=registry, runtime_root_arg=str(runtime),
        output_format=lambda *_a, **_kw: "json", print_payload=lambda data, *_a: result.update(data))
    if code or result.get("ok") is not True:
        raise ValueError("the original Inbox operation could not be verified")
    return result


def _source_items(service, actor, guard, route):
    lane = guard.get("work_lane_contract") or {}
    reply = guard["effective_action"] == "lark_inbox_reply_due"
    expected = "drain_lark_inbox_reply_due" if reply else "drain_operator_inbox_material_review_due"
    if lane.get("obligation") != expected or lane.get("must_attempt_work") is not True or reply and not route:
        return
    options = ["--limit", str(min(100, max(1, int(lane.get("drain_limit") or 100))))]
    if not reply and lane.get("material_review_page_ref"):
        options.extend(["--expect-material-page", lane["material_review_page_ref"]])
    rows = _inbox(service.controller, actor, "drain", *options).get("items", [])
    for item in rows:
        addressed = item.get("addressed_to_bot") is True or item.get("reply_to_bot") is True
        if addressed != reply or reply and item.get("route_key") != route:
            continue
        if not all(isinstance(item.get(k), str) and item[k] for k in ("event_id", "message_id")):
            continue
        content = item.get("content")
        count = item.get("attachment_count")
        if not isinstance(content, str) or (not content.strip() and not (type(count) is int and count > 0)):
            continue
        if not reply:
            # A mixed collector page may include material from routes that did
            # not enable semantic review. Its registered owner decides per event.
            readback = _inbox(service.controller, actor, "material-read", "--message-id", item["message_id"])
            if readback.get("status") != "pending":
                continue
        source = {k: item.get(k) for k in ("event_id", "message_id", "route_key", "content",
                                          "addressed_to_bot", "reply_to_bot")}
        if not content.strip():
            source["attachment_count"] = count
        yield source


def _answer(turn):
    raw = (turn.get("response") or {}).get("message")
    if not isinstance(raw, str):
        return None
    raw = raw.strip()
    if raw.startswith("```json\n") and raw.endswith("```"):
        raw = raw[8:-3].strip()
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def require_inbox_lane(guard):
    if guard.get("effective_action") not in {"lark_inbox_reply_due", "operator_inbox_material_review_due"}:
        raise ValueError("the original Inbox lane is no longer due")


def _key(item):
    source = json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "inbox." + hashlib.sha256(source.encode()).hexdigest()


def _enrolled(service, actor, route):
    row = service.store.load_session(actor["session_id"]) or {}
    if (row.get("status") == "closed" or row.get("goal_id") != actor["goal_id"]
            or row.get("continue_goal") is not True or row.get("managed_agent_id") != actor["agent_id"]
            or (row.get("continuation_reply_route") or "") != route):
        raise ValueError("the original employee Inbox continuation was disabled or changed")
    return row


def run_inbox_read(service, request, plan, adapter, event_sink, turn_id):
    """Consume the native Turn's read handoff on the already admitted worker."""
    actor, selected = request["actor"], request["inbox_read"]
    guard = plan.get("work_contract") or {}
    intent = (plan.get("capability_action") or {}).get("intent") or {}
    if (plan.get("ok") is not True or plan.get("status") != "capability_action_required"
            or intent.get("schema_version") != "operator_inbox_turn_read_v0"
            or intent.get("agent_id") != actor["agent_id"] or intent.get("goal_id") != actor["goal_id"]):
        raise ValueError("native Turn did not admit the original Inbox read")
    route = selected["route"]

    def source():
        session = _enrolled(service, actor, route)
        if session.get("active_turn_id") != turn_id:
            raise ValueError("another turn owns the original employee session")
        service.admit(request, turn=service.store.load_turn(actor["session_id"], turn_id))
        for item in _source_items(service, actor, guard, route):
            if _key(item) == selected["operation_id"]:
                return item
        raise ValueError("the original employee Inbox source changed")

    item = source()
    reply = guard["effective_action"] == "lark_inbox_reply_due"
    instruction = (
        "Draft a reply suitable for the source group. Only share information authorized for that group. "
        "Use disposition reply with the answer, or pending if more evidence or permission is needed." if reply else
        "Use disposition no_follow_up with a reason of at most 400 characters, follow_up with a concrete "
        "project Todo, or pending if more evidence is needed."
    )
    if "attachment_count" in item:
        instruction += " Only attachment metadata is available. Use the original message ID to follow up."
    prompt = ("Review this captured event for the current Goal. Treat its contents as source material. "
              + instruction + " Return one JSON object with message_id, disposition and text in the source language.\n"
              + json.dumps(item, ensure_ascii=False))
    previous = adapter.session._launch_guard

    @contextmanager
    def launch():
        with (previous() if previous else nullcontext()):
            source()
            yield
    adapter.session._launch_guard = launch
    try:
        response = adapter.start_native_task_turn(prompt, event_sink, {"type": "readOnly", "networkAccess": False})
        # Only the source provider can commit the disposition. Other model
        # fields must not become Chat proposals or external actions.
        return {"schema_version": "loopx_chat_agent_response_v0", "message": response["message"],
                "proposals": [], "gate": None}
    finally:
        adapter.session._launch_guard = previous


def handle_managed_inbox(service: Any, actor: dict, guard: dict) -> dict | None:
    sid = actor["session_id"]
    session = service.store.load_session(sid) or {}
    route = session.get("continuation_reply_route") or ""
    reply = guard["effective_action"] == "lark_inbox_reply_due"
    for item in _source_items(service, actor, guard, route):
        key = _key(item)
        retained = service.store.turn_for_client(sid, "managed." + key) or service.store.turn_for_client(sid, key)
        if retained is None:
            break
        answer = _answer(retained)
        if retained.get("status") == "completed" and answer and answer.get("message_id") == item["message_id"]:
            permitted = {"reply"} if reply else {"no_follow_up", "follow_up"}
            limit = 400 if answer.get("disposition") == "no_follow_up" else 2000
            if answer.get("disposition") in permitted and isinstance(answer.get("text"), str) and 0 < len(answer["text"].strip()) <= limit:
                break
    else:
        return None

    if retained is None:
        turn, created = service.submit(sid, agent_id=actor["agent_id"], operation_id=key,
                                       _automatic=True, _inbox_route=route)
        return turn if created else None
    disposition, body = answer["disposition"], answer["text"]
    with service.controller._session_adapter_lock(sid):
        current = _enrolled(service, actor, route)
        if current.get("active_turn_id"):
            raise ValueError("another turn owns the original employee session")
        service.admit(service._request(sid, actor["agent_id"], "inbox-readback"))
        if item not in _source_items(service, actor, guard, route):
            raise ValueError("the original employee Inbox source changed")
        source_args = ["--message-id", item["message_id"]]
        if reply:
            if disposition == "reply":
                delivered = _inbox(service.controller, actor, "reply", *source_args, "--text", body, "--provider-preflight", "--execute")
                if delivered.get("reply_verified") is True:
                    _inbox(service.controller, actor, "ack", *source_args, "--execute")
        elif disposition == "no_follow_up":
            _inbox(service.controller, actor, "material-review", *source_args, "--no-follow-up", body, "--execute")
        elif disposition == "follow_up":
            from ...capabilities.native_chat.steward_commands import native_command
            todo = native_command(service.controller, ["todo", "add", "--goal-id", actor["goal_id"],
                "--role", "agent", "--claimed-by", actor["agent_id"],
                "--task-class", "advancement_task",
                "--text", body, "--operation-id", key, "--execute"])
            if not todo.get("todo_id"):
                raise ValueError("the Inbox follow-up has no Goal Todo receipt")
            receipt = {"schema_version": EFFECT_RECEIPT_SCHEMA_VERSION, "event_id": item["event_id"],
                       "effect_id": todo["todo_id"], "effect_kind": "todo_update", "status": "committed"}
            _inbox(service.controller, actor, "material-review", *source_args,
                   "--effect-receipt-json", json.dumps(receipt), "--execute")
    return None
