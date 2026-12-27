from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import TypeVar

from ..effect_runtime import EffectRuntimeRejected
from ..todos.quota_selection import StaleCanonicalQuotaSourceError
from .live_decision_contracts import (
    OperatorInboxUrgencyProjector,
    mapping_or_empty,
    non_negative_int,
)


# A host may retain every otherwise runnable attempt. This observation is
# local to the current check, never authority to acknowledge or resume work.
_idle_request: ContextVar[tuple[Path, str, str, str, str] | None] = ContextVar("idle_request", default=None)
_held_bypass_request: ContextVar[tuple[Path, str, str, str, Mapping[str, str] | None] | None] = ContextVar("held_bypass_request", default=None)


@contextmanager
def idle_delegation_review(root: Path, goal: str, agent: str, evidence: Mapping[str, str]) -> Iterator[None]:
    token = _idle_request.set((root.resolve(), goal, agent, evidence["frontier_revision"],
                               evidence["held_advancement_digest"]))
    try:
        yield
    finally:
        _idle_request.reset(token)


@contextmanager
def held_frontier_bypass_review(root: Path, goal: str, agent: str, held_advancement_digest: str,
                                intake: Mapping[str, str] | None = None) -> Iterator[None]:
    token = _held_bypass_request.set((root.resolve(), goal, agent, held_advancement_digest, intake))
    try:
        yield
    finally:
        _held_bypass_request.reset(token)


def held_frontier_bypass_request(
    root: Path, *, goal_id: str, agent_id: str | None, unbound: bool,
) -> dict[str, object] | None:
    """Transport a scoped held-frontier bypass witness only on unbound checks."""
    bypass = _held_bypass_request.get()
    if unbound and agent_id and bypass and bypass[:3] == (root.resolve(), goal_id, agent_id):
        return {"agent_id": agent_id, "frontier_revision": bypass[3],
                **({"intake": bypass[4]} if bypass[4] else {})}
    return None


def _new_revision(request: Mapping[str, object]) -> str | None:
    rid, revision = request.get("request_id"), request.get("request_revision")
    if request.get("unsupplied") is True and isinstance(rid, str) and rid and type(revision) is int and revision > 0:
        return f"{rid}:{revision}"
    return None


def _planning_item(content: Mapping[str, object], agent_id: str) -> Mapping[str, object]:
    agenda = mapping_or_empty(content.get("unfinished_delegations"))
    request = mapping_or_empty(agenda.get("planning_request"))
    return request if content.get("ok") is True and request.get("agent_id") == agent_id else {}


def unsupplied_delegation_revision(content: Mapping[str, object], agent_id: str) -> str | None:
    return _new_revision(_planning_item(content, agent_id))


def _pending_request(guard: Mapping[str, object], agent_id: str) -> Mapping[str, object]:
    contract = mapping_or_empty(guard.get("interaction_contract"))
    channel = mapping_or_empty(contract.get("agent_channel"))
    sources = mapping_or_empty(channel.get("work_context")).get("sources")
    for entry in sources if isinstance(sources, list) else ():
        row = mapping_or_empty(entry)
        if row.get("hook_id") == "manager.context_inbox":
            return _planning_item(mapping_or_empty(row.get("content")), agent_id)
    return {}


def pending_delegation_revision(guard: Mapping[str, object], agent_id: str) -> str | None:
    """Return a hint only. The fresh manager hook must still confirm the revision."""
    return _new_revision(_pending_request(guard, agent_id))


def review_delegations(guard: Mapping[str, object], agent_id: str) -> str | list[object] | None:
    """Transport the scoped intake, leaving revision comparison to Core."""
    request = _pending_request(guard, agent_id)
    lead = _new_revision(request)
    if not lead or "other_unsupplied" not in request:
        return lead
    extra = request["other_unsupplied"]
    return [lead, *extra] if isinstance(extra, list) else []


def manager_planning_request(
    dispatch: Mapping[str, object] | None, agent_id: str | None, *, root: Path, goal_id: str, unbound: bool,
) -> dict[str, object] | None:
    """Transport only a witness from the scoped manager hook's own read."""
    if not dispatch or not agent_id:
        return None
    commands = {read["command"] for read in _turn_start_required_reads(dispatch)
                if read.get("hook_id") == "manager.context_inbox"}
    contexts = dispatch.get("contexts")
    for item in contexts if isinstance(contexts, list) else []:
        row = mapping_or_empty(item)
        if row.get("command") not in commands:
            continue
        if request := _planning_item(mapping_or_empty(row.get("content")), agent_id):
            projected = {k: request.get(k) for k in ("agent_id", "request_id", "request_revision")}
            idle = _idle_request.get()
            if unbound and idle and idle[:4] == (root.resolve(), goal_id, agent_id, _new_revision(request)):
                projected["held_advancement_digest"] = idle[4]
            return projected
    return None


