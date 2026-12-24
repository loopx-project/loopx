from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from pathlib import Path
from typing import Any, cast

from ..effect_runtime import effect_runtime_result
from ..runtime.json_clone import clone_json_value
from .vision_checkpoint import (
    GOAL_VISION_BUDGET_ERROR as GOAL_VISION_BUDGET_ERROR,
    GoalVisionBudgetError as GoalVisionBudgetError,
    prepare_vision_refresh,
)

GOAL_VISION_PACKET_COMPACT_METHOD = "goal.vision_packet.compact"
GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA = "goal_vision_packet_compact_request_v0"
GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA = "goal_vision_packet_compact_result_v0"
_MAX_VISION_PACKET_BATCH_ITEMS = 512
_vision_packet_batch_cache: ContextVar[dict[int, dict[str, Any] | None] | None] = ContextVar(
    "goal_vision_packet_batch_cache", default=None,
)

GOAL_VISION_REPLAN_SCHEMA_VERSION = "goal_vision_replan_contract_v0"
GOAL_PATH_DELTA_SCHEMA_VERSION = "goal_path_delta_v0"
GOAL_VISION_TOTAL_LIMIT = 1800


GOAL_VISION_FIELD_LIMITS: dict[str, int] = {
    "vision_summary": 420,
    "role_scope": 280,
    "acceptance_summary": 420,
    "advancement_policy": 32,
    "replan_trigger_summary": 240,
    "dreaming_policy": 240,
    "last_patch_summary": 240,
}
GOAL_PATH_DELTA_OUTCOMES = frozenset(
    {"continue", "replan", "wait", "no_change", "ask_human", "stop"}
)
GOAL_PATH_DELTA_SCALAR_LIMITS: dict[str, int] = {
    "prior_assumption": 320,
    "observed_reality": 320,
    "reentry_condition": 180,
}
GOAL_PATH_DELTA_LIST_LIMITS: dict[str, tuple[int, int]] = {
    "retained": (3, 120),
    "changed": (3, 120),
    "stopped": (3, 120),
    "unresolved_questions": (2, 140),
    "evidence_refs": (4, 140),
}
GOAL_VISION_BUDGET_COMPACT_FIELDS = (
    "schema_version",
    "status",
    "field_usage",
    "total_limit",
    "total_usage",
)
# Mirrors the TS-owned prepare contract for bounded typed fallback
# declarations so compaction cannot drop a declared fallback direction.
GOAL_VISION_FALLBACK_DECLARATION_ENTRY_LIMIT = 4
GOAL_VISION_FALLBACK_DECLARATION_ID_LIMIT = 120
GOAL_VISION_FALLBACK_DECLARATION_FIELDS = ("target_todo_id", "successor_todo_id")


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_wire_value(item) for item in value]
    return value


@contextmanager
def goal_vision_compaction_scope(packets: Iterable[Any]) -> Iterator[None]:
    """Prefetch compact_goal_vision_packet for distinct packets in one TS IPC call."""
    retained_refs: list[dict[str, Any]] = []
    pending: list[tuple[int, dict[str, Any]]] = []
    seen: set[int] = set()
    for packet in packets:
        if not isinstance(packet, dict):
            continue
        pid = id(packet)
        if pid in seen:
            continue
        seen.add(pid)
        retained_refs.append(packet)
        pending.append((pid, packet))
    cache: dict[int, dict[str, Any] | None] = {}
    if len(pending) >= 2:
        for start in range(0, len(pending), _MAX_VISION_PACKET_BATCH_ITEMS):
            chunk = pending[start : start + _MAX_VISION_PACKET_BATCH_ITEMS]
            response = effect_runtime_result(
                GOAL_VISION_PACKET_COMPACT_METHOD,
                {
                    "schema_version": GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA,
                    "packets": [_wire_value(pkt) for _, pkt in chunk],
                },
            )
            if (
                not isinstance(response, Mapping)
                or response.get("schema_version") != GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA
                or not isinstance(response.get("packets"), list)
                or len(response["packets"]) != len(chunk)
            ):
                raise RuntimeError(
                    "TypeScript goal.vision_packet.compact returned an invalid batch response"
                )
            for (pid, _), compacted in zip(chunk, response["packets"], strict=True):
                cache[pid] = cast(dict[str, Any], compacted) if isinstance(compacted, dict) else None
    token = _vision_packet_batch_cache.set(cache)
    try:
        yield
    finally:
        _vision_packet_batch_cache.reset(token)
        retained_refs.clear()


def compact_goal_vision_packet(value: Any) -> dict[str, Any] | None:
    """Return the public read-path shape of an agent goal-vision packet."""
    if not isinstance(value, dict):
        return None
    scope_cache = _vision_packet_batch_cache.get()
    if scope_cache is not None and id(value) in scope_cache:
        cached = scope_cache[id(value)]
        return cast(dict[str, Any], clone_json_value(cached)) if cached is not None else None
    response = effect_runtime_result(
        GOAL_VISION_PACKET_COMPACT_METHOD,
        {
            "schema_version": GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA,
            "packet": _wire_value(value),
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != GOAL_VISION_PACKET_COMPACT_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript goal.vision_packet.compact returned an invalid response"
        )
    packet = response.get("packet")
    return cast(dict[str, Any], packet) if isinstance(packet, dict) else None


def normalize_goal_vision_packet(
    packet: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None,
) -> dict[str, Any]:
    return prepare_vision_refresh(
        packet,
        goal_id=goal_id,
        agent_id=agent_id,
        existing_agent_vision=None,
        merge_patch=False,
        require_path_delta_for_durable_change=False,
    )
