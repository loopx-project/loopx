"""Recent visible context for a replacement native conversation."""
from collections.abc import Mapping, Sequence

MAX_MESSAGES = 24
MAX_ITEM_CHARS = 4_000
MAX_TOTAL_CHARS = 48_000


def rollover_history(messages: Sequence[Mapping[str, object]]) -> list[dict[str, str]]:
    """Keep recent messages in source order. The complete transcript stays with Chat."""
    kept: list[dict[str, str]] = []
    used = 0
    for item in reversed(messages[-MAX_MESSAGES:]):
        content = str(item.get("content") or "")
        if len(content) > MAX_ITEM_CHARS:
            content = content[: MAX_ITEM_CHARS - 3].rstrip() + "..."
        if used + len(content) > MAX_TOTAL_CHARS:
            break
        kept.append({"role": str(item.get("role") or "user"), "content": content})
        used += len(content)
    kept.reverse()
    return kept
