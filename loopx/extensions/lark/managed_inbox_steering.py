"""Convert bound Lark @mentions into native Turn steering or same-session input.

Reuses the shared Lark conversation interaction layer (`conversation_interaction.py`)
so managed group steering delivers the same product-layer experience as LoopX 管家:
- `Get` -> `OnIt` reaction feedback on admission/processing;
- immediate Chinese steering receipt (`finalize_reactions=False`) on live steering;
- durable per-turn delivery binding recorded immediately after native steering /
  enqueue succeeds (before sending the immediate receipt) and guarded by a
  per-turn lock so completion-first races and post-crash recovery always settle
  the final Markdown `post` answer, verified ACK, and `OnIt` cleanup without
  duplicate steers or double replies;
- multi-route continuation support across all authorized reply-enabled routes.
"""

from __future__ import annotations

import ast
import hashlib
import json
import shlex
import shutil
import time
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ...capabilities.native_chat.steward_commands import native_goal_source
from ...chat.store import session_live_steering_supported
from ...cli_commands.lark_inbox import _resolve_lark_activation
from ...control_plane.runtime.goal_project_route import resolve_goal_project_route
from ...file_lock import exclusive_file_lock
from ..ts_runtime import TsExtensionInvocationError, TsExtensionRuntimeUnavailableError, invoke_ts_module_export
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
    InboxReceiptRead,
    _context_only,
    acknowledge_lark_event_inbox,
    inspect_loaded_inbox,
    is_lark_event_inbox_processed,
    load_lark_event_inbox_config,
    read_captured_material_review_event,
)
from .identity_shapes import LARK_MESSAGE_ID_PATTERN
from .inbox_reply import (
    REPLY_RECEIPT_PURPOSE_FINAL_ANSWER,
    CommandRunner,
    _default_runner,
    material_review_event_receipt_enabled,
    read_verified_reply_receipt,
)
from .joined_chat_speak_policy import (
    JOINED_CHAT_WILDCARD_ROUTE,
    consume_dynamic_joined_inbox_ack_pending,
    is_dynamic_joined_inbox_outbound_allowed,
    is_joined_inbox_message_idle_eligible,
    is_joined_chat_route_key,
    is_route_authorized_by_session,
)
from .private_images import _IMAGE as _LARK_IMAGE_PATTERN, private_message_caption, private_message_images
from .private_json import write_private_json_atomic
from .routed_inbox import InboxRoutes, ResolvedInbox

_DELIVERY_BINDING_SCHEMA_VERSION = "lark_managed_steering_delivery_v0"
_FAILED_TURN_STATUSES = frozenset({"failed", "timed_out", "interrupted"})
_SESSION_IMAGE_ATTACHMENT_ADAPTERS = frozenset(
    {"codex_app_server", "antigravity"}
)


def _extract_group_mention_image_attachments(
    item: Mapping[str, Any],
    *,
    project: Path,
    config_path: str | Path,
    session: Mapping[str, Any],
    live_adapter: object | None = None,
    runner: CommandRunner | None = None,
) -> tuple[Mapping[str, Any], list[dict[str, Any]] | None]:
    """Download bounded Lark image attachments for group mentions on multimodal sessions."""
    adapter_kind = str(session.get("adapter_kind") or "").strip()
    if adapter_kind not in _SESSION_IMAGE_ATTACHMENT_ADAPTERS:
        return item, None
    content = str(item.get("content") or "")
    message_type = str(item.get("message_type") or "").strip().lower()
    if message_type != "image" and not _LARK_IMAGE_PATTERN.search(content):
        return item, None
    message_id = str(item.get("message_id") or "").strip()
    if not message_id:
        return item, None
    try:
        source = load_lark_event_inbox_config(project=project, config_path=config_path)
    except (OSError, ValueError):
        return item, None
    reply_cfg = source.get("reply")
    if not isinstance(reply_cfg, Mapping):
        return item, None
    profile = str(reply_cfg.get("sender_profile") or "").strip()
    if not profile:
        return item, None
    cli_bin = str(reply_cfg.get("cli_bin") or "").strip() or (shutil.which("lark-cli") or "lark-cli")

    def image_runner(args: list[str], cwd: Path, _timeout: int) -> Mapping[str, Any]:
        if runner is not None:
            try:
                return runner(args, cwd=cwd)  # type: ignore[call-arg]
            except TypeError:
                return runner(args)
        return _default_runner(args, cwd=cwd)

    try:
        normalized_text, attachments = private_message_images(
            content=content,
            message_type=message_type or "post",
            message_id=message_id,
            profile=profile,
            cli_bin=cli_bin,
            runner=image_runner,
        )
    except (OSError, ValueError):
        return item, None
    if not attachments:
        return item, None
    updated = dict(item)
    updated["content"] = normalized_text
    updated["attachment_count"] = max(int(item.get("attachment_count") or 0), len(attachments))
    return updated, attachments


def _enrolled(service: Any, actor: Mapping[str, Any], route: str) -> dict[str, Any]:
    row = service.store.load_session(actor["session_id"]) or {}
    if (
        row.get("continue_goal") is not True
        or row.get("managed_agent_id") != actor["agent_id"]
        or row.get("goal_id") != actor["goal_id"]
        or not route
        or not is_route_authorized_by_session(route, authorized_continuation_reply_routes(row))
    ):
        raise ValueError("managed Goal continuation no longer authorizes this route")
    return row


def _mention_ingress_id(route: str, message_id: str) -> str:
    source_id = route + "\0" + message_id
    return "inbox." + hashlib.sha256(source_id.encode("utf-8")).hexdigest()


def _mention_retry_ingress_id(route: str, message_id: str) -> str:
    source_id = f"{route}\0{message_id}\0retry:1"
    return "inbox." + hashlib.sha256(source_id.encode("utf-8")).hexdigest()


def _mention_selection(export: str, **payload: Any) -> list[bool]:
    choices = invoke_ts_module_export("packages/loopx-lark/src/inbox-page.ts", export, payload)
    if not isinstance(choices, list) or len(choices) != len(payload["rows"]) or any(type(v) is not bool for v in choices):
        raise ValueError("invalid managed mention selection")
    return choices


