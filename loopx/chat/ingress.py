"""Durable queued inputs and ingress receipts for the existing Chat store."""
from __future__ import annotations

from collections.abc import Callable, Iterator
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from functools import cached_property
import os
import json
from pathlib import Path
import uuid
from typing import TYPE_CHECKING, Any
from ..chat import require_matching_message_replay, require_matching_replay
from ..file_lock import exclusive_file_lock
from ..capabilities.native_chat.file_discovery import FileChatDiscovery
from ..control_plane.runtime.time import chronology_key

if TYPE_CHECKING:
    from ..capabilities.native_chat.conversation_bindings import ChatConversationBindings


SESSION_QUEUE_MAX_PENDING = 20
SESSION_QUEUE_TTL_SECONDS: int | None = None
STEWARD_BINDING_ADOPTION_PENDING = "steward_executor_binding_pending"


def resolve_external_admission_source(
    bindings: ChatConversationBindings, binding_id: str, source: dict[str, Any],
    source_preflight: Callable[[dict[str, Any]], None] | None, *,
    session: dict[str, Any] | None = None,
) -> dict[str, Any]:
    observation_args = {**source}
    if source_preflight is not None:
        observation_args["include_observation"] = True
    if session is not None:
        observation_args.update(session=session, session_context=session["steward_context"])
    selected = bindings.resolve(binding_id=binding_id, **observation_args)
    if source_preflight is not None and source_preflight(deepcopy(selected)) is not None:
        raise ValueError("source preflight must complete verification or raise")
    return selected


def ensure_external_admission_scope(
    bindings: ChatConversationBindings, selected: dict[str, Any], path: Path, request: dict[str, Any], *,
    source_preflight: Callable[[dict[str, Any]], None] | None,
) -> dict[str, Any]:
    source = request["source"]
    previous = selected["binding"]
    if (request["command"] is not None or request.get("agent_target") is not None
            or source.get("private_human_message") is not True
            or previous["context_kind"] != "steward" or previous.get("audience", "owner") != "owner"
            or previous.get("goal_scope") not in {"all_registered", "selected"} or bindings.controller is None):
        bindings.ensure_delivery_scope(selected)
        return selected

    with exclusive_file_lock(bindings.path, operation="configure_bound_delivery_scope"):
        current = next((binding for binding in bindings.read()["bindings"]
                        if binding["binding_id"] == previous["binding_id"]), None)
        if current == previous:
            bindings._ensure_delivery_scope(selected)  # This caller retains the binding fence.
            return selected
        if (current is None
                or {previous.get("executor_endpoint_id"), current.get("executor_endpoint_id")} != {"antigravity", "codex"}
                or current != {**previous, "executor_endpoint_id": current["executor_endpoint_id"]}):
            raise ValueError("conversation binding is no longer authorized")
        endpoint = current["executor_endpoint_id"]
        candidates = bindings.controller.store.resumable_session_candidates(
            goal_id="loopx-manager", agent_id=endpoint, channel_id=selected["channel_id"])
        if len(candidates) != 1:
            raise ValueError("the original steward Session is unavailable for admission")
        original = candidates[0]
        session_id = original["session_id"]
        if (original.get("executor_endpoint_id") != endpoint
                or not isinstance(original.get("steward_context"), dict)
                or request.get("session_id") not in (None, session_id)):
            raise ValueError("the original steward Session changed during admission")
        # Preserve the original Session across provider IO, service interruption
        # or Close. The existing prepared-request path owns subsequent admission.
        from ..chat_store import _atomic_write_json
        request.update(session_id=session_id, response_code=STEWARD_BINDING_ADOPTION_PENDING)
        _atomic_write_json(path, request)

    # No delivery effect has run. Reverify the same original source outside
    # the binding fence, then require the exact refreshed binding at the fence.
    fresh = resolve_external_admission_source(bindings, previous["binding_id"], source, source_preflight, session=original)
    if (fresh["binding"] != current or fresh["context"] != selected["context"]
            or fresh["channel_id"] != selected["channel_id"]):
        raise ValueError("conversation binding changed during identity verification")
    bindings.ensure_delivery_scope(fresh)
    return fresh


def chat_runtime_activation_lock(runtime_root: Path, *, timeout_seconds: float | None = None):
    """Fence new durable input against a managed-service runtime switch."""
    return exclusive_file_lock(
        runtime_root.expanduser().resolve() / "chat" / "runtime-activation",
        agent_id="loopx-chat",
        operation="chat_runtime_activation",
        timeout_seconds=timeout_seconds,
    )


