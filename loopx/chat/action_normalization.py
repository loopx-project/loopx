"""Host-fact adapter for built-in typed Chat action normalization.

All validation and normalization rules for the 15 built-in Chat action kinds
live in ``loopx/control_plane/collaboration/chat_action_normalization.ts`` and
run through a single coarse-grained Effect runtime call (``chat.action.normalize``).
This module retains only filesystem, registry, session-binding, and endpoint
eligibility observations. Lock-acquiring and capability-resolving host checks
run ONLY AFTER pure TypeScript parameter validation succeeds.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any
from collections.abc import Mapping

from ..agent_registry import registered_agent_ids_for_goal
from ..control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..control_plane.goals.activation import goal_activation_state
from ..control_plane.runtime.time import now_utc
from ..control_plane.todos.contract import TODO_ACTION_KIND_ADVANCEMENT_VALUES
from ..public_safe_text import OPAQUE_ID_PATTERN
from ..registry import registry_goals


# Retained for tests/control_plane/test_compact_identifier_shape_owner.py.
_AUTHORITY_PRINCIPAL = re.compile(r"^[a-z][a-z0-9._-]{0,30}:[A-Za-z0-9._:-]{1,200}$")

_GOAL_VIA_TODO_SOURCE = frozenset({"todo.create", "todo.update", "monitor.update"})
_GOAL_VIA_REGISTRY = frozenset({
    "goal.acceptance.check",
    "operation.execute",
    "run.correct",
    "goal.update",
    "goal.lifecycle",
    "agent.bind",
    "heartbeat.bind",
    "team.plan",
    "monitor.create",
    "gate.resolve",
})


class WorkspaceNotGranted(ValueError):
    """The supplied directory exists but is outside all configured roots."""


def _exact_number_tokens(value: object, *, prefix: list[object]) -> list[list[object]]:
    """Record exact Python spellings for floats and ints outside JS safe range."""
    tokens: list[list[object]] = []

    def visit(item: object, path: list[object]) -> None:
        if type(item) is float:
            if not math.isfinite(item):
                raise ValueError("Out of range float values are not JSON compliant")
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif type(item) is int and abs(item) > 2**53 - 1:
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif isinstance(item, Mapping):
            for key, child in item.items():
                visit(child, [*path, str(key)])
        elif isinstance(item, (list, tuple)):
            for index, child in enumerate(item):
                visit(child, [*path, index])

    visit(value, prefix)
    return tokens


class ChatActionNormalizationMixin:
    """Gather host facts and delegate typed action normalization to TypeScript."""

    def _goal(self, goal_id: str) -> dict[str, Any]:
        raise NotImplementedError

    @staticmethod
    def _allowed_parameters(
        parameters: Mapping[str, Any], *, allowed: set[str],
    ) -> dict[str, Any]:
        raise NotImplementedError

    def _configured_workspace_roots(self) -> list[Path]:
        roots: list[Path] = []
        for root in getattr(self, "workspace_roots", ()):
            try:
                resolved = Path(root).expanduser().resolve(strict=True)
            except OSError:
                continue
            if resolved.is_dir():
                roots.append(resolved)
        return roots

    @staticmethod
    def _validate_workspace_subpath(raw_subpath: object) -> str:
        if (
            not isinstance(raw_subpath, str)
            or not raw_subpath.strip()
            or "\x00" in raw_subpath
            or "\\" in raw_subpath
            or len(raw_subpath) > 400
        ):
            raise ValueError("workspace_subpath must be a safe relative directory path")
        cleaned = raw_subpath.strip()
        if cleaned.startswith("/"):
            raise ValueError("workspace_subpath must be a relative directory path")
        parts = cleaned.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError("workspace_subpath must not contain traversal or empty segments")
        return "/".join(parts)

    def _match_configured_workspace_root(self, resolved_path: Path) -> Path | None:
        matches = [
            root
            for root in self._configured_workspace_roots()
            if resolved_path == root or resolved_path.is_relative_to(root)
        ]
        if not matches:
            return None
        return max(matches, key=lambda root: len(root.parts))

    def _resolve_configured_workspace_subpath(
        self, parameters: Mapping[str, object], workspace_ref: str
    ) -> tuple[Path, dict[str, object]] | None:
        from .actions import ProtectedActionGate, goal_workspace_ref

        if parameters.get("open_session") is not False:
            return None
        root_ref = parameters.get("workspace_root_ref")
        raw_subpath = parameters.get("workspace_subpath")
        if not isinstance(root_ref, str) or not root_ref or raw_subpath is None:
            return None
        try:
            subpath = self._validate_workspace_subpath(raw_subpath)
        except ValueError:
            return None
        allowed_root = next(
            (root for root in self._configured_workspace_roots() if goal_workspace_ref(root) == root_ref),
            None,
        )
        if allowed_root is None:
            return None
        try:
            resolved = (allowed_root / subpath).resolve(strict=True)
        except OSError as exc:
            raise ProtectedActionGate(
                "goal.create",
                gate={
                    "kind": "workspace_unavailable",
                    "summary": "The selected workspace directory is unavailable.",
                    "next_action": "Choose an existing workspace directory and regenerate this preview.",
                },
            ) from exc
        if not resolved.is_dir():
            raise ProtectedActionGate(
                "goal.create",
                gate={
                    "kind": "workspace_unavailable",
                    "summary": "The selected workspace directory is unavailable.",
                    "next_action": "Choose an existing workspace directory and regenerate this preview.",
                },
            )
        if not resolved.is_relative_to(allowed_root) or goal_workspace_ref(resolved) != workspace_ref:
            return None
        return resolved, {
            "id": "",
            "domain": "project-goal-control-plane",
            "repo": str(resolved),
            "adapter": {"kind": "generic_project_goal_v0"},
        }

    def _observe_workspace_fact(
        self, parameters: Mapping[str, Any]
    ) -> dict[str, object] | None:
        from .actions import goal_workspace_ref

        raw_path = parameters.get("workspace_path")
        if "workspace_path" in parameters and raw_path is not None:
            if not isinstance(raw_path, str) or not raw_path.strip() or "\x00" in raw_path:
                return None
            candidate = Path(raw_path.strip()).expanduser()
            if not candidate.is_absolute():
                return {"status": "error", "message": "workspace_path must be an absolute directory"}
            try:
                resolved = candidate.resolve(strict=True)
            except OSError:
                return {"status": "error", "message": "workspace_path does not exist"}
            if not resolved.is_dir():
                return {"status": "error", "message": "workspace_path must be an existing directory"}
            allowed_root = self._match_configured_workspace_root(resolved)
            if allowed_root is None:
                return {
                    "status": "not_granted",
                    "message": "workspace_path must lie within a server-configured workspace root (--scan-path)",
                }
            fact: dict[str, object] = {
                "status": "ok",
                "workspace_ref": goal_workspace_ref(resolved),
            }
            if resolved != allowed_root:
                fact["workspace_root_ref"] = goal_workspace_ref(allowed_root)
                fact["workspace_subpath"] = resolved.relative_to(allowed_root).as_posix()
            return fact

        root_ref = parameters.get("workspace_root_ref")
        raw_subpath = parameters.get("workspace_subpath")
        if root_ref is None or raw_subpath is None:
            return None
        if not isinstance(root_ref, str) or not OPAQUE_ID_PATTERN.fullmatch(root_ref.strip()):
            return None
        try:
            subpath = self._validate_workspace_subpath(raw_subpath)
        except ValueError:
            return None
        cleaned_root = root_ref.strip()
        allowed_root = next(
            (root for root in self._configured_workspace_roots() if goal_workspace_ref(root) == cleaned_root),
            None,
        )
        if allowed_root is None:
            return {
                "status": "error",
                "message": "workspace_root_ref must match a server-configured workspace root (--scan-path)",
            }
        try:
            resolved = (allowed_root / subpath).resolve(strict=True)
        except OSError:
            return {"status": "error", "message": "workspace_subpath does not exist"}
        if not resolved.is_dir():
            return {"status": "error", "message": "workspace_subpath must be an existing directory"}
        if not resolved.is_relative_to(allowed_root):
            return {"status": "error", "message": "workspace_subpath must stay within its configured workspace root"}
        fact = {"status": "ok", "workspace_ref": goal_workspace_ref(resolved)}
        if resolved != allowed_root:
            fact["workspace_root_ref"] = cleaned_root
            fact["workspace_subpath"] = resolved.relative_to(allowed_root).as_posix()
        return fact

    def _apply_operation_agent_binding_check(
        self,
        check: Mapping[str, Any],
        goal: dict[str, Any],
        normalized: dict[str, Any],
    ) -> None:
        from ..control_plane.collaboration.goal_instance_scope import collaboration_goal_scope
        from ..control_plane.goals.activation import goal_is_stopped
        from ..thread_agent_binding import (
            collect_accepted_bindings,
            resolve_registry_thread_agent_binding,
            resolve_thread_agent_binding,
        )

        goal_id = str(check["goal_id"])
        agent_id = str(check["agent_id"])
        executor = dict(check["executor"])
        exec_kind = executor.get("kind")

        if exec_kind == "agent_session":
            binding = resolve_registry_thread_agent_binding(
                registry_path=self.registry_path,
                host_surface=str(executor.get("host_surface", "")),
                thread_id=str(executor.get("thread_id", "")),
            )
            if (
                binding.get("status") != "bound"
                or (binding.get("goal_id"), binding.get("agent_id")) != (goal_id, agent_id)
            ):
                raise ValueError(
                    "agent operation requires the original registered session"
                )

        with collaboration_goal_scope(
            self.registry_path,
            goal_id=goal_id,
            agents=(agent_id,),
            require_active=True,
        ) as scope:
            if goal_is_stopped(scope.goal):
                raise ValueError("agent operation Goal is stopped")
            if scope.current_goal_ref is not None:
                normalized["origin_goal_ref"] = scope.current_goal_ref
            if exec_kind == "managed_turn":
                from ..control_plane.collaboration.operation_handoff import (
                    managed_operation_binding_current,
                )

                if not managed_operation_binding_current(
                    self.store.root.parent.parent,
                    {
                        "goal_id": goal_id,
                        "agent_id": agent_id,
                        "executor": executor,
                        "origin_goal_ref": scope.current_goal_ref,
                    },
                ):
                    raise ValueError(
                        "managed operation requires its current Turn session and profile"
                    )

        if exec_kind == "managed_turn":
            selected_route = check.get("selected_route")
            if isinstance(selected_route, Mapping):
                selected_binding = resolve_thread_agent_binding(
                    goal,
                    host_surface=selected_route.get("host_surface"),
                    thread_id=selected_route.get("thread_id"),
                )
                selected_route = {
                    **dict(selected_route),
                    "host_surface": selected_binding["host_surface"],
                    "thread_id": selected_binding["thread_id"],
                }
            normalized["source_route"] = effect_runtime_result(
                "operation.source_route.resolve",
                {
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                    "bindings": collect_accepted_bindings([goal]),
                    "selected_route": selected_route,
                },
            )["source_route"]

    def _gather_host_facts(
        self, action_kind: str, parameters: Mapping[str, Any]
    ) -> tuple[dict[str, object], dict[str, Any] | None]:
        from .todo_source import resolve_chat_todo_source

        facts: dict[str, object] = {}
        goal: dict[str, Any] | None = None
        goal_id: str | None = None
        raw_goal = parameters.get("goal_id")
        if isinstance(raw_goal, str):
            token = raw_goal.strip()
            if OPAQUE_ID_PATTERN.fullmatch(token):
                goal_id = token

        if action_kind in _GOAL_VIA_TODO_SOURCE and goal_id is not None:
            try:
                goal = resolve_chat_todo_source(self, goal_id).goal
            except ValueError as exc:
                facts["goal_error"] = str(exc)
        elif action_kind in _GOAL_VIA_REGISTRY and goal_id is not None:
            try:
                goal = self._goal(goal_id)
            except ValueError as exc:
                facts["goal_error"] = str(exc)

        if goal is not None:
            facts["registered_agent_ids"] = sorted(registered_agent_ids_for_goal(goal))

        if action_kind == "goal.lifecycle" and goal is not None:
            facts["goal_activation_state"] = goal_activation_state(goal).value

        if action_kind == "goal.create" and goal_id is not None:
            facts["goal_id_exists"] = any(
                str(entry.get("id") or "") == goal_id
                for entry in registry_goals(self._registry())
            )
            workspace = self._observe_workspace_fact(parameters)
            if workspace is not None:
                facts["workspace"] = workspace

        if action_kind == "operation.execute":
            facts["now_iso"] = now_utc().isoformat()

        if action_kind == "team.plan":
            facts["supported_action_kinds"] = sorted(TODO_ACTION_KIND_ADVANCEMENT_VALUES)

        return facts, goal

    @staticmethod
    def _restore_exact_python_values(
        action_kind: str,
        raw_parameters: Mapping[str, Any],
        normalized: dict[str, Any],
    ) -> None:
        """Restore exact Python float/int/opaque JSON values lost across JS JSON round-trip."""
        if action_kind == "operation.execute" and isinstance(raw_parameters.get("payload"), Mapping):
            normalized["payload"] = dict(raw_parameters["payload"])
        elif action_kind == "goal.acceptance.check" and isinstance(raw_parameters.get("document"), Mapping):
            normalized["document"] = dict(raw_parameters["document"])
        elif action_kind == "pr.merge":
            if "pr_number" in normalized and "pr_number" in raw_parameters:
                normalized["pr_number"] = raw_parameters["pr_number"]
            if "approval_review" in normalized and isinstance(raw_parameters.get("approval_review"), Mapping):
                normalized["approval_review"] = dict(raw_parameters["approval_review"])
        elif action_kind == "todo.update":
            for key in ("task_lease_expected_version", "priority"):
                if key in normalized and key in raw_parameters:
                    normalized[key] = raw_parameters[key]
        elif action_kind == "todo.create":
            if "priority" in normalized and "priority" in raw_parameters:
                normalized["priority"] = raw_parameters["priority"]
        elif action_kind == "goal.create":
            if "native_token_budget" in normalized and "native_token_budget" in raw_parameters:
                normalized["native_token_budget"] = raw_parameters["native_token_budget"]
        elif action_kind == "team.plan":
            raw_plan = raw_parameters.get("plan")
            norm_plan = normalized.get("plan")
            if (
                isinstance(raw_plan, Mapping)
                and isinstance(norm_plan, Mapping)
                and isinstance(raw_plan.get("quota_envelope"), Mapping)
            ):
                normalized["plan"] = {
                    **dict(norm_plan),
                    "quota_envelope": dict(raw_plan["quota_envelope"]),
                }

    def _normalize(
        self, action_kind: str, parameters: Mapping[str, Any]
    ) -> dict[str, Any]:
        from .actions import ProtectedActionGate

        if action_kind == "team.plan" and isinstance(parameters.get("plan"), Mapping):
            from ..control_plane.runtime.public_safety import validate_public_safe_value
            validate_public_safe_value(parameters["plan"], path="steward_team_plan_preview")

        params_dict = dict(parameters)
        try:
            json.dumps(params_dict, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"typed action parameters must be valid JSON: {exc}") from exc

        host_facts, goal = self._gather_host_facts(action_kind, params_dict)
        request_payload: dict[str, object] = {
            "action_kind": action_kind,
            "parameters": params_dict,
            "host_facts": host_facts,
        }
        tokens = _exact_number_tokens(params_dict, prefix=["parameters"])
        if tokens:
            request_payload["source_number_tokens"] = tokens

        try:
            outcome = effect_runtime_result("chat.action.normalize", request_payload)
        except EffectRuntimeRejected as exc:
            if exc.diagnostic_code == "delegated_request_rejected":
                raise EffectRuntimeRejected(str(exc), diagnostic_code="invalid_request") from exc
            if exc.diagnostic_code and exc.diagnostic_code != "invalid_request":
                raise
            raise ValueError(str(exc)) from exc

        kind = outcome.get("outcome")
        if kind == "gate":
            raise ProtectedActionGate(
                str(outcome["action_kind"]),
                gate=dict(outcome["gate"]),  # type: ignore[arg-type]
            )
        if kind == "workspace_not_granted":
            raise WorkspaceNotGranted(str(outcome["message"]))

        normalized = dict(outcome["parameters"])  # type: ignore[arg-type]
        self._restore_exact_python_values(action_kind, params_dict, normalized)
        post_checks = outcome.get("post_host_checks")
        if isinstance(post_checks, Mapping):
            resolve_ep = post_checks.get("resolve_endpoint_agent")
            if isinstance(resolve_ep, Mapping):
                assert goal is not None
                normalized["agent_id"] = self._resolve_goal_agent(
                    str(resolve_ep["goal_id"]),
                    str(resolve_ep["endpoint_id"]),
                    goal=goal,
                )
            op_check = post_checks.get("operation_agent_binding")
            if isinstance(op_check, Mapping):
                assert goal is not None
                self._apply_operation_agent_binding_check(op_check, goal, normalized)

        if action_kind == "team.plan":
            from ..control_plane.runtime.public_safety import validate_public_safe_value
            validate_public_safe_value(normalized["plan"], path="steward_team_plan_preview")
        elif action_kind == "goal.create" and normalized.get("agent_id"):
            self._creation_agent_eligibility(
                str(normalized["agent_id"]),
                host_session=normalized.get("open_session") is False,
            )
        elif action_kind in {"agent.bind", "heartbeat.bind"} and normalized.get("agent_id"):
            self._agent_eligibility(str(normalized["agent_id"]))

        return normalized
