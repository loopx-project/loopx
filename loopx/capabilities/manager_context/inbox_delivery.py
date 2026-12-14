"""Private Inbox delivery shared by Quota commands and managed Turns."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
import json
import os
from pathlib import Path
from secrets import token_hex
from typing import Any

from ...control_plane.turn_driver.codex_context import _locked, _save, _state, captured_file_context_directory

_MAX_INBOX_PAGES = 32


def _checked(page: dict[str, Any]) -> dict[str, Any]:
    if page.get("ok") is not True:
        raise ValueError("Inbox page unavailable")
    for source in (page, page.get("peer_returns", {}), page.get("native_child_results", {})):
        if not isinstance(source, dict) or source.get("unavailable_count") or source.get("scan_complete") is False:
            raise ValueError("incomplete Inbox page")
        if source.get("has_more") and not source.get("next_cursor"):
            raise ValueError("missing Inbox cursor")
    return page


def _next(page: dict[str, Any], section: str) -> str | None:
    if section == "operation_handoffs":
        return page.get("operation_handoff_next_cursor")
    source = page.get(section, {}) if section else page
    return source.get("next_cursor")


def read_pages(read: Callable[..., dict[str, Any]], **parameters: Any) -> list[dict[str, Any]]:
    # Each stream starts on the opening page. Other sections may repeat on a
    # continuation page, so follow only the stream that owns that cursor.
    read = partial(read, **parameters)
    pages = [_checked(read())]
    seen: set[str] = set()
    for section in ("", "peer_returns", "native_child_results", "operation_handoffs"):
        page = pages[0]
        while (cursor := _next(page, section)) is not None:
            if not isinstance(cursor, str) or not cursor or cursor in seen or len(pages) >= _MAX_INBOX_PAGES:
                raise ValueError("invalid or unbounded Inbox cursor")
            seen.add(cursor)
            page = read(operation_cursor=cursor) if section == "operation_handoffs" else read(cursor=cursor)
            pages.append(_checked(page))
    return pages


@dataclass(frozen=True)
class _Checkpoint:
    directory: str

    def load(self) -> dict[str, Any]:
        with _locked(self.directory) as cursor:
            return _state(cursor)

    def replace(self, prior: dict[str, Any], state: dict[str, Any]) -> None:
        with _locked(self.directory) as cursor:
            if _state(cursor) != prior:
                raise ValueError("Inbox read superseded by a newer observation")
            _save(cursor, state)


def _checkpoint(root: Path, *, session: str, goal_instance_id: str | None, goal_id: str, agent_id: str) -> _Checkpoint:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = json.dumps([session, goal_instance_id], separators=(",", ":"))
    return _Checkpoint(captured_file_context_directory(
        root, host="managed_inbox_reads", session=key, goal_id=goal_id, agent_id=agent_id))


def confirm_read(runtime_root: Path, *, session: str, goal_instance_id: str | None,
                 goal_id: str, agent_id: str, turn: str, token: str) -> None:
    """The caller must qualify this native Turn before consuming its single-use offer."""
    checkpoint = _checkpoint(runtime_root / "context-delivery", session=session, goal_instance_id=goal_instance_id,
                             goal_id=goal_id, agent_id=agent_id)
    prior = checkpoint.load()
    offer = prior.get("offer")
    if (not isinstance(offer, dict) or not turn or offer.get("turn") != turn or not token
            or offer.get("token") != token or not isinstance(offer.get("versions"), list)):
        raise ValueError("No matching Inbox read offer for this Turn")
    checkpoint.replace(prior, {"confirmed": offer["versions"]})


@dataclass
class InboxOpening:
    """Present private, complete source pages without changing receipt or task authority."""

    session_id: str | None
    read_confirmation: str | None = None
    confirm_read: Callable[[], None] | None = None

    def opening(
        self, pages: list[dict[str, Any]], *, actor: Mapping[str, object], runtime_root: Path,
        capture: Callable[..., dict[str, Any]], turn: str | None = None,
    ) -> list[dict[str, Any]]:
        """Offer optional old rows only when a current, private source can be selected."""
        from ...control_plane.effect_runtime import effect_runtime_result
        from ...control_plane.turn_driver.native_context_profile import private_capture_supported

        self.confirm_read = self.read_confirmation = None
        instance = actor.get("goal_instance_id")
        if (not self.session_id or actor.get("session_id") != self.session_id
                or not any(p.get("items") or p.get("open_request_summaries")
                           or (p.get("peer_returns") or {}).get("items") for p in pages)
                or (instance is not None and (not isinstance(instance, str) or not instance))
                or not private_capture_supported() or os.environ.get("LOOPX_CONTEXT_DELIVERY") == "off"):
            return pages
        try:
            checkpoint = _checkpoint(
                runtime_root / "context-delivery", session=self.session_id, goal_instance_id=instance,
                goal_id=str(actor["goal_id"]), agent_id=str(actor["agent_id"]))
            prior = checkpoint.load()
            confirmed = prior.get("confirmed", [])
            plan = effect_runtime_result("collaboration.inbox.attention", {"pages": pages, "confirmed": confirmed})
            current = plan["current"]
            view = plan["pages"] or pages
            if plan["history"]:
                source = capture({"pages": pages, "history": plan["history"]}, runtime_root=runtime_root)
                if source.get("available") is False:
                    return pages
                view[0]["previously_read"] = {**plan["earlier"], "index_pointer": "/history",
                                              "sha256": source["sha256"], "select_command": source["select_command"]}
            if plan["unread_count"]:
                token = token_hex(8)
                if turn is None:
                    self.confirm_read = partial(checkpoint.replace, prior, {"confirmed": current})
                else:
                    # A CLI read and its explicit confirmation run in separate processes.
                    offer = {"token": token, "turn": turn, "versions": current}
                    checkpoint.replace(prior, {"confirmed": confirmed, "offer": offer})
                self.read_confirmation = token
                view = [*view[:-1], {**view[-1], "read_confirmation": self.read_confirmation}]
            return view
        except (IndexError, KeyError, OSError, RuntimeError, TypeError, ValueError):
            # Optional presentation must never repeat the scoped read or block a Turn.
            return pages
