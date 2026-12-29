"""Find selected managed revisions independently of the message pagination window."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ...control_plane.effect_runtime import effect_runtime_request_scope
from ...control_plane.turn_driver.loop_controller import progress_identity
from ...control_plane.runtime.time import parse_timestamp
from .file_discovery import FileChatDiscovery
from .managed_retry import (
    ADVANCEMENT_PROGRESS_STEP_PREFIX, _owned_execution, advancement_operation,
    automatic_advancement, completed_native_execution,
)
from .steward_monitor_turns import (
    ADVANCEMENT_ADMISSION_RETRY_SUFFIX,
    ADVANCEMENT_ATTEMPT_SUFFIXES,
    ADVANCEMENT_QUOTA_RETRY_PREFIX,
    is_advancement_attempt_suffix,
)


def latest_intake(history: Sequence[Mapping[str, Any]], digest: str, revision: str | None) -> dict[str, str] | None:
    """Locate a committed review of the same work. Core still checks the ACK."""
    if history:
        latest = history[0]
        match latest.get("loopx_request"), completed_native_execution(latest):
            case (
                {"idle_delegation": {"held_advancement_digest": held, "frontier_revision": str(prior)}},
                {"result_kind": "replan_required", "receipt": {
                    "status": "committed", "lineage": {"replan_obligation_id": str(key)},
                }},
            ) if key and prior and held == digest and revision in (None, prior):
                return {"frontier_revision": prior, "obligation_id": key}
    return None


def _reference(path: Path, turn: Mapping[str, Any]) -> dict[str, Any]:
    ref = _attempt_reference(path, turn)
    if turn.get("_managed_wake_id"):
        # A button press is an alias of the scheduled attempt, never another attempt.
        if not ref:
            ref = {"id": path.stem, "client": turn["client_turn_id"], "unselected": True,
                   "start": parse_timestamp(turn["created_at"])}
        ref["wake"] = turn["_managed_wake_id"]
    return ref


def _attempt_reference(path: Path, turn: Mapping[str, Any]) -> dict[str, Any]:
    # Keep identifiers and timestamps only. Latest receipts and live
    # decisions always come from their original owners.
    client = turn.get("client_turn_id")
    started = parse_timestamp(turn.get("created_at"))
    if not isinstance(client, str) or not started or turn.get("turn_id") != path.stem:
        return {}
    request = turn.get("loopx_request")
    if not isinstance(request, Mapping):
        return {}
    ref = {"id": path.stem, "client": client, "start": started}
    if turn.get("origin") in ("web", "lark", "api") and turn.get("status") == "completed":
        completed = parse_timestamp(turn.get("completed_at")) or started
        return {**ref, "stop_superseder": completed, "owner_input": True}
    result = completed_native_execution(turn) or {}
    if turn.get("_automatic_continuation") is False:
        # This is only a locator. A selected ID cannot prove progress.
        explicit = request.get("todo_id")
        selection = result.get("agent_selection")
        if explicit is None and isinstance(selection, Mapping):
            explicit = selection.get("todo_id")
        return {**ref, "explicit": explicit} if isinstance(explicit, str) else {}
    choices = request.get("advancement_choices")
    if turn.get("_automatic_continuation") is not True:
        # Pre-provenance choices can retain a stop. They cannot establish
        # a limit, a replan or the start of a new segment.
        if ("_automatic_continuation" in turn or not automatic_advancement(turn)
                or not isinstance(choices, dict) or result.get("status") != "stopped"):
            return {}
        ref["retained_only"] = True
    if client.startswith("managed.replan."):
        # A later repair can commit the original journal without changing this immutable reply.
        if result.get("ok") is False and result.get("resume_turn_key") and result.get("journal_observation"):
            return ref
        if result.get("result_kind") == "replan_required" and result.get("status") == "committed":
            # A review of parked work is not an external change to that work.
            if "held_frontier_bypass" in request or "idle_delegation" in request:
                return ref
            completed = parse_timestamp(turn.get("completed_at")) or started
            return {**ref, "stop_superseder": completed}
        return {}
    if not client.startswith("managed.advancement."):
        return {}
    if isinstance(choices, dict):
        selection = result.get("agent_selection")
        todo = selection.get("todo_id") if isinstance(selection, Mapping) else None
        revision = choices.get(todo) if isinstance(todo, str) else None
    else:
        todo = request.get("todo_id")
        revision = ".".join(client.split(".")[1:3])
    if not isinstance(todo, str) or not isinstance(revision, str):
        # A failed choice before selection can still occupy an attempt.
        return {**ref, "unselected": True}
    actor = request.get("actor")
    if (turn.get("_automatic_continuation") is True and result.get("result_kind") == "validated_progress"
            and isinstance(actor, dict) and _owned_execution(
                actor, turn, client.removeprefix("managed."), choices, todo_id=None if choices else todo,
            )):
        ref["progress"] = progress_identity(result)
    return {**ref, "todo": todo, "revision": revision, "choice": choices is not None}


def _references(store: Any, session: str) -> Iterable[dict[str, Any]]:
    from ...chat.ingress_common import read_chat_json
    from ...chat.ingress_discovery import read_strict_turn_state

    directory = store._session_dir(session) / "turns"
    # Reuse Chat's terminal headers. Unrelated bodies (including attachments)
    # never enter the managed scheduler's metadata cache.
    paths = (path for path, row, _ in store._turn_discovery_rows(session, directory, read_chat_json)
             if str(row.get("client_turn_id")).startswith("managed."))
    discovery = getattr(store, "_advancement_discovery", None)
    if not isinstance(discovery, FileChatDiscovery):
        discovery = store._advancement_discovery = FileChatDiscovery()
    with effect_runtime_request_scope():
        yield from (item for _, item in discovery.rows(
            directory, paths, read=lambda p: read_strict_turn_state(p, session_id=session),
            project=_reference, copy_cached=False,
        ) if item)


def wake_turn(store: Any, session: str, operation: str) -> dict[str, Any] | None:
    for ref in _references(store, session):
        if ref.get("wake") == operation:
            turn = store.load_turn(session, ref["id"])
            if not turn or turn.get("_managed_wake_id") != operation:
                raise ValueError("accepted managed Turn is unavailable")
            return turn
    return None


@dataclass
class ManagedHistory:
    """Index automatic requests by the revision that was actually selected."""

    attempt_count: int = 0
    progress: dict[str, tuple[str, str, str, str, str] | None] = field(default_factory=dict)
    last_ordinal: dict[str, tuple[int, str]] = field(default_factory=dict)
    last_quota_ordinal: dict[str, tuple[int, str]] = field(default_factory=dict)
    first: dict[tuple[str, str], datetime] = field(default_factory=dict)
    last: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    last_choice: dict[tuple[str, str], str] = field(default_factory=dict)
    bound_progress: dict[tuple[str, str], list[tuple[datetime, str]]] = field(default_factory=dict)
    explicit: dict[str, list[tuple[datetime, str]]] = field(default_factory=dict)
    replans: list[dict[str, Any]] = field(default_factory=list)
    latest_stop_superseder: datetime | None = None

    def observe_attempt(self, client: str, progress: tuple[str, str, str, str, str] | None) -> None:
        self.attempt_count += 1
        self.progress[client] = None if client in self.progress else progress
        attempt = client.removeprefix("managed.")
        slot, retry, ordinal = attempt.rpartition(ADVANCEMENT_QUOTA_RETRY_PREFIX)
        if retry and is_advancement_attempt_suffix(retry + ordinal):
            self.last_quota_ordinal[slot] = max(self.last_quota_ordinal.get(slot, (0, "")), (len(ordinal), ordinal))
        base, marker, _ = attempt.partition(ADVANCEMENT_PROGRESS_STEP_PREFIX)
        operation = advancement_operation(client, base) if marker else None
        if operation:
            # Canonical decimal strings sort by length then digits. Never use
            # an observed ordinal as a loop bound, allocation or grant.
            digits = operation[len(base) + len(marker):]
            self.last_ordinal[base] = max(self.last_ordinal.get(base, (0, "")), (len(digits), digits))

    def has_later_attempt(self, base: str, step: int) -> bool:
        digits = str(step)
        return self.last_ordinal.get(base, (0, "")) > (len(digits), digits)

    def has_later_quota_retry(self, slot: str, attempt: str) -> bool:
        """Numbered retries follow every admission and precommit attempt of this slot."""
        prefix = slot + ADVANCEMENT_QUOTA_RETRY_PREFIX
        digits = attempt[len(prefix):] if attempt.startswith(prefix) else ""
        return self.last_quota_ordinal.get(slot, (0, "")) > (len(digits), digits)

    def unretried_progress(self, operation: str) -> tuple[str, str, str, str, str] | None:
        if operation in self.last_quota_ordinal:
            return None
        return self.progress.get("managed." + operation)

    def retry_progress(
        self, operation: str, precommit: str,
    ) -> tuple[tuple[str, str, str, str, str] | None, tuple[str, ...]]:
        """Locate committed progress and any intervening admission that must be reread."""
        if ("managed." + precommit not in self.progress
                or "managed." + operation + ADVANCEMENT_ADMISSION_RETRY_SUFFIX in self.progress):
            return None, ()
        admission = precommit + ADVANCEMENT_ADMISSION_RETRY_SUFFIX
        nested = admission if "managed." + admission in self.progress else None
        quota = self.last_quota_ordinal.get(operation)
        if nested and not quota:
            return None, ()  # The admission supersedes the precommit result.
        token = operation + ADVANCEMENT_QUOTA_RETRY_PREFIX + quota[1] if quota else precommit
        parents = (operation, precommit, nested) if nested else (operation, precommit)
        return self.progress.get("managed." + token), parents

    def missing_attempt_is_gap(self, base: str, step: int, candidate: str) -> bool:
        """A later slot or an existing retry rules out a fresh dispatch."""
        if self.has_later_attempt(base, step):
            return True
        if any("managed." + candidate + suffix in self.progress for suffix in ADVANCEMENT_ATTEMPT_SUFFIXES):
            return True
        slot = base + (f"{ADVANCEMENT_PROGRESS_STEP_PREFIX}{step}" if step else "")
        return self.has_later_quota_retry(slot, candidate)

    def prior_progress(
        self, actor: Mapping[str, Any], base: str, todo_ids: set[str],
    ) -> dict[int, tuple[str, str]]:
        """Collapse only the verified prefix. Re-read the latest slot of each Todo.

        Never infer coverage from a high ordinal. Gaps, recoveries, retries and
        stops keep the normal ordered readback from that point onward.
        """
        latest: dict[str, int] = {}
        prefix: dict[int, tuple[str, str]] = {}
        for step in range(len(self.progress)):
            operation = base + (f"{ADVANCEMENT_PROGRESS_STEP_PREFIX}{step}" if step else "")
            item = self.unretried_progress(operation)
            if not item:
                break
            goal, agent, todo, turn, effect = item
            if goal != actor.get("goal_id") or agent != actor.get("agent_id") or todo not in todo_ids:
                break
            latest[todo] = step
            prefix[step] = turn, effect
        for step in latest.values():
            del prefix[step]
        return prefix

    def explicit_before(self, todo: str, following: Mapping[str, Any] | None) -> str | None:
        """Latest same-task observation in this interval. Never cross the next admitted slot."""
        return self._before(self.explicit.get(todo, ()), following)

    def bound_before(self, todo: str, revision: str, following: Mapping[str, Any] | None) -> str | None:
        return self._before(self.bound_progress.get((todo, revision), ()), following)

    @staticmethod
    def _before(rows: Sequence[tuple[datetime, str]], following: Mapping[str, Any] | None) -> str | None:
        end = parse_timestamp(following.get("created_at")) if following is not None else None
        if following is not None and end is None:
            return None
        for started, key in reversed(rows):
            if end is None or started < end:
                return key
        return None

    def earlier_choices(self, store: Any, session: str, revisions: Mapping[str, str]) -> Iterable[dict[str, Any]]:
        """Stream the original selected Turn per current revision, independent of the Chat page."""
        for pair in revisions.items():
            if key := self.last_choice.get(pair):
                prior = store.load_turn(session, key)
                if not prior or prior.get("turn_id") != key:
                    raise ValueError("selected automatic Turn is unavailable")
                yield prior


def managed_history(
    store: Any, session: str, revisions: Mapping[str, str] | None, *, active: str | None = None,
) -> ManagedHistory:
    index = ManagedHistory()
    if revisions == {} or not hasattr(type(store), "_turn_discovery_rows"):
        return index
    for item in sorted(_references(store, session), key=lambda ref: (ref["start"], ref["id"])):
        if item["id"] == active:
            continue
        superseder = item.get("stop_superseder")
        if isinstance(superseder, datetime):
            if index.latest_stop_superseder is None or superseder > index.latest_stop_superseder:
                index.latest_stop_superseder = superseder
        if item.get("owner_input"):
            continue
        client = item["client"]
        if client.startswith("managed.advancement."):
            index.observe_attempt(client, item.get("progress"))
        if item.get("unselected"):
            continue
        if "explicit" in item:
            index.explicit.setdefault(item["explicit"], []).append((item["start"], item["id"]))
        elif "todo" not in item:
            index.replans.append(item)
        elif revisions is None or item["todo"] in revisions:
            pair = (item["todo"], item["revision"])
            if item["choice"]:
                index.last_choice[pair] = item["id"]
            elif item.get("progress"):
                index.bound_progress.setdefault(pair, []).append((item["start"], item["id"]))
            if not item.get("retained_only"):
                index.first.setdefault(pair, item["start"])
                index.last[pair] = item
    return index