def _mention_candidates(
    rows: Sequence[Mapping[str, Any]], route: str, *,
    live: tuple[float, float] | None = None, approved: tuple[str, ...] = (),
) -> list[Mapping[str, Any]]:
    """Keep provider identities, route membership and message bodies on the host."""
    selected = []
    approved_ids = set(approved)
    default = route if live is None and is_joined_chat_route_key(route) else "default"
    # Stay below the extension host's 1 MB limit even for an unbounded inbox.
    for start in range(0, len(rows), 8192):
        items = [
            row for row in rows[start:start + 8192]
            if row.get("message_id") and row.get("route_key", default) == route
        ]
        if not items:
            continue
        facts = []
        for row in items:
            stamp = row.get("live_mention_received_at_ms") if live else None
            facts.append((
                row["sender_type"] == "user" if "sender_type" in row else None, _context_only(row),
                row.get("addressed_to_bot") is True, row.get("target_mention_count") == 1,
                row.get("reply_context_verified") is True, row.get("reply_to_bot") is True,
                bool(row.get("content")), bool(row.get("attachment_count")),
                stamp if type(stamp) is int and 0 < stamp < 2**53 else None,
                row["message_id"] in approved_ids,
            ))
        choices = _mention_selection("selectManagedMentions", rows=facts, live=live)
        selected.extend(row for row, chosen in zip(items, choices, strict=True) if chosen)
    return selected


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


def _delivery_bindings_dir(runtime_root: Path) -> Path:
    return runtime_root / "lark" / "managed-steering-deliveries"


def _session_binding_prefix(session_id: str) -> str:
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]


def _delivery_binding_name(session_id: str, turn_id: str) -> str:
    session_prefix = _session_binding_prefix(session_id)
    turn_digest = hashlib.sha256(f"{session_id}\0{turn_id}".encode("utf-8")).hexdigest()[:32]
    return f"{session_prefix}__{turn_digest}.json"


def _delivery_binding_path(runtime_root: Path, session_id: str, turn_id: str) -> Path:
    return _delivery_bindings_dir(runtime_root) / _delivery_binding_name(session_id, turn_id)


def _delivery_binding_lock_path(path: Path) -> Path:
    return path.with_suffix(".lock")


def _load_delivery_binding(path: Path) -> dict[str, Any] | None:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("schema_version") != _DELIVERY_BINDING_SCHEMA_VERSION:
        return None
    sid, tid = payload.get("session_id"), payload.get("turn_id")
    if not isinstance(sid, str) or not isinstance(tid, str) or not sid or not tid:
        return None
    if path.name != _delivery_binding_name(sid, tid):
        return None
    entries = payload.get("entries")
    if not isinstance(entries, list):
        return None
    for row in entries:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("route"), str)
            or not row["route"].strip()
            or not isinstance(row.get("message_id"), str)
            or not row["message_id"].strip()
            or not isinstance(row.get("status"), str)
            or not row["status"].strip()
            or (row["status"] == "cleanup_pending" and row.get("settled_status") not in (
                "delivered", "already_processed", "failed_cleaned", "answer_empty",
            ))
        ):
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
    project: str | Path,
    config_path: str | Path,
) -> Path | None:
    if runtime_root is None or not session_id or not turn_id:
        return None
    path = _delivery_binding_path(runtime_root, session_id, turn_id)
    resolved_project = Path(project).expanduser().resolve()
    raw_config = Path(config_path).expanduser()
    resolved_config = (
        raw_config.resolve()
        if raw_config.is_absolute()
        else (resolved_project / raw_config).resolve()
    )
    try:
        with exclusive_file_lock(
            _delivery_binding_lock_path(path),
            operation="managed_steering_delivery_binding",
        ):
            existing = _load_delivery_binding(path)
            if path.is_file() and existing is None:
                return None
            entries: list[dict[str, Any]] = []
            if existing and isinstance(existing.get("entries"), list):
                entries = [dict(row) for row in existing["entries"] if isinstance(row, Mapping)]
            for row in entries:
                if row.get("route") == route and row.get("message_id") == message_id:
                    return path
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
            write_private_json_atomic(path, payload)
    except OSError:
        return None
    return path


