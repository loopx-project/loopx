from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from typing import cast

from ..effect_runtime import effect_runtime_projection_result
from ..goals.goal_vision_policy import COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD
from ..runtime.time import now_utc
from .frontier_deadline import todo_summary_frontier_deadline
from .quota_selection import (
    _decode_quota_summary_wire, collect_quota_authority_checks,
    project_quota_planning, project_quota_wires_with_head_checks,
)
from .summary_item import todo_planning_source_items, todo_summary_source_items

Payload = dict[str, object]
PayloadView = Mapping[str, object]

_QUOTA_SUMMARY_COMPACTION_EFFECT = "todo.quota_summary_compaction.evaluate"


def _as_dict(value: object) -> Payload | None:
    return cast(Payload, value) if isinstance(value, dict) else None


def _to_dict_or_none(value: PayloadView | None) -> Payload | None:
    if value is None:
        return None
    return cast(Payload, value) if isinstance(value, dict) else dict(value)


def _require_dict_list(value: object, *, error: str) -> list[Payload]:
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        raise RuntimeError(error)
    return cast(list[Payload], value)


def _summarize_todos_for_quota(
    value: object, *, summary_kind: str, agent_identity: PayloadView | None = None,
    filter_user_gate_blocks_agent: bool = False, available_capabilities: object = None,
    resolve_capacity: bool = False,
) -> Payload | None:
    source = _as_dict(value)
    if source is None:
        return None
    return cast(Payload, project_quota_planning(
        source, all_open_items=[], source_open_count=source.get("open_count"),
        agent_identity=_to_dict_or_none(agent_identity),
        filter_user_gate_blocks_agent=filter_user_gate_blocks_agent,
        available_capabilities=available_capabilities, resolve_capacity=resolve_capacity,
        summary_kind=summary_kind,
    ))


def summarize_user_todos_for_quota(
    value: object, *, agent_identity: PayloadView | None = None,
    filter_user_gate_blocks_agent: bool = False, available_capabilities: object = None,
    resolve_capacity: bool = False,
) -> Payload | None:
    return _summarize_todos_for_quota(
        value, summary_kind="user", agent_identity=agent_identity,
        filter_user_gate_blocks_agent=filter_user_gate_blocks_agent,
        available_capabilities=available_capabilities, resolve_capacity=resolve_capacity,
    )


def compact_quota_todo_summary_for_payload(summary: PayloadView) -> Payload:
    """Keep quota hot-path todo summaries bounded without changing decision input."""
    frontier_deadline = todo_summary_frontier_deadline(summary, current_time=now_utc())
    result = cast(
        Payload,
        effect_runtime_projection_result(
            _QUOTA_SUMMARY_COMPACTION_EFFECT,
            {
                "action": "compact_quota_todo_summary",
                "summary": dict(summary),
                "frontier_deadline": frontier_deadline,
                "completed_todo_chain_replan_threshold": COMPLETED_TODO_CHAIN_REPLAN_THRESHOLD,
            },
        ),
    )
    return cast(Payload, result["compact"])


def _compact_agent_lane_status_todo_summary(summary: PayloadView, *, role: str) -> Payload:
    result = cast(
        Payload,
        effect_runtime_projection_result(
            _QUOTA_SUMMARY_COMPACTION_EFFECT,
            {
                "action": "compact_agent_lane_todo_summary",
                "summary": dict(summary),
                "role": role,
            },
        ),
    )
    return cast(Payload, result["compact"])


def compact_agent_lane_todos_for_status_display(payload: Payload) -> None:
    queue = _as_dict(payload.get("attention_queue"))
    items = queue.get("items") if queue is not None else None
    if not isinstance(items, list):
        return
    batch: list[Payload] = []
    for index, item in enumerate(items):
        item_dict = _as_dict(item)
        if item_dict is None:
            continue
        row: Payload = {"index": index}
        project_asset = _as_dict(item_dict.get("project_asset"))
        has_any = False
        for key in ("user_todos", "agent_todos"):
            summary = _as_dict(item_dict.get(key))
            if summary is not None:
                row[key] = summary
                has_any = True
            if project_asset is not None:
                asset_summary = _as_dict(project_asset.get(key))
                if asset_summary is not None:
                    row[f"project_asset_{key}"] = asset_summary
                    has_any = True
        if has_any:
            batch.append(row)
    if not batch:
        return
    result = cast(
        Payload,
        effect_runtime_projection_result(
            _QUOTA_SUMMARY_COMPACTION_EFFECT,
            {"action": "compact_agent_lane_status_items", "items": batch},
        ),
    )
    for row in cast(list[Payload], result["items"]):
        idx = row["index"]
        if not isinstance(idx, int):
            continue
        item_dict = _as_dict(items[idx])
        if item_dict is None:
            continue
        project_asset = _as_dict(item_dict.get("project_asset"))
        for key in ("user_todos", "agent_todos"):
            if key in row:
                item_dict[key] = row[key]
            asset_key = f"project_asset_{key}"
            if project_asset is not None and asset_key in row:
                project_asset[key] = row[asset_key]
    compaction = result.get("agent_lane_todo_summary_compaction")
    if isinstance(compaction, dict):
        payload["agent_lane_todo_summary_compaction"] = compaction


