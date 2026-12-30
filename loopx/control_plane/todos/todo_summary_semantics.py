"""Collect normalized Todo item facts and attach one summary read to its source rows."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_projection_result
from ..scheduler import monitor_todo
from .contract import normalize_todo_claimed_by
from .todo_item_semantics import (
    TodoMapping,
    TodoObject,
    positive_int,
    todo_item_allows_normalized_agent,
    todo_item_is_actionable_open,
    todo_item_is_watch_only_monitor,
    todo_item_next_due_at,
    todo_item_expires_at,
    todo_item_task_class,
    todo_projection_sort_key,
)


def todo_summary_claim_scope_agent_id(summary: TodoMapping | None) -> str | None:
    if not isinstance(summary, Mapping):
        return None
    claim_scope = summary.get("claim_scope")
    if not isinstance(claim_scope, Mapping):
        return None
    return normalize_todo_claimed_by(claim_scope.get("agent_id"))


def todo_summary_monitor_writeback_contract(
    summary: TodoMapping | None,
) -> TodoObject | None:
    if not isinstance(summary, Mapping):
        return None
    contract = summary.get("monitor_writeback")
    if not isinstance(contract, Mapping):
        return None
    if contract.get("supported") is not False:
        return None
    compact: TodoObject = {"supported": False}
    source = str(contract.get("source") or "").strip()
    if source:
        compact["source"] = source
    return compact


def todo_summary_monitor_writeback_supported(summary: TodoMapping | None) -> bool:
    contract = todo_summary_monitor_writeback_contract(summary)
    if not contract:
        return True
    return contract.get("supported") is not False


def todo_summary_open_count(summary: TodoMapping | None) -> int:
    if not isinstance(summary, Mapping):
        return 0
    return positive_int(summary.get("open_count") or 0)


@dataclass(frozen=True)
class TodoSummaryRead:
    counts: dict[str, int]
    monitors: list[TodoObject]
    poll_candidates: list[TodoObject]
    due: list[TodoObject]
    watch_due: list[TodoObject]
    ordinary_due: list[TodoObject]
    gaps: list[TodoObject]
    first_executable: TodoObject | None
    future_only: bool
    scoped_watch: bool


# One immutable projection per context. Retain no rows, text or agent identifiers.
_last_read: ContextVar[tuple[bytes, float, float | None, str] | None] = ContextVar(
    "last_todo_summary_read", default=None
)


def _project(facts: TodoObject) -> TodoObject:
    key = hashlib.sha256(
        json.dumps(facts, allow_nan=False, separators=(",", ":")).encode()
    ).digest()
    now = monitor_todo.now_utc().timestamp()
    prior = _last_read.get()
    if prior is not None:
        digest, observed, deadline, payload = prior
        if key == digest and observed <= now and (deadline is None or now < deadline):
            cached: TodoObject = json.loads(payload)
            return cached
    result: TodoObject = effect_runtime_projection_result(
        "todo.summary.read", {**facts, "now": now}
    )
    next_change = result["next_change"]
    if next_change is not None and (isinstance(next_change, bool) or not isinstance(next_change, (int, float))):
        raise ValueError("invalid Todo summary deadline")
    _last_read.set((key, now, next_change, json.dumps(result)))
    return result


def read_todo_summary(summary: TodoMapping | None) -> TodoSummaryRead:
    source = summary if isinstance(summary, Mapping) else {}
    agent = todo_summary_claim_scope_agent_id(source)
    originals: list[TodoObject] = []
    rows: list[TodoObject] = []
    identities: dict[str, int] = {}
    indices: dict[int, int] = {}
    lanes: dict[str, list[int]] = {}
    for key in (
        "monitor_due_items",
        "current_agent_claimed_monitor_items",
        "monitor_open_items",
        "claimed_monitor_open_items",
        "first_open_items",
        "monitor_schedule_gap_items",
        "watch_only_monitor_due_items",
        "non_watch_only_monitor_due_items",
        "current_agent_claimed_advancement_items",
        "unclaimed_priority_open_items",
        "first_executable_items",
        "executable_backlog_items",
        "items",
    ):
        values = source.get(key)
        if not isinstance(values, list) or (
            key == "items" and source.get("work_counts") is not None
        ):
            continue
        lane = lanes[key] = []
        for item in values:
            if not isinstance(item, dict):
                continue
            if id(item) not in indices:
                indices[id(item)] = len(rows)
                originals.append(item)
                due = todo_item_next_due_at(item)
                expiry = todo_item_expires_at(item)
                text = str(item.get("text") or "").strip()
                # Intern legacy identities locally. No Todo content or durable ids cross the transport.
                legacy = str(
                    item.get("todo_id") or (str(item.get("index")) + ":" + text)
                )
                rows.append(
                    {
                        "identity": str(identities.setdefault(legacy, len(identities)))
                        if text and item.get("done") is not True
                        else None,
                        "task_class": todo_item_task_class(item),
                        "actionable": todo_item_is_actionable_open(item),
                        "allowed": todo_item_allows_normalized_agent(
                            item, normalized_agent_id=agent
                        ),
                        "watch_only": todo_item_is_watch_only_monitor(item),
                        "due_at": due.timestamp() if due else None,
                        "expires_at": expiry.timestamp() if expiry else None,
                        "sort": todo_projection_sort_key(item),
                    }
                )
            lane.append(indices[id(item)])
    try:
        result = _project(
            {
                "agent_id": agent,
                "source_open_count": source.get("open_count"),
                "work_counts": source.get("work_counts"),
                "due_count": source.get("monitor_due_count"),
                "gap_count": source.get("monitor_schedule_gap_count"),
                "claimed_advancement": positive_int(
                    source.get("current_agent_claimed_advancement_count")
                )
                > 0,
                "writeback": todo_summary_monitor_writeback_supported(source),
                "rows": rows,
                "lanes": lanes,
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc

    def attach(key: str) -> list[TodoObject]:
        selected = result[key]
        if not isinstance(selected, list) or any(
            type(i) is not int or not 0 <= i < len(originals) for i in selected
        ):
            raise ValueError("invalid Todo summary selection")
        return [originals[i] for i in selected]

    first = attach("first")
    counts, future_only, scoped_watch = result["counts"], result["future_only"], result["scoped_watch"]
    if not isinstance(counts, dict) or not isinstance(future_only, bool) or not isinstance(scoped_watch, bool):
        raise ValueError("invalid Todo summary flags or counts")
    return TodoSummaryRead(
        counts=counts,
        monitors=attach("monitors"),
        poll_candidates=attach("poll_candidates"),
        due=attach("due"),
        watch_due=attach("watch_due"),
        ordinary_due=attach("ordinary_due"),
        gaps=attach("gaps"),
        first_executable=first[0] if first else None,
        future_only=future_only,
        scoped_watch=scoped_watch,
    )
