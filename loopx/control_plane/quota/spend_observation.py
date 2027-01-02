"""Measured-spend observations shared by the spend-ceiling CLI and Turn guard.

One index snapshot measures every rule scope and every pending settlement
together, so a ceiling grade and the hold it releases cannot disagree about
which runs are in the window.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ...history import load_index_snapshot
from ..runtime.time import now_utc, parse_timestamp
from .ledger_readback import (
    QUOTA_SLOT_SPENT_CLASSIFICATION,
    QUOTA_SLOT_VOIDED_CLASSIFICATION,
)
from .usage_collector import UsageRowError, collect_usage_for_run
from .usage_summary import build_usage_summary

_LEDGER_RECEIPT_CLASSIFICATIONS = frozenset(
    {QUOTA_SLOT_SPENT_CLASSIFICATION, QUOTA_SLOT_VOIDED_CLASSIFICATION}
)


def _window_cutoff(current: datetime, window: str) -> datetime:
    return current - (timedelta(hours=24) if window == "24h" else timedelta(days=7))


def _usage_coverage(
    records: list[dict[str, Any]], cutoff: datetime, unit: str,
) -> tuple[bool, bool]:
    """Require every subject run in the rule's window to carry the bounded metric.

    Returns ``(complete, has_subject_runs)`` evaluated against one clock.
    Aggregates can be non-empty while another run in the same scope and window
    has no usage row, and a partial aggregate is not a measured upper bound.
    """
    complete = True
    has_subject_runs = False
    for record in records:
        generated_at = parse_timestamp(record.get("generated_at"))
        if generated_at is None:
            complete = False
            continue
        if generated_at < cutoff:
            continue
        is_ledger_receipt = (
            str(record.get("classification") or "") in _LEDGER_RECEIPT_CLASSIFICATIONS
        )
        try:
            sample = collect_usage_for_run(record)
        except UsageRowError:
            complete = False
            continue
        if sample is None:
            if not is_ledger_receipt:
                # Slot spend and void receipts adjust the ledger; without a
                # usage block they are not measurement subjects. An unclassified
                # or non-receipt run without usage makes the window partial.
                has_subject_runs = True
                complete = False
            continue
        has_subject_runs = True
        if unit == "usd" and sample.cost_usd is None:
            complete = False
    return complete, has_subject_runs


_UNREADABLE_SNAPSHOT = object()


def _spend_snapshot(runtime_root: Path, goal_id: str) -> Any:
    """Load the run index once so every derived measurement agrees.

    The window total and each pending settlement's per-run coverage must come
    from the same index view. Reading it twice lets a usage row land between
    the two reads: the aggregate would still exclude it while the run looks
    visible, and a hard ceiling would grade the next launch against a total
    that omits spend the run already booked.
    """
    index_path = runtime_root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.is_file():
        return None
    try:
        snapshot = load_index_snapshot(
            index_path,
            tolerate_undecodable=True,
            runs_dir=index_path.parent,
            goal_id=goal_id,
        )
    except (OSError, ValueError):
        return _UNREADABLE_SNAPSHOT

    # Legacy rows inherit the directory's Goal. An explicit mismatch is a
    # hole in this index and cannot prove a pending settlement by run ID.
    records = [row for row in snapshot.records if row.get("goal_id") in (None, "", goal_id)]
    rejected = len(snapshot.records) - len(records)
    if rejected:
        return replace(snapshot, records=records, invalid_count=snapshot.invalid_count + rejected)
    return snapshot


def _run_owners(record: Mapping[str, Any]) -> tuple[str, ...]:
    """Retain both claims on conflict so neither agent can infer zero spend."""
    identity = record.get("settlement_identity")
    bound = identity.get("agent_id") if isinstance(identity, Mapping) else None
    owner = record.get("agent_id")
    if owner is None:
        return () if bound is None else (bound,)
    return (owner,) if bound is None or owner == bound else (owner, bound)


def _observe_scope(
    snapshot: Any, runtime_root: Path, goal_id: str, unit: str, window: str,
    agent_id: str | None = None, now: Any = None,
) -> dict[str, Any] | None:
    """Read one rule's own measured spend from an already loaded snapshot.

    A rule is compared against the history it actually constrains: the Goal
    rule over the Goal's runs, an agent rule over that agent's runs, and in the
    rule's own 24h or 7d window. ``build_usage_summary`` owns the token and
    cost aggregation, so a ceiling cannot disagree with the status surface.

    Absent history is ``None``. A hole in it is ``partial`` so hard mode fails
    closed instead of reading a fabricated zero: an undecodable or invalid
    index row, an illegal usage row, an unreadable quota event, a window with
    runs but no usage row, or a metric that was never observed.
    """
    if snapshot is _UNREADABLE_SNAPSHOT:
        return {"unit": unit, "observed": 0, "coverage": "unreadable"}
    if snapshot is None:
        return None
    current = now_utc() if now is None else now
    cutoff = _window_cutoff(current, window)
    partial = bool(snapshot.invalid_count)
    records = []
    for record in snapshot.records:
        if agent_id is not None:
            owners = _run_owners(record)
            if agent_id not in owners:
                continue
            if len(owners) > 1:
                # Count the run once for the Goal. Neither claimant can prove
                # its share unless the row is known to be outside this window.
                stamp = parse_timestamp(record.get("generated_at"))
                if stamp is None or stamp >= cutoff:
                    partial = True
                continue
        # Pin legacy rows to their index directory rather than "unknown-goal".
        records.append({**record, "goal_id": record.get("goal_id") or goal_id})
    try:
        summary = build_usage_summary(
            {"runs": records}, parse_timestamp=parse_timestamp,
            runtime_root=runtime_root, now=current,
        )
    except (OSError, ValueError, UsageRowError):
        # A present but illegal usage row is an unmeasured row, never zero.
        return {"unit": unit, "observed": 0, "coverage": "partial"}
    complete_usage, has_subject_runs = _usage_coverage(records, cutoff, unit)
    bucket = next(
        (row for row in summary.get("goals") or []
         if str(row.get("goal_id")) == goal_id),
        None,
    )
    if bucket is None:
        return {"unit": unit, "observed": 0,
                "coverage": "partial" if partial or not complete_usage else "complete"}
    if partial or not complete_usage or int(bucket.get(f"unreadable_event_count_{window}") or 0):
        coverage = "partial"
    else:
        coverage = "complete"
    if int(bucket.get(f"runs_{window}") or 0) == 0:
        # Nothing ran in this scope and window, so zero spend is measured.
        return {"unit": unit, "observed": 0, "coverage": coverage}
    if unit == "tokens":
        inputs = bucket.get(f"input_tokens_{window}")
        outputs = bucket.get(f"output_tokens_{window}")
        if inputs is None and outputs is None:
            # Subject runs exist without usage rows, or only ledger receipts fell in this window.
            return {"unit": unit, "observed": 0,
                    "coverage": "partial" if has_subject_runs else coverage}
        return {"unit": unit, "observed": int(inputs or 0) + int(outputs or 0),
                "coverage": coverage}
    cost = bucket.get(f"cost_usd_{window}")
    if cost is None:
        # Subject runs exist without pricing, or only ledger receipts fell in this window.
        return {"unit": unit, "observed": 0,
                "coverage": "partial" if has_subject_runs else coverage}
    return {"unit": unit, "observed": float(cost), "coverage": coverage}


def _observed_spend(
    runtime_root: Path, goal_id: str, unit: str, window: str,
    agent_id: str | None = None,
) -> dict[str, Any] | None:
    """Read one rule's spend from a fresh index snapshot."""
    return _observe_scope(
        _spend_snapshot(runtime_root, goal_id), runtime_root, goal_id, unit, window,
        agent_id)


