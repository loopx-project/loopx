"""Thin adapter delegating Todo summary semantics to TypeScript."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import cast

from .. import effect_runtime as _ts_todo_summary_runtime
from ..effect_runtime import EffectRuntimeRejected
from .contract import (
    TODO_TASK_CLASS_MONITOR,
    normalize_todo_claimed_by,
    normalize_todo_id,
)
from .todo_item_semantics import (
    TodoMapping,
    TodoObject,
    positive_int,
    todo_item_allows_normalized_agent,
    todo_item_is_actionable_open,
    todo_item_is_due_monitor,
    todo_item_is_watch_only_monitor,
    todo_item_missing_monitor_schedule,
    todo_item_task_class,
    todo_projection_sort_key,
)

_MONITOR_SUMMARY_SOURCE_KEYS = (
    "monitor_due_items",
    "current_agent_claimed_monitor_items",
    "monitor_open_items",
    "claimed_monitor_open_items",
    "first_open_items",
)
_ADVANCEMENT_CONFLICT_KEYS = (
    "current_agent_claimed_advancement_items",
    "unclaimed_priority_open_items",
    "first_executable_items",
    "executable_backlog_items",
)
_LEGACY_WORK_COUNT_KEYS = (
    "items",
    "executable_backlog_items",
    "first_executable_items",
    "first_open_items",
    "monitor_open_items",
)


def _eval_summary_policy(action: str, **payload: object) -> dict[str, object]:
    return cast(
        dict[str, object],
        _ts_todo_summary_runtime.effect_runtime_result(
            "todo.summary_semantics.evaluate", {"action": action, **payload}
        ),
    )


def _raw_monitor_writeback(summary: TodoMapping) -> dict[str, object] | None:
    raw = summary.get("monitor_writeback")
    return dict(raw) if isinstance(raw, Mapping) else None


def _collect_list_fields(summary: TodoMapping, keys: tuple[str, ...]) -> list[object]:
    combined: list[object] = []
    for key in keys:
        values = summary.get(key)
        if isinstance(values, list):
            combined.extend(values)
    return combined


def _encode_candidates(
    raw_items: object,
    *,
    agent_id: str | None = None,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
    include_monitor_flags: bool = False,
    include_sort: bool = False,
    predicate: Callable[[TodoObject], bool] | None = None,
) -> tuple[list[TodoObject], list[dict[str, object]]]:
    if not isinstance(raw_items, list):
        return [], []
    originals: list[TodoObject] = []
    encoded: list[dict[str, object]] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        item = cast(TodoObject, raw)
        row: dict[str, object] = {
            "ordinal": len(originals),
            "todo_id": normalize_todo_id(item.get("todo_id")) or "",
            "object_id": id(raw),
            "actionable": todo_item_is_actionable_open(item),
            "task_class": todo_item_task_class(item, task_text_keys=task_text_keys),
            "allows_agent": (
                todo_item_allows_normalized_agent(item, normalized_agent_id=agent_id)
                if agent_id
                else True
            ),
        }
        if include_monitor_flags:
            row["is_due"] = todo_item_is_due_monitor(item, task_text_keys=task_text_keys)
            row["watch_only"] = todo_item_is_watch_only_monitor(item)
            row["missing_schedule"] = todo_item_missing_monitor_schedule(
                item, task_text_keys=task_text_keys
            )
        if predicate is not None:
            row["predicate_match"] = bool(predicate(item))
        if include_sort:
            rank, index_rank = todo_projection_sort_key(item, text_mode=text_mode)
            row["sort_key"] = [rank, index_rank]
        originals.append(item)
        encoded.append(row)
    return originals, encoded


def todo_summary_claim_scope_agent_id(summary: TodoMapping | None) -> str | None:
    claim_scope = summary.get("claim_scope") if isinstance(summary, Mapping) else None
    return (
        normalize_todo_claimed_by(claim_scope.get("agent_id"))
        if isinstance(claim_scope, Mapping)
        else None
    )


def todo_summary_monitor_writeback_contract(summary: TodoMapping | None) -> TodoObject | None:
    if not isinstance(summary, Mapping):
        return None
    raw_contract = _raw_monitor_writeback(summary)
    if raw_contract is None:
        return None
    contract = _eval_summary_policy(
        "monitor_writeback_contract", monitor_writeback=raw_contract
    ).get("contract")
    return cast(TodoObject, contract) if isinstance(contract, dict) else None


def todo_summary_monitor_writeback_supported(summary: TodoMapping | None) -> bool:
    contract = todo_summary_monitor_writeback_contract(summary)
    return not contract or contract.get("supported") is not False


def todo_summary_monitor_items(summary: TodoMapping | None) -> list[TodoObject]:
    if not isinstance(summary, Mapping):
        return []
    originals, encoded = _encode_candidates(
        _collect_list_fields(summary, _MONITOR_SUMMARY_SOURCE_KEYS)
    )
    ordinals = cast(
        list[int], _eval_summary_policy("monitor_items", rows=encoded).get("ordinals", [])
    )
    return [originals[idx] for idx in ordinals]


def _summary_has_monitor_item(summary: TodoMapping | None) -> bool:
    if not isinstance(summary, Mapping):
        return False
    return any(
        isinstance(value, dict)
        and todo_item_is_actionable_open(cast(TodoObject, value))
        and todo_item_task_class(cast(TodoObject, value)) == TODO_TASK_CLASS_MONITOR
        for value in _collect_list_fields(summary, _MONITOR_SUMMARY_SOURCE_KEYS)
    )


def _summary_monitor_items(
    summary: TodoMapping | None,
    *,
    projected_key: str,
    predicate: Callable[[TodoObject], bool] | str,
    task_text_keys: tuple[str, ...],
    text_mode: str,
    sort_items: bool = True,
) -> list[TodoObject]:
    if not isinstance(summary, Mapping):
        return []
    agent_id = todo_summary_claim_scope_agent_id(summary)
    projected_raw = summary.get(projected_key)
    use_projected = isinstance(projected_raw, list)
    predicate_fn = predicate if callable(predicate) else None
    originals, encoded = _encode_candidates(
        projected_raw if use_projected else summary.get("monitor_open_items"),
        agent_id=agent_id,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
        include_monitor_flags=predicate_fn is None,
        include_sort=sort_items,
        predicate=predicate_fn,
    )
    result = _eval_summary_policy(
        "select_monitor_lane",
        monitor_writeback=_raw_monitor_writeback(summary),
        has_agent_scope=bool(agent_id),
        use_projected=use_projected,
        projected_rows=encoded if use_projected else [],
        fallback_open_rows=[] if use_projected else encoded,
        predicate="custom" if predicate_fn is not None else predicate,
        sort_items=sort_items,
    )
    return [originals[idx] for idx in cast(list[int], result.get("ordinals", []))]


def todo_summary_monitor_due_items(
    summary: TodoMapping | None,
    *,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
) -> list[TodoObject]:
    return _summary_monitor_items(
        summary,
        projected_key="monitor_due_items",
        predicate="due",
        task_text_keys=task_text_keys,
        text_mode=text_mode,
    )


def _summary_partitioned_due_monitor_items(
    summary: TodoMapping | None,
    *,
    projected_key: str,
    expect_watch_only: bool,
    task_text_keys: tuple[str, ...],
    text_mode: str,
) -> list[TodoObject]:
    if not isinstance(summary, Mapping):
        return []
    agent_id = todo_summary_claim_scope_agent_id(summary)
    partition_raw = summary.get(projected_key)
    use_partition = isinstance(partition_raw, list)
    projected_due = summary.get("monitor_due_items")
    use_projected_due = isinstance(projected_due, list)
    source_raw = (
        partition_raw
        if use_partition
        else (projected_due if use_projected_due else summary.get("monitor_open_items"))
    )
    originals, encoded = _encode_candidates(
        source_raw,
        agent_id=agent_id,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
        include_monitor_flags=True,
        include_sort=True,
    )
    result = _eval_summary_policy(
        "partitioned_due_monitor_items",
        monitor_writeback=_raw_monitor_writeback(summary),
        has_agent_scope=bool(agent_id),
        expect_watch_only=expect_watch_only,
        use_partition=use_partition,
        partition_rows=encoded if use_partition else [],
        use_projected_due=use_projected_due,
        projected_due_rows=encoded if (not use_partition and use_projected_due) else [],
        fallback_open_rows=encoded if (not use_partition and not use_projected_due) else [],
    )
    return [originals[idx] for idx in cast(list[int], result.get("ordinals", []))]


def todo_summary_watch_only_monitor_due_items(
    summary: TodoMapping | None,
    *,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
) -> list[TodoObject]:
    """Consume the typed watch-only partition; legacy summaries fall back safely."""
    return _summary_partitioned_due_monitor_items(
        summary,
        projected_key="watch_only_monitor_due_items",
        expect_watch_only=True,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
    )


def todo_summary_non_watch_only_monitor_due_items(
    summary: TodoMapping | None,
    *,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
) -> list[TodoObject]:
    """Consume the typed ordinary-due partition; classify only legacy summaries."""
    return _summary_partitioned_due_monitor_items(
        summary,
        projected_key="non_watch_only_monitor_due_items",
        expect_watch_only=False,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
    )


def _monitor_count(
    summary: TodoMapping | None,
    *,
    kind: str,
    projected_count_key: str,
    projected_items_key: str,
    fallback_items: list[TodoObject] | None,
    task_text_keys: tuple[str, ...],
    text_mode: str,
) -> int:
    if not isinstance(summary, Mapping):
        return 0
    agent_id = todo_summary_claim_scope_agent_id(summary)
    raw_open = summary.get("monitor_open_items")
    has_open = isinstance(raw_open, list)
    _, open_rows = _encode_candidates(
        raw_open if has_open else None,
        agent_id=agent_id,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
        include_monitor_flags=True,
    )
    projected_raw = summary.get(projected_items_key)
    use_projected = isinstance(projected_raw, list)
    _, projected_rows = _encode_candidates(
        projected_raw if (use_projected and fallback_items is None and not (agent_id and has_open)) else None,
        agent_id=agent_id,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
        include_monitor_flags=True,
    )
    result = _eval_summary_policy(
        "monitor_count",
        kind=kind,
        monitor_writeback=_raw_monitor_writeback(summary),
        has_agent_scope=bool(agent_id),
        projected_count=summary.get(projected_count_key),
        has_monitor_open_items=has_open,
        monitor_open_rows=open_rows,
        fallback_items_count=len(fallback_items) if fallback_items is not None else None,
        use_projected=use_projected,
        projected_rows=projected_rows,
        fallback_open_rows=open_rows,
    )
    return cast(int, result["count"])


def todo_summary_monitor_due_count(
    summary: TodoMapping | None,
    *,
    due_items: list[TodoObject] | None = None,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
) -> int:
    return _monitor_count(
        summary,
        kind="due",
        projected_count_key="monitor_due_count",
        projected_items_key="monitor_due_items",
        fallback_items=due_items,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
    )


def todo_summary_monitor_schedule_gap_items(
    summary: TodoMapping | None,
    *,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
) -> list[TodoObject]:
    return _summary_monitor_items(
        summary,
        projected_key="monitor_schedule_gap_items",
        predicate="schedule_gap",
        task_text_keys=task_text_keys,
        text_mode=text_mode,
    )


def todo_summary_monitor_schedule_gap_count(
    summary: TodoMapping | None,
    *,
    gap_items: list[TodoObject] | None = None,
    task_text_keys: tuple[str, ...] = ("title", "text"),
    text_mode: str = "label",
) -> int:
    return _monitor_count(
        summary,
        kind="schedule_gap",
        projected_count_key="monitor_schedule_gap_count",
        projected_items_key="monitor_schedule_gap_items",
        fallback_items=gap_items,
        task_text_keys=task_text_keys,
        text_mode=text_mode,
    )


def todo_summary_open_count(summary: TodoMapping | None) -> int:
    return positive_int(summary.get("open_count") or 0) if isinstance(summary, Mapping) else 0


def todo_summary_open_task_counts(summary: TodoMapping | None) -> dict[str, int]:
    """Consume pre-limit counts; old display-only summaries provide lower bounds."""
    resolved: TodoMapping = summary if isinstance(summary, Mapping) else {}
    scoped_agent_id = todo_summary_claim_scope_agent_id(resolved)
    raw_counts = resolved.get("work_counts")
    legacy_rows: list[TodoObject] = []
    if raw_counts is None:
        for raw in _collect_list_fields(resolved, _LEGACY_WORK_COUNT_KEYS):
            if not isinstance(raw, dict) or raw.get("done") is True:
                continue
            item = cast(TodoObject, raw)
            text = str(item.get("text") or "").strip()
            if text:
                legacy_rows.append(
                    {
                        "identity": str(item.get("todo_id") or f"{item.get('index')}:{text}"),
                        "actionable": todo_item_is_actionable_open(item),
                        "task_class": todo_item_task_class(item),
                    }
                )
    try:
        projected = _eval_summary_policy(
            "open_task_counts",
            work_counts=dict(raw_counts) if isinstance(raw_counts, Mapping) else raw_counts,
            legacy_rows=legacy_rows,
            source_open_count=resolved.get("open_count"),
            agent_id=scoped_agent_id,
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    return {
        "open": cast(int, projected["open"]),
        "advancement": cast(int, projected["advancement"]),
        "monitor": cast(int, projected["monitor"]),
        "hidden": cast(int, projected["hidden"]),
        "complete": cast(bool, projected["complete"]),
        "monitor_due": todo_summary_monitor_due_count(resolved),
        "monitor_schedule_gap": todo_summary_monitor_schedule_gap_count(resolved),
    }


def todo_summary_has_only_future_scoped_monitor_work(summary: TodoMapping | None) -> bool:
    """Return true when the scoped agent has only non-due monitor work left."""
    agent_id = todo_summary_claim_scope_agent_id(summary)
    if not agent_id or not isinstance(summary, Mapping) or not _summary_has_monitor_item(summary):
        return False
    counts = todo_summary_open_task_counts(summary)
    _, conflict_rows = _encode_candidates(
        _collect_list_fields(summary, _ADVANCEMENT_CONFLICT_KEYS), agent_id=agent_id
    )
    result = _eval_summary_policy(
        "has_only_future_scoped_monitor_work",
        has_agent_scope=True,
        has_monitor_item=True,
        counts_complete=counts["complete"] is True,
        advancement_count=counts["advancement"],
        monitor_due_count=counts["monitor_due"],
        monitor_schedule_gap_count=counts["monitor_schedule_gap"],
        claimed_advancement_count=positive_int(
            summary.get("current_agent_claimed_advancement_count")
        ),
        conflict_rows=conflict_rows,
    )
    return result.get("only_future_scoped_monitor_work") is True


def todo_summary_first_executable_item(summary: TodoMapping | None) -> TodoObject | None:
    if not isinstance(summary, Mapping):
        return None
    originals, encoded = _encode_candidates(summary.get("first_executable_items"))
    ordinal = _eval_summary_policy("first_executable_item", rows=encoded).get("ordinal")
    return originals[ordinal] if isinstance(ordinal, int) else None
