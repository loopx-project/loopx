"""Turn lifecycle, interruption, and completion methods for ChatSessionStore."""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Any, Iterator

from . import resolve_attached_completion_replay
from .event_cache import recover_completing_turns
from .journal import decode_chat_journal
from ..control_plane.collaboration.source_chat_observation import (
    CHAT_TURN_SCHEMA_VERSION,
    _opaque_id,
    _read_json,
)


def _store_module():
    from . import store as chat_store
    return chat_store


def _atomic_write_json(path: Path, payload: dict[str, Any], *, preserve_mode: bool = False) -> None:
    _store_module()._atomic_write_json(path, payload, preserve_mode=preserve_mode)


def _utc_now() -> str:
    return _store_module().utc_now()


def _scheduled_task_completion_request(turn: dict[str, Any]) -> dict[str, Any] | None:
    return _store_module().scheduled_task_completion_request(turn)


class ChatTurnCompletionMixin:
    """Turn readback, mutation, interrupt, and completion publication helpers."""

    def load_turn(self, session_id: str, turn_id: str) -> dict[str, Any] | None:
        payload = _read_json(self._turn_path(session_id, turn_id))
        return payload if payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION else None

    def previous_reply_turn(
        self, session_id: str, *, before_turn_id: str | None = None,
    ) -> dict[str, Any] | None:
        return next(self.previous_reply_turns(session_id, before_turn_id=before_turn_id), None)

    def previous_reply_turns(
        self, session_id: str, *, before_turn_id: str | None = None, errors_only: bool = False,
    ) -> Iterator[dict[str, Any]]:
        """Read adjacent replies newest first. The bounded journal tail is only an index."""
        terminal_role = "error" if errors_only else "agent"
        try:
            with (self._session_dir(session_id) / "messages.jsonl").open("rb") as stream:
                offset = max(0, stream.seek(0, 2) - 512 * 1024)
                stream.seek(offset)
                data = stream.read(512 * 1024 + 1)
            if len(data) > 512 * 1024 or not data.endswith(b"\n"):
                return
            lines = data[:-1].split(b"\n")
            if offset:
                del lines[:1]  # May start inside a record.
            rows = decode_chat_journal(lines, strict=True)
            end = len(rows)
            if before_turn_id is not None:
                # Stop at the request, including when the later Turn failed.
                end = next((i for i, row in enumerate(rows) if row.get("turn_id") == before_turn_id), 0)
                if not end or rows[end].get("role") != "user":
                    return
            while end and rows[end - 1].get("role") == terminal_role:
                turn_id = rows[end - 1].get("turn_id")
                if not isinstance(turn_id, str) or not turn_id:
                    return
                turn = self.load_turn(session_id, turn_id)
                if not turn or turn.get("turn_id") != turn_id or turn.get("session_id") != session_id:
                    return
                yield turn
                end -= 1
                while end and rows[end - 1].get("turn_id") == turn_id and rows[end - 1].get("role") == terminal_role:
                    end -= 1
                if not end or rows[end - 1].get("turn_id") != turn_id or rows[end - 1].get("role") != "user":
                    return
                end -= 1
        except (OSError, ValueError, RecursionError):
            return

    def native_result(self, session_id: str, turn_id: str) -> dict[str, Any]:
        """Private provider facts, outside public Turn/event projections."""
        token = _opaque_id(turn_id, field="turn_id")
        return _read_json(self._session_dir(session_id) / "native-results" / f"{token}.json")

    def retain_native_result(self, session_id: str, turn_id: str, result: dict[str, Any], *,
                             completed_turn: dict[str, Any] | None = None) -> None:
        """Freeze once; a completed backfill requires the exact unchanged Turn.

        The automatic recovery owner first verifies the original native proof
        and current source.
        """
        with self._locked_turn_path(session_id, turn_id, "retain_native_result"):
            turn = self.load_turn(session_id, turn_id)
            if completed_turn is not None:
                if turn != completed_turn or turn is None or turn.get("status") != "completed":
                    raise ValueError("the original completed Turn changed")
            elif turn is None or turn.get("status") != "running":
                return
            if not result.get("upstream_turn_id") or result["upstream_turn_id"] != turn.get("upstream_turn_id"):
                raise ValueError("native result belongs to another invocation")
            token = _opaque_id(turn_id, field="turn_id")
            path = self._session_dir(session_id) / "native-results" / f"{token}.json"
            if path.exists():
                if _read_json(path) != result:
                    raise ValueError("the original native result is immutable")
                return
            path.parent.mkdir(mode=0o700, exist_ok=True)
            _atomic_write_json(path, result)

    def update_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        expected_statuses: set[str] | None = None,
        **changes: Any,
    ) -> dict[str, Any] | None:
        with self._locked_turn_path(session_id, turn_id, "update_chat_turn") as path:
            payload = self.load_turn(session_id, turn_id)
            if payload is None:
                raise KeyError("chat turn was not found")
            allowed = {
                "status", "upstream_turn_id", "response", "error_code", "error",
                "started_at", "first_event_at", "completed_at", "last_activity_at",
                "delta_count", "sse_reconnect_count", "expires_at", "host_claim_id",
                "completion_id", "loopx_execution", "loopx_request",
                "collaboration_answer",
                "native_context_preparation", "execution_dispatch",
            }
            unknown = set(changes) - allowed
            if unknown:
                raise ValueError(f"unsupported chat turn fields: {sorted(unknown)}")
            if expected_statuses is not None and payload.get("status") not in expected_statuses:
                return None
            if "execution_dispatch" in changes:
                previous = payload.get("execution_dispatch")
                dispatch = changes["execution_dispatch"]
                if (dispatch == "pending" and previous is None and payload.get("status") == "queued"
                        and changes.get("status") == "starting"):
                    # This is established in the same write that starts the worker.
                    # Legacy records never acquire evidence about whether they dispatched.
                    if payload.get("origin") != "lark" or not str(payload.get("client_turn_id") or "").startswith("external-"):
                        changes.pop("execution_dispatch")
                elif (dispatch != "committed" or previous not in {"pending", "committed"}
                      or payload.get("status") not in {"starting", "running"} or "status" in changes):
                    raise ValueError("invalid chat execution dispatch transition")
            if "native_context_preparation" in changes:
                observation = changes["native_context_preparation"]
                flags = {"native_checkpoint_requested", "working_checkpoint_available", "manager_context_migration",
                    "provider_context_migration", "project_context_migration", "manager_profile_changed",
                    "settings_changed", "executor_reallocated", "isolated_answer_review"}
                fields = flags | {"schema_version", "planned_method", "source_thread_id", "history_message_count",
                    "manager_context_version", "required_manager_context_version"}
                if (payload.get("status") != "queued" or payload.get("upstream_turn_id")
                        or not isinstance(observation, dict) or set(observation) != fields
                        or observation.get("schema_version") != "codex_native_context_preparation_v0"
                        or observation.get("planned_method") not in {"thread/start", "thread/resume", "thread/fork"}
                        or not isinstance(observation.get("source_thread_id"), str) or not observation["source_thread_id"]
                        or any(type(observation.get(key)) is not bool for key in flags)
                        or any(type(observation.get(key)) is not int or observation[key] < 0
                            for key in ("history_message_count", "required_manager_context_version"))
                        or observation.get("manager_context_version") is not None
                            and type(observation["manager_context_version"]) is not int
                        or payload.get("native_context_preparation", observation) != observation):
                    raise ValueError("native context preparation is an immutable queued-Turn observation")
            if "collaboration_answer" in changes:
                answer = changes["collaboration_answer"]
                if (payload.get("origin") != "peer" or not isinstance(payload.get("collaboration_request"), dict)
                        or not isinstance(answer, dict) or payload.get("collaboration_answer", answer) != answer):
                    raise ValueError("original peer model output is immutable and belongs only to its admitted Turn")
            payload.update(changes)
            _atomic_write_json(path, payload, preserve_mode=True)
            return payload

    def begin_turn_interrupt(
        self,
        session_id: str,
        turn_id: str,
        *,
        expected_statuses: set[str],
    ) -> dict[str, Any] | None:
        """Record stop intent and enter `interrupting` as one Turn transition.

        Holding the Turn write lock across the status check, the durable intent
        event and the status write closes the completion race: a Turn that
        already reached a terminal state cannot gain a stop-intent event after
        its terminal outcome, and a Turn this call does interrupt cannot lose
        that intent to a later completion. The event still precedes the status
        change, so a crash between them leaves the requested stop recorded
        rather than silently turning it into an automatic review.
        """
        with self._locked_turn_path(session_id, turn_id, "begin_chat_turn_interrupt") as path:
            payload = self.load_turn(session_id, turn_id)
            if payload is None:
                raise KeyError("chat turn was not found")
            if payload.get("status") not in expected_statuses:
                return None
            self.append_event(session_id, turn_id, kind="turn.interrupt_requested", payload={})
            payload["status"] = "interrupting"
            _atomic_write_json(path, payload, preserve_mode=True)
            return payload

    def finalize_managed_turn_completion(
        self,
        session_id: str,
        turn_id: str,
        *,
        coordination_runtime_root: Path | None = None,
    ) -> dict[str, Any] | None:
        """Publish a reserved managed completion after all visible side effects."""
        with self._locked_turn_path(session_id, turn_id, "finalize_managed_chat_turn") as path:
            turn = self.load_turn(session_id, turn_id)
            if turn is None:
                raise KeyError("chat turn was not found")
            if turn.get("status") == "completed":
                return turn
            if turn.get("status") != "completing":
                return None
            response = turn.get("response")
            if not isinstance(response, dict):
                raise ValueError("completing chat turn requires a response")
            scheduled_request = _scheduled_task_completion_request(turn)
            if scheduled_request is not None:
                from ..capabilities.native_chat.steward_turn_common import committed_steward_result_matches_request

                native = response["native_loopx"]
                if coordination_runtime_root is None or not committed_steward_result_matches_request(
                    native, scheduled_request, runtime_root=coordination_runtime_root,
                ):
                    return None
                results = [event["payload"] for event in self.events_after(session_id, turn_id, None)
                    if event["kind"] == "native_loopx.result"]
                if results != [native]:
                    return None
            completed_at = str(turn.get("completed_at") or _utc_now())
            attachments = response.get("attachments")
            if attachments:
                from .attachments import local_goal_reply_route
                from ..control_plane.collaboration import conversation_scope
                session = self.load_session(session_id) or {}
                if not local_goal_reply_route(session, turn, scope_kind=conversation_scope(session)["kind"]):
                    attachments = None
            if response.get("message") or attachments:
                self.append_message(
                    session_id, role="agent", text=str(response.get("message") or ""), turn_id=turn_id,
                    attachments=attachments,
                    message_id=f"managed.{turn_id}.completed", goal_draft=response.get("goal_draft"),
                )
            self.append_completed_response_events(session_id, turn_id, response=response, idempotent=True)
            self.release_active_turn(session_id, turn_id, last_activity_at=completed_at, last_error_code=None)
            turn["status"] = "completed"
            _atomic_write_json(path, turn, preserve_mode=True)
        if coordination_runtime_root is not None and turn.get("origin") == "web" and not turn.get("loopx_execution"):
            # Observe committed transcript rows only, after releasing the turn lock.
            with suppress(Exception):
                from ..capabilities.turn_memory.hooks import capture_direct_chat

                capture_direct_chat(
                    coordination_runtime_root, self.load_session(session_id) or {}, turn,
                    lambda: self._paged_history_messages(session_id, copy_cached=False),
                )
        return turn

    def finalize_turn_completion(
        self,
        session_id: str,
        turn_id: str,
        *,
        coordination_runtime_root: Path | None = None,
    ) -> dict[str, Any] | None:
        turn = self.load_turn(session_id, turn_id)
        if turn is None:
            raise KeyError("chat turn was not found")
        if turn.get("completion_id"):
            return self.finalize_attached_turn_completion(session_id, turn_id)
        return self.finalize_managed_turn_completion(
            session_id, turn_id, coordination_runtime_root=coordination_runtime_root,
        )

    def _recover_turn_completions(self) -> None:
        recover_completing_turns(self)

    def finalize_attached_turn_completion(
        self,
        session_id: str,
        turn_id: str,
    ) -> dict[str, Any] | None:
        """Publish a reserved attached completion after all visible side effects."""
        with self._locked_turn_path(session_id, turn_id, "finalize_attached_chat_turn") as turn_path:
            turn = self.load_turn(session_id, turn_id)
            if turn is None:
                raise KeyError("attached Agent turn was not found")
            if turn.get("status") not in {"completing", "completed"}:
                return None
            response = turn.get("response")
            if not isinstance(response, dict):
                raise ValueError("completing attached Agent turn requires a response")
            completion_id = _opaque_id(turn.get("completion_id"), field="completion_id")
            completed_at = str(turn.get("completed_at") or _utc_now())
            message_id = resolve_attached_completion_replay(
                self.messages(session_id), turn_id=turn_id,
                completion_id=completion_id, response_message=str(response.get("message") or ""),
            )
            if message_id:
                self.append_message(
                    session_id, role="agent", text=str(response.get("message") or ""),
                    turn_id=turn_id, origin="attached_host", message_id=message_id,
                    goal_draft=response.get("goal_draft"),
                )
            self.append_completed_response_events(
                session_id, turn_id, response=response,
                terminal_metadata={"delivery_mode": _store_module().CHAT_SESSION_MODE_ATTACHED, "completion_id": completion_id},
                idempotent=True,
            )
            self.release_active_turn(session_id, turn_id, last_activity_at=completed_at, last_error_code=None)
            if turn.get("status") == "completing":
                turn["status"] = "completed"
                _atomic_write_json(turn_path, turn, preserve_mode=True)
            return turn

    def complete_attached_turn(
        self,
        session_id: str,
        turn_id: str,
        *,
        claim_id: str,
        completion_id: str,
        response: dict[str, Any],
        agent_message: str,
    ) -> tuple[dict[str, Any], bool]:
        """Reserve and finalize one duplicate-safe attached-host completion."""
        normalized_claim_id = _opaque_id(claim_id, field="claim_id")
        normalized_completion_id = _opaque_id(completion_id, field="completion_id")
        with self._locked_turn_path(session_id, turn_id, "complete_attached_chat_turn") as turn_path:
            session = self.load_session(session_id)
            turn = self.load_turn(session_id, turn_id)
            if session is None or turn is None:
                raise KeyError("attached Agent turn was not found")
            created = turn.get("status") == "running"
            if turn.get("status") in {"completing", "completed"}:
                if turn.get("completion_id") != normalized_completion_id:
                    raise ValueError("the Turn was already completed by another receipt")
            elif created:
                if session.get("active_turn_id") != turn_id:
                    raise ValueError("the Turn is not the active claimed attached-host Turn")
                if turn.get("host_claim_id") != normalized_claim_id:
                    raise ValueError("claim_id does not own the active attached-host Turn")
                completed_at = _utc_now()
                turn.update({
                    "status": "completing",
                    "response": {**response, "message": str(response.get("message") or agent_message)},
                    "completion_id": normalized_completion_id,
                    "completed_at": completed_at,
                    "last_activity_at": completed_at,
                    "error_code": None,
                    "error": None,
                })
                _atomic_write_json(turn_path, turn, preserve_mode=True)
            else:
                raise ValueError("the Turn is not the active claimed attached-host Turn")
        finalized = self.finalize_attached_turn_completion(session_id, turn_id)
        if finalized is None:
            raise ValueError("the attached Agent turn could not be finalized")
        return finalized, created
