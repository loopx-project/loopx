"""Codex app-server readback. Inspect provider state without starting or resuming work."""
from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
import time
from typing import Protocol, cast

from .errors import CodexChatAgentError

JsonDict = dict[str, object]
JsonMap = Mapping[str, object]


class Reader(Protocol):
    response_timeout_sec: float | None

    def _control_items(self, method: str, params: JsonDict, deadline: float | None) -> Iterator[JsonDict]: ...
    def _background_terminals(self, deadline: float | None) -> list[JsonDict]: ...
    def _request(self, method: str, params: JsonDict, *, deadline: float | None = None) -> JsonDict: ...


_READ_ONLY_ITEM_TYPES = frozenset({"reasoning", "webSearch", "imageView", "contextCompaction"})
CODEX_TERMINAL_STATUSES = frozenset({"completed", "failed", "interrupted"})
_TERMINAL_EFFECT_STATUSES = frozenset({"completed", "failed", "declined"})
_WORK_EFFECT_TYPES = frozenset({"commandExecution", "fileChange", "mcpToolCall"})
_INTERRUPTED_EFFECT_TYPES = _WORK_EFFECT_TYPES | {"dynamicToolCall"}
_AGENT_PHASES_COMPLETED = frozenset({"commentary", "final_answer"})
_AGENT_PHASES_INTERRUPTED = frozenset({"commentary"})


def ordinary_usage_allowed(native: Reader) -> bool | None:
    """Ask the authenticated provider directly. Never turn a percentage into a grant."""
    answer = native._request("account/rateLimits/read", {}, deadline=time.monotonic() + 5)
    allowed = answer.get("ordinaryUsageAllowed")
    return allowed if type(allowed) is bool else None


def require_task_allowance(native: Reader) -> None:
    """An explicit refusal blocks input. Some providers have no subscription meter."""
    try:
        allowed = ordinary_usage_allowed(native)
    except (CodexChatAgentError, OSError, ValueError):
        return
    if allowed is False:
        raise CodexChatAgentError("Codex usage limit reached.", error_code="usage_limit_exceeded", gate=None)


def quota_recovered(native: Reader) -> bool:
    """Only an affirmative meter read clears a subscription refusal."""
    account = native._request("account/read", {"refreshToken": False}).get("account")
    if not isinstance(account, Mapping):
        return False
    if account.get("type") == "apiKey":
        return True  # Unmetered here. The caller still observes the Quota clock.
    return account.get("type") == "chatgpt" and ordinary_usage_allowed(native) is True


def turn_inventory(session: Reader, deadline: float) -> list[JsonDict]:
    return list(session._control_items("thread/turns/list", {"sortDirection": "desc", "itemsView": "summary"}, deadline))


def turn_items(session: Reader, turn_id: str, deadline: float) -> list[JsonDict]:
    return list(session._control_items("thread/items/list", {"turnId": turn_id}, deadline))


def _inventory_items_unchanged(session: Reader, deadline: float,
                               inventory: list[JsonDict], turn_id: str, items: list[JsonDict]) -> bool:
    return turn_inventory(session, deadline) == inventory and turn_items(session, turn_id, deadline) == items


def read_terminal_inventory(session: Reader, deadline: float, *, turn_id: str | None = None,
                             required_status: str | None = None, known_turn_ids: set[str] | None = None,
                             check_background: bool = False) -> tuple[list[JsonDict], JsonDict | None, list[str]] | None:
    inventory = turn_inventory(session, deadline)
    if not inventory:
        return None
    ids, seen_ids, target = list[str](), set[str](), cast(JsonDict | None, None)
    for row in inventory:
        row_id, status = row.get("id"), row.get("status")
        if not isinstance(row_id, str) or not row_id or row_id in seen_ids or status not in CODEX_TERMINAL_STATUSES:
            return None
        seen_ids.add(row_id)
        ids.append(row_id)
        if turn_id is not None and row_id == turn_id:
            target = row
    if turn_id is not None:
        if target is None or (required_status is not None and target.get("status") != required_status):
            return None
        later = ids[: ids.index(turn_id)]
        if known_turn_ids is not None and any(ref not in known_turn_ids for ref in later):
            return None
    else:
        later = []
    return None if check_background and session._background_terminals(deadline) else (inventory, target, later)


def classify_turn_items(items: Sequence[object], *, turn_id: str, allowed: set[str], routing: bool) -> str:
    """Classify turn items as 'valid', 'empty', 'malformed', or 'contradicted'."""
    if not items:
        return "empty"
    ids, users = set[str](), 0
    for entry in items:
        item = entry.get("item") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or entry.get("turnId") != turn_id or not isinstance(item, dict)
                or not isinstance(item_id := item.get("id"), str) or not item_id or item_id in ids
                or not isinstance(item_type := item.get("type"), str) or not item_type):
            return "malformed"
        ids.add(item_id)
        if item_type not in allowed:
            return "contradicted"
        users += item_type == "userMessage"
    return "empty" if users == 0 else "contradicted" if users != 1 or (not routing and len(items) != 1) else "valid"