def summarize_project_asset_todos_for_quota(
    value: object, *, agent_identity: PayloadView | None = None,
    filter_user_gate_blocks_agent: bool = False, available_capabilities: object = None,
    resolve_capacity: bool = False,
) -> Payload | None:
    return _summarize_todos_for_quota(
        value, summary_kind="project_asset", agent_identity=agent_identity,
        filter_user_gate_blocks_agent=filter_user_gate_blocks_agent,
        available_capabilities=available_capabilities, resolve_capacity=resolve_capacity,
    )


def is_canonical_attention_todo_summary(value: object) -> bool:
    mapping = _as_dict(value)
    if mapping is None:
        return False
    if mapping.get("schema_version") == "todo_summary_v0":
        return True
    source_section = str(mapping.get("source_section") or "").strip().lower()
    if source_section.startswith("raw "):
        return False
    return source_section in {"agent todo", "user todo"}


def select_quota_todo_summary(
    canonical_value: object, project_asset_value: object, *,
    agent_identity: PayloadView | None = None, filter_user_gate_blocks_agent: bool = False,
    available_capabilities: object = None,
) -> Payload | None:
    sources: tuple[tuple[Callable[..., Payload | None], object], ...] = (
        (summarize_user_todos_for_quota, canonical_value),
        (summarize_project_asset_todos_for_quota, project_asset_value),
    )
    if not is_canonical_attention_todo_summary(canonical_value):
        sources = tuple(reversed(sources))
    # Source precedence is decided before projecting Agent lanes/capacity.
    # The fallback is needed only when the preferred source has no summary.
    for summarize, value in sources:
        summary = summarize(
            value, agent_identity=agent_identity,
            filter_user_gate_blocks_agent=filter_user_gate_blocks_agent,
            available_capabilities=available_capabilities, resolve_capacity=True,
        )
        if summary:
            return summary
    return None


def _quota_projection_request(
    source: Payload, *, agent_identity: PayloadView | None,
    filter_user_gate_blocks_agent: bool, available_capabilities: object = None,
    resolve_capacity: bool = False, summary_kind: str = "user",
    consume_display_views: bool = False,
    display_view_names: list[str] | None = None, include_source_reference: bool = True,
) -> Payload:
    return cast(Payload, project_quota_planning(
        source, all_open_items=[], source_open_count=source.get("open_count"),
        agent_identity=_to_dict_or_none(agent_identity),
        filter_user_gate_blocks_agent=filter_user_gate_blocks_agent,
        available_capabilities=available_capabilities, resolve_capacity=resolve_capacity,
        summary_kind=summary_kind, consume_display_views=consume_display_views,
        request_only=True, display_view_names=display_view_names,
        include_source_reference=include_source_reference,
    ))


def _project_quota_wires(requests: list[Payload], *, error: str) -> list[object]:
    from .goal_todo_projection import project_todo_read

    result = project_todo_read({"kind": "quota_projection", "requests": requests})
    wires = result.get("quota_wires")
    if not isinstance(wires, list) or len(wires) != len(requests):
        raise RuntimeError(error)
    return cast(list[object], wires)


def select_quota_todo_summaries(
    user_source: object, agent_source: object, *, agent_identity: PayloadView | None,
) -> tuple[Payload | None, Payload | None]:
    """Compose the refresh caller's two native summaries in one transaction.

    Supplied and expired source references retain the standalone adapters.
    The native owner still validates every source and independent request.
    """
    from .quota_selection import _decode_quota_summary_wire
    from .summary_item import _CanonicalTodoSummary

    if isinstance(user_source, _CanonicalTodoSummary) and isinstance(agent_source, _CanonicalTodoSummary):
        requests = [
            _quota_projection_request(
                source, agent_identity=agent_identity, filter_user_gate_blocks_agent=index == 0
            )
            for index, source in enumerate((user_source, agent_source))
        ]
        if all(
            (summary_req := _as_dict(request.get("summary_request"))) is not None
            and "source_reference" in summary_req
            for request in requests
        ):
            wires = _project_quota_wires(requests, error="invalid complete quota summary response")
            return (
                cast(Payload, _decode_quota_summary_wire(wires[0], user_source)),
                cast(Payload, _decode_quota_summary_wire(wires[1], agent_source)),
            )
    return (
        select_quota_todo_summary(
            user_source, None, agent_identity=agent_identity, filter_user_gate_blocks_agent=True
        ),
        select_quota_todo_summary(agent_source, None, agent_identity=agent_identity),
    )