def _fresh_operator_inbox_observation_count(
    dispatch: Mapping[str, object] | None,
    *,
    external_only: bool = True,
) -> int:
    """Count required Inbox reads that can cover fresh provider material."""

    if not isinstance(dispatch, Mapping):
        return 0
    required_reads = dispatch.get("required_reads")
    results = dispatch.get("results")
    if not isinstance(required_reads, list) or not isinstance(results, list):
        return 0
    operator_inbox_hook_ids = {
        str(read.get("hook_id") or "")
        for read in required_reads
        if isinstance(read, Mapping)
        and read.get("kind") == "operator_inbox"
        and str(read.get("hook_id") or "")
    }
    return sum(
        non_negative_int(result.get("observation_count"))
        for result in results
        if isinstance(result, Mapping)
        and result.get("agent_read_required") is True
        and result.get("hook_id") in operator_inbox_hook_ids
        and (not external_only or result.get("external_reads_performed") is True)
    )


def _fresh_operator_inbox_read_required(
    dispatch: Mapping[str, object] | None,
    *,
    external_only: bool = False,
) -> bool:
    """Return whether the current dispatch carries an Inbox read in scope."""

    return _fresh_operator_inbox_observation_count(dispatch, external_only=external_only) > 0


def _fresh_read_covers_pending_count(
    fresh_count: int,
    projector: OperatorInboxUrgencyProjector | None,
) -> OperatorInboxUrgencyProjector | None:
    """Wrap the urgency projector using a precomputed fresh inbox observation count."""

    if projector is None:
        return None

    def project(**kwargs: object) -> dict[str, object]:
        urgency = dict(projector(**kwargs))
        pending_count = non_negative_int(urgency.get("pending_count"))
        if pending_count <= fresh_count:
            urgency["material_review_due"] = False
        return urgency

    return project


def _fresh_read_covers_all_pending_material(
    dispatch: Mapping[str, object] | None,
    projector: OperatorInboxUrgencyProjector | None,
) -> OperatorInboxUrgencyProjector | None:
    """Clear material-review-due when current turn-start reads cover all pending inbox rows."""

    if projector is None:
        return None
    fresh_count = _fresh_operator_inbox_observation_count(dispatch)
    return _fresh_read_covers_pending_count(fresh_count, projector)


def _turn_start_required_reads(
    dispatch: Mapping[str, object] | None,
) -> list[dict[str, object]]:
    """Read only the generic, kernel-validated pre-work projection."""

    if not isinstance(dispatch, Mapping):
        return []
    reads = dispatch.get("required_reads")
    if not isinstance(reads, list):
        return []
    projected: list[dict[str, object]] = []
    seen_commands: set[str] = set()
    for read in reads:
        if not isinstance(read, Mapping):
            continue
        command = read.get("command")
        if not isinstance(command, str) or not command.strip():
            continue
        normalized = command.strip()
        if normalized in seen_commands:
            continue
        projected.append(
            {
                key: read[key]
                for key in (
                    "kind",
                    "command",
                    "reason",
                    "source",
                    "ordering",
                    "hook_id",
                    "capability_id",
                    "prompt_budget_bytes",
                )
                if key in read
            }
        )
        seen_commands.add(normalized)
    return projected


def merge_turn_start_required_reads(
    existing: object,
    projected: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Append newly projected turn-start reads while preserving command order and uniqueness."""

    required_reads = (
        [dict(mapping_or_empty(item)) for item in existing if isinstance(item, Mapping)]
        if isinstance(existing, list)
        else []
    )
    seen_commands = {
        str(item.get("command") or "").strip()
        for item in required_reads
        if str(item.get("command") or "").strip()
    }
    for required_read in projected:
        command = str(required_read.get("command") or "").strip()
        if command in seen_commands:
            continue
        required_reads.append(required_read)
        seen_commands.add(command)
    return required_reads


_Snapshot = TypeVar("_Snapshot")


def read_live_quota_snapshot(
    status: _Snapshot,
    decide: Callable[[_Snapshot], dict[str, object]],
    reload_status: Callable[[], _Snapshot] | None,
    *,
    repair: Callable[[Exception], bool] | None = None,
) -> tuple[_Snapshot, dict[str, object]]:
    """Refresh a rejected snapshot once. Keep all execution and ACKs outside the read."""
    try:
        return status, decide(status)
    except (ValueError, EffectRuntimeRejected) as exc:
        if reload_status is None or not (
            isinstance(exc, StaleCanonicalQuotaSourceError) or (repair is not None and repair(exc))
        ):
            raise
    fresh = reload_status()
    return fresh, decide(fresh)
