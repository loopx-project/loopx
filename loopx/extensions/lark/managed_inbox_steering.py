"""Convert bound Lark @mentions into native Turn steering or same-session input.

The business layer only converts authorized-route @mentions / verified replies
into native steering messages. Long-horizon Goal driving, Turn steering, and
ordinary non-@ group message hooks remain owned by native `loopx turn`.
"""

from __future__ import annotations

import hashlib
import shlex
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...capabilities.native_chat.steward_commands import native_goal_source
from ...cli_commands.lark_inbox import _resolve_lark_activation
from ...control_plane.runtime.goal_project_route import resolve_goal_project_route
from . import goal_inbox_config
from .event_inbox import inspect_lark_event_inbox, load_lark_event_inbox_config
from .routed_inbox import resolve_routed_lark_inbox_route


def _enrolled(service: Any, actor: Mapping[str, Any], route: str) -> dict[str, Any]:
    row = service.store.load_session(actor["session_id"]) or {}
    if (
        row.get("continue_goal") is not True
        or row.get("managed_agent_id") != actor["agent_id"]
        or row.get("goal_id") != actor["goal_id"]
        or not route
        or row.get("continuation_reply_route") != route
    ):
        raise ValueError("managed Goal continuation no longer authorizes this route")
    return row


def _mention_ingress_id(route: str, message_id: str) -> str:
    source_id = route + "\0" + message_id
    return "inbox." + hashlib.sha256(source_id.encode("utf-8")).hexdigest()


def _live_mention(
    item: Mapping[str, Any],
    route: str,
    started: datetime,
    now: datetime,
) -> bool:
    if (
        item.get("route_key", "default") != route
        or item.get("sender_type") != "user"
        or item.get("historical_context_only")
        or item.get("worker_co_addressed")
        or item.get("bot_loop_guarded")
        or item.get("attachment_count")
        or item.get("addressed_to_bot") is not True
        or item.get("target_mention_count") != 1
        or not item.get("content")
        or not item.get("message_id")
    ):
        return False
    stamp = item.get("live_mention_received_at_ms")
    return (
        type(stamp) is int
        and started.timestamp() * 1000 < stamp <= now.timestamp() * 1000
    )


def _idle_mention(item: Mapping[str, Any], route: str) -> bool:
    if (
        item.get("route_key", "default") != route
        or item.get("historical_context_only")
        or item.get("worker_co_addressed")
        or item.get("bot_loop_guarded")
        or item.get("sender_type", "user") != "user"
        or not item.get("message_id")
    ):
        return False
    return bool(
        item.get("addressed_to_bot") is True
        or (item.get("reply_context_verified") is True and item.get("reply_to_bot") is True)
    )


def _agent_scoped_inbox(goal: Mapping[str, Any], agent_id: str) -> bool:
    control_plane = goal.get("control_plane")
    if not isinstance(control_plane, Mapping):
        return False
    agent_inboxes = control_plane.get("lark_event_inboxes")
    return isinstance(agent_inboxes, Mapping) and isinstance(agent_inboxes.get(agent_id), Mapping)


def format_mention_steering_message(
    item: Mapping[str, Any],
    *,
    route: str,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    agent_scoped: bool,
) -> str:
    """Convert one authorized-route Lark @mention into a native steering message."""
    message_id = str(item["message_id"])
    content = str(item.get("content") or "").strip()
    attachments = int(item.get("attachment_count") or 0)
    base = [
        "loopx",
        "--registry",
        str(registry_path.expanduser()),
        "--runtime-root",
        str(runtime_root),
        "lark-inbox",
    ]
    scope_args = ["--goal-id", goal_id, *(["--agent-id", agent_id] if agent_scoped else [])]
    reply_cmd = shlex.join([*base, "reply", *scope_args, "--message-id", message_id, "--text", "<reply>", "--execute"])
    ack_cmd = shlex.join([*base, "ack", *scope_args, "--message-id", message_id, "--execute"])
    lines = [
        f"Group mention on bound Inbox route `{route}` (message_id=`{message_id}`).",
        "Use it as steering input in this session. The Inbox provider owns the group reply and acknowledgement:",
        f"- Reply: `{reply_cmd}`",
        f"- Acknowledge after replying: `{ack_cmd}`",
    ]
    if attachments > 0:
        lines.append(f"- Attachments: {attachments}")
    if content:
        lines.append(content)
    return "\n".join(lines)


def _resolve_route_inbox(
    service: Any,
    actor: Mapping[str, Any],
    route: str,
) -> tuple[Path, Path, Mapping[str, Any], Path, Path] | None:
    registry, runtime = native_goal_source(service.controller, actor["goal_id"])
    goal, project, _ = resolve_goal_project_route(
        registry_path=registry, goal_id=actor["goal_id"]
    )
    config = goal_inbox_config(goal, agent_id=actor["agent_id"])
    if not config:
        return None
    ref = resolve_routed_lark_inbox_route(
        project=project, config_path=config, route_key=route
    )
    source = load_lark_event_inbox_config(project=project, config_path=ref)
    if not source["enabled"] or not source["inbox_path"].is_dir():
        return None
    return registry, runtime, goal, project, ref