def select_quota_todo_summaries_with_terminal(
    user_source: object, agent_source: object, *, agent_identity: PayloadView | None,
) -> tuple[Payload | None, Payload | None, list[Payload]]:
    """Read two summaries and complete Agent terminal rows in one transaction.

    Reuse the typed quota and display owners while requesting only consumed
    views. Ordinary quota retains its own full displays and prepared wait facts.
    """
    from .quota_selection import _decode_quota_summary_wire

    sources: list[tuple[str, Payload]] = [
        (role, cast(Payload, value))
        for role, value in (("user", user_source), ("agent", agent_source))
        if isinstance(value, dict)
    ]
    requests = [
        _quota_projection_request(
            value, agent_identity=agent_identity, filter_user_gate_blocks_agent=role == "user",
            consume_display_views=role == "agent",
            display_view_names=["terminal"] if role == "agent" else None,
        )
        for role, value in sources
    ]
    summaries: dict[str, Payload] = {}
    terminal: list[Payload] = []
    if requests:
        wires = _project_quota_wires(requests, error="invalid complete quota projection response")
        for (role, source), wire in zip(sources, wires, strict=True):
            summaries[role] = cast(Payload, _decode_quota_summary_wire(wire, source))
            if role == "agent":
                wire_dict = _as_dict(wire)
                views = _as_dict(wire_dict.get("display_views")) if wire_dict is not None else None
                if views is None or set(views) != {"terminal"}:
                    raise RuntimeError("invalid consumed Agent terminal view")
                terminal = _require_dict_list(
                    views["terminal"], error="invalid Agent terminal source rows"
                )
    return summaries.get("user"), summaries.get("agent"), terminal


def select_quota_todo_contexts(
    user_canonical: object, user_asset: object, agent_canonical: object, agent_asset: object,
    *, agent_identity: PayloadView | None, available_capabilities: object,
    reuse_fresh_canonical_snapshot: bool = False, consume_vision_wait_basis: bool = True,
    consume_backlog_hygiene: bool = False, hygiene_ack_sources: Sequence[PayloadView] = (),
    backlog_hygiene_out: Payload | None = None,
) -> tuple[Payload | None, Payload | None, dict[str, list[Payload]], list[Payload]]:
    """The quota caller explicitly consumes both summaries and Agent displays."""
    from .summary_item import _QuotaProjectedSummary

    selected = [
        (role, *pair) for role, c, a in (("user", user_canonical, user_asset), ("agent", agent_canonical, agent_asset))
        if (pair := _select_todo_source(c, a)) is not None
    ]
    values, roles = [source for _, _, source in selected], [role for role, _, _ in selected]
    authority_checks = collect_quota_authority_checks(values) if reuse_fresh_canonical_snapshot and selected else []
    requests: list[Payload] = []
    for role, kind, source in selected:
        request = _quota_projection_request(
            source, agent_identity=agent_identity, filter_user_gate_blocks_agent=role == "user",
            available_capabilities=available_capabilities, resolve_capacity=True,
            summary_kind=kind, consume_display_views=role == "agent", include_source_reference=not authority_checks,
        )
        summary_req = _as_dict(request.get("summary_request"))
        if summary_req is not None:
            summary_req["consume_source_summary"] = role == "user"
            summary_req["consume_vision_wait_basis"] = role == "agent" and consume_vision_wait_basis
            if role == "agent" and consume_backlog_hygiene:
                summary_req["consume_backlog_hygiene"] = True
                if hygiene_ack_sources:
                    summary_req["backlog_hygiene_ack_sources"] = list(hygiene_ack_sources)
        requests.append(request)
    summaries: dict[str, Payload] = {}
    views: dict[str, list[Payload]] = {"summary": [], "planning": [], "terminal": []}
    user_rows: list[Payload] = []
    if requests:
        error = "invalid complete quota projection response"
        wires = (
            project_quota_wires_with_head_checks(requests, authority_checks=authority_checks, error=error)
            if authority_checks else _project_quota_wires(requests, error=error)
        )
        for role, source, wire in zip(roles, values, wires, strict=True):
            summaries[role] = cast(Payload, _decode_quota_summary_wire(wire, source))
            wire_dict = _as_dict(wire)
            if role == "user":
                user_rows = _require_dict_list(
                    wire_dict.get("source_summary") if wire_dict is not None else None,
                    error="invalid User quota source display",
                )
            elif role == "agent":
                raw = _as_dict(wire_dict.get("display_views")) if wire_dict is not None else None
                if raw is None or set(raw) != set(views):
                    raise RuntimeError("invalid explicit Agent quota display views")
                views = {n: _require_dict_list(r, error="invalid explicit Agent quota display views") for n, r in raw.items()}
                if consume_vision_wait_basis:
                    basis = _as_dict(wire_dict.get("vision_wait_basis")) if wire_dict is not None else None
                    if basis is None:
                        raise RuntimeError("invalid prepared quota vision wait basis")
                    summaries[role] = cast(Payload, _QuotaProjectedSummary(
                        summaries[role], basis, views["terminal"], (agent_identity or {}).get("agent_id"),
                    ))
                if consume_backlog_hygiene and backlog_hygiene_out is not None:
                    if wire_dict is None or "todo_backlog_hygiene" not in wire_dict:
                        raise RuntimeError("invalid prepared quota todo backlog hygiene report")
                    raw_hygiene = wire_dict["todo_backlog_hygiene"]
                    hygiene = _as_dict(raw_hygiene)
                    if raw_hygiene is not None and hygiene is None:
                        raise RuntimeError("invalid prepared quota todo backlog hygiene report")
                    digests = wire_dict.get("triaged_backlog_hygiene_digests")
                    if not isinstance(digests, list) or any(not isinstance(value, str) for value in digests):
                        raise RuntimeError("invalid prepared quota backlog hygiene digests")
                    backlog_hygiene_out.update(report=hygiene, triaged_digests=digests)
    return summaries.get("user"), summaries.get("agent"), views, user_rows


