from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..ts_runtime import TsExtensionInvocationError, TsExtensionRuntimeUnavailableError, invoke_ts_module_export
from .event_collector import (
    SUPPORTED_CONFIG_SCHEMA_VERSIONS as COLLECTOR_SCHEMA_VERSIONS,
)
from .event_collector import load_lark_event_collector_config
from .event_inbox import (
    CONFIG_SCHEMA_VERSION as INBOX_SCHEMA_VERSION,
)
from .event_inbox import (
    MESSAGE_ID_PATTERN,
    InboxReceiptRead,
    acknowledge_lark_event_inbox,
    ingest_lark_event_inbox,
    inspect_lark_event_inbox,
    load_lark_event_inbox_config,
    project_lark_event_inbox_urgency,
    read_captured_material_review_event,
    read_material_review,
    settle_lark_event_inbox_material_review,
    validated_ack_ids,
)
from .inbox_reply import REPLY_RECEIPT_PURPOSE_FINAL_ANSWER, read_verified_reply_receipt
from .joined_chat_speak_policy import (
    JOINED_CHAT_WILDCARD_ROUTE,
    SPEAK_POLICY_FULL_PARTICIPANT,
    SPEAK_POLICY_READ_ONLY_ALERT,
    SPEAK_POLICY_REPLY_ON_MENTION,
    consume_dynamic_joined_inbox_ack_pending,
    has_authorized_pending_joined_message,
    is_dynamic_joined_inbox_mention,
    is_dynamic_joined_inbox_outbound_allowed,
    is_joined_chat_route_key,
    is_route_authorized_by_session,
    list_authorized_joined_chat_routes,
    list_joined_chat_routes,
)


class LarkInboxConfigUnavailableError(ValueError):
    """Raised when a bound Lark inbox or collector configuration is missing or unreadable."""


def lark_inbox_config_kind(*, project: str | Path, config_path: str | Path) -> str:
    """Classify one local-private inbox or routed collector config."""

    root = Path(project).expanduser().resolve()
    path = Path(config_path).expanduser()
    path = (path if path.is_absolute() else root / path).resolve()
    try:
        path.relative_to(root)
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise LarkInboxConfigUnavailableError(
            "Lark inbox config must be readable inside the project"
        ) from exc
    schema_version = (
        str(payload.get("schema_version") or "") if isinstance(payload, Mapping) else ""
    )
    try:
        if schema_version == INBOX_SCHEMA_VERSION:
            load_lark_event_inbox_config(project=root, config_path=path)
            return "inbox"
        if schema_version in COLLECTOR_SCHEMA_VERSIONS:
            load_lark_event_collector_config(project=root, config_path=path)
            return "collector"
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise LarkInboxConfigUnavailableError(str(exc)) from exc
    raise LarkInboxConfigUnavailableError("Lark inbox config schema is unsupported")


