"""Loopback operator transport for the existing acceptance owner.

TypeScript retains configuration, evidence and CAS decisions. This adapter only
parses the local HTTP request and invokes the same host IO as the CLI.
"""

from __future__ import annotations
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import parse_qs, urlparse


class _AcceptanceServer(Protocol):
    registry_path: Path
    runtime_root: Path


_TREE_ACTION_MAP: dict[str, str] = {
    "bootstrap-tree": "bootstrap", "evolve-tree": "evolve",
    "evaluate-tree": "evaluate", "resolve-tree-gate": "resolve_owner_gate",
}


class GoalAcceptanceRequestMixin:
    server: _AcceptanceServer
    path: str

    def _read_json(self) -> dict[str, Any]:
        raise NotImplementedError

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        raise NotImplementedError

    def _send_error(self, message: str, *, status: int, error_code: str) -> None:
        raise NotImplementedError

    def _inspect_mounted_verify_tree(
        self,
        *,
        runtime_root: Path,
        repo_root: Path | None,
        acceptance_contract: Any,
    ) -> dict[str, Any] | None:
        return None

    def _dispatch_capability_acceptance_action(
        self,
        *,
        action: str,
        goal_id: str,
        revision: str,
        body: dict[str, Any],
    ) -> dict[str, Any] | None:
        return None

    def _goal_acceptance_inspect(self) -> None:
        from .acceptance import inspect_goal_acceptance, load_goal_from_registry, public_goal_acceptance, goal_acceptance_route

        try:
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            if (
                set(query) != {"goal_id"}
                or len(query["goal_id"]) != 1
                or not query["goal_id"][0].strip()
            ):
                raise ValueError("one goal_id is required")
            gid = query["goal_id"][0]
            route = goal_acceptance_route(self.server.registry_path, gid, str(self.server.runtime_root))
            result = public_goal_acceptance(inspect_goal_acceptance(**route))
            goal = load_goal_from_registry(route["registry_path"], gid) or {}
            repo_val = goal.get("repo") or goal.get("project")
            repo_root = Path(str(repo_val)) if isinstance(repo_val, str) and repo_val.strip() else None
            explorer = self._inspect_mounted_verify_tree(
                runtime_root=self.server.runtime_root,
                repo_root=repo_root,
                acceptance_contract=result.get("goal_acceptance_contract"),
            )
            extra = {"mounted_verify_tree": explorer} if explorer else {}
            self._send_json({**result, "goal_id": gid, **extra})
        except (OSError, TypeError, ValueError, RuntimeError):
            self._send_error(
                "Acceptance is unavailable for this Goal; reload after its local authority is available.",
                status=409,
                error_code="goal_acceptance_unavailable",
            )

    def _goal_acceptance_update(self) -> None:
        from .acceptance import (
            configure_goal_acceptance,
            handoff_goal_outcomes,
            mutate_goal_acceptance_tree,
            refine_goal_outcome,
            public_goal_acceptance,
            verify_goal_acceptance, goal_acceptance_route,
        )

        try:
            body = self._read_json()
            if set(body) - {
                "goal_id",
                "action",
                "document",
                "refinement",
                "expected_provider_revision",
                "operation_id",
            }:
                raise ValueError("unknown acceptance request fields")
            goal_id, action = body.get("goal_id"), body.get("action")
            if action == "disable":  # Retained client spelling; no feature switch.
                action = "clear-checks"
            revision = body.get("expected_provider_revision")
            if (
                not isinstance(goal_id, str)
                or not goal_id.strip()
                or not isinstance(revision, str)
                or not revision
            ):
                raise ValueError("Goal and current provider revision are required")
            common: dict[str, Any] = {
                **goal_acceptance_route(self.server.registry_path, goal_id,
                                        str(self.server.runtime_root)),
                "execute": True,
            }
            if action in {"preview-handoff", "handoff"}:
                if set(body) != {"goal_id", "action", "document", "expected_provider_revision", "operation_id"}:
                    raise ValueError("unexpected handoff fields")
                if not isinstance(body["document"], dict) or not isinstance(body["operation_id"], str) or not body["operation_id"]:
                    raise ValueError("handoff requires a selection document and stable operation id")
                common["execute"] = action == "handoff"
                result = public_goal_acceptance(handoff_goal_outcomes(**common, document=body["document"],
                    operation_id=body["operation_id"], expected_provider_revision=revision))
            elif action == "refine":
                if set(body) != {"goal_id", "action", "refinement", "expected_provider_revision", "operation_id"}:
                    raise ValueError("refine requires an exact outcome request")
                if not isinstance(body["refinement"], dict) or not isinstance(body["operation_id"], str) or not body["operation_id"]:
                    raise ValueError("refine requires a document and stable operation id")
                result = public_goal_acceptance(refine_goal_outcome(**common, refinement=body["refinement"],
                    operation_id=body["operation_id"], expected_provider_revision=revision))
            elif action == "verify":
                if set(body) - {"goal_id", "action", "expected_provider_revision"}:
                    raise ValueError("check does not accept declarations or results")
                result = verify_goal_acceptance(
                    **common, expected_provider_revision=revision
                )
            elif action in {"bind-mounted-packs", "run-tree"}:
                dispatched = self._dispatch_capability_acceptance_action(
                    action=str(action),
                    goal_id=goal_id,
                    revision=revision,
                    body=body,
                )
                if dispatched is None:
                    raise ValueError("unknown acceptance operation")
                result = dispatched
            elif action in _TREE_ACTION_MAP:
                document, operation_id = body.get("document"), body.get("operation_id")
                if (document is not None and not isinstance(document, dict)) or not isinstance(operation_id, str) or not operation_id:
                    raise ValueError("AcceptanceTree mutation requires a JSON document and stable operation identity")
                result = public_goal_acceptance(mutate_goal_acceptance_tree(
                    **common, tree_operation=_TREE_ACTION_MAP[action], document=document,
                    expected_provider_revision=revision, operation_id=operation_id))
            elif action in {"configure", "clear-checks"}:
                document = body.get("document")
                if (
                    action == "configure"
                    and not isinstance(document, dict)
                    or action == "clear-checks"
                    and document is not None
                ):
                    raise ValueError(
                        "configuration requires a document; clear-checks requires no document"
                    )
                operation_id = body.get("operation_id")
                if not isinstance(operation_id, str) or not operation_id:
                    raise ValueError(
                        "configuration requires a stable operation identity"
                    )
                result = public_goal_acceptance(
                    configure_goal_acceptance(
                        **common,
                        document=document,
                        expected_provider_revision=revision,
                        operation_id=operation_id,
                    )
                )
            else:
                raise ValueError("unknown acceptance operation")
            self._send_json({**result, "goal_id": goal_id})
        except (OSError, TypeError, ValueError, RuntimeError):
            # An uncertain check is never automatically replayed. The caller
            # can inspect the current receipt before explicitly running again.
            self._send_error(
                "Acceptance could not be applied or checked. Read back the current contract and receipt before retrying.",
                status=409,
                error_code="goal_acceptance_operation_failed",
            )