def _settled_work_effect(item: JsonMap) -> bool:
    """A recorded process exit can settle a command without making it succeed."""
    if item.get("status") == "completed":
        return True
    code, started, ended = item.get("exitCode"), item.get("startedAtMs"), item.get("completedAtMs")
    return (item.get("type") == "commandExecution" and item.get("status") == "failed"
            and type(code) is int and 0 < code < 128 and code not in {124, 125}
            and type(started) is int and type(ended) is int and 0 < started <= ended
            and isinstance(item.get("aggregatedOutput"), str))


def _validate_turn_items(rows: list[JsonDict], *, turn_id: str, allowed_agent_phases: frozenset[str],
                         effect_types: frozenset[str], require_settled_effects: bool,
                         require_final_answer: bool, require_effects: bool = False) -> list[str] | None:
    seen, finals, users, effects = set[str](), list[str](), 0, 0
    for row in rows:
        item = row.get("item") if isinstance(row, dict) else None
        if (not isinstance(row, dict) or row.get("turnId") != turn_id or not isinstance(item, dict)
                or not isinstance(item_id := item.get("id"), str) or not item_id or item_id in seen):
            return None
        seen.add(item_id)
        kind = item.get("type")
        if kind == "userMessage":
            users += 1
        elif kind == "agentMessage":
            if (phase := item.get("phase")) not in allowed_agent_phases:
                return None
            if require_final_answer and phase == "final_answer":
                if not isinstance(text := item.get("text"), str):
                    return None
                finals.append(text)
        elif isinstance(kind, str) and kind in effect_types:
            settled = _settled_work_effect(item) if require_settled_effects else item.get("status") in _TERMINAL_EFFECT_STATUSES
            if not settled:
                return None
            effects += 1
        elif kind not in _READ_ONLY_ITEM_TYPES:
            return None
    return finals if users == 1 and (not require_final_answer or len(finals) == 1) and (not require_effects or effects) else None


def completed_turn(session: Reader, turn_id: str, *, known_turn_ids: set[str],
                   settled: bool) -> tuple[str, list[object]] | None:
    """Return the final text and the original digest inputs for work or review."""
    deadline = time.monotonic() + min(session.response_timeout_sec or 5.0, 5.0)
    checked = read_terminal_inventory(session, deadline, turn_id=turn_id, required_status="completed",
                                      known_turn_ids=known_turn_ids, check_background=settled)
    if checked is None:
        return None
    inventory, target, later = checked
    items = turn_items(session, turn_id, deadline)
    finals = _validate_turn_items(items, turn_id=turn_id, allowed_agent_phases=_AGENT_PHASES_COMPLETED,
                                  effect_types=_WORK_EFFECT_TYPES, require_settled_effects=settled, require_final_answer=True)
    if not finals or not _inventory_items_unchanged(session, deadline, inventory, turn_id, items):
        return None
    if not settled:
        return finals[0], [target, items]
    if session._background_terminals(deadline):
        return None
    later_items = {}
    for key in later:
        rows = turn_items(session, key, deadline)
        if _validate_turn_items(rows, turn_id=key, allowed_agent_phases=_AGENT_PHASES_COMPLETED,
                                effect_types=_WORK_EFFECT_TYPES, require_settled_effects=True, require_final_answer=False) is None:
            return None
        later_items[key] = rows
    if (any(turn_items(session, key, deadline) != rows for key, rows in later_items.items())
            or turn_inventory(session, deadline) != inventory or session._background_terminals(deadline)):
        return None
    return finals[0], [inventory, items, later_items]


def interrupted_turn(session: Reader, turn_id: str) -> list[object] | None:
    """Read interrupted effects without granting permission to repeat them."""
    deadline = time.monotonic() + (session.response_timeout_sec or 30.0)
    checked = read_terminal_inventory(session, deadline, turn_id=turn_id, required_status="interrupted")
    if checked is None:
        return None
    inventory, target, _ = checked
    items = turn_items(session, turn_id, deadline)
    if _validate_turn_items(items, turn_id=turn_id, allowed_agent_phases=_AGENT_PHASES_INTERRUPTED,
                            effect_types=_INTERRUPTED_EFFECT_TYPES, require_settled_effects=False,
                            require_final_answer=False, require_effects=True) is None:
        return None
    return [target, items] if _inventory_items_unchanged(session, deadline, inventory, turn_id, items) else None


def confirmed_context_overflow(native: Reader, turn_ids: list[str]) -> bool:
    """Verify a stable, input-only tail. One inventory pair covers all requested turns."""
    deadline = time.monotonic() + (native.response_timeout_sec or 30.0)
    # Background terminals are process-local. The live adapter checks them under the handoff lock.
    checked = read_terminal_inventory(native, deadline)
    if not turn_ids or not checked or [r["id"] for r in checked[0][:len(turn_ids)]] != turn_ids:
        return False
    items = {}
    for key, row in zip(turn_ids, checked[0]):
        error = row.get("error")
        if (row.get("status") != "failed" or not isinstance(error, dict)
                or error.get("codexErrorInfo") != "contextWindowExceeded"):
            return False
        rows = turn_items(native, key, deadline)
        if classify_turn_items(rows, turn_id=key, allowed={"userMessage"}, routing=False) != "valid":
            return False
        items[key] = rows
    return (all(turn_items(native, key, deadline) == rows for key, rows in items.items())
            and read_terminal_inventory(native, deadline) == checked)
