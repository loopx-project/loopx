"""Freshness projection for expired and superseded Core Chat action proposals.

Pure decision owner: Python supplies compact proposal fields, canonical monitor
Todo observations, `source_number_tokens`, `non_finite_floats`, and the current
clock timestamp. Routine observation/poll clocks (`updated_at`, `last_checked_at`,
`next_due_at`, `last_actor_agent_id`, `last_result_hash`, `reason`) are
intentionally excluded from the semantic config digest so a no-change
`quota monitor-poll` never hides a pending edit or its recovery path.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import json
import math
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.runtime.time import now_utc, parse_timestamp
from ..control_plane.todos.list_readback import list_goal_todos
from .todo_source import resolve_chat_todo_source

# Keep each RPC batch comfortably under the 8 MiB request envelope.
_MAX_FRESHNESS_BATCH_BYTES = 4 * 1024 * 1024

_NON_FINITE_SENTINEL = "__loopx_non_finite__"


def _as_dict(value: object) -> dict[str, object]:
    return dict(value) if isinstance(value, Mapping) else {}


def _todo_lookup_key(goal_id: str, todo_id: str) -> str:
    return f"{goal_id}\0{todo_id}"


def _now_iso(now_dt: object | None) -> str:
    current_now = now_dt if now_dt is not None else now_utc()
    return current_now.isoformat().replace("+00:00", "Z")  # type: ignore[union-attr]


def _json_safe_value(
    value: object,
    *,
    path: list[object],
    non_finite: list[list[object]],
) -> object:
    """Match Python ``json.dumps(..., default=str)`` while tracking non-finite floats."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if math.isfinite(value):
            return value
        if math.isnan(value):
            token = "NaN"
        elif value > 0:
            token = "Infinity"
        else:
            token = "-Infinity"
        non_finite.append([path, token])
        return {_NON_FINITE_SENTINEL: token}
    if isinstance(value, Mapping):
        return {
            str(key): _json_safe_value(item, path=[*path, str(key)], non_finite=non_finite)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [
            _json_safe_value(item, path=[*path, index], non_finite=non_finite)
            for index, item in enumerate(value)
        ]
    return str(value)


def _exact_number_tokens(value: object, *, prefix: list[object]) -> list[list[object]]:
    """Record exact Python spellings for floats and ints outside JS safe range."""
    tokens: list[list[object]] = []

    def visit(item: object, path: list[object]) -> None:
        if type(item) is float and math.isfinite(item):
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif type(item) is int and abs(item) > 2**53 - 1:
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif isinstance(item, Mapping):
            for key, child in item.items():
                visit(child, [*path, str(key)])
        elif isinstance(item, list):
            for index, child in enumerate(item):
                visit(child, [*path, index])

    visit(value, prefix)
    return tokens


def _compact_proposal(proposal: Mapping[str, object]) -> dict[str, object]:
    """Extract only the fields required by freshness/supersession evaluation.

    Keeping opaque payloads and large histories out of the RPC avoids both the
    8 MiB request cap and JS numeric rounding on readback.
    """
    context = _as_dict(proposal.get("context"))
    params = _as_dict(proposal.get("normalized_parameters"))
    compact_context: dict[str, object] = {}
    for key in ("expires_at", "goal_id", "target_monitor_config_digest"):
        if key in context:
            compact_context[key] = context[key]
    compact_params: dict[str, object] = {}
    for key in ("goal_id", "todo_id"):
        if key in params:
            compact_params[key] = params[key]
    return {
        "proposal_id": proposal.get("proposal_id"),
        "status": proposal.get("status"),
        "action_kind": proposal.get("action_kind"),
        "created_at": proposal.get("created_at"),
        "context": compact_context,
        "normalized_parameters": compact_params,
    }


def _merge_freshness_verdict(
    proposal: dict[str, object],
    verdict: Mapping[str, object],
) -> dict[str, object]:
    """Overlay a TS freshness verdict onto the untouched original Python proposal."""
    if verdict.get("unchanged") is True:
        return proposal
    if verdict.get("status") == "stale":
        return {
            **proposal,
            "status": "stale",
            "stale": verdict.get("stale"),
            "available_transitions": list(verdict.get("available_transitions") or ["regenerate", "cancel"]),  # type: ignore[arg-type]
        }
    return proposal


def monitor_semantic_config_digest(todo: Mapping[str, object]) -> str:
    """Delegate semantic monitor configuration digest to TypeScript owner."""
    non_finite: list[list[object]] = []
    safe_todo = _json_safe_value(todo, path=["todo"], non_finite=non_finite)
    payload: dict[str, object] = {"mode": "monitor_digest", "todo": safe_todo}
    tokens = _exact_number_tokens(safe_todo, prefix=["todo"])
    if tokens:
        payload["source_number_tokens"] = tokens
    if non_finite:
        payload["non_finite_floats"] = non_finite
    result = effect_runtime_result("chat.proposal.project_freshness", payload)
    return str(result["digest"])


def lookup_monitor_todo(
    host: Any,
    goal_id: str,
    todo_id: str,
    *,
    cache: dict[tuple[str, str], dict[str, object] | None] | None = None,
) -> dict[str, object] | None:
    """Read the canonical target Todo dict (fail-open returning ``None`` on error)."""
    key = (goal_id, todo_id)
    if cache is not None and key in cache:
        return cache[key]
    todo_dict: dict[str, object] | None = None
    try:
        source = resolve_chat_todo_source(host, goal_id)
        listed = list_goal_todos(
            **source.writer_scope(),
            goal_id=goal_id,
            role="agent",
            todo_id=todo_id,
        )
        todo = listed.get("todo")
        if isinstance(todo, Mapping):
            todo_dict = dict(todo)
    except Exception:
        todo_dict = None
    if cache is not None:
        cache[key] = todo_dict
    return todo_dict


def capture_monitor_config_digest(
    host: Any,
    action_kind: str,
    normalized_parameters: Mapping[str, object],
) -> str | None:
    """Capture the target monitor's semantic config digest at preview time."""
    if action_kind != "monitor.update":
        return None
    raw_goal = normalized_parameters.get("goal_id")
    raw_todo = normalized_parameters.get("todo_id")
    if not (isinstance(raw_goal, str) and raw_goal.strip() and isinstance(raw_todo, str) and raw_todo.strip()):
        return None
    todo = lookup_monitor_todo(host, raw_goal.strip(), raw_todo.strip())
    return monitor_semantic_config_digest(todo) if todo is not None else None


def _monitor_target_for_proposal(proposal: Mapping[str, object]) -> tuple[str, str] | None:
    """Return ``(goal_id, todo_id)`` when a proposal needs a monitor Todo lookup."""
    if proposal.get("status") != "preview_ready" or proposal.get("action_kind") != "monitor.update":
        return None
    raw_created = proposal.get("created_at")
    if not (isinstance(raw_created, str) and parse_timestamp(raw_created) is not None):
        return None
    context = _as_dict(proposal.get("context"))
    params = _as_dict(proposal.get("normalized_parameters"))
    raw_goal = params.get("goal_id") or context.get("goal_id")
    raw_todo = params.get("todo_id")
    if isinstance(raw_goal, str) and raw_goal.strip() and isinstance(raw_todo, str) and raw_todo.strip():
        return raw_goal.strip(), raw_todo.strip()
    return None


def project_proposal_freshness(
    host: Any,
    proposal: dict[str, object],
    *,
    now_dt: object | None = None,
    todo_cache: dict[tuple[str, str], dict[str, object] | None] | None = None,
) -> dict[str, object]:
    """Project a single ``preview_ready`` proposal via the TypeScript freshness owner."""
    if proposal.get("status") != "preview_ready":
        return proposal
    target = _monitor_target_for_proposal(proposal)
    raw_todo = (
        lookup_monitor_todo(host, target[0], target[1], cache=todo_cache)
        if target is not None
        else None
    )
    non_finite: list[list[object]] = []
    safe_todo = (
        _json_safe_value(raw_todo, path=["monitor_todo"], non_finite=non_finite)
        if raw_todo is not None
        else None
    )
    payload: dict[str, object] = {
        "compact": True,
        "proposal": _compact_proposal(proposal),
        "monitor_todo": safe_todo,
        "now_iso": _now_iso(now_dt),
    }
    if safe_todo is not None:
        tokens = _exact_number_tokens(safe_todo, prefix=["monitor_todo"])
        if tokens:
            payload["source_number_tokens"] = tokens
    if non_finite:
        payload["non_finite_floats"] = non_finite
    result = effect_runtime_result("chat.proposal.project_freshness", payload)
    verdict = result.get("verdict")
    if isinstance(verdict, Mapping):
        return _merge_freshness_verdict(proposal, verdict)
    return proposal


def _chunk_freshness_batches(
    entries: list[tuple[int, dict[str, object], tuple[str, str] | None]],
    todos_by_key: Mapping[str, object],
    tokens_by_key: Mapping[str, list[list[object]]],
    non_finite_by_key: Mapping[str, list[list[object]]],
    now_iso: str,
) -> list[tuple[list[int], dict[str, object]]]:
    """Group compact proposals into RPC batches strictly under ``_MAX_FRESHNESS_BATCH_BYTES``."""
    batches: list[tuple[list[int], dict[str, object]]] = []
    cur_indices: list[int] = []
    cur_proposals: list[dict[str, object]] = []
    cur_keys: set[str] = set()
    cur_bytes = 256

    def flush() -> None:
        if not cur_indices:
            return
        batch_todos = {key: todos_by_key[key] for key in cur_keys}
        batch_tokens: list[list[object]] = []
        batch_non_finite: list[list[object]] = []
        for key in cur_keys:
            batch_tokens.extend(tokens_by_key.get(key, ()))
            batch_non_finite.extend(non_finite_by_key.get(key, ()))
        payload: dict[str, object] = {
            "compact": True,
            "proposals": cur_proposals,
            "monitor_todos_by_key": batch_todos,
            "now_iso": now_iso,
        }
        if batch_tokens:
            payload["source_number_tokens"] = batch_tokens
        if batch_non_finite:
            payload["non_finite_floats"] = batch_non_finite
        batches.append((cur_indices, payload))

    for index, compact_item, target in entries:
        item_bytes = len(json.dumps(compact_item, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        lookup_key = _todo_lookup_key(target[0], target[1]) if target is not None else None
        extra_bytes = 0
        if lookup_key is not None and lookup_key not in cur_keys:
            extra_bytes = len(
                json.dumps(
                    {lookup_key: todos_by_key[lookup_key]},
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            key_tokens = tokens_by_key.get(lookup_key)
            if key_tokens:
                extra_bytes += len(
                    json.dumps(key_tokens, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ) + 2
            key_non_finite = non_finite_by_key.get(lookup_key)
            if key_non_finite:
                extra_bytes += len(
                    json.dumps(key_non_finite, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                ) + 2
        if cur_indices and cur_bytes + item_bytes + extra_bytes > _MAX_FRESHNESS_BATCH_BYTES:
            flush()
            cur_indices = []
            cur_proposals = []
            cur_keys = set()
            cur_bytes = 256
        cur_indices.append(index)
        cur_proposals.append(compact_item)
        cur_bytes += item_bytes
        if lookup_key is not None and lookup_key not in cur_keys:
            cur_keys.add(lookup_key)
            cur_bytes += extra_bytes

    flush()
    return batches


def list_proposals_with_freshness(
    host: Any,
    *,
    goal_id: str | None,
    context_kind: str | None,
    status: str | None,
    project_recovery: Callable[[dict[str, object]], dict[str, object]],
) -> list[dict[str, object]]:
    """List proposals and project compact freshness verdicts in batched TS calls."""
    query_status = None if status in {"preview_ready", "stale"} else status
    proposals = host.store.list(
        goal_id=goal_id, context_kind=context_kind, status=query_status
    )
    if not proposals:
        return []
    recovered = [project_recovery(proposal) for proposal in proposals]
    todo_cache: dict[tuple[str, str], dict[str, object] | None] = {}
    todos_by_key: dict[str, object] = {}
    tokens_by_key: dict[str, list[list[object]]] = {}
    non_finite_by_key: dict[str, list[list[object]]] = {}
    entries: list[tuple[int, dict[str, object], tuple[str, str] | None]] = []

    for index, proposal in enumerate(recovered):
        if proposal.get("status") != "preview_ready":
            continue
        target = _monitor_target_for_proposal(proposal)
        if target is not None:
            lookup_key = _todo_lookup_key(target[0], target[1])
            if lookup_key not in todos_by_key:
                raw_todo = lookup_monitor_todo(
                    host, target[0], target[1], cache=todo_cache
                )
                non_finite: list[list[object]] = []
                safe_todo = (
                    _json_safe_value(
                        raw_todo,
                        path=["monitor_todos_by_key", lookup_key],
                        non_finite=non_finite,
                    )
                    if raw_todo is not None
                    else None
                )
                todos_by_key[lookup_key] = safe_todo
                if safe_todo is not None:
                    tokens_by_key[lookup_key] = _exact_number_tokens(
                        safe_todo,
                        prefix=["monitor_todos_by_key", lookup_key],
                    )
                if non_finite:
                    non_finite_by_key[lookup_key] = non_finite
        entries.append((index, _compact_proposal(proposal), target))

    projected = list(recovered)
    if entries:
        now_iso = _now_iso(None)
        for indices, batch_payload in _chunk_freshness_batches(
            entries, todos_by_key, tokens_by_key, non_finite_by_key, now_iso
        ):
            verdicts = effect_runtime_result(
                "chat.proposal.project_freshness",
                batch_payload,
            )["verdicts"]
            for idx, verdict in zip(indices, verdicts, strict=True):  # type: ignore[arg-type]
                if isinstance(verdict, Mapping):
                    projected[idx] = _merge_freshness_verdict(projected[idx], verdict)

    if status is None:
        return projected
    return [proposal for proposal in projected if proposal.get("status") == status]
