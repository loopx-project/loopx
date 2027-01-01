"""Urgency ranking and bounded pending selection for Lark event inbox draining."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any


def is_context_only_event(event: Mapping[str, Any]) -> bool:
    """Return True when an event was degraded to ambient context-only."""
    return (
        event.get("historical_context_only") is True
        or event.get("worker_co_addressed") is True
        or event.get("bot_loop_guarded") is True
    )


def event_drain_urgency(event: Mapping[str, Any]) -> int:
    """Rank pending events so explicit bot mentions never starve behind ambient backlog.

    Returns 2 for explicit bot mentions, 1 for verified direct replies to the bot
    that do not solely mention another member, and 0 for ambient group messages.
    """
    if is_context_only_event(event):
        return 0
    target_mentions = event.get("target_mention_count")
    if (
        isinstance(target_mentions, int)
        and not isinstance(target_mentions, bool)
        and target_mentions > 0
    ):
        return 2
    provider_mentions = event.get("provider_mention_count")
    other_only_mention = (
        isinstance(provider_mentions, int)
        and not isinstance(provider_mentions, bool)
        and provider_mentions > 0
        and (
            not isinstance(target_mentions, int)
            or isinstance(target_mentions, bool)
            or target_mentions == 0
        )
    )
    if other_only_mention:
        return 0
    if event.get("addressed_to_bot") is True:
        source = str(event.get("addressing_source") or "")
        return 2 if source in {"provider_mention", "legacy_text", "bot_mention", "text_mention"} else 1
    if event.get("reply_context_verified") is True and event.get("reply_to_bot") is True:
        return 1
    return 0


def select_bounded_pending_events(
    pending: Sequence[tuple[str, str, Path]],
    *,
    files: Any,
    reads: dict[str, dict[str, Any]],
    bound: int,
    material_only: bool,
    material_review_enabled: bool,
    event_loader: Callable[[Path], dict[str, Any] | None],
    is_attention_event: Callable[[Mapping[str, Any]], bool],
) -> list[dict[str, Any]]:
    """Select up to ``bound`` pending events, prioritizing urgent bot-directed items in O(1)."""
    bounded: list[dict[str, Any]] = []
    urgent_events: list[tuple[int, str, str, dict[str, Any]]] = []
    urgent_ids: set[str] = set()
    if not material_only and bound > 0:
        # CaptureFiles caches ambient_attachments only when addressed_to_bot and
        # reply_to_bot are both False, so scanning only None-cached entries keeps
        # large ambient/alert inboxes O(1) while surfacing explicit bot mentions.
        for created, mid, path in pending:
            entry = files.entries.get(mid)
            if entry is not None and entry.ambient_attachments is not None:
                continue
            event = reads.pop(mid, None)
            if event is None or not files.unchanged(path):
                event = event_loader(path)
            if event is None or event["message_id"] != mid:
                continue
            urgency = event_drain_urgency(event)
            if urgency > 0:
                urgent_events.append((-urgency, created, mid, event))
                urgent_ids.add(mid)
            else:
                reads[mid] = event
        urgent_events.sort(key=lambda row: (row[0], row[1], row[2]))
        bounded.extend(row[3] for row in urgent_events[:bound])
    for _, mid, path in pending:
        if len(bounded) >= bound:
            break
        if mid in urgent_ids:
            continue
        if material_only and not material_review_enabled:
            break
        event = reads.pop(mid, None)
        if event is None or not files.unchanged(path):
            event = event_loader(path)
        if event is None or event["message_id"] != mid:
            continue
        if material_only and is_attention_event(event):
            continue
        bounded.append(event)
        if len(bounded) == bound:
            break
    return bounded
