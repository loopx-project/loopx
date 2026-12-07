"""Loopback Chat HTTP mixin for typed action proposals and project collaboration."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from ..chat import redact_local_paths
from ..chat_action_store import ActionConflictError
from ..chat_actions import ProtectedActionGate
from ..control_plane.collaboration.operation_delivery_journal import (
    OperationDeliveryJournalRouteConflict,
)
from ..control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)


def _action_query_text(query: Mapping[str, list[str]], key: str, *, limit: int) -> str | None:
    return " ".join(str((query.get(key) or [""])[0] or "").split())[:limit].strip() or None


class ChatActionRequestMixin:
    """HTTP request handlers for ``/api/actions/*`` and project collaboration routes."""

    server: Any
    path: str

    def _read_json(self, *, max_bytes: int | None = None) -> dict[str, Any]:
        raise NotImplementedError

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        raise NotImplementedError

    def _send_error(
        self,
        message: str,
        *,
        status: int = 400,
        error_code: str | None = None,
        delivery_state: str | None = None,
    ) -> None:
        raise NotImplementedError

    def _action_preview(self) -> None:
        try:
            proposal = self.server.action_service.preview(self._read_json())
        except ProtectedActionGate as exc:
            self._send_json(
                {
                    "ok": False,
                    "schema_version": "loopx_chat_action_preview_gate_v1",
                    "error": "This preview needs an explicit public-safe selection.",
                    "error_code": "action_preview_gate",
                    "gate": exc.gate,
                    "write_attempted": False,
                },
                status=409,
            )
            return
        except OperationDeliveryJournalRouteConflict as exc:
            self._send_error(str(exc), status=409, error_code=exc.blocker)
            return
        except ActionConflictError as exc:
            self._send_error(str(exc), status=409, error_code="action_conflict")
            return
        except LocalCoordinationAuthorityUnavailable as exc:
            # The canonical owner already decided this refusal. Adapt its
            # diagnostic without publishing the source snapshot or granting
            # an actor/lease on the caller's behalf.
            self._send_error(
                redact_local_paths(str(exc)) + ". Resolve the canonical authority requirement and retry.",
                status=400,
                error_code=exc.code,
            )
            return
        except (KeyError, ValueError) as exc:
            self._send_error(str(exc), status=400, error_code="invalid_action_preview")
            return
        except Exception:
            self._send_error(
                "Typed action preview could not be created.",
                status=400,
                error_code="action_preview_failed",
            )
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_action_preview_v1",
                "proposal": proposal,
            },
            status=201,
        )

    def _action_not_found(self) -> None:
        self._send_error(
            "typed Chat action proposal was not found",
            status=404,
            error_code="action_not_found",
        )

    def _action_snapshot(self, proposal_id: str) -> None:
        try:
            proposal = self.server.action_service.load(proposal_id)
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_proposal_id")
            return
        if proposal is None:
            self._action_not_found()
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_action_v1",
                "proposal": self.server.action_service.project_task_dispatch(proposal),
            }
        )

    def _action_list(self) -> None:
        query = parse_qs(urlparse(self.path).query)
        try:
            proposals = self.server.action_service.list_proposals(
                goal_id=_action_query_text(query, "goal_id", limit=200),
                context_kind=_action_query_text(query, "context_kind", limit=200),
                status=_action_query_text(query, "status", limit=80),
            )
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code="invalid_action_query")
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_action_list_v1",
                "proposals": [self.server.action_service.project_task_dispatch(item) for item in proposals],
            }
        )

    def _read_empty_action_body(self, action_name: str) -> None:
        if self._read_json():
            raise ValueError(f"action {action_name} request must be empty")

    def _mark_action_failed(self, proposal_id: str, error_code: str, message: str) -> dict[str, object] | None:
        try:
            marked = self.server.action_store.mark_failed(proposal_id, error_code=error_code, message=message)
            return marked if isinstance(marked, dict) else None
        except (ActionConflictError, KeyError, ValueError, OSError):
            return None

    def _run_action_mutation(
        self,
        *,
        action_name: str,
        invalid_code: str,
        schema_version: str,
        mutate: Callable[[], tuple[dict[str, object], int]],
    ) -> None:
        try:
            self._read_empty_action_body(action_name)
            proposal, status = mutate()
        except KeyError:
            self._action_not_found()
            return
        except ActionConflictError as exc:
            self._send_error(str(exc), status=409, error_code="action_conflict")
            return
        except ValueError as exc:
            self._send_error(str(exc), status=400, error_code=invalid_code)
            return
        self._send_json({"ok": True, "schema_version": schema_version, "proposal": proposal}, status=status)

    def _action_cancel(self, proposal_id: str) -> None:
        self._run_action_mutation(
            action_name="cancel",
            invalid_code="invalid_action_cancel",
            schema_version="loopx_chat_action_cancel_v1",
            mutate=lambda: (self.server.action_service.cancel(proposal_id), 200),
        )

    def _action_transition(self, proposal_id: str, transition: str) -> None:
        transitions: dict[str, tuple[Callable[[str], dict[str, object]], int]] = {
            "regenerate": (self.server.action_service.regenerate, 201),
            "reject": (self.server.action_service.reject, 200),
            "defer": (self.server.action_service.defer, 200),
        }

        def mutate() -> tuple[dict[str, object], int]:
            handler = transitions.get(transition)
            if handler is None:
                raise ValueError("unsupported action transition")
            fn, status = handler
            return fn(proposal_id), status

        self._run_action_mutation(
            action_name="transition",
            invalid_code="invalid_action_transition",
            schema_version="loopx_chat_action_transition_v1",
            mutate=mutate,
        )

    def _action_apply(self, proposal_id: str) -> None:
        proposal: dict[str, object] | None
        try:
            self._read_empty_action_body("apply")
            result = self.server.action_service.apply(proposal_id)
        except ProtectedActionGate as exc:
            try:
                proposal = self.server.action_store.mark_gated(proposal_id, gate=exc.gate)
            except (ActionConflictError, KeyError, ValueError):
                proposal = self.server.action_store.load(proposal_id)
            self._send_json(
                {
                    "ok": False,
                    "schema_version": "loopx_chat_action_gate_v1",
                    "error": "This action requires a protected canonical LoopX transition.",
                    "error_code": "protected_action",
                    "gate": exc.gate,
                    "proposal": proposal,
                    "write_attempted": False,
                },
                status=409,
            )
            return
        except KeyError:
            self._action_not_found()
            return
        except ActionConflictError as exc:
            self._send_error(str(exc), status=409, error_code="action_conflict")
            return
        except ValueError as exc:
            self._mark_action_failed(proposal_id, "invalid_canonical_transition", str(exc))
            self._send_error(str(exc), status=400, error_code="invalid_action_apply")
            return
        except Exception:
            proposal = self._mark_action_failed(
                proposal_id,
                "canonical_action_failed",
                "Canonical LoopX service did not complete the transition.",
            )
            payload: dict[str, object] = {
                "ok": False,
                "error": "Typed action could not be applied through its canonical LoopX service.",
                "error_code": "canonical_action_failed",
            }
            if proposal and proposal.get("action_kind") in {"todo.create", "monitor.create"}:
                # Present the original confirmation's durable facts, including
                # when the first write succeeded and this acknowledgement failed.
                payload["proposal"] = proposal
            self._send_json(payload, status=424)
            return
        proposal = result["proposal"]
        if proposal.get("status") == "stale":
            self._send_json(
                {
                    "ok": False,
                    "schema_version": "loopx_chat_action_stale_v1",
                    "error": "The source state changed; regenerate the action preview.",
                    "error_code": "action_stale",
                    "proposal": proposal,
                    "write_attempted": False,
                },
                status=409,
            )
            return
        self._send_json(
            {
                "ok": True,
                "schema_version": "loopx_chat_action_apply_v1",
                "proposal": proposal,
                "turn": result.get("turn"),
                "gate": result.get("gate"),
            },
            status=202 if result.get("turn") else 200,
        )

    def _project_collaboration(self, session_id: str | None = None, *, apply: bool = False) -> None:
        from ..capabilities.native_chat.conversation_bindings import OriginalConversationRequests

        try:
            service = OriginalConversationRequests(self.server.runtime_controller)
            if not apply:
                if session_id is None:
                    raise ValueError("session_id is required for project collaboration view")
                query = parse_qs(urlparse(self.path).query)
                self._send_json(
                    service.management_view(
                        session_id,
                        search=str(query.get("search", [""])[0])[:200],
                        cursor=query.get("cursor", [None])[0],
                    )
                )
                return
            body = self._read_json(max_bytes=128000)
            if session_id is not None:
                if set(body) - {
                    "grant",
                    "execute",
                    "requester",
                    "parent_request_id",
                    "recipient",
                    "source_id",
                    "expected_policy_sha256",
                }:
                    raise ValueError("unsupported original conversation grant fields")
                self._send_json(service.configure(session_id, body))
                return
            if Path(str(body.pop("coordination_runtime_root", ""))).resolve() != service.root.resolve():
                raise ValueError("Chat service belongs to another coordination runtime")
            operation = body.pop("operation", None)
            common = {"requester", "parent_request_id"}
            if operation == "discover" and set(body) == common:
                self._send_json(service.discover(body["requester"], body["parent_request_id"]))
                return
            if operation == "request" and set(body) == common | {"recipient", "operation_id", "brief"}:
                self._send_json(service.publish(body), status=202)
                return
            if operation == "control" and set(body) == {
                "requester",
                "recipient",
                "request_id",
                "control",
                "parameters",
            }:
                self._send_json(service.control(body))
                return
            raise ValueError("unsupported original conversation collaboration request")
        except (ValueError, KeyError, TypeError, OSError, RuntimeError) as exc:
            self._send_error(str(exc), status=409, delivery_state="unresolved")