def chat_runtime_activation_state(
    runtime_root: Path, *, active_session_ids: list[str] | None = None,
) -> dict[str, int]:
    """Strict read of all accepted work; never initialize or recover a store.

    The caller holds ``chat_runtime_activation_lock`` through the service switch.
    Session summaries alone omit queued input and are insufficient for this check.
    Unknown or unreadable records must not authorize stopping their consumer.
    When requested, collect Sessions with active pointers during this same scan.
    Their pointers only select recovery candidates. Turn records decide admission.
    """
    from ..chat_store import CHAT_SESSION_SCHEMA_VERSION, CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES

    sessions = runtime_root.expanduser().resolve() / "chat" / "sessions"
    counts = {"sessions": 0, "nonterminal_turns": 0}
    if not sessions.exists():
        return counts
    for directory in sessions.iterdir():
        if not directory.is_dir():
            continue
        session = json.loads((directory / "session.json").read_text(encoding="utf-8"))
        if not isinstance(session, dict) or session.get("schema_version") != CHAT_SESSION_SCHEMA_VERSION:
            raise ValueError("unreadable Chat Session state")
        counts["sessions"] += 1
        active_id = session.get("active_turn_id")
        active_found = not active_id
        turns = directory / "turns"
        for path in turns.iterdir() if turns.exists() else ():
            if path.suffix != ".json":
                continue
            turn = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(turn, dict)
                    or turn.get("schema_version") != CHAT_TURN_SCHEMA_VERSION
                    or not isinstance(turn.get("status"), str)
                    or turn.get("status") not in TERMINAL_TURN_STATES | {
                        "queued", "starting", "running", "completing", "interrupting",
                    }):
                raise ValueError("unreadable Chat Turn state")
            if turn.get("turn_id") == active_id:
                active_found = True
            if turn["status"] not in TERMINAL_TURN_STATES:
                counts["nonterminal_turns"] += 1
        if not active_found:
            raise ValueError("active Chat Turn state is missing")
        if active_id and active_session_ids is not None:
            if session.get("session_id") != directory.name:
                raise ValueError("active Chat Session identity does not match its directory")
            active_session_ids.append(directory.name)
    return counts


