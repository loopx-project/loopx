"""Thin Python dispatcher over the TypeScript Turn store owner."""
from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Any, Iterator

from .event_cache import recover_completing_turns
from .ingress_common import as_dict, chat_store_transact, store_cache_dropper


class ChatTurnCompletionMixin:
    """Turn readback, mutation, interrupt, and completion publication helpers."""

    def load_turn(self, session_id: str, turn_id: str) -> dict[str, Any] | None:
        raw = chat_store_transact(
            self.root.parent, "turn.load", {"session_id": session_id, "turn_id": turn_id},
        ).get("turn")
        return as_dict(raw) if isinstance(raw, dict) else None

    def collaboration_turns(self, session_id: str, turn_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Fetch only the carrier fields needed for collaboration readback."""
        return self._page_turns(session_id, turn_ids, feedback=False)

    def feedback_turns(self, session_id: str, turn_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Private proof inputs for generated answers, never a public history payload."""
        return self._page_turns(session_id, turn_ids, feedback=True)

    def _page_turns(self, session_id: str, turn_ids: list[str], *, feedback: bool) -> dict[str, dict[str, Any]]:
        size = 16 if feedback else 200
        found = {}
        for start in range(0, len(turn_ids), size):
            keys = turn_ids[start:start + size]
            rows = chat_store_transact(self.root.parent, "turn.history", {
                "session_id": session_id, "turn_ids": keys, ("feedback" if feedback else "collaboration"): True,
            }).get("turns")
            if not isinstance(rows, list) or len(rows) != len(keys):
                raise ValueError("incomplete Turn history")
            for key, row in zip(keys, rows, strict=True):
                if row is not None and (not isinstance(row, dict) or row.get("turn_id") != key):
                    raise ValueError("invalid Turn history")
                found[key] = row or {}
        return found

    def history_turns(self, session_id: str, messages: list[dict], active_turn_id: str | None) -> list[dict]:
        ids = [row["turn_id"] for row in messages if row.get("role") == "user"
               and row.get("origin") == "native_loopx" and row.get("session_id", session_id) == session_id
               and row.get("turn_id") and row["turn_id"] != active_turn_id]
        if not ids:
            return []
        result = chat_store_transact(self.root.parent, "turn.history", {"session_id": session_id, "turn_ids": ids})
        return result["turns"]

    def history_turns_with_total(
        self, session_id: str, messages: list[dict], active_turn_id: str | None,
    ) -> tuple[list[dict], int | None]:
        ids = [row["turn_id"] for row in messages if row.get("role") == "user"
               and row.get("origin") == "native_loopx" and row.get("session_id", session_id) == session_id
               and row.get("turn_id") and row["turn_id"] != active_turn_id]
        params: dict[str, Any] = {"session_id": session_id, "turn_ids": ids}
        if active_turn_id:
            params["active_turn_id"] = active_turn_id
        result = chat_store_transact(self.root.parent, "turn.history", params)
        raw_total = result.get("native_turn_total")
        total = raw_total if isinstance(raw_total, int) and not isinstance(raw_total, bool) and raw_total >= 0 else None
        return result["turns"], total

    def previous_reply_turn(self, session_id: str, *, before_turn_id: str | None = None) -> dict[str, Any] | None:
        return next(self.previous_reply_turns(session_id, before_turn_id=before_turn_id, limit=1), None)

    def previous_reply_turns(
        self, session_id: str, *, before_turn_id: str | None = None, errors_only: bool = False,
        limit: int | None = None,
    ) -> Iterator[dict[str, Any]]:
        """Bound the adjacent reply window in the TypeScript store before loading Turn files."""
        turns = chat_store_transact(
            self.root.parent, "turn.previous_replies",
            {"session_id": session_id, "before_turn_id": before_turn_id, "errors_only": errors_only, "limit": limit},
        ).get("turns")
        if isinstance(turns, list):
            yield from (item for item in turns if isinstance(item, dict))

    def native_result(self, session_id: str, turn_id: str) -> dict[str, Any]:
        """Private provider facts, outside public Turn/event projections."""
        from ..control_plane.collaboration.source_chat_observation import _opaque_id, _read_json

        session = self._session_dir(session_id)
        path = session / "native-results" / f"{_opaque_id(turn_id, field='turn_id')}.json"
        if session.is_symlink() or path.parent.is_symlink() or path.is_symlink():
            return {}
        return _read_json(path)

    def retain_native_result(
        self, session_id: str, turn_id: str, result: dict[str, Any], *, completed_turn: dict[str, Any] | None = None,
    ) -> None:
        """Freeze one immutable native invocation result in the TypeScript store."""
        chat_store_transact(
            self.root.parent, "turn.retain_native_result",
            {"session_id": session_id, "turn_id": turn_id, "result": result, "completed_turn": completed_turn},
            held_lock_paths=(self._turn_path(session_id, turn_id),),
            number_source={"result": result, "completed_turn": completed_turn},
        )

    def checkpoint_turn_progress(
        self, session_id: str, turn_id: str, progress: dict[str, Any], *, force: bool,
    ) -> bool:
        result = chat_store_transact(
            self.root.parent, "turn.checkpoint_progress",
            {"session_id": session_id, "turn_id": turn_id, "force": force, "progress": progress},
            held_lock_paths=(self._turn_path(session_id, turn_id), self._session_path(session_id)),
        )
        if result["deferred"] is True and not force:
            return False
        if result["deferred"] is not False:
            raise ValueError("invalid Turn progress acknowledgement")
        return True

    def update_turn(
        self, session_id: str, turn_id: str, *, expected_statuses: set[str] | None = None, **changes: Any,
    ) -> dict[str, Any] | None:
        change_dict = dict(changes)
        raw = chat_store_transact(
            self.root.parent, "turn.update",
            {
                "session_id": session_id, "turn_id": turn_id,
                "expected_statuses": sorted(expected_statuses) if expected_statuses is not None else None,
                "changes": change_dict,
            },
            held_lock_paths=(self._turn_path(session_id, turn_id),), number_source=change_dict,
        ).get("turn")
        return as_dict(raw) if isinstance(raw, dict) else None

    def begin_turn_interrupt(
        self, session_id: str, turn_id: str, *, expected_statuses: set[str],
    ) -> dict[str, Any] | None:
        """Record stop intent and enter ``interrupting`` atomically in TypeScript."""
        self.flush_events(session_id, turn_id)
        raw = chat_store_transact(
            self.root.parent, "turn.begin_interrupt",
            {"session_id": session_id, "turn_id": turn_id, "expected_statuses": sorted(expected_statuses)},
            held_lock_paths=(self._turn_path(session_id, turn_id),), drop_cache=store_cache_dropper(self),
        ).get("turn")
        return as_dict(raw) if isinstance(raw, dict) else None

    def finalize_managed_turn_completion(
        self, session_id: str, turn_id: str, *, coordination_runtime_root: Path | None = None,
    ) -> dict[str, Any] | None:
        """Publish a reserved managed completion atomically in TypeScript."""
        from . import store as chat_store

        self.flush_events(session_id, turn_id)
        current = self.load_turn(session_id, turn_id)
        if current is None:
            raise KeyError("chat turn was not found")
        verified_native: dict[str, Any] | None = None
        if current.get("status") == "completing" and (req := chat_store.scheduled_task_completion_request(current)) is not None:
            from ..capabilities.native_chat.steward_turn_common import committed_steward_result_matches_request

            native = current["response"]["native_loopx"]
            if coordination_runtime_root is None or not committed_steward_result_matches_request(
                native, req, runtime_root=coordination_runtime_root,
            ):
                return None
            verified_native = native
        resp = chat_store_transact(
            self.root.parent, "turn.finalize_managed_completion",
            {"session_id": session_id, "turn_id": turn_id, "verified_scheduled_native": verified_native},
            held_lock_paths=(self._session_path(session_id), self._turn_path(session_id, turn_id)),
            number_source={"verified_scheduled_native": verified_native} if verified_native is not None else None,
            drop_cache=store_cache_dropper(self),
        )
        raw = resp.get("turn")
        turn = as_dict(raw) if isinstance(raw, dict) else None
        if (
            turn is not None and resp.get("finalized_now") is True
            and coordination_runtime_root is not None and turn.get("origin") == "web"
            and not turn.get("loopx_execution")
        ):
            with suppress(Exception):
                from ..capabilities.turn_memory.hooks import capture_direct_chat

                capture_direct_chat(
                    coordination_runtime_root, self.load_session(session_id) or {}, turn,
                    lambda: self._paged_history_messages(session_id, copy_cached=False),
                )
        return turn

    def finalize_turn_completion(
        self, session_id: str, turn_id: str, *, coordination_runtime_root: Path | None = None,
    ) -> dict[str, Any] | None:
        turn = self.load_turn(session_id, turn_id)
        if turn is None:
            raise KeyError("chat turn was not found")
        if turn.get("completion_id"):
            return self.finalize_attached_turn_completion(session_id, turn_id)
        return self.finalize_managed_turn_completion(session_id, turn_id, coordination_runtime_root=coordination_runtime_root)

    def _recover_turn_completions(self) -> None:
        recover_completing_turns(self)

    def finalize_attached_turn_completion(self, session_id: str, turn_id: str) -> dict[str, Any] | None:
        """Publish a reserved attached completion atomically in TypeScript."""
        self.flush_events(session_id, turn_id)
        raw = chat_store_transact(
            self.root.parent, "turn.finalize_attached_completion",
            {"session_id": session_id, "turn_id": turn_id},
            held_lock_paths=(self._session_path(session_id), self._turn_path(session_id, turn_id)),
            drop_cache=store_cache_dropper(self),
        ).get("turn")
        return as_dict(raw) if isinstance(raw, dict) else None

    def complete_attached_turn(
        self, session_id: str, turn_id: str, *, claim_id: str, completion_id: str,
        response: dict[str, Any], agent_message: str,
    ) -> tuple[dict[str, Any], bool]:
        """Reserve and finalize one duplicate-safe attached-host completion in TypeScript."""
        self.flush_events(session_id, turn_id)
        result = chat_store_transact(
            self.root.parent, "turn.complete_attached",
            {
                "session_id": session_id, "turn_id": turn_id, "claim_id": claim_id,
                "completion_id": completion_id, "response": response, "agent_message": agent_message,
            },
            held_lock_paths=(self._session_path(session_id), self._turn_path(session_id, turn_id)),
            number_source=response, drop_cache=store_cache_dropper(self),
        )
        return as_dict(result.get("turn")), bool(result.get("created"))
