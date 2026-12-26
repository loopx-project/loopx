from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

OPERATOR_INBOX_URGENCY_SCHEMA_VERSION = "operator_inbox_urgency_v0"
CAPTURE_SCOPES = {"addressed_only", "configured_chat_all"}
QUESTION_SIGNAL_PATTERN = re.compile(
    r"[?？]|(?:请问|怎么|怎样|为何|为什么|是不是|是否|能否|可以吗|行吗|结论呢|回复吗)"
)


@dataclass(frozen=True)
class OperatorInboxSourceContract:
    """Map validated provider observations to the shared urgency vocabulary."""

    reply_flag_field: str
    operator_display_name_field: str
    attachment_count_field: str
    addressed_flag_field: str | None = None


def _parse_event_time(value: object) -> datetime | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        number = int(raw)
        if number > 10_000_000_000:
            number //= 1000
        try:
            return datetime.fromtimestamp(number, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def operator_inbox_attention_kind(
    event: Mapping[str, Any],
    *,
    operator_display_name: str,
    capture_scope: str,
) -> str | None:
    if (
        event.get("reply_context_verified") is True
        and event.get("reply_to_operator") is True
    ):
        return "reply_to_operator"
    typed_addressing = "addressed_to_operator" in event
    addressed_to_operator = event.get("addressed_to_operator") is True
    content = str(event.get("content") or "")
    folded = content.casefold()
    operator_name = " ".join(operator_display_name.split()).casefold()
    explicit_mention = bool(
        operator_name and "@" in content and operator_name in folded
    )
    loopx_mention = "@" in content and "loopx" in folded
    if typed_addressing:
        # A configured-chat source must prove addressing at its provider
        # normalization boundary.  Missing/false evidence stays material-only;
        # the control plane must not guess from unrelated @mentions or prose.
        if capture_scope != "addressed_only" and not addressed_to_operator:
            return None
    elif (
        capture_scope != "addressed_only" and not explicit_mention and not loopx_mention
    ):
        return None
    if QUESTION_SIGNAL_PATTERN.search(content):
        return "direct_question"
    if addressed_to_operator or explicit_mention or loopx_mention:
        return "direct_mention"
    return None


def project_operator_inbox_urgency(
    *,
    config: Mapping[str, Any],
    pending: Iterable[Mapping[str, Any]],
    source_contract: OperatorInboxSourceContract,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Reduce validated observations without retaining message bodies or reading provider files."""

    material = config["material_review"]
    reply = config["reply"]
    capture_scope = config["capture_scope"]
    result: dict[str, Any] = {
        "schema_version": OPERATOR_INBOX_URGENCY_SCHEMA_VERSION,
        "enabled": config["enabled"],
        "pending_count": 0,
        "direct_question_count": 0,
        "direct_mention_count": 0,
        "reply_to_operator_count": 0,
        "attention_required_count": 0,
        "reply_due": False,
        "material_review_count": 0,
        "material_attachment_count": 0,
        "material_review_due": False,
        "material_review_drain_limit": material["drain_limit"],
        "local_private_content_returned": False,
    }
    if not config["enabled"]:
        return result

    oldest: datetime | None = None
    for event in pending:
        result["pending_count"] += 1
        parsed = _parse_event_time(event.get("create_time"))
        if parsed is not None and (oldest is None or parsed < oldest):
            oldest = parsed
        normalized = {
            "content": event.get("content"),
            "reply_context_verified": event.get("reply_context_verified"),
            "reply_to_operator": event.get(source_contract.reply_flag_field),
        }
        if source_contract.addressed_flag_field is not None:
            normalized["addressed_to_operator"] = event.get(source_contract.addressed_flag_field)
        kind = operator_inbox_attention_kind(
            normalized,
            operator_display_name=reply[source_contract.operator_display_name_field],
            capture_scope=capture_scope,
        )
        if kind is None:
            result["material_review_count"] += 1
            result["material_attachment_count"] += event[source_contract.attachment_count_field]
        else:
            result[kind + "_count"] += 1
            result["attention_required_count"] += 1

    current = (now or datetime.now(UTC)).astimezone(UTC)
    result.update(
        thread_complete=capture_scope == "configured_chat_all",
        oldest_pending_at=oldest.isoformat() if oldest else None,
        oldest_pending_age_seconds=max(0, int((current - oldest).total_seconds())) if oldest else None,
        reply_due=reply["enabled"] and result["attention_required_count"] > 0,
        material_review_due=material["enabled"] and result["material_review_count"] > 0,
    )
    return result