def _observed_for_rules(
    runtime_root: Path, goal_id: str, rules: list[dict[str, Any]],
) -> dict[str, dict[str, Any] | None]:
    """One observation per applicable rule scope, keyed by ``agent_id ?? ""``."""
    return _observe_for_rules(
        _spend_snapshot(runtime_root, goal_id), runtime_root, goal_id, rules)


def _observe_for_rules(
    snapshot: Any, runtime_root: Path, goal_id: str, rules: list[dict[str, Any]],
    now: Any = None,
) -> dict[str, dict[str, Any] | None]:
    """Derive every scope observation from one snapshot."""
    current = now_utc() if now is None else now
    observations: dict[str, dict[str, Any] | None] = {}
    for rule in rules:
        agent_id = rule.get("agent_id")
        key = str(agent_id) if agent_id is not None else ""
        if key in observations:
            continue
        observations[key] = _observe_scope(
            snapshot, runtime_root, goal_id, str(rule.get("unit")), str(rule.get("window")),
            agent_id=str(agent_id) if agent_id is not None else None, now=current,
        )
    return observations


def _visible_run_usage(
    runtime_root: Path, goal_id: str, tracked: dict[str, set[str]],
) -> dict[str, dict[str, Any]]:
    """Usage rows a fresh index snapshot already holds for tracked runs."""
    return _visible_from_snapshot(
        _spend_snapshot(runtime_root, goal_id), tracked, set()
    )


def _observe_admission(
    runtime_root: Path, goal_id: str, rules: list[dict[str, Any]],
    tracked: dict[str, set[str]],
) -> tuple[dict[str, dict[str, Any] | None], dict[str, dict[str, Any]]]:
    """One index view for both the window totals and pending settlements.

    Grade and release from the same snapshot and the same clock; a usage row
    that lands later simply leaves the hold in place until the next
    consistent read. Each window flag below is derived from the instant the
    totals used, so a run cannot be "inside" one view and "outside" another.
    """
    snapshot = _spend_snapshot(runtime_root, goal_id)
    current = now_utc()
    windows = {
        str(rule.get("window")) for rule in rules if rule.get("window")
    }
    return (
        _observe_for_rules(snapshot, runtime_root, goal_id, rules, now=current),
        _visible_from_snapshot(snapshot, tracked, windows, now=current),
    )