def _collector_routes(
    *, project: str | Path, config_path: str | Path
) -> tuple[Path, list[dict[str, Any]]]:
    try:
        config = load_lark_event_collector_config(
            project=project,
            config_path=config_path,
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise LarkInboxConfigUnavailableError(str(exc)) from exc
    return Path(config["project"]), list(config["routes"])


def _routed_inbox_instruction(
    *,
    project: str | Path,
    routes: Sequence[Mapping[str, Any]],
    material_only: bool,
) -> str:
    from .inbox_reply import material_review_event_receipt_enabled

    if material_only:
        return (
            "Use each item's route_key to bind it to the stable requirement "
            "context, then process it through the same Agent lane. Decide "
            "autonomously per message—including ordinary unaddressed messages on "
            "reply-enabled routes—whether to reply in thread and ACK, update or "
            "replan canonical work, or settle silently via "
            "`loopx lark-inbox material-review`. Message-scoped reply, reaction, "
            "and ACK commands resolve the unique routed inbox while preserving "
            "the item's source-context guidance."
        )
    enabled_routes = sorted(
        str(route["route_key"])
        for route in routes
        if material_review_event_receipt_enabled(
            load_lark_event_inbox_config(
                project=project,
                config_path=route["event_inbox_config_ref"],
            )
        )
    )
    if routes and len(enabled_routes) == len(routes):
        return (
            "Use each item's route_key to bind it to the stable requirement "
            "context, then process it through the same Agent lane. Decide "
            "autonomously per message—including ordinary unaddressed messages on "
            "reply-enabled routes—whether to reply in thread and ACK, update or "
            "replan canonical work, or settle silently via "
            "`loopx lark-inbox material-review`. Message-scoped reply, reaction, "
            "and ACK commands resolve the unique routed inbox while preserving "
            "the item's source-context guidance."
        )
    if enabled_routes:
        scoped = ", ".join(enabled_routes)
        return (
            "Use each item's route_key to bind it to the stable requirement "
            "context, then process it through the same Agent lane. Only for "
            f"material-review-enabled route(s) ({scoped}), decide autonomously "
            "whether to reply in thread and ACK, update or replan canonical "
            "work, or settle silently via `loopx lark-inbox material-review`; "
            "for reply-only routes, keep directed-only handling and do not "
            "autonomously reply to ordinary unaddressed group messages. "
            "Message-scoped reply, reaction, and ACK commands resolve the unique "
            "routed inbox while preserving the item's source-context guidance."
        )
    return (
        "Use each item's route_key to bind it to the stable requirement "
        "context, then process it through the same Agent lane. Message-scoped "
        "reply, reaction, and ACK commands resolve the unique routed inbox while "
        "preserving the item's source-context guidance."
    )


def _select_bounded_routed_items(
    static_items: Sequence[dict[str, Any]],
    joined_items: Sequence[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    """Pass only ordering and existing grant facts to the shared page selector."""
    items = [*static_items, *joined_items]
    cap = max(1, min(int(limit), 100))

    def chronological(item: Mapping[str, Any]) -> tuple[str, str]:
        return str(item.get("create_time") or ""), str(item["message_id"])

    # Configured routes alone form a single chronological stream. No joined
    # group can compete for a slot, so a cold CLI needs no policy worker.
    if not joined_items:
        return sorted(items, key=chronological)[:cap]
    keys = [chronological(item) for item in items]
    ranks = {key: i for i, key in enumerate(sorted(set(keys)))}
    rows: list[tuple[int, int | None, bool]] = []
    routes: dict[str, int] = {}
    window: list[int] = []

    def select() -> list[int]:
        picked = invoke_ts_module_export(
            "packages/loopx-lark/src/inbox-page.ts",
            "selectRoutedInboxPage",
            {"rows": [rows[i] for i in window], "limit": cap},
        )
        return [window[i] for i in picked]

    for index, item in enumerate(items):
        route = None
        if index >= len(static_items):
            key = str(item["route_key"])
            # Keep complete routes together under the host's 1 MB request limit.
            # Adding another route can displace winners but cannot promote a
            # discarded item. Preserve input order for ties in the next batch.
            if key not in routes and len(window) >= 20_000:
                window = sorted(select())
            route = routes.setdefault(key, len(routes))
        rows.append((ranks[keys[index]], route, item.get("outbound_reply_allowed") is True))
        window.append(index)
    return [items[i] for i in select()]


def inspect_routed_lark_event_inbox(
    *, project: str | Path, config_path: str | Path, limit: int = 20, material_only: bool = False
) -> dict[str, Any]:
    """Drain one inbox or a collector's isolated route inboxes as one lane."""

    kind = lark_inbox_config_kind(project=project, config_path=config_path)
    if kind == "inbox":
        return inspect_lark_event_inbox(
            project=project,
            config_path=config_path,
            limit=limit,
            material_only=material_only,
        )
    root, routes = _collector_routes(project=project, config_path=config_path)
    static_items: list[dict[str, Any]] = []
    joined_items: list[dict[str, Any]] = []
    statuses: list[dict[str, Any]] = []
    joined_routes: list[dict[str, Any]] = []
    joined_statuses: list[dict[str, Any]] = []
    for route in routes:
        route_key = str(route["route_key"])
        status = inspect_lark_event_inbox(
            project=root,
            config_path=route["event_inbox_config_ref"],
            limit=100,
            material_only=material_only,
        )
        statuses.append(status)
        guidance = status.get("reply_guidance")
        for raw_item in status.get("items") or []:
            if isinstance(raw_item, Mapping):
                item = dict(raw_item)
                if item.get("route_key") != route_key:
                    raise ValueError(
                        "routed Lark inbox item route_key must match its configured route"
                    )
                if isinstance(guidance, Mapping):
                    item["reply_guidance"] = dict(guidance)
                static_items.append(item)
    if not material_only:
        joined_routes = list_joined_chat_routes(project=root, config_path=config_path)
        for dyn in joined_routes:
            dyn_route_key = str(dyn["route_key"])
            dyn_ref = str(dyn["event_inbox_config_ref"])
            speak_policy = str(dyn.get("speak_policy") or "observe_only")
            allow_proactive = dyn.get("allow_proactive_speak_requests", True) is True
            try:
                dyn_inbox_cfg = load_lark_event_inbox_config(project=root, config_path=dyn_ref)
                status = inspect_lark_event_inbox(
                    project=root,
                    config_path=dyn_ref,
                    limit=100,
                    material_only=False,
                )
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                continue
            joined_statuses.append(status)
            guidance = status.get("reply_guidance")
            for raw_item in status.get("items") or []:
                if isinstance(raw_item, Mapping):
                    item = dict(raw_item)
                    if item.get("route_key") != dyn_route_key:
                        raise ValueError(
                            "routed Lark inbox item route_key must match its configured route"
                        )
                    outbound_allowed = (
                        speak_policy != SPEAK_POLICY_READ_ONLY_ALERT
                        and is_dynamic_joined_inbox_outbound_allowed(
                            dyn_inbox_cfg,
                            source_event=item,
                            source_message_id=str(item.get("message_id") or ""),
                        )
                    )
                    item["joined_chat_speak_policy"] = speak_policy
                    item["outbound_reply_allowed"] = outbound_allowed
                    if outbound_allowed and isinstance(guidance, Mapping):
                        item["reply_guidance"] = {
                            **dict(guidance),
                            "speak_policy": speak_policy,
                            "outbound_reply_allowed": True,
                        }
                    else:
                        if speak_policy == SPEAK_POLICY_READ_ONLY_ALERT:
                            proactive_speak_request_allowed = False
                            mention_speak_request_allowed = False
                        else:
                            proactive_speak_request_allowed = allow_proactive
                            mention_speak_request_allowed = is_dynamic_joined_inbox_mention(
                                dyn_inbox_cfg, source_event=item
                            )
                        speak_request_allowed = (
                            proactive_speak_request_allowed or mention_speak_request_allowed
                        )
                        if speak_policy == SPEAK_POLICY_READ_ONLY_ALERT:
                            instruction = (
                                "Read-only alert group: observe for context and settle silently "
                                "via `loopx lark-inbox material-review` or `ack`; never reply "
                                "or request speak grant."
                            )
                        elif speak_request_allowed:
                            instruction = (
                                "Observe-only joined group: review on turn start and settle "
                                "silently via `loopx lark-inbox material-review` or `ack`; "
                                "outbound reply requires Owner speak-grant approval."
                            )
                        else:
                            instruction = (
                                "Observe-only joined group (proactive speak requests disabled): "
                                "review on turn start and settle silently via "
                                "`loopx lark-inbox material-review` or `ack`; "
                                "speak-grant requests require an explicit bot mention."
                            )
                        item["reply_guidance"] = {
                            "enabled": False,
                            "speak_policy": speak_policy,
                            "outbound_reply_allowed": False,
                            "speak_request_allowed": speak_request_allowed,
                            "proactive_speak_request_allowed": proactive_speak_request_allowed,
                            "mention_speak_request_allowed": mention_speak_request_allowed,
                            "instruction": instruction,
                        }
                    joined_items.append(item)
    all_statuses = [*statuses, *joined_statuses]
    bounded = _select_bounded_routed_items(static_items, joined_items, limit=limit)
    pending_count = sum(int(status.get("pending_count") or 0) for status in all_statuses)
    joined_pending_count = sum(
        int(status.get("pending_count") or 0) for status in joined_statuses
    )
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_projection_v1",
        "enabled": all(status.get("enabled") is True for status in all_statuses),
        "configured": True,
        "capture_scope": "configured_chat_all",
        "thread_complete": all(
            status.get("thread_complete") is True for status in all_statuses
        ),
        "route_count": len(routes),
        "joined_route_count": len(joined_routes),
        "routes_with_pending_count": sum(
            int(status.get("pending_count") or 0) > 0 for status in all_statuses
        ),
        "pending_count": pending_count,
        "joined_pending_count": joined_pending_count,
        "captured_count": sum(
            int(status.get("captured_count") or 0) for status in all_statuses
        ),
        "returned_count": len(bounded),
        "processed_count": sum(
            int(status.get("processed_count") or 0) for status in all_statuses
        ),
        "invalid_count": sum(
            int(status.get("invalid_count") or 0) for status in all_statuses
        ),
        "items": bounded,
        "local_private_content_returned": bool(bounded),
        "external_reads_performed": False,
        "chat_ids_returned": False,
        "route_keys_returned": bool(bounded),
        "profiles_returned": False,
        "instruction": _routed_inbox_instruction(
            project=project,
            routes=routes,
            material_only=material_only,
        ),
    }


def _material_page_ref(project: str | Path, config_path: str | Path, page: Mapping[str, Any]) -> str:
    config = (Path(project).expanduser() / Path(config_path).expanduser()).resolve()
    scope = [str(config), page["items"], page.get("reply_guidance")]
    encoded = json.dumps(scope, sort_keys=True, ensure_ascii=True, separators=(",", ":")).encode()
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def material_review_page(
    *, project: str | Path, config_path: str | Path, limit: int, expected: str | None = None,
) -> dict[str, Any]:
    """Bind the bounded, ordered material read to its local inbox configuration."""
    if not 1 <= limit <= 100:
        raise ValueError("material review limit must be between 1 and 100")
    page = inspect_routed_lark_event_inbox(
        project=project, config_path=config_path, limit=limit, material_only=True,
    )
    ref = _material_page_ref(project, config_path, page)
    if expected is not None and ref != expected:
        raise ValueError("material review page changed; read a fresh quota decision")
    return {**page, "material_review_page_ref": ref}


def verify_material_review_page(
    *, project: str | Path, config_path: str | Path, page: object, expected: str,
) -> dict[str, Any]:
    """Check dispositions against the original private drain, even after it leaves the queue."""
    if not isinstance(page, dict) or not isinstance(page.get("items"), list) or not 1 <= len(page["items"]) <= 100:
        raise ValueError("expected a nonempty original material page")
    if page.get("material_review_page_ref") != expected or _material_page_ref(project, config_path, page) != expected:
        raise ValueError("original material page does not match the expected reference")

    proof = _material_receipts(project, config_path, page["items"])
    return {**proof["verification"], "material_review_page_ref": expected}


def material_review_page_existing_receipts(
    *, project: str | Path, config_path: str | Path, page: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Read existing content-free disposition/reply receipts for a captured material page."""
    items = page.get("items")
    if not isinstance(items, list) or not items:
        return []
    proof = _material_receipts(project, config_path, items, recovery=True)
    if proof.get("recovery_available") is not True:
        raise ValueError(
            "Original material receipt evidence unavailable. Check inbox routes and receipts "
            "before retrying. Do not resend or acknowledge until verified."
        )
    return [
        {"message_id": item["message_id"], **receipt}
        for item, receipt in zip(items, proof["receipts"], strict=True) if receipt is not None
    ]


def _material_receipts(
    project: str | Path, config_path: str | Path, items: list[Any], *, recovery: bool = False,
) -> dict[str, Any]:
    """Read private evidence afresh. Only statuses, finality and ACK flags cross the bridge."""
    if len(items) > 100:
        raise ValueError("expected a bounded original material page")
    routed = lark_inbox_config_kind(project=project, config_path=config_path) != "inbox"
    if routed:
        _, routes = _collector_routes(project=project, config_path=config_path)
        configs = {r["route_key"]: r["inbox"] for r in routes}
    else:
        configs = {None: load_lark_event_inbox_config(project=project, config_path=config_path)}

    reads = InboxReceiptRead()
    confirmed: dict[str, Mapping[str, Any]] = {}
    rows = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("message_id"), str):
            raise ValueError("invalid event in the original material page")
        mid = item["message_id"]
        if not MESSAGE_ID_PATTERN.fullmatch(mid):
            raise ValueError("invalid event in the original material page")
        route = item.get("route_key") if routed else None
        if routed and not isinstance(route, str):
            raise ValueError("invalid route in the original material page")
        config = configs.get(route)
        if config is None or not config["enabled"]:
            rows.append((None, False, None, False, False))
            continue
        event = {k: v for k, v in item.items() if k != "reply_guidance"} if routed else item
        if recovery and routed:
            # Confirm the same capture as the two receipt readers, never just the page's route key.
            if reads.capture(config["inbox_path"] / f"{mid}.json", mid) == ("readable", event):
                confirmed[mid] = config
        review = read_material_review(config, mid, reviewed_event=event, _page=reads)
        reply = read_verified_reply_receipt(config, mid, reviewed_event=event, _page=reads)
        rows.append((
            review.get("status"), review.get("acknowledged") is True,
            reply.get("status"), reply.get("acknowledged") is True,
            reply.get("receipt", {}).get("receipt_purpose") == REPLY_RECEIPT_PURPOSE_FINAL_ANSWER,
        ))
    # The eventual ACK carries only IDs. Even an off-page capture can make it ambiguous.
    verified = not routed
    if recovery and routed and len(confirmed) == len(items):
        verified = bool(_ack_targets(project, config_path, list(confirmed), routes, confirmed=confirmed, reads=reads))
    try:
        proof = invoke_ts_module_export("packages/loopx-lark/src/inbox-page.ts", "materialReviewReceipts", {
            "rows": rows, "ack_routes_verified": verified,
        })
    except (TsExtensionInvocationError, TsExtensionRuntimeUnavailableError) as exc:
        raise ValueError("material receipt verification unavailable") from exc
    reads.check_unchanged()
    return proof


def project_routed_lark_event_inbox_urgency(
    *,
    project: str | Path,
    config_path: str | Path,
    allowed_reply_routes: Sequence[str] | None = None,
    defer_material_review_preemption: bool = False,
) -> dict[str, Any]:
    """Aggregate route urgency without returning messages or route identities."""

    result = _routed_urgency(
        project=project,
        config_path=config_path,
        allowed_reply_routes=allowed_reply_routes,
        defer_material_review_preemption=defer_material_review_preemption,
    )
    if result.get("material_review_due"):
        page = material_review_page(
            project=project, config_path=config_path, limit=result["material_review_drain_limit"],
        )
        if page["items"]:
            result["material_review_page_ref"] = page["material_review_page_ref"]
        else:
            result["material_review_due"] = False
    return result


def _routed_urgency(
    *,
    project: str | Path,
    config_path: str | Path,
    allowed_reply_routes: Sequence[str] | None = None,
    defer_material_review_preemption: bool = False,
) -> dict[str, Any]:
    allowed_reply_set = (
        {str(route) for route in allowed_reply_routes}
        if allowed_reply_routes is not None
        else None
    )
    kind = lark_inbox_config_kind(project=project, config_path=config_path)
    if kind == "inbox":
        projection = project_lark_event_inbox_urgency(
            project=project,
            config_path=config_path,
        )
        if allowed_reply_set is not None:
            route_key = str(
                load_lark_event_inbox_config(
                    project=project, config_path=config_path
                ).get("route_key")
                or "default"
            )
            if route_key not in allowed_reply_set:
                projection["reply_due"] = False
        if defer_material_review_preemption:
            projection["material_review_due"] = False
        return projection
    root, routes = _collector_routes(project=project, config_path=config_path)
    route_projections = [
        (
            str(route["route_key"]),
            project_lark_event_inbox_urgency(
                project=root,
                config_path=route["event_inbox_config_ref"],
            ),
        )
        for route in routes
    ]
    projections = [projection for _, projection in route_projections]
    joined_routes = list_joined_chat_routes(project=root, config_path=config_path)
    joined_projections: list[dict[str, Any]] = []
    for dyn in joined_routes:
        try:
            joined_projections.append(
                project_lark_event_inbox_urgency(
                    project=root,
                    config_path=dyn["event_inbox_config_ref"],
                )
            )
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            continue
    all_projections = [*projections, *joined_projections]
    oldest_values = [
        str(projection.get("oldest_pending_at"))
        for projection in all_projections
        if projection.get("oldest_pending_at")
    ]
    age_values = [
        int(projection["oldest_pending_age_seconds"])
        for projection in all_projections
        if projection.get("oldest_pending_age_seconds") is not None
    ]
    reply_due = any(
        projection.get("reply_due") is True
        and (allowed_reply_set is None or route_key in allowed_reply_set)
        for route_key, projection in route_projections
    )
    if not reply_due and allowed_reply_set is not None and (
        JOINED_CHAT_WILDCARD_ROUTE in allowed_reply_set
        or any(is_joined_chat_route_key(r) for r in allowed_reply_set)
    ):
        for dyn in list_authorized_joined_chat_routes(project=root, config_path=config_path):
            dyn_key = str(dyn["route_key"])
            if not is_route_authorized_by_session(dyn_key, allowed_reply_set):
                continue
            if has_authorized_pending_joined_message(
                project=root, inbox_config_path=dyn["event_inbox_config_ref"]
            ):
                reply_due = True
                break
    joined_pending_count = sum(
        int(projection.get("pending_count") or 0) for projection in joined_projections
    )
    result: dict[str, Any] = {
        "schema_version": "lark_event_inbox_urgency_v1",
        "enabled": all(projection.get("enabled") is True for projection in all_projections),
        "thread_complete": all(
            projection.get("thread_complete") is True for projection in all_projections
        ),
        "route_count": len(routes),
        "joined_route_count": len(joined_routes),
        "joined_routes_with_pending_count": sum(
            int(projection.get("pending_count") or 0) > 0
            for projection in joined_projections
        ),
        "joined_pending_count": joined_pending_count,
        "routes_with_pending_count": sum(
            int(projection.get("pending_count") or 0) > 0
            for projection in all_projections
        ),
        "oldest_pending_at": min(oldest_values) if oldest_values else None,
        "oldest_pending_age_seconds": max(age_values) if age_values else None,
        "reply_due": reply_due,
        "local_private_content_returned": False,
        "chat_ids_returned": False,
        "profiles_returned": False,
    }
    # Configured routes are capped by the collector. Keep unbounded joined
    # observations local and pass only their total, without routing identities.
    counts = invoke_ts_module_export(
        "packages/loopx-lark/src/inbox-page.ts",
        "routedInboxCounts",
        {
            "configured": projections,
            "joinedPending": joined_pending_count,
            "deferMaterial": defer_material_review_preemption,
        },
    )
    result.update(counts)
    return result


def settle_routed_lark_event_inbox_material_review(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    effect_receipt: Mapping[str, Any] | None = None,
    no_follow_up_reason: str | None = None,
    execute: bool = False,
) -> dict[str, Any]:
    """Settle one material against the unique inbox that captured it."""

    routed_config = resolve_routed_lark_inbox_config(
        project=project,
        config_path=config_path,
        message_id=message_id,
        include_observe_only=True,
    )
    return settle_lark_event_inbox_material_review(
        project=project,
        config_path=routed_config,
        message_id=message_id,
        effect_receipt=effect_receipt,
        no_follow_up_reason=no_follow_up_reason,
        execute=execute,
    )


def resolve_routed_lark_inbox_config(
    *,
    project: str | Path,
    config_path: str | Path,
    message_id: str,
    include_ack_pending: bool = False,
    include_observe_only: bool = False,
) -> str:
    """Resolve one message to exactly one inbox without exposing route identity."""

    message = str(message_id or "").strip()
    if not MESSAGE_ID_PATTERN.fullmatch(message):
        raise ValueError("routed Lark inbox lookup requires a valid message id")
    found, _, unreadable = _scan_routed_inbox_matches(
        project, config_path, [message],
        include_ack_pending=include_ack_pending,
        include_observe_only=include_observe_only,
    )
    if unreadable or len(found[message]) != 1:
        raise ValueError("message id must resolve to exactly one configured Lark inbox route")
    return found[message][0]


def _scan_routed_inbox_matches(
    project: str | Path,
    config_path: str | Path,
    message_ids: Sequence[str],
    *,
    routes: Sequence[Mapping[str, Any]] | None = None,
    confirmed: Mapping[str, Mapping[str, Any]] | None = None,
    reads: InboxReceiptRead | None = None,
    include_ack_pending: bool = False,
    include_observe_only: bool = False,
) -> tuple[dict[str, list[str]], int, int]:
    """Discover routes once per batch. Do not stop at the first readable match."""
    if routes is None:
        if lark_inbox_config_kind(project=project, config_path=config_path) == "inbox":
            return {mid: [str(config_path)] for mid in message_ids}, 1, 0
        _, routes = _collector_routes(project=project, config_path=config_path)
    matches: dict[str, list[str]] = {mid: [] for mid in message_ids}
    available = unreadable = 0
    capture = reads.capture if reads is not None else read_captured_material_review_event

    def scan(ref: str, config: Mapping[str, Any], ids: Sequence[str]) -> None:
        nonlocal available, unreadable
        inbox = config.get("inbox_path")
        if inbox is None:
            return
        available += 1
        for mid in ids:
            if confirmed is not None and confirmed.get(mid) is config:
                matches[mid].append(ref)
                continue
            state, _ = capture(inbox / f"{mid}.json", mid)
            if state == "unavailable":
                unreadable += 1
            elif state == "readable":
                matches[mid].append(ref)

    for route in routes:
        scan(str(route["event_inbox_config_ref"]), route["inbox"], message_ids)
    dynamic_routes = (
        list_joined_chat_routes(project=project, config_path=config_path)
        if include_observe_only
        else list_authorized_joined_chat_routes(
            project=project,
            config_path=config_path,
            include_ack_pending=include_ack_pending,
        )
    )
    for dyn in dynamic_routes:
        dyn_ref = str(dyn.get("event_inbox_config_ref") or "").strip()
        if not dyn_ref:
            continue
        ids = [mid for mid in message_ids if dyn_ref not in matches[mid]]
        if not include_observe_only and dyn.get("speak_policy") not in (
            SPEAK_POLICY_REPLY_ON_MENTION, SPEAK_POLICY_FULL_PARTICIPANT,
        ):
            allowed = {m for m in dyn.get("approved_message_ids") or [] if isinstance(m, str)}
            if include_ack_pending:
                allowed.update(m for m in dyn.get("ack_pending_message_ids") or [] if isinstance(m, str))
            ids = [mid for mid in ids if mid in allowed]
        if not ids:
            continue
        try:
            dyn_inbox = load_lark_event_inbox_config(project=project, config_path=dyn_ref)
        except (OSError, ValueError, TypeError):
            unreadable += 1
            continue
        scan(dyn_ref, dyn_inbox, ids)
    return matches, available, unreadable


def _ack_targets(
    project: str | Path, config_path: str | Path, ids: Sequence[str], routes: Sequence[Mapping[str, Any]],
    *, confirmed: Mapping[str, Mapping[str, Any]] | None = None, reads: InboxReceiptRead | None = None,
) -> dict[str, str]:
    """Recovery and execution require the same unique target, including observe-only chats."""
    found, _, unreadable = _scan_routed_inbox_matches(
        project, config_path, ids, routes=routes, confirmed=confirmed, reads=reads, include_observe_only=True,
    )
    if unreadable or any(len(refs) != 1 for refs in found.values()):
        return {}
    return {mid: refs[0] for mid, refs in found.items()}


def read_routed_material_review(*, project: str | Path, config_path: str | Path,
                                message_id: str, route_key: str | None = None) -> dict[str, Any]:
    message = str(message_id or "").strip()
    if not MESSAGE_ID_PATTERN.fullmatch(message):
        raise ValueError("material review requires a valid Lark message id")
    if route_key is None:
        found, available, unreadable = _scan_routed_inbox_matches(
            project, config_path, [message], include_observe_only=True,
        )
        matches = found[message]
        if unreadable:
            return {"ok": False, "schema_version": "lark_material_review_readback_v0",
                    "status": "readback_unavailable", "write_performed": False}
        if len(matches) != 1:
            status = (
                "ambiguous_route" if matches
                else "inbox_unavailable" if available == 0
                else "not_captured"
            )
            return {"ok": status == "not_captured", "schema_version": "lark_material_review_readback_v0",
                    "status": status, "write_performed": False}
        selected = matches[0]
    else:
        selected = resolve_routed_lark_inbox_route(
            project=project,
            config_path=config_path,
            route_key=route_key,
            include_observe_only=True,
        )
    try:
        config = load_lark_event_inbox_config(project=project, config_path=selected)
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise LarkInboxConfigUnavailableError(str(exc)) from exc
    return read_material_review(config, message)


def resolve_routed_lark_inbox_route(
    *,
    project: str | Path,
    config_path: str | Path,
    route_key: str | None,
    include_observe_only: bool = False,
) -> str:
    """Resolve one explicit top-level route without exposing its target."""

    kind = lark_inbox_config_kind(project=project, config_path=config_path)
    requested = str(route_key or "").strip()
    if kind == "inbox":
        if requested not in {"", "default"}:
            raise ValueError("single Lark inbox accepts only the default route")
        return str(config_path)
    _, routes = _collector_routes(project=project, config_path=config_path)
    matches = [
        str(route["event_inbox_config_ref"])
        for route in routes
        if str(route["route_key"]) == requested
    ]
    if not matches and is_joined_chat_route_key(requested):
        candidates = (
            list_joined_chat_routes(project=project, config_path=config_path)
            if include_observe_only
            else list_authorized_joined_chat_routes(project=project, config_path=config_path)
        )
        matches = [
            str(dyn["event_inbox_config_ref"])
            for dyn in candidates
            if str(dyn["route_key"]) == requested
        ]
    if not requested or len(matches) != 1:
        raise ValueError(
            "routed Lark inbox requires exactly one configured route_key"
        )
    return matches[0]


def acknowledge_routed_lark_event_inbox(
    *,
    project: str | Path,
    config_path: str | Path,
    message_ids: Sequence[str],
    execute: bool = False,
) -> dict[str, Any]:
    """ACK messages across isolated routes only after all routes resolve."""

    kind = lark_inbox_config_kind(project=project, config_path=config_path)
    if kind == "inbox":
        return acknowledge_lark_event_inbox(
            project=project,
            config_path=config_path,
            message_ids=message_ids,
            execute=execute,
        )
    ids = validated_ack_ids(message_ids)
    _, routes = _collector_routes(project=project, config_path=config_path)
    targets = _ack_targets(project, config_path, ids, routes)
    if not targets:
        raise ValueError("message id must resolve to exactly one configured Lark inbox route")
    grouped: dict[str, list[str]] = {}
    for message_id, route_config in targets.items():
        grouped.setdefault(route_config, []).append(message_id)
    receipts = []
    for route_config, values in grouped.items():
        receipt = acknowledge_lark_event_inbox(
            project=project,
            config_path=route_config,
            message_ids=values,
            execute=execute,
        )
        receipts.append(receipt)
        if execute and receipt.get("ok") is True:
            try:
                loaded_cfg = load_lark_event_inbox_config(project=project, config_path=route_config)
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                loaded_cfg = None
            if loaded_cfg is not None:
                consume_dynamic_joined_inbox_ack_pending(loaded_cfg, source_message_ids=values)
    return {
        "ok": all(receipt.get("ok") is True for receipt in receipts),
        "schema_version": "lark_event_inbox_ack_v1",
        "execute": execute,
        "requested_count": len(message_ids),
        "new_count": sum(int(receipt.get("new_count") or 0) for receipt in receipts),
        "already_acknowledged_count": sum(
            int(receipt.get("already_acknowledged_count") or 0) for receipt in receipts
        ),
        "write_performed": any(
            receipt.get("write_performed") is True for receipt in receipts
        ),
        "message_ids": list(message_ids),
        "route_count": len(grouped),
        "local_private_content_captured": False,
        "external_writes_performed": False,
        "chat_ids_returned": False,
        "profiles_returned": False,
    }


def ingest_routed_lark_event_inbox(
    *,
    project: str | Path,
    config_path: str | Path,
    events: Sequence[object],
    execute: bool = False,
    recover_history_parent: bool = False,
    verified_create_times: Mapping[str, str] | None = None,
    verified_identities: Mapping[str, Mapping[str, str]] | None = None,
    provider_mutable_content_ids: Collection[str] | None = None,
) -> dict[str, Any]:
    """Backfill collector events by configured chat without cross-route fallback."""

    kind = lark_inbox_config_kind(project=project, config_path=config_path)
    if kind == "inbox":
        return ingest_lark_event_inbox(
            project=project,
            config_path=config_path,
            events=events,
            execute=execute,
            recover_history_parent=recover_history_parent,
            verified_create_times=verified_create_times,
            verified_identities=verified_identities,
            provider_mutable_content_ids=provider_mutable_content_ids,
        )
    _, routes = _collector_routes(project=project, config_path=config_path)
    by_chat = {str(route["chat_id"]): route for route in routes}
    grouped: dict[str, list[object]] = {}
    invalid_count = 0
    for event in events:
        chat_id = (
            str(event.get("chat_id") or "").strip()
            if isinstance(event, Mapping)
            else ""
        )
        route = by_chat.get(chat_id)
        if route is None:
            invalid_count += 1
            continue
        grouped.setdefault(str(route["event_inbox_config_ref"]), []).append(
            {**event, "route_key": route["route_key"]}
        )
    receipts = [
        ingest_lark_event_inbox(
            project=project,
            config_path=route_config,
            events=values,
            execute=execute,
            recover_history_parent=recover_history_parent,
            verified_create_times=verified_create_times,
            verified_identities=verified_identities,
            provider_mutable_content_ids=provider_mutable_content_ids,
        )
        for route_config, values in grouped.items()
    ]
    verified_times_out: dict[str, str] = {}
    verified_identities_out: dict[str, dict[str, str]] = {}
    unverified_timestamp_refs: list[str] = []
    if recover_history_parent:
        for receipt in receipts:
            verified_times_out.update(receipt.get("verified_create_times") or {})
            for mid, fields in (receipt.get("verified_identities") or {}).items():
                verified_identities_out.setdefault(mid, {}).update(fields)
            for ref in receipt.get("unverified_timestamp_refs") or []:
                if isinstance(ref, str) and ref not in unverified_timestamp_refs:
                    unverified_timestamp_refs.append(ref)
    return {
        "ok": True,
        "schema_version": "lark_event_inbox_ingest_v1",
        "execute": execute,
        "requested_count": len(events),
        "accepted_count": sum(
            int(receipt.get("accepted_count") or 0) for receipt in receipts
        ),
        "invalid_count": invalid_count
        + sum(int(receipt.get("invalid_count") or 0) for receipt in receipts),
        "duplicate_count": sum(
            int(receipt.get("duplicate_count") or 0) for receipt in receipts
        ),
        "write_performed": any(
            receipt.get("write_performed") is True for receipt in receipts
        ),
        **(
            {
                "verified_create_times": verified_times_out,
                "verified_identities": verified_identities_out,
                **(
                    {"unverified_timestamp_refs": unverified_timestamp_refs}
                    if unverified_timestamp_refs
                    else {}
                ),
            }
            if recover_history_parent
            else {}
        ),
        "route_count": len(grouped),
        "local_private_content_returned": False,
        "external_reads_performed": False,
        "external_writes_performed": False,
        "chat_ids_returned": False,
        "profiles_returned": False,
    }
