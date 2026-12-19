"""Deterministic Goal Channel delivery adapter for scheduled blocker digests.

Reuses GoalChannelMessageDeliverySession and periodic_report_lark_sink_adapter
for project-Bot identity verification, exact history dedupe, and readback
verification without invoking any LLM turn or emitting auto-mentions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import inspect
import json
from pathlib import Path
from typing import Any

from ...capabilities.periodic_report.adapters import ARTIFACT_SCHEMA, PeriodicReportAdapterRegistry
from ...control_plane.digest_envelope import ENVELOPED_SHA256_PATTERN, sha256_envelope
from ...presentation.public_safety import redact_public_text
from .cli_transport import CommandRunner, default_subprocess_runner
from .goal_channel_contracts import (
    binding_for_goal,
    default_goal_channel_binding_path,
    read_goal_channel_binding,
)
from .goal_channel_delivery_contract import goal_channel_delivery_route
from .goal_channel_message_delivery import GoalChannelMessageDeliverySession
from .goal_channel_targets import (
    default_goal_channel_target_path,
    goal_channel_target_for_name,
    read_goal_channel_targets,
)
from .presentation.periodic_report import periodic_report_lark_sink_adapter

BLOCKER_DIGEST_DELIVERY_SINK_ID = "lark_blocker_digest_goal_channel"
_DIGEST_FOOTER_EN = "LoopX scheduled blocker digest · zero-LLM deterministic summary"
_DIGEST_FOOTER_ZH = "LoopX 周期卡点汇总 · 确定性零 LLM 投递"


def _resolve_bound_goal_channel(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
) -> dict[str, Any]:
    payload = read_goal_channel_binding(
        default_goal_channel_binding_path(registry_path)
    )
    raw = binding_for_goal(payload, goal_id)
    if raw is None:
        raise ValueError("blocker digest delivery requires a configured Goal Channel binding")
    target = None
    target_ref = str(raw.get("target_ref") or "").strip()
    if target_ref:
        target = goal_channel_target_for_name(
            read_goal_channel_targets(default_goal_channel_target_path(runtime_root)),
            target_ref,
        )
        if target is None:
            raise ValueError("blocker digest Goal Channel target is missing")
    resolved = binding_for_goal(payload, goal_id, provider_target=target)
    if resolved is None:
        raise ValueError("blocker digest Goal Channel binding is incomplete")
    return resolved


def _blocker_digest_idempotency_key(
    *,
    goal_id: str,
    window_id: str,
    digest_sha256: str,
    content: str,
) -> str:
    material = "\0".join(
        ("periodic_report_blocker_digest_delivery_v1", goal_id, window_id, digest_sha256, content)
    )
    return "blocker-digest-v1:" + hashlib.sha256(material.encode("utf-8")).hexdigest()


def blocker_digest_target_identity_digest(route: Mapping[str, Any]) -> str:
    """Compute a public-safe sha256 envelope pinning verified channel and project-Bot identity."""
    payload = {
        "schema_version": "lark_blocker_digest_target_v1",
        "provider": "lark",
        "goal_id": str(route["goal_id"]),
        "chat_id": str(route["chat_id"]),
        "sender_identity": str(route["sender_identity"]),
        "sender_profile": str(route["sender_profile"]),
        "bot_app_id": str(route["bot_app_id"]),
        "bot_display_name": str(route["bot_display_name"]),
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return sha256_envelope(encoded)


def _callable_accepts_positional_arg(fn: Callable[..., Any]) -> bool:
    try:
        params = list(inspect.signature(fn).parameters.values())
    except (TypeError, ValueError):
        return False
    return any(
        p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
            inspect.Parameter.VAR_POSITIONAL,
        )
        for p in params
    )


def deliver_blocker_digest_to_goal_channel(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    window_id: str,
    digest: Mapping[str, object],
    history_start_at: str | None = None,
    expected_target_digest: str | None = None,
    finalize_digest: Callable[[str], Mapping[str, object]] | None = None,
    before_send: Callable[..., None] | None = None,
    execute: bool = True,
    runner: CommandRunner = default_subprocess_runner,
    sink_id: str = BLOCKER_DIGEST_DELIVERY_SINK_ID,
) -> dict[str, Any]:
    """Deliver one deterministic blocker digest card to the Goal's bound Lark channel."""
    if digest.get("should_deliver") is not True:
        return {
            "status": "skipped",
            "message_id": None,
            "readback_verified": False,
            "goal_channel_verified": False,
            "sender_identity_verified": False,
            "external_writes_performed": 0,
        }
    initial_content = str(digest.get("markdown") or "").strip()
    if finalize_digest is None and not initial_content:
        raise ValueError("blocker digest markdown content is required")
    initial_digest_sha256 = str(digest.get("digest_sha256") or "").strip()
    if not ENVELOPED_SHA256_PATTERN.fullmatch(initial_digest_sha256):
        raise ValueError("blocker digest digest_sha256 must be a valid sha256 envelope")
    if expected_target_digest is not None and (
        not isinstance(expected_target_digest, str)
        or not ENVELOPED_SHA256_PATTERN.fullmatch(expected_target_digest)
    ):
        raise ValueError(
            "blocker digest expected_target_digest must be a valid sha256 envelope"
        )

    resolved_history_start = str(
        history_start_at or digest.get("generated_at") or ""
    ).strip()
    if not resolved_history_start:
        raise ValueError("blocker digest history_start_at or generated_at is required")

    binding = _resolve_bound_goal_channel(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
    )
    verified_target_digest: dict[str, str | None] = {"value": None}
    preverified_route: dict[str, Any] = {}

    def _session_before_send() -> None:
        target_digest = verified_target_digest["value"]
        if (
            not isinstance(target_digest, str)
            or not ENVELOPED_SHA256_PATTERN.fullmatch(target_digest)
        ):
            raise RuntimeError(
                "blocker digest Goal Channel target identity was not verified before send"
            )
        if (
            expected_target_digest is not None
            and target_digest != expected_target_digest
        ):
            raise RuntimeError(
                "blocker digest Goal Channel target or project-Bot identity changed before send"
            )
        if before_send is None:
            return
        if _callable_accepts_positional_arg(before_send):
            before_send(target_digest)
        else:
            before_send()

    session = GoalChannelMessageDeliverySession(
        goal_id=goal_id,
        binding=binding,
        binding_lock_path=default_goal_channel_binding_path(registry_path),
        target_lock_path=default_goal_channel_target_path(runtime_root),
        history_start_at=resolved_history_start,
        resolve_current_binding=lambda: _resolve_bound_goal_channel(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
        ),
        runner=runner,
        before_send=_session_before_send,
    )

    def _verify_goal_channel(route: Mapping[str, Any]) -> bool:
        if preverified_route and dict(route) == preverified_route:
            return True
        if session.verify(route) is not True:
            return False
        target_digest = blocker_digest_target_identity_digest(route)
        if (
            expected_target_digest is not None
            and target_digest != expected_target_digest
        ):
            raise RuntimeError(
                "blocker digest Goal Channel target or project-Bot identity changed from frozen intent"
            )
        verified_target_digest["value"] = target_digest
        return True

    active_digest: Mapping[str, object] = digest
    if finalize_digest is not None:
        route = goal_channel_delivery_route(goal_id, session.resolve)
        if _verify_goal_channel(route) is not True:
            raise RuntimeError(
                "blocker digest Goal Channel delivery could not verify project-Bot send and readback"
            )
        preverified_route.update(route)
        verified_digest = verified_target_digest["value"]
        if (
            not isinstance(verified_digest, str)
            or not ENVELOPED_SHA256_PATTERN.fullmatch(verified_digest)
        ):
            raise RuntimeError(
                "blocker digest Goal Channel target identity was not verified before send"
            )
        active_digest = finalize_digest(verified_digest)
        if active_digest.get("should_deliver") is not True:
            return {
                "status": "skipped",
                "message_id": None,
                "readback_verified": False,
                "goal_channel_verified": False,
                "sender_identity_verified": False,
                "external_writes_performed": 0,
            }

    content = str(active_digest.get("markdown") or "").strip()
    if not content:
        raise ValueError("blocker digest markdown content is required")
    digest_sha256 = str(active_digest.get("digest_sha256") or "").strip()
    if not ENVELOPED_SHA256_PATTERN.fullmatch(digest_sha256):
        raise ValueError("blocker digest digest_sha256 must be a valid sha256 envelope")

    locale = str(active_digest.get("locale") or "en").strip().lower()
    anti_fatigue = active_digest.get("anti_fatigue")
    collapsed = (
        isinstance(anti_fatigue, Mapping) and anti_fatigue.get("collapsed") is True
    )
    if locale == "zh":
        raw_title = (
            f"周期卡点汇总（无变化折叠）· {goal_id}"
            if collapsed
            else f"周期卡点汇总 · {goal_id}"
        )
        footer = _DIGEST_FOOTER_ZH
    else:
        raw_title = (
            f"Scheduled Blocker Digest (Folded) · {goal_id}"
            if collapsed
            else f"Scheduled Blocker Digest · {goal_id}"
        )
        footer = _DIGEST_FOOTER_EN
    title = redact_public_text(raw_title, limit=72)

    registry = PeriodicReportAdapterRegistry()
    registry.register_sink(
        periodic_report_lark_sink_adapter(
            send=session.send,
            readback=session.readback,
            resolve_goal_channel=session.resolve,
            verify_goal_channel=_verify_goal_channel,
            sink_id=sink_id,
        )
    )
    idempotency_key = _blocker_digest_idempotency_key(
        goal_id=goal_id,
        window_id=window_id,
        digest_sha256=digest_sha256,
        content=content,
    )
    content_digest = sha256_envelope(content.encode("utf-8"))
    artifact_id = f"blocker_digest_{window_id.removeprefix('cadence_')[:24]}"
    result = registry.deliver(
        sink_id,
        {
            "schema_version": ARTIFACT_SCHEMA,
            "artifact_id": artifact_id,
            "renderer_id": "blocker_digest_markdown_v0",
            "renderer_kind": "markdown",
            "artifact_ref": f"blocker-digest://{goal_id}/{window_id}",
            "content": content,
            "content_digest": content_digest,
            "document_digest": digest_sha256,
            "boundary": {
                "schedule_policy_applied": False,
                "business_evidence_judged": False,
                "external_writes_performed": False,
            },
        },
        {
            "execute": bool(execute),
            "goal_id": goal_id,
            "idempotency_key": idempotency_key,
            "title": title,
            "footer": footer,
        },
    )
    message_id = str(result.get("message_id") or result.get("receipt_ref") or "").strip()
    target_digest = verified_target_digest["value"]
    if execute and not (
        result.get("status") == "sent"
        and result.get("readback_verified") is True
        and result.get("goal_channel_verified") is True
        and result.get("sender_identity_verified") is True
        and isinstance(target_digest, str)
        and ENVELOPED_SHA256_PATTERN.fullmatch(target_digest)
        and bool(message_id)
    ):
        raise RuntimeError(
            "blocker digest Goal Channel delivery could not verify project-Bot send and readback"
        )
    return {
        **dict(result),
        "message_id": message_id or None,
        "target_digest": target_digest,
    }