def _reconcile_turn_binding_if_terminal(
    controller: Any,
    *,
    session_id: str,
    turn_id: str,
    fallback_session: Mapping[str, Any] | None = None,
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    store = getattr(controller, "store", None)
    load_turn = getattr(store, "load_turn", None)
    if not callable(load_turn) or not session_id or not turn_id:
        return []
    try:
        latest_turn = load_turn(session_id, turn_id)
    except (OSError, KeyError, ValueError, RuntimeError):
        return []
    if not isinstance(latest_turn, Mapping):
        return []
    status = str(latest_turn.get("status") or "")
    load_session = getattr(store, "load_session", None)
    latest_session: Mapping[str, Any] | None = None
    if callable(load_session):
        try:
            loaded = load_session(session_id)
            if isinstance(loaded, Mapping):
                latest_session = loaded
        except (OSError, KeyError, ValueError, RuntimeError):
            latest_session = None
    effective_session = latest_session or fallback_session
    if not isinstance(effective_session, Mapping):
        return []
    if status == "completed":
        return finalize_managed_inbox_mention_turn(
            controller,
            session=effective_session,
            turn=latest_turn,
            response=latest_turn.get("response"),
            runner=runner,
        )
    if status in _FAILED_TURN_STATUSES:
        return cleanup_failed_managed_inbox_mention_turn(
            controller,
            session=effective_session,
            turn=latest_turn,
            runner=runner,
        )
    return []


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
    todo_add_cmd = shlex.join([
        "loopx",
        "--registry",
        str(registry_path.expanduser()),
        "--runtime-root",
        str(runtime_root),
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--claimed-by",
        agent_id,
        "--priority",
        "P1",
        "--text",
        "<follow-up task>",
        "--execute",
    ])
    lines = [
        f"Group mention on bound Inbox route `{route}` (message_id=`{message_id}`).",
        "Use it as steering input in this session. Within session permissions and explicit restrictions, "
        "execute requested deliverables directly in this turn. For work that needs more turns, create or update "
        "the agent's canonical Todos so it can continue automatically. The final Markdown response goes to "
        "the source thread and is acknowledged automatically unless already answered. Available commands:",
        f"- Reply: `{reply_cmd}`",
        f"- Acknowledge after replying: `{ack_cmd}`",
        f"- Register multi-step agent Todo: `{todo_add_cmd}`",
    ]
    if attachments > 0:
        lines.append(f"- Attachments: {attachments}")
    if content:
        lines.append(content)
    return "\n".join(lines)


def _session_inboxes(
    service: Any,
    actor: Mapping[str, Any],
    routes: Sequence[str],
    *,
    strict: bool = False,
) -> Iterator[tuple[str, Path, Path, Mapping[str, Any], Path, ResolvedInbox]]:
    try:
        registry, runtime = native_goal_source(service.controller, actor["goal_id"])
        goal, project, _ = resolve_goal_project_route(registry_path=registry, goal_id=actor["goal_id"])
        config = goal_inbox_config(goal, agent_id=actor["agent_id"])
        if config:
            for route, target in InboxRoutes(project, config).reply_inboxes(routes, strict=strict):
                yield route, registry, runtime, goal, project, target
    except (OSError, ValueError):
        # Only an explicit static idle request reports missing bindings to the caller.
        if strict:
            raise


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


def _ack_if_verified_reply_exists(
    *,
    project: Path,
    config_path: str | Path,
    message_id: str,
) -> bool:
    """ACK one message on a failed/timed-out Turn strictly when a verified reply receipt exists."""
    try:
        inbox_cfg = load_lark_event_inbox_config(project=project, config_path=config_path)
        observation = read_verified_reply_receipt(inbox_cfg, message_id)
    except (OSError, ValueError, TypeError):
        return False
    if observation.get("status") != "sent_verified":
        return False
    receipt_payload = observation.get("receipt")
    if (
        not isinstance(receipt_payload, Mapping)
        or receipt_payload.get("receipt_purpose") != REPLY_RECEIPT_PURPOSE_FINAL_ANSWER
    ):
        return False
    try:
        receipt = acknowledge_lark_event_inbox(
            project=project,
            config_path=config_path,
            message_ids=[message_id],
            execute=True,
        )
    except (OSError, ValueError, TypeError):
        return False
    if receipt.get("ok") is not True:
        return False
    _clear_pending_grant(inbox_cfg, message_id)
    return True


def _clear_pending_grant(config: Mapping[str, Any], message_id: str) -> None:
    try:
        consume_dynamic_joined_inbox_ack_pending(config, source_message_ids=[message_id])
    except (OSError, ValueError, TypeError):
        pass  # The ACK is durable even when policy cleanup is unavailable.


def _reconcile_existing_ingress_if_settled(
    service: Any,
    *,
    delivery_root: Path | None,
    session: Mapping[str, Any],
    actor: Mapping[str, Any],
    route: str,
    message_id: str,
    ingress: str,
    project: Path,
    config_path: str | Path,
    existing_turn: Mapping[str, Any] | None,
    existing_receipt: Mapping[str, Any] | None,
    runner: CommandRunner | None = None,
) -> None:
    """Recover delivery/cleanup when Core already persisted steering or turn admission."""
    if is_lark_event_inbox_processed(
        project=project,
        config_path=config_path,
        message_id=message_id,
    ):
        return
    target_turn_id = ""
    kind = ""
    if (
        isinstance(existing_receipt, Mapping)
        and existing_receipt.get("status") == "delivered"
        and existing_receipt.get("active_turn_id")
    ):
        target_turn_id = str(existing_receipt["active_turn_id"])
        kind = "live_steer"
    elif isinstance(existing_turn, Mapping) and existing_turn.get("turn_id"):
        target_turn_id = str(existing_turn["turn_id"])
        kind = "idle_mention"
    if not target_turn_id:
        return
    _record_managed_delivery_binding(
        runtime_root=delivery_root,
        session_id=str(actor["session_id"]),
        turn_id=target_turn_id,
        goal_id=str(actor["goal_id"]),
        agent_id=str(actor["agent_id"]),
        kind=kind,
        route=route,
        message_id=message_id,
        client_ingress_id=ingress,
        project=project,
        config_path=config_path,
    )
    _reconcile_turn_binding_if_terminal(
        service.controller,
        session_id=str(actor["session_id"]),
        turn_id=target_turn_id,
        fallback_session=session,
        runner=runner,
    )
    target_turn = existing_turn
    if target_turn is None and target_turn_id:
        store = getattr(service, "store", None) or getattr(
            getattr(service, "controller", None), "store", None
        )
        load_turn = getattr(store, "load_turn", None)
        if callable(load_turn):
            loaded = load_turn(str(actor["session_id"]), target_turn_id)
            if isinstance(loaded, Mapping):
                target_turn = loaded
    if (
        isinstance(target_turn, Mapping)
        and str(target_turn.get("status") or "") in _FAILED_TURN_STATUSES
        and not is_lark_event_inbox_processed(
            project=project,
            config_path=config_path,
            message_id=message_id,
        )
    ):
        _ack_if_verified_reply_exists(
            project=project,
            config_path=config_path,
            message_id=message_id,
        )


def _session_live_steering_unsupported(
    controller: Any,
    session: Mapping[str, Any],
    session_id: str,
) -> tuple[Any, bool]:
    adapter_map = getattr(controller, "adapters", None)
    live_adapter = adapter_map.get(session_id) if isinstance(adapter_map, Mapping) else None
    unsupported = not session_live_steering_supported(session, live_adapter=live_adapter)
    return live_adapter, unsupported


def steer_running_inbox(
    service: Any,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    observations: dict[str, tuple[str, float, Any]],
    *,
    runner: CommandRunner | None = None,
    queue_only: bool = False,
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
    if queue_only:
        _, precheck_unsupported = _session_live_steering_unsupported(service.controller, session, sid)
        if not precheck_unsupported:
            return
    previous = observations.get(sid)
    tick = time.monotonic()
    if previous and previous[0] == tid and tick < previous[1]:
        return
    prev_snapshot = previous[2] if previous and previous[0] == tid else None
    observations[sid] = (tid, tick + 5, prev_snapshot)

    route_targets = []
    for resolved in _session_inboxes(service, actor, routes):
        route, *_, target = resolved
        directory = target.config["inbox_path"]
        try:
            stamp = (route, directory, directory.stat().st_mtime_ns, target.grant_key)
        except OSError:
            continue
        route_targets.append((stamp, resolved))

    if not route_targets:
        observations[sid] = (tid, tick + 5, None)
        return
    # A one-shot grant updates the policy outside the inbox directory.
    snapshot = tuple(stamp for stamp, _ in route_targets)
    if prev_snapshot == snapshot:
        return

    started = datetime.fromisoformat(str(turn["started_at"]).replace("Z", "+00:00"))
    now = datetime.now(timezone.utc)

    complete = True
    for _, (route, registry, runtime, goal, project, target) in route_targets:
        ref, source_cfg = target.ref, target.config
        delivery_root = _managed_delivery_root(service.controller, fallback_runtime=runtime)
        # Use the enrolled route's private pending projection. Old material in any
        # collector page must not crowd a new mention out of the public drain limit.
        _resolve_lark_activation("drain", runtime_root_arg=str(runtime))
        try:
            rows = _mention_candidates(
                inspect_loaded_inbox(source_cfg, limit=0)["items"], route,
                live=(started.timestamp() * 1000, now.timestamp() * 1000),
            )
        except (OSError, ValueError, TsExtensionInvocationError, TsExtensionRuntimeUnavailableError):
            # Repairing an ACK in place need not change the directory mtime.
            complete = False
            continue
        agent_scoped = _agent_scoped_inbox(goal, str(actor["agent_id"]))
        for item in rows:
            if is_joined_chat_route_key(route) and not is_dynamic_joined_inbox_outbound_allowed(
                source_cfg, source_event=item, source_message_id=str(item.get("message_id") or "")
            ):
                continue
            current = _enrolled(service, actor, route)
            if current.get("active_turn_id") != tid:
                return
            if request is not None:
                service.admit(request, turn=turn)
            else:
                service.admit(service._request(sid, str(actor["agent_id"]), "inbox-steer"), turn=turn)
            message_id = str(item["message_id"])
            ingress = _mention_ingress_id(route, message_id)
            existing_turn = service.store.turn_for_client(sid, ingress)
            existing_receipt = service.store.steering_receipt(sid, ingress)
            if existing_turn is not None or existing_receipt is not None:
                if queue_only:
                    continue
                _reconcile_existing_ingress_if_settled(
                    service,
                    delivery_root=delivery_root,
                    session=current,
                    actor=actor,
                    route=route,
                    message_id=message_id,
                    ingress=ingress,
                    project=project,
                    config_path=ref,
                    existing_turn=existing_turn if isinstance(existing_turn, Mapping) else None,
                    existing_receipt=existing_receipt if isinstance(existing_receipt, Mapping) else None,
                    runner=runner,
                )
                continue
            live_adapter, live_steering_unsupported = _session_live_steering_unsupported(
                service.controller, current, sid
            )
            if queue_only and not live_steering_unsupported:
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
            effective_item: Mapping[str, Any] = item
            mention_attachments: list[dict[str, Any]] | None = None
            if live_steering_unsupported:
                effective_item, mention_attachments = _extract_group_mention_image_attachments(
                    item,
                    project=project,
                    config_path=ref,
                    session=current,
                    live_adapter=live_adapter,
                    runner=runner,
                )
            message = format_mention_steering_message(
                effective_item,
                route=route,
                registry_path=registry,
                runtime_root=runtime,
                goal_id=str(actor["goal_id"]),
                agent_id=str(actor["agent_id"]),
                agent_scoped=agent_scoped,
            )
            if live_steering_unsupported:
                def _validate_enqueue_session(live_session: Mapping[str, object]) -> None:
                    if (
                        live_session.get("continue_goal") is not True
                        or str(live_session.get("active_turn_id") or "") != tid
                        or not is_route_authorized_by_session(
                            route, authorized_continuation_reply_routes(live_session)
                        )
                    ):
                        raise ValueError(
                            "managed continuation route or active turn changed before queue commit"
                        )

                try:
                    enqueue_kwargs: dict[str, Any] = {
                        "session_id": sid,
                        "client_turn_id": ingress,
                        "message": message,
                        "work_dir": Path(str(actor.get("workspace_path") or project)),
                        "objective": "Handle a queued group mention on the bound Inbox route.",
                        "origin": "lark",
                        "validate_session": _validate_enqueue_session,
                    }
                    if mention_attachments:
                        enqueue_kwargs["attachments"] = mention_attachments
                    queued_turn, created = service.controller.enqueue_turn(
                        **enqueue_kwargs,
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
                target_turn_id = str(queued_turn.get("turn_id") or "") if isinstance(queued_turn, Mapping) else ""
                if target_turn_id:
                    _record_managed_delivery_binding(
                        runtime_root=delivery_root,
                        session_id=sid,
                        turn_id=target_turn_id,
                        goal_id=str(actor["goal_id"]),
                        agent_id=str(actor["agent_id"]),
                        kind="idle_mention",
                        route=route,
                        message_id=message_id,
                        client_ingress_id=ingress,
                        project=project,
                        config_path=ref,
                    )
                if created:
                    deliver_lark_markdown_reply(
                        project=project,
                        config_path=ref,
                        message_id=message_id,
                        text=format_steering_feedback_text(action="queued"),
                        finalize_reactions=steering_feedback_finalizes_reactions(action="queued"),
                        acknowledge=False,
                        record_event_receipt=False,
                        delivery_id=f"steer-receipt:{ingress}",
                        runner=runner,
                        fail_open=True,
                    )
                if target_turn_id and not queue_only:
                    _reconcile_turn_binding_if_terminal(
                        service.controller,
                        session_id=sid,
                        turn_id=target_turn_id,
                        fallback_session=current,
                        runner=runner,
                    )
                continue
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
            steered_turn = steered[0] if isinstance(steered, tuple) and len(steered) == 2 else steered
            target_turn_id = (
                str(steered_turn.get("turn_id") or tid)
                if isinstance(steered_turn, Mapping)
                else tid
            )
            # Persist the durable pending binding BEFORE sending the immediate
            # receipt so a Turn completing while the immediate `post` is in
            # flight still sees the binding and settles the final answer, ACK,
            # and `OnIt` cleanup.
            _record_managed_delivery_binding(
                runtime_root=delivery_root,
                session_id=sid,
                turn_id=target_turn_id,
                goal_id=str(actor["goal_id"]),
                agent_id=str(actor["agent_id"]),
                kind="live_steer",
                route=route,
                message_id=message_id,
                client_ingress_id=ingress,
                project=project,
                config_path=ref,
            )
            if created:
                deliver_lark_markdown_reply(
                    project=project,
                    config_path=ref,
                    message_id=message_id,
                    text=format_steering_feedback_text(action="delivered"),
                    finalize_reactions=steering_feedback_finalizes_reactions(action="delivered"),
                    acknowledge=False,
                    record_event_receipt=False,
                    delivery_id=f"steer-receipt:{ingress}",
                    runner=runner,
                    fail_open=True,
                )
            # Reconcile immediately if the Turn finished before binding write or
            # while the immediate `post` was in flight (idempotent under lock).
            _reconcile_turn_binding_if_terminal(
                service.controller,
                session_id=sid,
                turn_id=target_turn_id,
                fallback_session=current,
                runner=runner,
            )
    observations[sid] = (tid, tick + 5, snapshot if complete else None)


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
    try:
        reconcile_pending_managed_inbox_deliveries(
            service.controller,
            session=current,
            runner=runner,
        )
    except Exception:  # noqa: BLE001 - recovery reconcile must fail open.
        pass
    if current.get("active_turn_id") or service.store.queued_turns(sid):
        return None
    strict = route != JOINED_CHAT_WILDCARD_ROUTE and not is_joined_chat_route_key(route)
    for resolved in _session_inboxes(service, actor, (route,), strict=strict):
        delivered = _deliver_idle_route(service, actor, *resolved, runner=runner)
        if delivered is not None:
            return delivered
    return None


def _idle_attempts(
    service: Any, session: Mapping[str, Any], actor: Mapping[str, Any], route: str,
    project: Path, target: ResolvedInbox, delivery_root: Path | None,
    rows: Sequence[Mapping[str, Any]], runner: CommandRunner | None,
) -> Iterator[tuple[Mapping[str, Any], str]]:
    """Keep inbox order. Resolve a run of prior attempts before the next fresh message."""
    sid = str(actor["session_id"])
    prior: list[tuple[Mapping[str, Any], Mapping[str, Any], str, str]] = []

    def retries() -> Iterator[tuple[Mapping[str, Any], str]]:
        if not prior or delivery_root is None or not material_review_event_receipt_enabled(target.config):
            return
        reads = InboxReceiptRead()
        candidates, facts = [], []
        for item, turn, ingress, retry in prior:
            mid = item["message_id"]
            tid = turn.get("turn_id")
            if not isinstance(tid, str) or not tid:
                continue
            path = _delivery_binding_path(delivery_root, sid, tid)
            binding = _load_delivery_binding(path)
            if (
                not binding or path.is_symlink()
                or binding.get("session_id") != sid or binding.get("turn_id") != tid
                or ("goal_id" in binding and binding.get("goal_id") != actor["goal_id"])
                or ("agent_id" in binding and binding.get("agent_id") != actor["agent_id"])
            ):
                continue
            matches = [row for row in binding["entries"] if row["message_id"] == mid]
            if len(matches) != 1:
                continue
            entry = matches[0]
            if (
                entry["route"] != route or entry.get("kind") != "idle_mention"
                or entry.get("client_ingress_id") != ingress
            ):
                continue
            # The local arrival clock is not part of the provider capture.
            reviewed = dict(item)
            reviewed.pop("live_mention_received_at_ms", None)
            observation = read_verified_reply_receipt(target.config, mid, reviewed_event=reviewed, _page=reads)
            response = turn.get("response")
            blank = response is None or (isinstance(response, Mapping) and not str(response.get("message") or "").strip())
            settled = entry.get("settled_status")
            if len(entry["status"]) > 40 or (settled is not None and (not isinstance(settled, str) or len(settled) > 40)):
                continue
            candidates.append((item, retry, path, binding, ingress, turn))
            facts.append((
                turn["status"], blank, entry["status"], settled,
                entry.get("source_acknowledged", False) is not False, entry.get("acknowledged_verified_reply", False) is not False,
                entry.get("delivered_at") is not None, observation.get("ok") is True,
                observation.get("status"), observation.get("acknowledged") is not False,
            ))
        if not facts:
            return
        choices = _mention_selection("selectIdleMentionRetries", rows=facts)
        for (item, retry, path, binding, ingress, turn), selected in zip(candidates, choices, strict=True):
            if not selected:
                continue
            # A concurrent steer, reply or retry may have won while the batch was in flight.
            if (
                service.store.turn_for_client(sid, ingress) != turn
                or service.store.steering_receipt(sid, ingress) is not None
                or service.store.turn_for_client(sid, retry) is not None
                or service.store.steering_receipt(sid, retry) is not None
                or path.is_symlink() or _load_delivery_binding(path) != binding
            ):
                continue
            reads.check_unchanged()
            yield item, retry

    def reconcile(mid: str, key: str, turn: Any, receipt: Any) -> None:
        _reconcile_existing_ingress_if_settled(
            service, delivery_root=delivery_root, session=session, actor=actor, route=route,
            message_id=mid, ingress=key, project=project, config_path=target.ref,
            existing_turn=turn if isinstance(turn, Mapping) else None,
            existing_receipt=receipt if isinstance(receipt, Mapping) else None, runner=runner,
        )

    for item in rows:
        mid = item["message_id"]
        ingress = _mention_ingress_id(route, mid)
        turn = service.store.turn_for_client(sid, ingress)
        receipt = service.store.steering_receipt(sid, ingress)
        if turn is None and receipt is None:
            if prior:
                yield from retries()
                prior.clear()
                if service.store.turn_for_client(sid, ingress) is not None or service.store.steering_receipt(sid, ingress) is not None:
                    continue
            yield item, ingress
            continue
        if is_joined_chat_route_key(route) and not is_joined_inbox_message_idle_eligible(target.config, item, route=route):
            continue
        reconcile(mid, ingress, turn, receipt)
        retry = _mention_retry_ingress_id(route, mid)
        retried = service.store.turn_for_client(sid, retry)
        steered = service.store.steering_receipt(sid, retry)
        if retried is not None or steered is not None:
            reconcile(mid, retry, retried, steered)
        elif receipt is None and isinstance(turn, Mapping) and str(turn.get("status")) in _FAILED_TURN_STATUSES:
            prior.append((item, turn, ingress, retry))
            if len(prior) == 32:
                yield from retries()
                prior.clear()
    yield from retries()


def _deliver_idle_route(
    service: Any, actor: Mapping[str, Any], route: str, registry: Path,
    runtime: Path, goal: Mapping[str, Any], project: Path, target: ResolvedInbox,
    *, runner: CommandRunner | None,
) -> dict[str, Any] | None:
    sid = str(actor["session_id"])
    current = _enrolled(service, actor, route)
    if current.get("active_turn_id") or service.store.queued_turns(sid):
        return None
    ref, source_cfg = target.ref, target.config
    _resolve_lark_activation("drain", runtime_root_arg=str(runtime))
    is_dynamic = is_joined_chat_route_key(route)
    try:
        pending = inspect_loaded_inbox(source_cfg, limit=0)["items"]
    except (OSError, ValueError):
        return None
    # Let the idle pump record a selector failure and retry. Returning None
    # would let it clear reply preemption as if the mention had been handled.
    rows = _mention_candidates(pending, route, approved=target.grant_key[1] if target.grant_key else ())
    agent_scoped = _agent_scoped_inbox(goal, str(actor["agent_id"]))
    delivery_root = _managed_delivery_root(service.controller, fallback_runtime=runtime)
    for item, ingress in _idle_attempts(
        service, current, actor, route, project, target, delivery_root, rows, runner,
    ):
        message_id = item["message_id"]
        if is_dynamic and not is_joined_inbox_message_idle_eligible(source_cfg, item, route=route):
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
        adapter_map = getattr(service.controller, "adapters", None)
        live_adapter = adapter_map.get(sid) if isinstance(adapter_map, Mapping) else None
        effective_item, mention_attachments = _extract_group_mention_image_attachments(
            item,
            project=project,
            config_path=ref,
            session=current,
            live_adapter=live_adapter,
            runner=runner,
        )
        message = format_mention_steering_message(
            effective_item,
            route=route,
            registry_path=registry,
            runtime_root=runtime,
            goal_id=str(actor["goal_id"]),
            agent_id=str(actor["agent_id"]),
            agent_scoped=agent_scoped,
        )
        try:
            enqueue_kwargs = {
                "session_id": sid,
                "client_turn_id": ingress,
                "message": message,
                "work_dir": Path(str(actor["workspace_path"])),
                "objective": "Handle a direct group mention on the bound Inbox route.",
                "origin": "lark",
            }
            if mention_attachments:
                enqueue_kwargs["attachments"] = mention_attachments
            turn: dict[str, Any]
            turn, created = service.controller.enqueue_turn(**enqueue_kwargs)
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
            turn_id = str(turn.get("turn_id") or "")
            _record_managed_delivery_binding(
                runtime_root=delivery_root,
                session_id=sid,
                turn_id=turn_id,
                goal_id=str(actor["goal_id"]),
                agent_id=str(actor["agent_id"]),
                kind="idle_mention",
                route=route,
                message_id=message_id,
                client_ingress_id=ingress,
                project=project,
                config_path=ref,
            )
            _reconcile_turn_binding_if_terminal(
                service.controller,
                session_id=sid,
                turn_id=turn_id,
                fallback_session=current,
                runner=runner,
            )
            return turn
    return None


def _reaction_cleanup_verified(cleanup: Mapping[str, Any] | None) -> bool:
    return bool(isinstance(cleanup, Mapping) and cleanup.get("ok") is True)


def _retry_cleanup_pending_entry(
    entry: dict[str, Any],
    *,
    runner: CommandRunner | None = None,
) -> tuple[bool, dict[str, Any]]:
    route = str(entry.get("route") or "")
    message_id = str(entry.get("message_id") or "")
    project = Path(str(entry.get("project") or ""))
    config_path = Path(str(entry.get("config_path") or ""))
    settled_status = entry["settled_status"]
    before = dict(entry)
    if settled_status == "delivered" and entry.get("source_acknowledged") is not True:
        entry["source_acknowledged"] = _ack_if_verified_reply_exists(
            project=project, config_path=config_path, message_id=message_id,
        )
    # A verified reaction cleanup is independent of an outstanding ACK.
    cleanup = None
    cleaned = entry.get("reaction_cleanup_verified") is True
    if not cleaned:
        cleanup = finalize_feedback(
            project=project, config_path=config_path, message_id=message_id, runner=runner, fail_open=True,
        )
        cleaned = _reaction_cleanup_verified(cleanup)
    entry["reaction_cleanup_verified"] = cleaned
    if cleaned and (settled_status != "delivered" or entry.get("source_acknowledged") is True):
        entry["status"] = settled_status
    return entry != before, {
        "route": route, "message_id": message_id, "status": entry["status"],
        "delivered": False, "reaction_cleanup_verified": cleaned, "cleanup": cleanup,
    }


def _reconcile_cleanup_pending_binding(
    path: Path,
    *,
    session_id: str,
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    with exclusive_file_lock(
        _delivery_binding_lock_path(path),
        operation="managed_steering_delivery_binding",
    ):
        binding = _load_delivery_binding(path)
        if binding is None or binding.get("session_id") != session_id:
            return []
        entries = binding.get("entries")
        if not isinstance(entries, list):
            return []
        results: list[dict[str, Any]] = []
        mutated = False
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("status") != "cleanup_pending":
                continue
            if not str(entry.get("message_id") or ""):
                continue
            changed, outcome = _retry_cleanup_pending_entry(entry, runner=runner)
            mutated |= changed
            results.append(outcome)
        if mutated:
            try:
                write_private_json_atomic(path, binding)
            except OSError:
                pass
        return results


def _extract_turn_response_markdown(response: object) -> str:
    """Extract visible Markdown text from a chat turn response dict or string.

    ``ChatStore`` stores ``turn["response"]`` as a ``loopx_chat_agent_response_v0``
    mapping containing ``message``. Never leak a raw Python dict ``repr`` or JSON
    envelope to Feishu, while preserving ordinary JSON-shaped plain-text answers.
    """
    from ...chat import CHAT_AGENT_RESPONSE_SCHEMA_VERSION

    def _clean_response_mapping(payload: Mapping[str, Any]) -> str:
        message = payload.get("message")
        extracted = str(message).strip() if isinstance(message, str) else ""
        if not extracted:
            return ""
        native_loopx = payload.get("native_loopx")
        if isinstance(native_loopx, Mapping):
            from ...capabilities.native_chat.turn_feedback import incomplete_turn_feedback

            if extracted == incomplete_turn_feedback(native_loopx).strip():
                return ""
        return extracted

    if isinstance(response, Mapping):
        return _clean_response_mapping(response)
    text = str(response or "").strip()
    if text.startswith("{") and CHAT_AGENT_RESPONSE_SCHEMA_VERSION in text:
        parsed: object = None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            try:
                parsed = ast.literal_eval(text)
            except (SyntaxError, ValueError):
                parsed = None
        if (
            isinstance(parsed, Mapping)
            and parsed.get("schema_version") == CHAT_AGENT_RESPONSE_SCHEMA_VERSION
        ):
            return _clean_response_mapping(parsed)
    return text


def _capture_delivered_mentions(
    root: Path, session: Mapping[str, Any], delivery: Mapping[str, Any],
    mentions: list[tuple[Path, str]], answer: str,
) -> None:
    """Read only verified, delivered mentions. A live steer may belong to an unrelated host turn."""
    from ...capabilities.turn_memory.hooks import capture, chat_binding

    if delivery.get("goal_id") != session.get("goal_id") or delivery.get("agent_id") != session.get("managed_agent_id"):
        return
    binding = chat_binding(root, session, "lark_mention")
    if not binding:
        return
    # The inbox keeps transport image keys even after the host receives the attachments.
    reply = private_message_caption(answer)
    for inbox, message_id in mentions:
        if not LARK_MESSAGE_ID_PATTERN.fullmatch(message_id):
            continue
        _, event = read_captured_material_review_event(inbox / f"{message_id}.json", message_id)
        if event and event.get("content") and not event.get("historical_context_only"):
            capture(
                binding, turn=message_id, session=str(session["session_id"]),
                inbound=private_message_caption(event["content"]), outbound=reply,
            )


def _pending_answer_plans(
    entries: Sequence[dict[str, Any]], authorized_routes: set[str], *, has_answer: bool,
) -> dict[int, tuple[str, Mapping[str, Any], Mapping[str, Any]]]:
    """Read each shared ledger once for selection. Keep paths and identities local."""
    plans = {}
    for start in range(0, len(entries), 512):
        reads = InboxReceiptRead()
        candidates, facts = [], []
        for index, entry in enumerate(entries[start:start + 512], start):
            if entry["status"] != "pending" or not is_route_authorized_by_session(entry["route"], authorized_routes):
                continue
            try:
                config = load_lark_event_inbox_config(project=entry["project"], config_path=entry["config_path"])
                if config["reply"].get("enabled") is not True:
                    continue
                proof = read_verified_reply_receipt(config, entry["message_id"], _page=reads)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            candidates.append((index, config, proof))
            facts.append((
                proof.get("status") if proof.get("ok") is True else None,
                proof.get("acknowledged"),
                (proof.get("receipt") or {}).get("receipt_purpose") == REPLY_RECEIPT_PURPOSE_FINAL_ANSWER,
                "delivery_attempt" in entry,
            ))
        if not facts:
            continue
        actions = invoke_ts_module_export(
            "packages/loopx-lark/src/inbox-page.ts", "planManagedAnswers", {"rows": facts, "hasAnswer": has_answer},
        )
        if not isinstance(actions, list) or len(actions) != len(facts) or any(
            action not in (None, "send", "recover", "answer_empty", "already_processed", "delivered") for action in actions
        ):
            raise ValueError("invalid managed answer plan")
        reads.check_unchanged()
        for (index, config, proof), action in zip(candidates, actions, strict=True):
            if action is not None:
                plans[index] = (action, config, proof)
    return plans


def finalize_managed_inbox_mention_turn(
    controller: Any,
    *,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    response: object,
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    """Deliver final Markdown `post` answers, clean up `OnIt`, and ACK bound mentions."""
    runtime_root = _managed_delivery_root(controller)
    session_id = str(session.get("session_id") or "")
    turn_id = str(turn.get("turn_id") or "")
    if runtime_root is None or not session_id or not turn_id:
        return []
    path = _delivery_binding_path(runtime_root, session_id, turn_id)
    if not path.is_file():
        return []
    with exclusive_file_lock(
        _delivery_binding_lock_path(path),
        operation="managed_steering_delivery_binding",
    ):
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
        answer_text = _extract_turn_response_markdown(response)
        mentions: list[tuple[Path, str]] = []
        plans = _pending_answer_plans(entries, authorized_routes, has_answer=bool(answer_text))
        for index, entry in enumerate(entries):
            if entry["status"] == "cleanup_pending":
                changed, outcome = _retry_cleanup_pending_entry(entry, runner=runner)
                mutated |= changed
                results.append(outcome)
                continue
            if index not in plans:
                continue
            action, config, proof = plans[index]
            route, message_id = entry["route"], entry["message_id"]
            # An earlier entry in the same batch could already have settled this source.
            fresh = InboxReceiptRead()
            if read_verified_reply_receipt(config, message_id, _page=fresh) != proof:
                continue
            if action not in ("send", "recover"):
                entry.update(status="cleanup_pending", settled_status=action)
                if action == "already_processed":
                    entry["source_acknowledged"] = True
                    _clear_pending_grant(config, message_id)
                _, outcome = _retry_cleanup_pending_entry(entry, runner=runner)
                mutated = True
                results.append(outcome)
                continue
            project, config_path = Path(entry["project"]), Path(entry["config_path"])

            # Routes without a material ledger can still verify a prior post
            # through the provider's existing attempt contract. Never enable
            # material review or store answer text just to recover their ACK.
            needs_attempt = not material_review_event_receipt_enabled(config)
            attempt = entry.get("delivery_attempt")
            if (action == "recover") != ("delivery_attempt" in entry):
                continue
            if action == "recover" and not isinstance(attempt, Mapping):
                continue

            def record_attempt(value: Mapping[str, Any], row=entry) -> None:
                if not value and "delivery_attempt" in row:
                    return
                row["delivery_attempt"] = dict(value)
                try:
                    write_private_json_atomic(path, binding)
                except OSError:
                    if not value:
                        row.pop("delivery_attempt", None)
                    raise

            def before_send(_intent: str, snapshot=fresh, record=record_attempt, required=needs_attempt) -> dict[str, bool]:
                snapshot.check_unchanged()
                if required:
                    record({})  # Without a provider locator, recovery must hold.
                return {"continue_delivery": True}

            delivery = deliver_lark_markdown_reply(
                project=project,
                config_path=config_path,
                message_id=message_id,
                text=answer_text,
                before_send=before_send,
                prior_attempt=attempt,
                resume_parts=action == "recover",
                delivery_attempt_recorder=record_attempt if needs_attempt else None,
                finalize_reactions=True,
                acknowledge=True,
                delivery_id=f"managed-answer:{entry.get('client_ingress_id') or message_id}",
                runner=runner,
                fail_open=True,
            )
            reply_verified = bool(delivery.get("reply_verified") is True)
            if reply_verified and isinstance(config.get("inbox_path"), Path):
                mentions.append((config["inbox_path"], message_id))
            cleanup_ok = delivery.get("reaction_cleanup_verified") is True
            if not reply_verified and delivery.get("external_write_performed") is False and not entry.get("delivery_attempt"):
                if entry.pop("delivery_attempt", None) is not None:
                    mutated = True
            if reply_verified:
                acknowledged = delivery.get("source_acknowledged") is True
                if acknowledged:
                    _clear_pending_grant(config, message_id)
                entry.update(
                    delivered_at=datetime.now(timezone.utc).isoformat(),
                    source_acknowledged=acknowledged, reaction_cleanup_verified=cleanup_ok,
                )
                if acknowledged:
                    entry.pop("delivery_attempt", None)
                if acknowledged and cleanup_ok:
                    entry["status"] = "delivered"
                elif acknowledged or "delivery_attempt" not in entry:
                    entry.update(status="cleanup_pending", settled_status="delivered")
                mutated = True
            results.append(
                {
                    "route": route,
                    "message_id": message_id,
                    "status": entry["status"],
                    "delivered": reply_verified,
                    "reaction_cleanup_verified": cleanup_ok,
                    "delivery": delivery,
                }
            )
        if mutated:
            try:
                write_private_json_atomic(path, binding)
            except OSError:
                pass
    if mentions:
        try:
            _capture_delivered_mentions(runtime_root, session, binding, mentions, answer_text)
        except Exception:  # Optional memory cannot revoke a delivered reply.
            pass
    return results


def cleanup_failed_managed_inbox_mention_turn(
    controller: Any,
    *,
    session: Mapping[str, Any],
    turn: Mapping[str, Any],
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    """Clear active `OnIt` reactions on failed/timed-out Turns; ACK only when a verified reply receipt exists."""
    runtime_root = _managed_delivery_root(controller)
    session_id = str(session.get("session_id") or "")
    turn_id = str(turn.get("turn_id") or "")
    if runtime_root is None or not session_id or not turn_id:
        return []
    path = _delivery_binding_path(runtime_root, session_id, turn_id)
    if not path.is_file():
        return []
    with exclusive_file_lock(
        _delivery_binding_lock_path(path),
        operation="managed_steering_delivery_binding",
    ):
        binding = _load_delivery_binding(path)
        if binding is None:
            return []
        entries = binding.get("entries")
        if not isinstance(entries, list):
            return []

        results: list[dict[str, Any]] = []
        mutated = False
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            entry_status = entry.get("status")
            if entry_status == "cleanup_pending":
                if not str(entry.get("message_id") or ""):
                    continue
                changed, outcome = _retry_cleanup_pending_entry(entry, runner=runner)
                mutated |= changed
                results.append(outcome)
                continue
            if entry_status != "pending":
                continue
            message_id = str(entry.get("message_id") or "")
            if not message_id:
                continue
            project = Path(str(entry.get("project") or ""))
            config_path = Path(str(entry.get("config_path") or ""))
            acked_verified_reply = _ack_if_verified_reply_exists(
                project=project,
                config_path=config_path,
                message_id=message_id,
            )
            cleanup = finalize_feedback(
                project=project,
                config_path=config_path,
                message_id=message_id,
                runner=runner,
                fail_open=True,
            )
            cleanup_ok = _reaction_cleanup_verified(cleanup)
            entry["reaction_cleanup_verified"] = cleanup_ok
            if acked_verified_reply:
                entry["acknowledged_verified_reply"] = True
            if cleanup_ok:
                entry["status"] = "failed_cleaned"
            else:
                entry["status"] = "cleanup_pending"
                entry["settled_status"] = "failed_cleaned"
            mutated = True
            results.append(
                {
                    "route": str(entry.get("route") or ""),
                    "message_id": message_id,
                    "status": entry["status"],
                    "acknowledged_verified_reply": acked_verified_reply,
                    "reaction_cleanup_verified": cleanup_ok,
                    "cleanup": cleanup,
                }
            )
        if mutated:
            try:
                write_private_json_atomic(path, binding)
            except OSError:
                pass
        return results


def reconcile_pending_managed_inbox_deliveries(
    controller: Any,
    *,
    session: Mapping[str, Any],
    runner: CommandRunner | None = None,
) -> list[dict[str, Any]]:
    """Recover pending delivery and reaction-cleanup bindings for terminal Turns."""
    runtime_root = _managed_delivery_root(controller)
    session_id = str(session.get("session_id") or "")
    if runtime_root is None or not session_id or session.get("continue_goal") is not True:
        return []
    bindings_dir = _delivery_bindings_dir(runtime_root)
    if not bindings_dir.is_dir():
        return []
    prefix = _session_binding_prefix(session_id)
    settled: list[dict[str, Any]] = []
    for path in sorted(bindings_dir.glob(f"{prefix}__*.json")):
        binding = _load_delivery_binding(path)
        if binding is None or binding.get("session_id") != session_id:
            continue
        entries = binding.get("entries")
        if not isinstance(entries, list):
            continue
        has_cleanup_pending = any(
            isinstance(row, Mapping) and row.get("status") == "cleanup_pending"
            for row in entries
        )
        has_pending = any(
            isinstance(row, Mapping) and row.get("status") == "pending"
            for row in entries
        )
        if has_cleanup_pending:
            settled.extend(
                _reconcile_cleanup_pending_binding(
                    path,
                    session_id=session_id,
                    runner=runner,
                )
            )
        if not has_pending:
            continue
        turn_id = str(binding.get("turn_id") or "")
        if not turn_id:
            continue
        settled.extend(
            _reconcile_turn_binding_if_terminal(
                controller,
                session_id=session_id,
                turn_id=turn_id,
                fallback_session=session,
                runner=runner,
            )
        )
    return settled