def _visible_from_snapshot(
    snapshot: Any, tracked: dict[str, set[str]], windows: set[str],
    now: Any = None,
) -> dict[str, dict[str, Any]]:
    """Usage rows the loaded snapshot holds for tracked runs.

    A settled reservation releases headroom only once the run's own row is
    visible with the settled amount; until then the caller keeps the hold.
    Each row also records whether it is still inside the rule windows the
    totals were measured in: a run older than the window is not part of that
    rule's total, so its hold must not keep occupying headroom forever. Only
    pending settlement run ids are tracked, so the payload stays bounded.
    """
    if not tracked or snapshot is None or snapshot is _UNREADABLE_SNAPSHOT:
        return {}
    current = now if now is not None else now_utc()
    cutoffs = {window: _window_cutoff(current, window) for window in windows}
    visible: dict[str, dict[str, Any]] = {}
    known_owners: dict[str, str] = {}
    for record in snapshot.records:
        # State-refresh rows carry the Turn identity as ``turn_instance_id``;
        # older/host-native rows use ``run_id``. Both identify the usage row a
        # Turn reservation settles against.
        run_id = record.get("run_id") or record.get("turn_instance_id")
        settlement_identity = record.get("settlement_identity")
        if not run_id and isinstance(settlement_identity, Mapping):
            run_id = settlement_identity.get("turn_instance_id")
        if not isinstance(run_id, str) or run_id not in tracked:
            continue
        # A writeback can identify the run before the Host reports usage.
        # Retain explicit claims even if a row has no usable sample.
        prior = visible.get(run_id)
        if prior and prior.get("owner_conflict"):
            continue
        owners = _run_owners(record)
        if owners:
            owner = known_owners.setdefault(run_id, owners[0])
            if len(owners) > 1 or owner != owners[0]:
                visible[run_id] = {"owner_conflict": True}
                continue
        try:
            sample = collect_usage_for_run(record)
        except UsageRowError:
            continue
        if sample is None:
            continue
        agent_id = owners[0] if owners else None
        if prior is not None and prior.get("agent_id") != agent_id:
            visible[run_id] = {"owner_conflict": True}
            continue
        amounts: dict[str, Any] = {}
        visible[run_id] = amounts
        if agent_id is not None:
            amounts["agent_id"] = agent_id
        if "tokens" in tracked[run_id]:
            amounts["tokens"] = float(sample.input_tokens + sample.output_tokens)
        if "usd" in tracked[run_id] and sample.cost_usd is not None:
            amounts["usd"] = float(sample.cost_usd)
        generated_at = parse_timestamp(record.get("generated_at"))
        if cutoffs and generated_at is not None:
            # An unparseable timestamp leaves the window unmarked; the store
            # then keeps the hold instead of assuming the run is out.
            amounts["windows"] = {
                window: generated_at >= cutoff
                for window, cutoff in cutoffs.items()
            }
    for run_id, owner in known_owners.items():
        entry = visible.setdefault(run_id, {"agent_id": owner})
        if "agent_id" not in entry and not entry.get("owner_conflict"):
            # A separate writeback can veto a foreign settlement but cannot
            # prove that an anonymous usage sample entered an agent total.
            entry["writeback_agent_id"] = owner
    return visible


def _pending_settlement_runs(readback: dict[str, Any]) -> dict[str, set[str]]:
    """Run ids whose settled usage has not yet appeared in the index."""
    tracked: dict[str, set[str]] = {}
    for reservation in readback.get("outstanding_reserved") or []:
        if not isinstance(reservation, dict):
            continue
        run_id = reservation.get("run_id")
        if not run_id or reservation.get("usage_visible") is not False:
            continue
        tracked.setdefault(str(run_id), set()).add(str(reservation.get("unit")))
    return tracked


def _reservation_unit(readback: dict[str, Any], request_id: str | None) -> str | None:
    for reservation in readback.get("outstanding_reserved") or []:
        if isinstance(reservation, dict) and reservation.get("request_id") == request_id:
            unit = reservation.get("unit")
            if isinstance(unit, str):
                return unit
    return None


def _rule_bindings(rules: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Pin each observation to the policy revision it was measured against.

    The reservation write re-reads the current rules under its lock. Passing
    this fingerprint lets that transaction reject an observation read before a
    window change instead of grading the old count against the new window.
    """
    bindings: dict[str, dict[str, Any]] = {}
    for rule in rules:
        agent_id = rule.get("agent_id")
        key = str(agent_id) if agent_id is not None else ""
        bindings.setdefault(key, {
            "revision": rule.get("revision"),
            "window": rule.get("window"),
            "unit": rule.get("unit"),
            "amount": rule.get("amount"),
            "mode": rule.get("mode"),
        })
    return bindings
