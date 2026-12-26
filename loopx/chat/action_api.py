"""HTTP request mixin for typed Chat action preview, query, transition, cancel, and apply routes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from urllib.parse import parse_qs, urlparse

from ..control_plane.collaboration.action_store import ActionConflictError
from ..control_plane.collaboration.operation_delivery_journal import OperationDeliveryJournalRouteConflict
from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
from ..control_plane.runtime.effect_client_errors import (
    EffectRuntimeHostPermissionError,
    EffectRuntimeNodeProbeError,
    EffectRuntimeResponseAmbiguous,
    EffectRuntimeStartupError,
)
from . import redact_local_paths
from .action_normalization import WorkspaceNotGranted
from .actions import ProtectedActionGate

_EFFECT_RUNTIME_UNAVAILABLE_ERRORS = (
    EffectRuntimeNodeProbeError,
    EffectRuntimeStartupError,
    EffectRuntimeHostPermissionError,
)


def _query_text(query: Mapping[str, list[str]], key: str, *, limit: int) -> str | None:
    raw = (query.get(key) or [""])[0]
    return " ".join(str(raw or "").split())[:limit].strip() or None


class ChatActionRequestMixin:
    """Request-handler mixin owning typed Chat action HTTP routes."""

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
        except WorkspaceNotGranted as exc:
            self._send_error(str(exc), status=400, error_code="workspace_not_granted")
            return
        except _EFFECT_RUNTIME_UNAVAILABLE_ERRORS as exc:
            if isinstance(exc, EffectRuntimeResponseAmbiguous):
                self._send_error(
                    "Typed action preview could not be created.",
                    status=400,
                    error_code="action_preview_failed",
                )
                return
            self._send_error(
                str(exc),
                status=503,
                error_code="effect_runtime_unavailable",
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
        except _EFFECT_RUNTIME_UNAVAILABLE_ERRORS as exc:
            if isinstance(exc, EffectRuntimeResponseAmbiguous):
                raise
            self._send_error(
                str(exc),
                status=503,
                error_code="effect_runtime_unavailable",
            )
            return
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
                goal_id=_query_text(query, "goal_id", limit=200),
                context_kind=_query_text(query, "context_kind", limit=200),
                status=_query_text(query, "status", limit=80),
            )
        except _EFFECT_RUNTIME_UNAVAILABLE_ERRORS as exc:
            if isinstance(exc, EffectRuntimeResponseAmbiguous):
                raise
            self._send_error(
                str(exc),
                status=503,
                error_code="effect_runtime_unavailable",
            )
            return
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
            return self.server.action_store.mark_failed(proposal_id, error_code=error_code, message=message)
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
        except _EFFECT_RUNTIME_UNAVAILABLE_ERRORS as exc:
            if isinstance(exc, EffectRuntimeResponseAmbiguous):
                raise
            self._send_error(
                str(exc),
                status=503,
                error_code="effect_runtime_unavailable",
            )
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

    def _send_canonical_apply_failure(self, proposal_id: str) -> None:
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
        except _EFFECT_RUNTIME_UNAVAILABLE_ERRORS as exc:
            if isinstance(exc, EffectRuntimeResponseAmbiguous):
                self._send_canonical_apply_failure(proposal_id)
                return
            self._send_error(
                str(exc),
                status=503,
                error_code="effect_runtime_unavailable",
            )
            return
        except ValueError as exc:
            self._mark_action_failed(proposal_id, "invalid_canonical_transition", str(exc))
            self._send_error(str(exc), status=400, error_code="invalid_action_apply")
            return
        except Exception:
            self._send_canonical_apply_failure(proposal_id)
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
