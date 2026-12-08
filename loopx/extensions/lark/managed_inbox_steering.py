"""Convert bound Lark @mentions into native Turn steering or same-session input.

Reuses the shared Lark conversation interaction layer (`conversation_interaction.py`)
so managed group steering delivers the same product-layer experience as LoopX 管家:
- `Get` -> `OnIt` reaction feedback on admission/processing;
- immediate Chinese steering receipt (`finalize_reactions=False`) on live steering;
- formatted Markdown `post` final answer delivery + verified ACK + `OnIt` cleanup
  on Turn completion (with strict no-double-reply idempotency);
- multi-route continuation support across all authorized reply-enabled routes.
"""

from __future__ import annotations

import hashlib
import json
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
from .conversation_interaction import (
    authorized_continuation_reply_routes,
    deliver_lark_markdown_reply,
    emit_processing_feedback,
    emit_received_feedback,
    finalize_feedback,
    format_steering_feedback_text,
    steering_feedback_finalizes_reactions,
)
from .event_inbox import (
    inspect_lark_event_inbox,
    is_lark_event_inbox_processed,
    load_lark_event_inbox_config,
)
from .inbox_reply import CommandRunner
from .private_json import write_private_json_atomic
from .routed_inbox import resolve_routed_lark_inbox_route

_DELIVERY_BINDING_SCHEMA_VERSION = "lark_managed_steering_delivery_v0"


