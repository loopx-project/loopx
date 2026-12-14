"""Find selected managed revisions independently of the message pagination window."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ...control_plane.runtime.time import parse_timestamp
from .file_discovery import FileChatDiscovery
from .managed_retry import automatic_advancement, completed_native_execution


def _reference(path: Path, turn: Mapping[str, Any]) -> dict[str, Any]:
    # Discovery keeps identifiers and time only. Callers must read the full
    # current Turn and verify its ownership before using any receipt.
    client = turn.get("client_turn_id")
    started = parse_timestamp(turn.get("created_at"))
    if not isinstance(client, str) or not started or turn.get("turn_id") != path.stem:
        return {}
    request = turn.get("loopx_request")
    if not isinstance(request, Mapping):
        return {}
    ref = {"id": path.stem, "client": client, "start": started}
    result = completed_native_execution(turn) or {}
    if turn.get("_automatic_continuation") is False:
        # A later manual stop shadows any earlier recovery, even when the
        # user let the agent select the task. Selection alone cannot grant
        # credit for an explicit advance.
        explicit = request.get("todo_id")
        if explicit is None and result.get("status") == "stopped":
            selection, receipt = result.get("agent_selection"), result.get("receipt")
            lineage = receipt.get("lineage") if isinstance(receipt, Mapping) else None
            if (isinstance(selection, Mapping) and selection.get("host_invoked") is True
                    and isinstance(lineage, Mapping) and selection.get("todo_id") == lineage.get("todo_id")):
                explicit = selection.get("todo_id")
        return {**ref, "explicit": explicit} if isinstance(explicit, str) else {}
    choices = request.get("advancement_choices")
    if turn.get("_automatic_continuation") is not True:
        # Pre-provenance choices can retain a stop. They cannot establish
        # a limit, a review or the start of a new segment.
        if ("_automatic_continuation" in turn or not automatic_advancement(turn)
                or not isinstance(choices, dict) or result.get("status") != "stopped"):
            return {}
        ref["retained_only"] = True
    if client.startswith("managed.replan."):
        # A later repair can commit the original journal without changing this immutable reply.
        if result.get("ok") is False and result.get("resume_turn_key") and result.get("journal_observation"):
            return ref
        return ref if result.get("result_kind") == "replan_required" and result.get("status") == "committed" else {}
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
        return {}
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
    for _, item in discovery.rows(
        directory, paths, read=lambda p: read_strict_turn_state(p, session_id=session),
        project=_reference, copy_cached=False,
    ):
        if item:
            yield item


@dataclass
class ManagedHistory:
    """Index automatic requests by the revision that was actually selected."""

    first: dict[tuple[str, str], datetime] = field(default_factory=dict)
    last: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    last_choice: dict[tuple[str, str], str] = field(default_factory=dict)
    explicit: dict[str, list[tuple[datetime, str]]] = field(default_factory=dict)
    reviews: list[dict[str, Any]] = field(default_factory=list)

    def explicit_before(self, todo: str, following: Mapping[str, Any] | None) -> str | None:
        """Latest same-task observation in this interval. Never cross the next admitted slot."""
        end = parse_timestamp(following.get("created_at")) if following is not None else None
        if following is not None and end is None:
            return None
        for started, key in reversed(self.explicit.get(todo, ())):
            if end is None or started < end:
                return key
        return None

    def earlier_choices(
        self, store: Any, session: str, revisions: Mapping[str, str], window: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Supplement retained waits only. This must never extend a recovery window."""
        visible = {row["turn_id"] for row in window}
        older = []
        for pair in revisions.items():
            key = self.last_choice.get(pair)
            if key and key not in visible:
                prior = store.load_turn(session, key)
                if not prior or prior.get("turn_id") != key:
                    raise ValueError("selected automatic Turn is unavailable")
                older.append(prior)
        return older


def managed_history(
    store: Any, session: str, revisions: Mapping[str, str] | None, *, active: str | None = None,
) -> ManagedHistory:
    index = ManagedHistory()
    if revisions == {} or not hasattr(type(store), "_turn_discovery_rows"):
        return index
    for item in sorted(_references(store, session), key=lambda ref: (ref["start"], ref["id"])):
        if item["id"] == active:
            continue
        if "explicit" in item:
            index.explicit.setdefault(item["explicit"], []).append((item["start"], item["id"]))
        elif "todo" not in item:
            index.reviews.append(item)
        elif revisions is None or item["todo"] in revisions:
            pair = (item["todo"], item["revision"])
            if item["choice"]:
                index.last_choice[pair] = item["id"]
            if not item.get("retained_only"):
                index.first.setdefault(pair, item["start"])
                index.last[pair] = item
    return index