class ChatIngressStore:
    @cached_property
    def _terminal_turn_discovery(self) -> FileChatDiscovery:
        # Queue discovery and client lookup share this hint. Concurrent first use
        # may build two empty observers.
        return FileChatDiscovery()

    def _turn_discovery_rows(
        self, session_id: str, turns_dir: Path, read: Callable[[Path], dict[str, Any]],
    ) -> Iterator[tuple[Path, dict[str, Any], dict[str, Any] | None]]:
        from ..chat_store import CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES

        def terminal(path: Path, payload: dict[str, Any]) -> dict[str, Any] | None:
            status = payload.get("status")
            client_id = payload.get("client_turn_id")
            if (payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION
                    and payload.get("session_id") == session_id and payload.get("turn_id") == path.stem
                    and isinstance(status, str) and status in TERMINAL_TURN_STATES
                    and (client_id is None or isinstance(client_id, str))):
                return {
                    "schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": session_id,
                    "turn_id": path.stem, "status": status, "client_turn_id": client_id,
                }
            return None

        failed = getattr(self, "_last_read_error_paths", None)
        if isinstance(failed, dict):
            failed.pop(session_id, None)
        paths = (path for path in turns_dir.glob("*.json") if not path.name.endswith(".events.json"))
        fresh: dict[Path, dict[str, Any]] = {}

        def read_current(path: Path) -> dict[str, Any]:
            try:
                payload = read(path)
            except Exception:
                failed_map = getattr(self, "_last_read_error_paths", None)
                if not isinstance(failed_map, dict):
                    failed_map = {}
                    setattr(self, "_last_read_error_paths", failed_map)
                failed_map[session_id] = path
                raise
            fresh[path] = payload
            return payload

        for path, observation in self._terminal_turn_discovery.rows(
            turns_dir, paths, read=read_current, project=terminal,
        ):
            # Retain only the current iteration's complete read, never a body
            # in the discovery cache or a second read on the cold path.
            yield path, observation, fresh.pop(path, None)

    def _matched_discovered_turn(
        self, session_id: str, client_id: str, path: Path, fresh: dict[str, Any] | None,
    ) -> dict[str, Any]:
        from ..chat_store import CHAT_TURN_SCHEMA_VERSION, _read_json

        payload = fresh if fresh is not None else _read_json(path)
        if (payload.get("schema_version") != CHAT_TURN_SCHEMA_VERSION
                or payload.get("session_id") != session_id or payload.get("turn_id") != path.stem
                or payload.get("client_turn_id") != client_id):
            raise ValueError("Matched Chat Turn is unavailable; retry the same client_turn_id.")
        return payload

    def turn_for_client(self, session_id: str, client_turn_id: str) -> dict[str, Any] | None:
        from ..chat_store import _read_json

        turns_dir = self._session_dir(session_id) / "turns"
        if not turns_dir.is_dir():
            return None
        for path, observation, fresh in self._turn_discovery_rows(session_id, turns_dir, _read_json):
            if observation.get("client_turn_id") != client_turn_id:
                continue
            # Replay validation needs the complete current record, including
            # the original request body and the latest persisted result.
            return self._matched_discovered_turn(session_id, client_turn_id, path, fresh)
        return None

    def runtime_activation_lock(self):
        return chat_runtime_activation_lock(self.root.parent)

    def queued_turns(self, session_id: str, *, strict: bool = False, include_reserved: bool = False, capacity_at: str | None = None) -> list[dict[str, Any]]:
        from ..chat_store import _read_json, CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES

        session = self.load_session(session_id)
        if session is None:
            raise KeyError("chat session was not found")
        active_turn_id = str(session.get("active_turn_id") or "")
        turns_dir = self._session_dir(session_id) / "turns"
        rows: list[dict[str, Any]] = []

        def read(path):
            if strict:
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError) as exc:
                    raise OSError("Queued Turn state is unreadable") from exc
                if (not isinstance(payload, dict)
                        or payload.get("schema_version") != CHAT_TURN_SCHEMA_VERSION
                        or payload.get("session_id") != session_id
                        or payload.get("turn_id") != path.stem
                        or not isinstance(payload.get("status"), str)
                        or payload.get("status") not in TERMINAL_TURN_STATES | {
                            "queued", "starting", "running", "completing", "interrupting",
                        }):
                    raise OSError("Queued Turn state is invalid")
            else:
                payload = _read_json(path)
            return payload

        for _, payload, _ in self._turn_discovery_rows(session_id, turns_dir, read):
            if (
                payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION
                and payload.get("status") == "queued"
                and str(payload.get("turn_id") or "") != active_turn_id
            ):
                rows.append(payload)
        # The ordinary read has no selectable Turn when storage has no queued
        # candidates. Explicit capacity and strict reads still use the owner.
        if not rows and not strict and not include_reserved and capacity_at is None:
            return []

        from ..control_plane.chat_turn_acceptance import queued_chat_turn_ids
        selected = set(queued_chat_turn_ids(rows, active_turn_id, include_reserved=include_reserved, capacity_at=capacity_at))
        return sorted(
            [row for row in rows if row["turn_id"] in selected],
            key=lambda row: (
                chronology_key(row.get("created_at")),
                str(row.get("turn_id") or ""),
            ),
        )

    def queue_steering_lock(self, session_id: str, turn_id: str):
        """Use the same Session→Turn fences as automatic queue consumption."""
        from contextlib import ExitStack
        stack = ExitStack()
        try:
            stack.enter_context(self._session_lock(session_id))
            stack.enter_context(exclusive_file_lock(self._session_path(session_id),
                agent_id="loopx-chat", operation="steer_session_queue_turn"))
            stack.enter_context(exclusive_file_lock(self._turn_path(session_id, turn_id),
                agent_id="loopx-chat", operation="steer_queued_chat_turn"))
            return stack
        except BaseException:
            stack.close()
            raise

    def mutate_queued_input(self, session_id: str, turn_id: str, request: dict[str, Any]) -> dict[str, Any]:
        """Execute the TS owner's recoverable input plan under the consumer fences."""
        from ..chat_store import _atomic_write_json, _read_jsonl, utc_now
        from ..control_plane.chat_turn_acceptance import plan_queued_chat_mutation
        from ..file_lock import write_bytes_atomic

        with self.queue_steering_lock(session_id, turn_id):
            session, turn = self.load_session(session_id), self.load_turn(session_id, turn_id)
            if session is None or turn is None:
                raise KeyError("chat turn was not found")
            plan = plan_queued_chat_mutation(session, turn, request)
            if plan["action"] == "reject":
                raise RuntimeError(plan["error_code"])
            receipt = plan["receipt"]
            if plan["action"] == "apply":
                if turn.get("_queue_mutation") is None:
                    self._recover_queued_turn_input(session_id, turn)
                path = self._turn_path(session_id, turn_id)
                # The receipt precedes all other writes. A partial write stays
                # reserved, including across process death; only this identity
                # can finish it. No native call or active-Turn interrupt occurs.
                turn = {**turn, "_queue_mutation": receipt,
                        "_queue_original_message": turn.get("_queue_original_message", turn["message"])}
                _atomic_write_json(path, turn, preserve_mode=True)
                messages_path = self._session_dir(session_id) / "messages.jsonl"
                with exclusive_file_lock(messages_path, agent_id="loopx-chat", operation="update_queued_input"):
                    rows = _read_jsonl(messages_path, raise_on_error=True, strict=True)
                    matches = [r for r in rows if r.get("turn_id") == turn_id and r.get("role") == "user"]
                    if len(matches) != 1:
                        raise OSError("Original queued input is unavailable")
                    row = matches[0]
                    if row.get("queue_input_revision", 0) != receipt["input_revision"]:
                        if row.get("text") != turn["message"] or row.get("attachments") != turn.get("attachments"):
                            raise OSError("Original queued input changed")
                        if "text" in plan["message_patch"]:
                            row["queue_edit_history"] = [*row.get("queue_edit_history", []),
                                {"text": row["text"], "input_revision": turn.get("input_revision", 0),
                                 "operation_id": receipt["operation_id"]}]
                        row.update(plan["message_patch"])
                        write_bytes_atomic(messages_path,
                            ("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)).encode(), preserve_mode=True)
                    elif any(row.get(key) != value for key, value in plan["message_patch"].items()):
                        raise OSError("Queued input revision conflicts with its receipt")
                event = plan["event"]
                if not any(e.get("kind") == event["kind"] and e.get("payload") == event["payload"]
                           for e in self.events_after(session_id, turn_id, None)):
                    self.append_event(session_id, turn_id, kind=event["kind"], payload=event["payload"])
                # Metadata edits do not invent worker activity; invalidate the
                # existing Session history cache without changing liveness.
                session["updated_at"] = utc_now()
                _atomic_write_json(self._session_path(session_id), session, preserve_mode=True)
                turn.update(plan["turn_patch"])
                turn["_queue_operations"] = [*turn.get("_queue_operations", []), receipt]
                turn.pop("_queue_mutation")
                if receipt["action"] == "cancel":
                    turn["completed_at"] = utc_now()
                _atomic_write_json(path, turn, preserve_mode=True)
            return {"session_id": session_id, "queued_turn_id": turn_id,
                    "operation_id": receipt["operation_id"], "action": receipt["action"],
                    "input_revision": receipt["input_revision"], "status": "applied"}

    def steering_receipt(self, session_id: str, ingress_id: str):
        """A corrupt receipt cannot be treated as absence and resent."""
        return self._strict_ingress_receipt(session_id, ingress_id)

    def _strict_ingress_receipt(self, session_id: str, ingress_id: str) -> dict[str, Any] | None:
        """Absent is ``None``; any other unreadable receipt fails closed."""
        from ..chat_store import CHAT_INGRESS_SCHEMA_VERSION, _opaque_id
        # The receipt is stored under the normalized id, so a replay that repeats
        # the original (padded) text must be matched against that same id.
        ingress_id = _opaque_id(ingress_id, field="client_ingress_id")
        path = self._ingress_path(session_id, ingress_id)
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            if os.path.lexists(path):
                # A link whose target is gone is an existing entry, not absence:
                # replacing it would resend a message that may have been delivered.
                raise OSError("Ingress receipt is unreadable") from exc
            return None
        except (OSError, ValueError) as exc:
            raise OSError("Ingress receipt is unreadable") from exc
        if (not isinstance(value, dict) or value.get("schema_version") != CHAT_INGRESS_SCHEMA_VERSION
                or value.get("session_id") != session_id or value.get("client_ingress_id") != ingress_id):
            raise OSError("Ingress receipt is unreadable")
        return value

    def steering_delivery_lock(self, session_id: str, ingress_id: str):
        """Serialize one native send and its later readback across controllers."""
        return exclusive_file_lock(self._ingress_path(session_id, ingress_id).with_suffix(".delivery"),
            agent_id="loopx-chat", operation="chat_steering_delivery")

    def write_queue_steering(self, session_id: str, turn: dict[str, Any], plan: dict[str, Any]):
        """Persist the typed plan while the caller holds both queue fences."""
        from ..chat_store import _atomic_write_json, utc_now
        if plan["action"] not in {"dispatch", "complete", "release"}:
            return turn
        turn = {**turn, "_queue_steering": plan["reservation"]}
        if plan["action"] == "complete":
            # Keep the existing SSE response envelope for older readers. The
            # adoption marker distinguishes this receipt from a model answer;
            # no assistant transcript row or invented answer is published.
            response: dict[str, Any] = {
                "schema_version": "loopx_chat_agent_response_v0",
                "message": "",
                "proposals": [],
                "protected_action": None,
                "gate": None,
            }
            turn.update(status="completed", completed_at=turn.get("completed_at") or utc_now(), response=response)
        _atomic_write_json(self._turn_path(session_id, turn["turn_id"]), turn, preserve_mode=True)
        if plan["action"] == "complete":
            payload = {"steered_into_turn_id": plan["reservation"]["target_turn_id"], "response": turn["response"]}
            if not any(e.get("kind") == "turn.completed" and e.get("payload") == payload
                       for e in self.events_after(session_id, turn["turn_id"], None)):
                self.append_event(session_id, turn["turn_id"], kind="turn.completed", payload=payload)
        return turn

    def complete_recovered_terminalization(
        self, session_id: str, turn_id: str,
        session: dict[str, Any] | None, turn: dict[str, Any] | None,
        *, recovery_messages: dict[str, str],
    ) -> None:
        """Finish the lifecycle owner's already-persisted failure, never dispatch.

        State precedes the event, error message and claim release. If one of
        those writes failed, retain the exact recovery result and idempotently
        finish only its missing writes under the caller's execution fence.
        """
        from ..chat_store import CHAT_SESSION_MODE_MANAGED, utc_now

        if (session is None or turn is None
                or session.get("session_mode") != CHAT_SESSION_MODE_MANAGED
                or turn.get("status") != "failed"):
            return
        code = str(turn.get("error_code") or "")
        message = recovery_messages.get(code)
        if message is None or (code != "server_restarted" and turn.get("error") != message):
            return  # Match this owner's recorded recovery, not arbitrary failures.
        if not any(
            event.get("kind") == "turn.failed"
            and (event.get("payload") or {}).get("error_code") == code
            and (event.get("payload") or {}).get("message") == message
            for event in self.events_after(session_id, turn_id, None)
        ):
            self.append_event(session_id, turn_id, kind="turn.failed",
                              payload={"error_code": code, "message": message})
        if not any(
            item.get("turn_id") == turn_id and item.get("role") == "error"
            and item.get("text") == message for item in self.messages(session_id)
        ):
            self.append_message(session_id, role="error", text=message, turn_id=turn_id)
        if session.get("active_turn_id") == turn_id:
            self.release_active_turn(session_id, turn_id,
                                     last_activity_at=str(turn.get("completed_at") or utc_now()),
                                     last_error_code=code)

    def create_queued_turn(
        self,
        session_id: str,
        *,
        client_turn_id: str,
        message: str,
        attachments: list[dict[str, Any]] | None = None,
        goal_instance_id: str | None = None,
        ttl_seconds: int | None = SESSION_QUEUE_TTL_SECONDS,
        origin: str = "external",
        external_agent_target: dict[str, Any] | None = None,
        collaboration_request: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Persist one follow-up without replacing the active Turn.

        Accepted user input has no implicit wall-clock expiry. Callers may
        still supply an explicit TTL for time-sensitive work. Queue capacity,
        source revalidation and Stop remain independent bounds.
        """

        from ..chat_store import _opaque_id, _atomic_write_json, utc_now, CHAT_TURN_SCHEMA_VERSION

        client_id = _opaque_id(client_turn_id, field="client_turn_id")
        from .attachments import normalize_chat_attachments, validate_chat_turn_envelope
        normalized_attachments = normalize_chat_attachments(attachments) or None
        if normalized_attachments:
            validate_chat_turn_envelope({"message": message, "attachments": normalized_attachments})
        session_path = self._session_path(session_id)
        with self.runtime_activation_lock(), self._session_lock(session_id):
            with exclusive_file_lock(
                session_path,
                agent_id="loopx-chat",
                operation="create_chat_queued_turn",
            ):
                existing = self.turn_for_client(session_id, client_id)
                if existing is not None:
                    require_matching_replay(
                        {**existing, "message": existing.get("_queue_original_message", existing.get("message"))},
                        identity="client_turn_id",
                        request={
                            "message": str(message),
                            "attachments": normalized_attachments,
                            "origin": _opaque_id(origin, field="origin"),
                            "external_agent_target": external_agent_target,
                            **({"collaboration_request": collaboration_request} if collaboration_request is not None else {}),
                        },
                    )
                    # Managed acceptance retains its own message identity and
                    # visible text. A queue-mode retry only replays that receipt;
                    # the original typed acceptance owner finishes its writes.
                    if "_acceptance" not in existing:
                        self._recover_queued_turn_input(session_id, existing)
                    return existing, False
                session = self.load_session(session_id)
                if session is None or session.get("status") == "closed":
                    raise KeyError("chat session was not found")
                now = datetime.now(timezone.utc)
                queued = self.queued_turns(session_id, include_reserved=True, capacity_at=now.isoformat())
                if len(queued) >= SESSION_QUEUE_MAX_PENDING:
                    raise RuntimeError("session_queue_full")
                turn_id = uuid.uuid4().hex
                now_text = now.isoformat().replace("+00:00", "Z")
                payload = {
                    "schema_version": CHAT_TURN_SCHEMA_VERSION,
                    "turn_id": turn_id,
                    "session_id": session_id,
                    **(
                        {
                            "goal_instance_id": _opaque_id(
                                goal_instance_id,
                                field="goal_instance_id",
                            )
                        }
                        if goal_instance_id is not None
                        else {}
                    ),
                    "client_turn_id": client_id,
                    "status": "queued",
                    **({"external_agent_target": external_agent_target} if external_agent_target is not None else {}),
                    **({"collaboration_request": collaboration_request} if collaboration_request is not None else {}),
                    "message": str(message),
                    **({"attachments": normalized_attachments} if normalized_attachments else {}),
                    "origin": _opaque_id(origin, field="origin"),
                    "upstream_turn_id": None,
                    "response": None,
                    "error_code": None,
                    "error": None,
                    "created_at": now_text,
                    "expires_at": ((now + timedelta(seconds=max(1, ttl_seconds)))
                        .isoformat().replace("+00:00", "Z") if ttl_seconds is not None else None),
                    "started_at": None,
                    "first_event_at": None,
                    "completed_at": None,
                    "last_activity_at": now_text,
                    "delta_count": 0,
                    "sse_reconnect_count": 0,
                }
                path = self._turn_path(session_id, turn_id)
                _atomic_write_json(path, payload)
                os.chmod(path, 0o600)
                session.update(
                    {
                        "last_activity_at": now_text,
                        "updated_at": utc_now(),
                    }
                )
                _atomic_write_json(session_path, session, preserve_mode=True)
                # Keep the cross-process Session fence through publication:
                # neither another retry nor a queue claim may overtake it.
                self.append_message(
                    session_id,
                    role="user",
                    text=message,
                    turn_id=turn_id,
                    origin=origin,
                    attachments=normalized_attachments,
                )
                self.append_event(
                    session_id,
                    turn_id,
                    kind="turn.queued",
                    payload={"delivery_mode": "session_queue"},
                )
                return payload, True

    def _recover_queued_turn_input(self, session_id: str, turn: dict[str, Any]) -> None:
        """Finish interrupted input IO under the caller's Session fence.

        The existing queued event follows the transcript append. It is the
        publication marker, so healthy claims need no full transcript scan.
        Recovery uses the saved request, never a retry's replacement text.
        """
        from ..chat_store import _read_jsonl

        if "_acceptance" in turn:
            raise ValueError("managed Turn acceptance must finish before queue dispatch")
        turn_id = str(turn["turn_id"])
        event_path = self._event_path(session_id, turn_id)
        try:
            with event_path.open("rb") as stream:
                first = stream.readline()
        except FileNotFoundError:
            first = b""
        if first.strip():
            import json

            event = json.loads(first)
            if isinstance(event, dict) and event.get("kind") == "turn.queued":
                return
        self.flush_events(session_id, turn_id)
        events = _read_jsonl(event_path, raise_on_error=True, strict=True)
        if any(row["kind"] == "turn.queued" for row in events):
            return
        inputs = [row for row in _read_jsonl(self._session_dir(session_id) / "messages.jsonl", raise_on_error=True, strict=True)
                  if row.get("turn_id") == turn_id and row.get("role") == "user"]
        expected = {"message_id": "queue." + turn_id, "role": "user", "turn_id": turn_id,
                    "text": turn["message"], "origin": turn["origin"],
                    "attachments": turn.get("attachments")}
        if inputs:
            if len(inputs) != 1:
                raise ValueError("queued Turn has ambiguous input messages")
            require_matching_message_replay(inputs[0], expected)
        else:
            self.append_message(session_id, **expected)
        self.append_event(session_id, turn_id, kind="turn.queued", payload={"delivery_mode": "session_queue"})

    def create_ingress_receipt(
        self,
        session_id: str,
        *,
        client_ingress_id: str,
        mode: str,
        message: str,
        expected_turn_id: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Reserve one idempotent external ingress before provider delivery."""

        from ..chat_store import _opaque_id, _atomic_write_json, utc_now, CHAT_INGRESS_SCHEMA_VERSION

        if self.load_session(session_id) is None:
            raise KeyError("chat session was not found")
        path = self._ingress_path(session_id, client_ingress_id)
        with exclusive_file_lock(
            path,
            agent_id="loopx-chat",
            operation="create_chat_ingress_receipt",
        ):
            # A damaged receipt may record a delivered send. It is not absence:
            # recreating it would resend the message and erase that evidence.
            existing = self._strict_ingress_receipt(session_id, client_ingress_id)
            if existing is not None:
                request: dict[str, Any] = {
                    "mode": _opaque_id(mode, field="mode"),
                    "message": str(message),
                }
                if expected_turn_id is not None or "expected_turn_id" in existing:
                    request["expected_turn_id"] = expected_turn_id
                require_matching_replay(
                    existing,
                    identity="client_ingress_id",
                    request=request,
                )
                return existing, False
            now = utc_now()
            payload = {
                "schema_version": CHAT_INGRESS_SCHEMA_VERSION,
                "client_ingress_id": _opaque_id(
                    client_ingress_id,
                    field="client_ingress_id",
                ),
                "session_id": session_id,
                "mode": _opaque_id(mode, field="mode"),
                "status": "pending",
                "message": str(message),
                "active_turn_id": None,
                **({"expected_turn_id": _opaque_id(expected_turn_id, field="expected_turn_id")}
                   if expected_turn_id is not None else {}),
                "error_code": None,
                "created_at": now,
                "updated_at": now,
            }
            _atomic_write_json(path, payload)
            os.chmod(path, 0o600)
            return payload, True

    def update_ingress_receipt(
        self,
        session_id: str,
        client_ingress_id: str,
        **changes: Any,
    ) -> dict[str, Any]:
        from ..chat_store import _read_json, _atomic_write_json, utc_now, CHAT_INGRESS_SCHEMA_VERSION

        path = self._ingress_path(session_id, client_ingress_id)
        with exclusive_file_lock(
            path,
            agent_id="loopx-chat",
            operation="update_chat_ingress_receipt",
        ):
            payload = _read_json(path)
            if payload.get("schema_version") != CHAT_INGRESS_SCHEMA_VERSION:
                raise KeyError("chat ingress receipt was not found")
            allowed = {"status", "active_turn_id", "error_code", "native_steering"}
            unknown = set(changes) - allowed
            if unknown:
                raise ValueError(f"unsupported chat ingress fields: {sorted(unknown)}")
            payload.update(changes)
            payload["updated_at"] = utc_now()
            _atomic_write_json(path, payload, preserve_mode=True)
            return payload

    def loopx_ingress(self, session_id: str) -> list[dict[str, Any]]:
        """Read the existing ingress ledger; no second queue or delivery truth."""
        from ..chat_store import _read_json

        rows = [_read_json(path) for path in (self._session_dir(session_id) / "ingress").glob("*.json")]
        return sorted(
            (row for row in rows if row.get("mode") in {"loopx_queue", "loopx_inbox"}),
            key=lambda row: (chronology_key(row.get("created_at")), row.get("client_ingress_id", "")),
        )
