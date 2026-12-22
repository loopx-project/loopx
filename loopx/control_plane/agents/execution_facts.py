"""Execution facts behind the worker lifecycle projection: read, never lock.

`executing` has to be backed by something that runs, not by a fresh Todo
timestamp. This module gathers, per agent, the facts LoopX already keeps about
running work, so the agent management projection can derive `executing` and
`unknown` from them instead of from activity age:

- the Turn lane holder record, one per Goal and agent, read through
  `turn_lane_liveness`; a delegated member executes inside its own lane too;
- the delegation worker: an in-flight delegation journal row whose operation
  lock and the delegated Todo's execution slot are held by one live process;
- the task leases on the Goal's open Todos, read from the canonical head,
- active managed turns, grouped by registered agent and Goal.

It writes nothing, takes no lock and keeps no state of its own: every input is
owned elsewhere and this is a bounded read model over them. A fact that cannot
be read is reported as such (`unreadable`, `unavailable`), never as "not
running".
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from importlib import import_module
import json
from pathlib import Path
import re
from typing import Any

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "LOCK_HOLDER_LIVE": ("loopx.file_lock", "LOCK_HOLDER_LIVE"),
    "lock_holder_liveness": ("loopx.file_lock", "lock_holder_liveness"),
    "manager_context_hash": ("loopx.control_plane.collaboration.inbox", "_hash"),
    "read_manager_context_record": ("loopx.control_plane.collaboration.inbox", "_read"),
    "manager_context_root": ("loopx.control_plane.collaboration.inbox", "_root"),
    "BARE_SHA256_PATTERN": ("loopx.control_plane.content_digest", "BARE_SHA256_PATTERN"),
    "read_canonical_todos_if_promoted": (
        "loopx.control_plane.coordination.local_authority",
        "read_canonical_todos_if_promoted",
    ),
    "now_utc": ("loopx.control_plane.runtime.time", "now_utc"),
    "parse_timestamp": ("loopx.control_plane.runtime.time", "parse_timestamp"),
    "normalize_todo_claimed_by": ("loopx.control_plane.todos.contract", "normalize_todo_claimed_by"),
    "TURN_LANE_ABSENT": ("loopx.control_plane.turn_driver.lane_fence", "TURN_LANE_ABSENT"),
    "TURN_LANE_DEAD": ("loopx.control_plane.turn_driver.lane_fence", "TURN_LANE_DEAD"),
    "TURN_LANE_FOREIGN_HOST": ("loopx.control_plane.turn_driver.lane_fence", "TURN_LANE_FOREIGN_HOST"),
    "TURN_LANE_LIVE": ("loopx.control_plane.turn_driver.lane_fence", "TURN_LANE_LIVE"),
    "TURN_LANE_RELEASED": ("loopx.control_plane.turn_driver.lane_fence", "TURN_LANE_RELEASED"),
    "TURN_LANE_UNREADABLE": ("loopx.control_plane.turn_driver.lane_fence", "TURN_LANE_UNREADABLE"),
    "turn_lane_liveness": ("loopx.control_plane.turn_driver.lane_fence", "turn_lane_liveness"),
    "turn_lane_target": ("loopx.control_plane.turn_driver.lane_fence", "turn_lane_target"),
    "lease_expires_at": ("loopx.control_plane.work_items.task_lease", "lease_expires_at"),
    "normalize_goal_id": ("loopx.control_plane.work_items.task_lease", "normalize_goal_id"),
    "TaskLeaseError": ("loopx.control_plane.work_items.local_lease_record", "TaskLeaseError"),
    "LEASE_STATUS_UNAVAILABLE": (
        "loopx.control_plane.agents.management_projection",
        "LEASE_STATUS_UNAVAILABLE",
    ),
    "projected_agent_goals": (
        "loopx.control_plane.agents.management_projection",
        "projected_agent_goals",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    if name == "_LANE_PRECEDENCE":
        return (
            _resolve("TURN_LANE_LIVE"),
            _resolve("TURN_LANE_FOREIGN_HOST"),
            _resolve("TURN_LANE_UNREADABLE"),
            _resolve("TURN_LANE_DEAD"),
            _resolve("TURN_LANE_RELEASED"),
            _resolve("TURN_LANE_ABSENT"),
        )
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS) | {"_LANE_PRECEDENCE"})

LEASE_STATUS_ACTIVE = "active"
_LANE_HOLDER_FIELDS = ("host", "pid", "acquired_at")
_MANAGED_SESSION_ACTIVE_TURN_STATUSES = frozenset({"queued", "starting", "running"})
_MANAGED_SESSION_MAX_ACTIVE_AGE = timedelta(hours=2)
_SAFE_SESSION_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
# Observations that still have a transition in the delegation owner
# (`loopx/control_plane/collaboration/delegation.ts`); `accepted` and `rejected`
# are final, and an unlisted status is not evidence of a running worker.
_DELEGATION_IN_FLIGHT_STATUSES = frozenset({"prepared", "running", "turn_returned"})


def _lane_rank(state: str) -> int:
    precedence = _resolve("_LANE_PRECEDENCE")
    return precedence.index(state) if state in precedence else len(precedence)


def _lease_rank(lease: Mapping[str, Any]) -> int:
    """Uncertainty on any open Todo cannot be hidden by another lease."""

    status = lease.get("status")
    if status == _resolve("LEASE_STATUS_UNAVAILABLE"):
        return 0
    if status == LEASE_STATUS_ACTIVE:
        return 1 if lease.get("expired") is False else 2
    return 3


def _lane_fact(runtime_root: Path, *, goal_id: str, agent_id: str) -> dict[str, Any]:
    target = _resolve("turn_lane_target")(
        runtime_root=runtime_root,
        goal_id=goal_id,
        plan={"turn_envelope": {"agent_id": agent_id}},
    )
    liveness = _resolve("turn_lane_liveness")(target)
    fact: dict[str, Any] = {"lane": liveness["state"]}
    holder = {
        key: liveness["holder"][key]
        for key in _LANE_HOLDER_FIELDS
        if liveness["holder"].get(key) not in (None, "")
    }
    if holder:
        fact["lane_holder"] = holder
    return fact


def _same_process(holder: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    return bool(holder.get("host")) and all(holder.get(key) == other.get(key) for key in ("host", "pid"))


def _delegation_worker_agents(
    runtime_root: Path, *, goal_id: str, requesters: Iterable[str]
) -> set[str]:
    """Delegated members whose worker is executing their Todo right now.

    A journal row lives under its Goal and requester, so only this Goal's
    requesters are read. The worker holds the row's operation lock and, nested
    inside it, the execution slot of the delegated Todo, in one process. Two
    live holders are two facts until they are the same process: readers and
    result adoption hold an operation lock briefly, so a re-bound Todo can show
    a live reader on an old operation while another operation's worker holds
    the slot. A slot therefore attributes to at most one operation: in flight,
    held by the slot's own process, and the latest such operation to be taken
    before the slot. An operation with no further transition (see
    ``delegation.ts``) is never a worker, whoever holds its lock.
    """

    store = _resolve("manager_context_root")(runtime_root)
    hash_fn = _resolve("manager_context_hash")
    sha_pattern = _resolve("BARE_SHA256_PATTERN")
    holder_liveness = _resolve("lock_holder_liveness")
    parse_ts = _resolve("parse_timestamp")
    live_state = _resolve("LOCK_HOLDER_LIVE")
    read_record = _resolve("read_manager_context_record")
    normalize_claimed = _resolve("normalize_todo_claimed_by")
    candidates: dict[Path, list[tuple[datetime, str, Mapping[str, Any]]]] = {}
    for requester in dict.fromkeys(requesters):
        journal = store / "executions" / hash_fn([goal_id, requester])
        try:
            rows = sorted(journal.glob("*.json")) if journal.is_dir() else []
        except OSError:
            continue
        for path in rows:
            if not sha_pattern.fullmatch(path.stem) or path.is_symlink() or not path.is_file():
                continue
            liveness, holder = holder_liveness(path)
            acquired_at = parse_ts(holder.get("acquired_at"))
            if liveness != live_state or acquired_at is None:
                continue
            try:
                row = read_record(path)
                binding = row["identity"]["binding"]
                member, todo_id = binding["agent_id"], binding["todo_id"]
                slot = store / "execution-slots" / hash_fn([goal_id, todo_id])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            agent_id = normalize_claimed(member)
            if agent_id and row.get("status") in _DELEGATION_IN_FLIGHT_STATUSES:
                candidates.setdefault(slot, []).append((acquired_at, agent_id, holder))
    active: set[str] = set()
    for slot, operations in candidates.items():
        liveness, slot_holder = holder_liveness(slot)
        slot_acquired_at = parse_ts(slot_holder.get("acquired_at"))
        if liveness != live_state or slot_acquired_at is None:
            continue
        owned = [
            (acquired_at, agent_id)
            for acquired_at, agent_id, holder in operations
            if _same_process(holder, slot_holder) and acquired_at <= slot_acquired_at
        ]
        if not owned:
            continue
        latest = max(acquired_at for acquired_at, _agent in owned)
        agents = {agent_id for acquired_at, agent_id in owned if acquired_at == latest}
        # A tie between members cannot name the worker; fail closed on it.
        if len(agents) == 1:
            active |= agents
    return active


def _open_todo_leases(
    runtime_root: Path, *, goal_id: str, todo_ids: set[str]
) -> list[Mapping[str, Any]] | None:
    """Read the selected leases, or return ``None`` when authority is unreadable."""

    try:
        canonical = _resolve("read_canonical_todos_if_promoted")(
            runtime_root=runtime_root, goal_id=goal_id, include_leases=True,
            lease_todo_ids=todo_ids,
        )
    except (OSError, RuntimeError, ValueError):
        return None
    return list(canonical["leases"])


def _lease_fact(lease: Mapping[str, Any], *, at: datetime) -> dict[str, Any]:
    status = str(lease.get("status") or "").strip().lower() or "unknown"
    fact: dict[str, Any] = {"status": status}
    if status == LEASE_STATUS_ACTIVE:
        expires_at = _resolve("lease_expires_at")(dict(lease))
        # An active lease whose expiry cannot be read is not proven current.
        fact["expired"] = not (expires_at is not None and expires_at > at)
    return fact


def _merge_lane(row: dict[str, Any], fact: Mapping[str, Any]) -> None:
    if _lane_rank(fact["lane"]) < _lane_rank(row["lane"]):
        row.pop("lane_holder", None)
        row.update(fact)


def _merge_lease(row: dict[str, Any], fact: Mapping[str, Any]) -> None:
    if "lease" not in row or _lease_rank(fact) < _lease_rank(row["lease"]):
        row["lease"] = dict(fact)


def _read_managed_session_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _managed_chat_session_facts_by_goal(
    runtime_root: Path,
    *,
    goal_ids: set[str],
    at: datetime,
) -> dict[str, dict[str, dict[str, Any]]]:
    """Read Core managed-session metadata in one pass and group liveness facts by goal_id."""
    if not goal_ids:
        return {}
    sessions_dir = runtime_root / "chat" / "sessions"
    try:
        if sessions_dir.is_symlink() or not sessions_dir.is_dir():
            return {}
        entries = list(sessions_dir.iterdir())
    except OSError:
        return {}

    matched_by_goal: dict[
        str,
        list[tuple[bool, float, str, Path, dict[str, Any], str, datetime | None, str | None]],
    ] = {}
    normalize_claimed = _resolve("normalize_todo_claimed_by")
    parse_ts = _resolve("parse_timestamp")
    for session_dir in entries:
        if session_dir.is_symlink() or not session_dir.is_dir():
            continue
        session = _read_managed_session_json(session_dir / "session.json")
        if session is None or session.get("status") == "closed":
            continue
        goal_id = str(session.get("goal_id") or "").strip()
        if goal_id not in goal_ids:
            continue
        agent_id = normalize_claimed(session.get("managed_agent_id"))
        if not agent_id:
            continue
        session_id = str(session.get("session_id") or session_dir.name).strip()
        if session_id != session_dir.name or not _SAFE_SESSION_TOKEN_RE.fullmatch(session_id):
            continue

        raw_activity = str(session.get("last_activity_at") or session.get("updated_at") or "").strip()
        activity_dt = parse_ts(raw_activity) if raw_activity else None
        activity_iso = raw_activity if activity_dt is not None else None
        is_busy = session.get("status") == "busy" and isinstance(session.get("active_turn_id"), str)
        matched_by_goal.setdefault(goal_id, []).append((
            is_busy,
            activity_dt.timestamp() if activity_dt is not None else 0.0,
            session_id,
            session_dir,
            session,
            agent_id,
            activity_dt,
            activity_iso,
        ))

    observed_by_goal: dict[str, dict[str, dict[str, Any]]] = {}
    for goal_id, matched in matched_by_goal.items():
        matched.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        observed: dict[str, dict[str, Any]] = {}
        for _is_busy, _ts, session_id, session_dir, session, agent_id, activity_dt, activity_iso in matched[:256]:
            active = _is_managed_session_turn_running(session_dir, session, activity_dt=activity_dt, at=at)
            _record_managed_session_fact(
                observed,
                agent_id=agent_id,
                session_id=session_id,
                active=active,
                activity_iso=activity_iso,
            )
        observed_by_goal[goal_id] = observed
    return observed_by_goal


def _is_managed_session_turn_running(
    session_dir: Path,
    session: Mapping[str, Any],
    *,
    activity_dt: datetime | None,
    at: datetime,
) -> bool:
    active_turn_id = session.get("active_turn_id")
    if (
        session.get("status") != "busy"
        or not isinstance(active_turn_id, str)
        or not _SAFE_SESSION_TOKEN_RE.fullmatch(active_turn_id)
        or (session_dir / "turns").is_symlink()
    ):
        return False
    turn = _read_managed_session_json(session_dir / "turns" / f"{active_turn_id}.json")
    turn_running = (
        isinstance(turn, dict)
        and turn.get("session_id", session_dir.name) == session_dir.name
        and turn.get("turn_id", active_turn_id) == active_turn_id
        and str(turn.get("status") or "") in _MANAGED_SESSION_ACTIVE_TURN_STATUSES
    )
    return bool(turn_running and activity_dt is not None and (at - activity_dt) <= _MANAGED_SESSION_MAX_ACTIVE_AGE)


def _record_managed_session_fact(
    observed: dict[str, dict[str, Any]],
    *,
    agent_id: str,
    session_id: str,
    active: bool,
    activity_iso: str | None,
) -> None:
    prev = observed.get(agent_id)
    if prev is None:
        observed[agent_id] = {
            "managed_session_active": active,
            "managed_session_activity_at": activity_iso,
            "managed_session_id": session_id,
        }
        return
    if active and not prev.get("managed_session_active"):
        prev["managed_session_active"] = True
        prev["managed_session_id"] = session_id
    prev_iso = prev.get("managed_session_activity_at")
    if activity_iso and (not isinstance(prev_iso, str) or activity_iso > prev_iso):
        prev["managed_session_activity_at"] = activity_iso
        if not prev.get("managed_session_active"):
            prev["managed_session_id"] = session_id


def _merge_managed_session_row(row: dict[str, Any], ms: Mapping[str, Any], goal_id: str) -> None:
    if ms.get("managed_session_active"):
        row.setdefault("managed_session_active_goal_ids", []).append(goal_id)
    if ms.get("managed_session_activity_at"):
        prev_ts = row.get("managed_session_activity_at")
        if not isinstance(prev_ts, str) or str(ms["managed_session_activity_at"]) > prev_ts:
            row["managed_session_activity_at"] = ms["managed_session_activity_at"]
    if ms.get("managed_session_id") and (
        ms.get("managed_session_active") or "managed_session_id" not in row
    ):
        row["managed_session_id"] = ms["managed_session_id"]


def collect_agent_execution_facts(
    *, runtime_root: Path | str | None, status_payload: Mapping[str, Any]
) -> dict[str, dict[str, Any]] | None:
    """Return ``agent_id -> {lane, lane_holder?, delegation_worker_active, lease?}``.

    Agents and Goals are the ones the management projection rows: each Goal's
    registered agents plus its open-Todo claimants. ``None`` means no runtime
    root could be read, which the projection reports as facts not collected,
    never as "nobody is running".
    """

    if runtime_root is None:
        return None
    root = Path(runtime_root)
    if not root.is_dir():
        return None
    facts: dict[str, dict[str, Any]] = {}
    at = _resolve("now_utc")()
    normalize_goal = _resolve("normalize_goal_id")
    lease_err = _resolve("TaskLeaseError")
    absent_lane = _resolve("TURN_LANE_ABSENT")
    unavailable_lease = _resolve("LEASE_STATUS_UNAVAILABLE")
    normalize_claimed = _resolve("normalize_todo_claimed_by")
    normalized_goals: list[tuple[str, Mapping[str, Any]]] = []
    for raw_goal_id, projected in _resolve("projected_agent_goals")(dict(status_payload)).items():
        try:
            goal_id = normalize_goal(raw_goal_id)
        except lease_err:
            continue
        normalized_goals.append((goal_id, projected))
    managed_sessions_by_goal = _managed_chat_session_facts_by_goal(
        root, goal_ids={goal_id for goal_id, _ in normalized_goals}, at=at
    )
    for goal_id, agents in normalized_goals:
        workers = _delegation_worker_agents(
            root,
            goal_id=goal_id,
            requesters=(spelling for work in agents.values() for spelling in work["spellings"]),
        )
        todo_ids = {todo_id for work in agents.values() for todo_id in work["open_todo_ids"]}
        leases = _open_todo_leases(root, goal_id=goal_id, todo_ids=todo_ids) if todo_ids else []
        managed_sessions = managed_sessions_by_goal.get(goal_id, {})
        for agent_id, work in agents.items():
            row = facts.setdefault(
                agent_id, {"lane": absent_lane, "delegation_worker_active": False}
            )
            for spelling in work["spellings"]:
                _merge_lane(row, _lane_fact(root, goal_id=goal_id, agent_id=spelling))
            if agent_id in workers:
                row["delegation_worker_active"] = True
            ms = managed_sessions.get(agent_id)
            if ms:
                _merge_managed_session_row(row, ms, goal_id)
            if leases is None and work["open_todo_ids"]:
                _merge_lease(row, {"status": unavailable_lease})
        for lease in leases or []:
            owner = normalize_claimed(lease.get("owner"))
            if owner is not None and owner in agents:
                _merge_lease(facts[owner], _lease_fact(lease, at=at))
    return facts