def _select_todo_source(canonical_value: object, project_asset_value: object) -> tuple[str, Payload] | None:
    """Keep the projection kind selected by precedence, including aliased values."""
    sources: tuple[tuple[str, object], ...] = (
        ("user", canonical_value),
        ("project_asset", project_asset_value),
    )
    if not is_canonical_attention_todo_summary(canonical_value):
        sources = tuple(reversed(sources))
    return next(
        ((kind, cast(Payload, source)) for kind, source in sources if isinstance(source, dict)),
        None,
    )


def select_quota_todo_source_items(canonical_value: object, project_asset_value: object) -> list[Payload]:
    """Return the authoritative pre-hot-path todo source for semantic checks."""
    selected = _select_todo_source(canonical_value, project_asset_value)
    return cast(list[Payload], todo_summary_source_items(selected[1])) if selected is not None else []


def select_planning_inventory_source_items(
    canonical_value: object, project_asset_value: object, *, include_terminal: bool = False,
) -> list[Payload]:
    """Select the canonical non-terminal rows shared by planning read models."""
    selected = _select_todo_source(canonical_value, project_asset_value)
    return (
        cast(list[Payload], todo_planning_source_items(selected[1], include_terminal=include_terminal))
        if selected is not None
        else []
    )


def _task_orchestration_authority_items(value: object, *, role: str) -> list[Payload] | None:
    mapping = _as_dict(value)
    if mapping is None:
        return None
    authority = _as_dict(mapping.get("task_orchestration_authority"))
    if (
        authority is None
        or authority.get("schema_version") != "task_orchestration_authority_v0"
        or authority.get("role") != role
    ):
        return None
    key = "candidate_items" if role == "agent" else "user_blocker_items"
    items = authority.get(key)
    if not isinstance(items, list):
        return None
    return [cast(Payload, item) for item in items if isinstance(item, dict)]


def select_task_orchestration_authority_items(
    canonical_value: object, project_asset_value: object, *, role: str,
    fallback_source_items: list[Payload] | None = None,
) -> list[Payload]:
    canonical_items = _task_orchestration_authority_items(canonical_value, role=role)
    project_asset_items = _task_orchestration_authority_items(project_asset_value, role=role)
    if is_canonical_attention_todo_summary(canonical_value):
        selected = canonical_items if canonical_items is not None else project_asset_items
    else:
        selected = project_asset_items if project_asset_items is not None else canonical_items
    if selected is not None:
        return selected
    if fallback_source_items is not None:
        # Preserve the independent mutable display returned by the old call.
        return deepcopy(fallback_source_items)
    return select_quota_todo_source_items(canonical_value, project_asset_value)