def _enrolled(service: Any, actor: Mapping[str, Any], route: str) -> dict[str, Any]:
    row = service.store.load_session(actor["session_id"]) or {}
    if (
        row.get("continue_goal") is not True
        or row.get("managed_agent_id") != actor["agent_id"]
        or row.get("goal_id") != actor["goal_id"]
        or not route
        or route not in authorized_continuation_reply_routes(row)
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
    addressed = (
        (item.get("addressed_to_bot") is True and item.get("target_mention_count") == 1)
        or (item.get("reply_context_verified") is True and item.get("reply_to_bot") is True)
    )
    if (
        item.get("route_key", "default") != route
        or item.get("sender_type") != "user"
        or item.get("historical_context_only")
        or item.get("worker_co_addressed")
        or item.get("bot_loop_guarded")
        or item.get("attachment_count")
        or not addressed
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


def _managed_delivery_root(
    controller: Any,
    *,
    fallback_runtime: Path | None = None,
) -> Path | None:
    root = getattr(controller, "coordination_runtime_root", None)
    if isinstance(root, (str, Path)):
        return Path(root)
    return fallback_runtime


def _delivery_binding_path(runtime_root: Path, session_id: str, turn_id: str) -> Path:
    digest = hashlib.sha256(f"{session_id}\0{turn_id}".encode("utf-8")).hexdigest()
    return runtime_root / "lark" / "managed-steering-deliveries" / f"{digest}.json"


def _load_delivery_binding(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("schema_version") != _DELIVERY_BINDING_SCHEMA_VERSION:
        return None
    return payload


def _record_managed_delivery_binding(
    *,
    runtime_root: Path | None,
    session_id: str,
    turn_id: str,
    goal_id: str,
    agent_id: str,
    kind: str,
    route: str,
    message_id: str,
    client_ingress_id: str,
    project: Path,
    config_path: Path,
) -> Path | None:
    if runtime_root is None or not session_id or not turn_id:
        return None
    path = _delivery_binding_path(runtime_root, session_id, turn_id)
    existing = _load_delivery_binding(path)
    entries: list[dict[str, Any]] = []
    if existing and isinstance(existing.get("entries"), list):
        entries = [dict(row) for row in existing["entries"] if isinstance(row, Mapping)]
    for row in entries:
        if row.get("route") == route and row.get("message_id") == message_id:
            return path
    resolved_project = Path(project).expanduser().resolve()
    raw_config = Path(config_path).expanduser()
    resolved_config = (
        raw_config.resolve()
        if raw_config.is_absolute()
        else (resolved_project / raw_config).resolve()
    )
    entries.append(
        {
            "kind": kind,
            "route": route,
            "message_id": message_id,
            "client_ingress_id": client_ingress_id,
            "project": str(resolved_project),
            "config_path": str(resolved_config),
            "status": "pending",
            "delivered_at": None,
            "source_acknowledged": False,
        }
    )
    payload = {
        "schema_version": _DELIVERY_BINDING_SCHEMA_VERSION,
        "session_id": session_id,
        "turn_id": turn_id,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "entries": entries,
    }
    try:
        write_private_json_atomic(path, payload)
    except OSError:
        return None
    return path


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
        "Use it as steering input in this session. Your final response will be delivered as Markdown to the source thread and acknowledged automatically if not already replied; explicit Inbox commands remain available when needed:",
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
    reply_cfg = source.get("reply")
    if not isinstance(reply_cfg, Mapping) or reply_cfg.get("enabled") is not True:
        return None
    return registry, runtime, goal, project, ref


def _running_turn_actor(
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
) -> tuple[dict[str, Any], Mapping[str, Any] | None] | None:
    request = turn.get("loopx_request")
    if isinstance(request, Mapping) and request.get("work_kind") == "native_turn":
        actor = request.get("actor")
        if (
            isinstance(actor, Mapping)
            and actor.get("session_id") == session.get("session_id")
            and actor.get("agent_id") == session.get("managed_agent_id")
            and actor.get("goal_id") == session.get("goal_id")
        ):
            return dict(actor), request
        return None
    if (
        turn.get("origin") == "lark"
        and str(turn.get("client_turn_id") or "").startswith("inbox.")
        and session.get("session_id")
        and session.get("managed_agent_id")
        and session.get("goal_id")
    ):
        return (
            {
                "session_id": str(session["session_id"]),
                "agent_id": str(session["managed_agent_id"]),
                "goal_id": str(session["goal_id"]),
            },
            None,
        )
    return None


def steer_running_inbox(
    service: Any,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    observations: dict[str, tuple[str, float, Any]],
    *,
    runner: CommandRunner | None = None,
) -> None:
    """Convert fresh bound-route @mentions into native `steer_active_turn` input."""
    routes = authorized_continuation_reply_routes(session)
    actor_info = _running_turn_actor(session, turn)
    if (
        not routes
        or actor_info is None
        or session.get("continue_goal") is not True
        or turn.get("status") != "running"
        or not turn.get("upstream_turn_id")
    ):
        return
    actor, request = actor_info
    sid, tid = str(actor["session_id"]), str(turn["turn_id"])
    previous = observations.get(sid)
    tick = time.monotonic()
    if previous and previous[0] == tid and tick < previous[1]:
        return
    prev_snapshot = previous[2] if previous and previous[0] == tid else None
    observations[sid] = (tid, tick + 5, prev_snapshot)

    route_targets: list[tuple[str, Path, Path, Mapping[str, Any], Path, Path, Path, int]] = []
    for route in routes:
        try:
            resolved = _resolve_route_inbox(service, actor, route)
        except (OSError, ValueError):
            continue
        if resolved is None:
            continue
        registry, runtime, goal, project, ref = resolved
        directory = load_lark_event_inbox_config(project=project, config_path=ref)["inbox_path"]
        route_targets.append((route, registry, runtime, goal, project, ref, directory, directory.stat().st_mtime_ns))

    if not route_targets:
        return
    snapshot = tuple((route, directory, mtime_ns) for route, *_mid, directory, mtime_ns in route_targets)
    if prev_snapshot == snapshot:
        return

    started = datetime.fromisoformat(str(turn["started_at"]).replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)
    delivery_root = _managed_delivery_root(service.controller, fallback_runtime=route_targets[0][2])

    for route, registry, runtime, goal, project, ref, _directory, _mtime_ns in route_targets:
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
            if request is not None:
                service.admit(request, turn=turn)
            else:
                service.admit(service._request(sid, str(actor["agent_id"]), "inbox-steer"))
            message_id = str(item["message_id"])
            ingress = _mention_ingress_id(route, message_id)
            if (
                service.store.turn_for_client(sid, ingress) is not None
                or service.store.steering_receipt(sid, ingress) is not None
            ):
                continue
            emit_received_feedback(
                project=project,
                config_path=ref,
                event=item,
                runner=runner,
                fail_open=True,
            )
            emit_processing_feedback(
                project=project,
                config_path=ref,
                message_id=message_id,
                runner=runner,
                fail_open=True,
            )
            message = format_mention_steering_message(
                item,
                route=route,
                registry_path=registry,
                runtime_root=runtime,
                goal_id=str(actor["goal_id"]),
                agent_id=str(actor["agent_id"]),
                agent_scoped=agent_scoped,
            )
            try:
                steered = service.controller.steer_active_turn(
                    session_id=sid,
                    expected_turn_id=tid,
                    client_ingress_id=ingress,
                    message=message,
                    origin="lark",
                )
            except RuntimeError:
                finalize_feedback(
                    project=project,
                    config_path=ref,
                    message_id=message_id,
                    runner=runner,
                    fail_open=True,
                )
                raise
            created = bool(steered[1]) if isinstance(steered, tuple) and len(steered) == 2 else True
            if created:
                deliver_lark_markdown_reply(
                    project=project,
                    config_path=ref,
                    message_id=message_id,
                    text=format_steering_feedback_text(action="delivered"),
                    finalize_reactions=steering_feedback_finalizes_reactions(action="delivered"),
                    acknowledge=False,
                    delivery_id=f"steer-receipt:{ingress}",
                    runner=runner,
                    fail_open=True,
                )
                _record_managed_delivery_binding(
                    runtime_root=delivery_root,
                    session_id=sid,
                    turn_id=tid,
                    goal_id=str(actor["goal_id"]),
                    agent_id=str(actor["agent_id"]),
                    kind="live_steer",
                    route=route,
                    message_id=message_id,
                    client_ingress_id=ingress,
                    project=project,
                    config_path=ref,
                )
    observations[sid] = (tid, tick + 5, snapshot)


def deliver_idle_mention(
    service: Any,
    actor: Mapping[str, Any],
    route: str,
    *,
    runner: CommandRunner | None = None,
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
    delivery_root = _managed_delivery_root(service.controller, fallback_runtime=runtime)
    for item in rows:
        if not _idle_mention(item, route):
            continue
        message_id = str(item["message_id"])
        ingress = _mention_ingress_id(route, message_id)
        if (
            service.store.turn_for_client(sid, ingress) is not None
            or service.store.steering_receipt(sid, ingress) is not None
        ):
            continue
        current = _enrolled(service, actor, route)
        if current.get("active_turn_id") or service.store.queued_turns(sid):
            return None
        service.admit(service._request(sid, str(actor["agent_id"]), "inbox-steer"))
        emit_received_feedback(
            project=project,
            config_path=ref,
            event=item,
            runner=runner,
            fail_open=True,
        )
        emit_processing_feedback(
            project=project,
            config_path=ref,
            message_id=message_id,
            runner=runner,
            fail_open=True,
        )
        message = format_mention_steering_message(
            item,
            route=route,
            registry_path=registry,
            runtime_root=runtime,
            goal_id=str(actor["goal_id"]),
            agent_id=str(actor["agent_id"]),
            agent_scoped=agent_scoped,
        )
        try:
            turn, created = service.controller.enqueue_turn(
                session_id=sid,
                client_turn_id=ingress,
                message=message,
                work_dir=Path(str(actor["workspace_path"])),
                objective="Handle a direct group mention on the bound Inbox route.",
                origin="lark",
            )
        except Exception:
            finalize_feedback(
                project=project,
                config_path=ref,
                message_id=message_id,
                runner=runner,
                fail_open=True,
            )
            raise
        if created:
            _record_managed_delivery_binding(
                runtime_root=delivery_root,
                session_id=sid,
                turn_id=str(turn.get("turn_id") or ""),
                goal_id=str(actor["goal_id"]),
                agent_id=str(actor["agent_id"]),
                kind="idle_mention",
                route=route,
                message_id=message_id,
                client_ingress_id=ingress,
                project=project,
                config_path=ref,
            )
            return turn
    return None


def finalize_managed_inbox_mention_turn(
    controller: Any,
    *,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    response: str,
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    """Deliver final Markdown `post` answers, clean up `OnIt`, and ACK bound mentions."""
    runtime_root = _managed_delivery_root(controller)
    session_id = str(session.get("session_id") or "")
    turn_id = str(turn.get("turn_id") or "")
    if runtime_root is None or not session_id or not turn_id:
        return []
    path = _delivery_binding_path(runtime_root, session_id, turn_id)
    binding = _load_delivery_binding(path)
    if binding is None:
        return []
    if (
        binding.get("session_id") != session_id
        or binding.get("turn_id") != turn_id
        or session.get("continue_goal") is not True
    ):
        return []
    authorized_routes = set(authorized_continuation_reply_routes(session))
    entries = binding.get("entries")
    if not isinstance(entries, list):
        return []

    results: list[dict[str, Any]] = []
    mutated = False
    answer_text = str(response or "").strip()
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("status") != "pending":
            continue
        route = str(entry.get("route") or "")
        message_id = str(entry.get("message_id") or "")
        if not route or route not in authorized_routes or not message_id:
            continue
        project = Path(str(entry.get("project") or ""))
        config_path = Path(str(entry.get("config_path") or ""))
        try:
            config = load_lark_event_inbox_config(project=project, config_path=config_path)
        except (OSError, ValueError):
            continue
        reply_cfg = config.get("reply")
        if not isinstance(reply_cfg, Mapping) or reply_cfg.get("enabled") is not True:
            continue
        if is_lark_event_inbox_processed(
            project=project,
            config_path=config_path,
            message_id=message_id,
        ):
            finalize_feedback(
                project=project,
                config_path=config_path,
                message_id=message_id,
                runner=runner,
                fail_open=True,
            )
            entry["status"] = "already_processed"
            entry["source_acknowledged"] = True
            mutated = True
            results.append(
                {
                    "route": route,
                    "message_id": message_id,
                    "status": "already_processed",
                    "delivered": False,
                }
            )
            continue
        if not answer_text:
            finalize_feedback(
                project=project,
                config_path=config_path,
                message_id=message_id,
                runner=runner,
                fail_open=True,
            )
            results.append(
                {
                    "route": route,
                    "message_id": message_id,
                    "status": "answer_empty",
                    "delivered": False,
                }
            )
            continue
        delivery = deliver_lark_markdown_reply(
            project=project,
            config_path=config_path,
            message_id=message_id,
            text=answer_text,
            finalize_reactions=True,
            acknowledge=True,
            delivery_id=f"managed-answer:{entry.get('client_ingress_id') or message_id}",
            runner=runner,
            fail_open=True,
        )
        delivered = bool(delivery.get("ok") is True and delivery.get("reply_verified") is True)
        if delivered:
            entry["status"] = "delivered"
            entry["delivered_at"] = datetime.now(timezone.utc).isoformat()
            entry["source_acknowledged"] = bool(delivery.get("source_acknowledged"))
            mutated = True
        results.append(
            {
                "route": route,
                "message_id": message_id,
                "status": entry["status"],
                "delivered": delivered,
                "delivery": delivery,
            }
        )
    if mutated:
        try:
            write_private_json_atomic(path, binding)
        except OSError:
            pass
    return results


def cleanup_failed_managed_inbox_mention_turn(
    controller: Any,
    *,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    """Clear active `OnIt` reactions on failed/interrupted Turns without ACKing."""
    runtime_root = _managed_delivery_root(controller)
    session_id = str(session.get("session_id") or "")
    turn_id = str(turn.get("turn_id") or "")
    if runtime_root is None or not session_id or not turn_id:
        return []
    path = _delivery_binding_path(runtime_root, session_id, turn_id)
    binding = _load_delivery_binding(path)
    if binding is None:
        return []
    entries = binding.get("entries")
    if not isinstance(entries, list):
        return []

    results: list[dict[str, Any]] = []
    mutated = False
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("status") != "pending":
            continue
        message_id = str(entry.get("message_id") or "")
        if not message_id:
            continue
        project = Path(str(entry.get("project") or ""))
        config_path = Path(str(entry.get("config_path") or ""))
        cleanup = finalize_feedback(
            project=project,
            config_path=config_path,
            message_id=message_id,
            runner=runner,
            fail_open=True,
        )
        entry["status"] = "failed_cleaned"
        mutated = True
        results.append(
            {
                "route": str(entry.get("route") or ""),
                "message_id": message_id,
                "status": "failed_cleaned",
                "cleanup": cleanup,
            }
        )
    if mutated:
        try:
            write_private_json_atomic(path, binding)
        except OSError:
            pass
    return results