def steer_running_inbox(
    service: Any,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    observations: dict[str, tuple[str, float, tuple[str, Path, int] | None]],
) -> None:
    """Convert fresh bound-route @mentions into native `steer_active_turn` input."""
    request = turn.get("loopx_request") or {}
    actor = request.get("actor") or {}
    route = session.get("continuation_reply_route")
    if (
        not isinstance(route, str)
        or not route
        or session.get("continue_goal") is not True
        or request.get("work_kind") != "native_turn"
        or turn.get("status") != "running"
        or not turn.get("upstream_turn_id")
        or actor.get("session_id") != session["session_id"]
        or actor.get("agent_id") != session.get("managed_agent_id")
        or actor.get("goal_id") != session.get("goal_id")
    ):
        return
    sid, tid = actor["session_id"], turn["turn_id"]
    previous = observations.get(sid)
    tick = time.monotonic()
    if previous and previous[0] == tid and tick < previous[1]:
        return
    observations[sid] = (
        tid,
        tick + 5,
        previous[2] if previous and previous[0] == tid else None,
    )
    resolved = _resolve_route_inbox(service, actor, route)
    if resolved is None:
        return
    registry, runtime, goal, project, ref = resolved
    directory = load_lark_event_inbox_config(project=project, config_path=ref)["inbox_path"]
    change = (route, directory, directory.stat().st_mtime_ns)
    if observations[sid][2] == change:
        return
    started = datetime.fromisoformat(str(turn["started_at"]).replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    # Use the enrolled route's private pending projection. Old material in any
    # collector page must not crowd a new mention out of the public drain limit.
    _resolve_lark_activation("drain", runtime_root_arg=str(runtime))
    rows = inspect_lark_event_inbox(project=project, config_path=ref, limit=0)["items"]
    agent_scoped = _agent_scoped_inbox(goal, str(actor["agent_id"]))
    for item in rows:
        if not _live_mention(item, route, started, now):
            continue
        current = _enrolled(service, actor, route)
        if current.get("active_turn_id") != tid:
            return
        service.admit(request, turn=turn)
        ingress = _mention_ingress_id(route, str(item["message_id"]))
        if service.store.turn_for_client(sid, ingress) is not None:
            continue
        message = format_mention_steering_message(
            item,
            route=route,
            registry_path=registry,
            runtime_root=runtime,
            goal_id=str(actor["goal_id"]),
            agent_id=str(actor["agent_id"]),
            agent_scoped=agent_scoped,
        )
        service.controller.steer_active_turn(
            session_id=sid,
            expected_turn_id=tid,
            client_ingress_id=ingress,
            message=message,
            origin="lark",
        )
    observations[sid] = (tid, tick + 5, change)


def deliver_idle_mention(
    service: Any,
    actor: Mapping[str, Any],
    route: str,
) -> dict[str, Any] | None:
    """Convert one pending bound-route @mention into a native same-session Turn."""
    sid = str(actor["session_id"])
    current = _enrolled(service, actor, route)
    if current.get("active_turn_id") or service.store.queued_turns(sid):
        return None
    resolved = _resolve_route_inbox(service, actor, route)
    if resolved is None:
        return None
    registry, runtime, goal, project, ref = resolved
    _resolve_lark_activation("drain", runtime_root_arg=str(runtime))
    rows = inspect_lark_event_inbox(project=project, config_path=ref, limit=0)["items"]
    agent_scoped = _agent_scoped_inbox(goal, str(actor["agent_id"]))
    for item in rows:
        if not _idle_mention(item, route):
            continue
        ingress = _mention_ingress_id(route, str(item["message_id"]))
        if (
            service.store.turn_for_client(sid, ingress) is not None
            or service.store.steering_receipt(sid, ingress) is not None
        ):
            continue
        current = _enrolled(service, actor, route)
        if current.get("active_turn_id") or service.store.queued_turns(sid):
            return None
        service.admit(service._request(sid, str(actor["agent_id"]), "inbox-steer"))
        message = format_mention_steering_message(
            item,
            route=route,
            registry_path=registry,
            runtime_root=runtime,
            goal_id=str(actor["goal_id"]),
            agent_id=str(actor["agent_id"]),
            agent_scoped=agent_scoped,
        )
        turn, created = service.controller.enqueue_turn(
            session_id=sid,
            client_turn_id=ingress,
            message=message,
            work_dir=Path(str(actor["workspace_path"])),
            objective="Handle a direct group mention on the bound Inbox route.",
            origin="lark",
        )
        if created:
            return turn
    return None
