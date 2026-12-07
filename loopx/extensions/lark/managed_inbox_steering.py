"""Deliver a fresh, directly addressed Inbox message to its original running Turn."""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone

from ...capabilities.native_chat.steward_commands import native_goal_source
from ...control_plane.runtime.goal_project_route import resolve_goal_project_route
from . import goal_inbox_config
from ...cli_commands.lark_inbox import _resolve_lark_activation
from .event_inbox import inspect_lark_event_inbox, load_lark_event_inbox_config
from .managed_session_inbox import _enrolled
from .routed_inbox import resolve_routed_lark_inbox_route


def _live_mention(item, route, started, now):
    if (
        item.get("route_key", "default") != route
        or item.get("sender_type") != "user"
        or item.get("historical_context_only")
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


def steer_running_inbox(service, session, turn, observations):
    """Reuse the worker's existing wake and steering receipt. Inbox still owns reply/ACK."""
    request = turn.get("loopx_request") or {}
    actor = request.get("actor") or {}
    route = session.get("continuation_reply_route")
    if (
        not route
        or session.get("continue_goal") is not True
        or request.get("inbox_read")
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
    registry, runtime = native_goal_source(service.controller, actor["goal_id"])
    goal, project, _ = resolve_goal_project_route(
        registry_path=registry, goal_id=actor["goal_id"]
    )
    config = goal_inbox_config(goal, agent_id=actor["agent_id"])
    if not config:
        return
    ref = resolve_routed_lark_inbox_route(
        project=project, config_path=config, route_key=route
    )
    source = load_lark_event_inbox_config(project=project, config_path=ref)
    if not source["enabled"] or not source["inbox_path"].is_dir():
        return
    directory = source["inbox_path"]
    change = (route, directory, directory.stat().st_mtime_ns)
    if observations[sid][2] == change:
        return
    started = datetime.fromisoformat(turn["started_at"].replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    # Use the enrolled route's private pending projection. Old material in any
    # collector page must not crowd a new mention out of the public drain limit.
    _resolve_lark_activation("drain", runtime_root_arg=str(runtime))
    rows = inspect_lark_event_inbox(project=project, config_path=ref, limit=0)["items"]
    for item in rows:
        if not _live_mention(item, route, started, now):
            continue
        current = _enrolled(service, actor, route)
        if current.get("active_turn_id") != tid:
            return
        service.admit(request, turn=turn)
        source_id = route + "\0" + item["message_id"]
        ingress = "inbox." + hashlib.sha256(source_id.encode()).hexdigest()
        message = (
            "Group mention on the bound Inbox route. Use it as input to this task. "
            "The Inbox provider owns the group reply.\n" + item["content"]
        )
        service.controller.steer_active_turn(
            session_id=sid,
            expected_turn_id=tid,
            client_ingress_id=ingress,
            message=message,
            origin="lark",
        )
    observations[sid] = (tid, tick + 5, change)
