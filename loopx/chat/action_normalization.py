"""Normalization owner for built-in typed Chat actions."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import re
from typing import Any, Mapping

from ..agent_registry import registered_agent_ids_for_goal
from ..capabilities.issue_fix.github_public import _REPO_PATTERN
from ..control_plane.content_digest import BARE_SHA256_PATTERN
from ..control_plane.runtime.time import now_utc, parse_timestamp, utc_isoformat
from ..control_plane.todos.contract import require_supported_todo_resume_when
from ..registry import registry_goals


_AUTHORITY_PRINCIPAL = re.compile(r"^[a-z][a-z0-9._-]{0,30}:[A-Za-z0-9._:-]{1,200}$")


class WorkspaceNotGranted(ValueError):
    """The supplied directory exists but is outside all configured roots."""


class ChatActionNormalizationMixin:
    """Normalize typed action inputs without owning effects or persistence."""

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

    def _normalize(
        self, action_kind: str, parameters: Mapping[str, Any]
    ) -> dict[str, Any]:
        # Imported lazily to retain the compatibility helpers in chat.actions
        # without introducing a module initialization cycle.
        from .actions import (
            ProtectedActionGate,
            _digest,
            _normalize_cadence,
            _opaque,
            _text,
            goal_workspace_ref,
        )
        from .todo_source import resolve_chat_todo_source

        if action_kind == "goal.acceptance.check":
            values = self._allowed_parameters(parameters, allowed={"goal_id", "document", "prepared_by"})
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            goal = self._goal(goal_id)
            document = values.get("document")
            if not isinstance(document, Mapping):
                raise ValueError("a prepared check requires an acceptance document")
            prepared_by = values.get("prepared_by")
            if prepared_by is not None:
                if prepared_by not in registered_agent_ids_for_goal(goal):
                    raise ValueError("the preparing Agent must be registered for this Goal")
            return {"goal_id": goal_id, "document": dict(document), "prepared_by": prepared_by}
        if action_kind == "operation.execute":
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "schema_version",
                    "goal_id",
                    "agent_id",
                    "domain",
                    "operation_kind",
                    "operation_schema",
                    "payload_ref",
                    "payload",
                    "payload_digest",
                    "projection",
                    "destination_account_ref",
                    "expires_at",
                    "authorized_principals",
                    "executor",
                    "source_route",
                },
            )
            if values.get("schema_version") != "loopx_operation_request_v0":
                raise ValueError(
                    "operation.execute requires loopx_operation_request_v0"
                )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            goal = self._goal(goal_id)
            agent_id = _opaque(values.get("agent_id"), field="agent_id")
            if agent_id not in registered_agent_ids_for_goal(goal):
                raise ValueError("operation agent_id must be registered for the Goal")
            payload = values.get("payload")
            if not isinstance(payload, Mapping):
                raise ValueError("operation payload must be an object")
            payload_digest = str(values.get("payload_digest") or "").strip()
            if not BARE_SHA256_PATTERN.fullmatch(payload_digest):
                raise ValueError("operation payload_digest must be lowercase SHA-256")
            if _digest(payload) != payload_digest:
                raise ValueError("operation payload_digest does not match payload")

            projection = values.get("projection")
            if not isinstance(projection, Mapping):
                raise ValueError("operation projection must be an object")
            projection_values = self._allowed_parameters(
                projection,
                allowed={
                    "schema_version",
                    "title",
                    "subtitle",
                    "focus",
                    "fields",
                    "warning",
                    "simulated",
                },
            )
            if (
                projection_values.get("schema_version")
                != "loopx_operation_projection_v0"
            ):
                raise ValueError(
                    "operation projection requires loopx_operation_projection_v0"
                )
            normalized_projection: dict[str, Any] = {
                "schema_version": "loopx_operation_projection_v0",
                "title": _text(
                    projection_values.get("title"),
                    field="projection.title",
                    limit=80,
                ),
                "subtitle": _text(
                    projection_values.get("subtitle"),
                    field="projection.subtitle",
                    limit=120,
                ),
                "focus": _text(
                    projection_values.get("focus"),
                    field="projection.focus",
                    limit=120,
                ),
                "warning": _text(
                    projection_values.get("warning"),
                    field="projection.warning",
                    limit=300,
                ),
            }
            if not isinstance(projection_values.get("simulated"), bool):
                raise ValueError("operation projection simulated must be true or false")
            normalized_projection["simulated"] = projection_values["simulated"]
            raw_fields = projection_values.get("fields")
            if not isinstance(raw_fields, list) or not 1 <= len(raw_fields) <= 12:
                raise ValueError("operation projection fields must contain 1-12 items")
            normalized_fields: list[dict[str, str]] = []
            for index, raw_field in enumerate(raw_fields):
                if not isinstance(raw_field, Mapping) or set(raw_field) != {
                    "label",
                    "value",
                }:
                    raise ValueError(
                        f"operation projection field {index + 1} is invalid"
                    )
                normalized_fields.append(
                    {
                        "label": _text(
                            raw_field.get("label"),
                            field=f"projection.fields[{index}].label",
                            limit=40,
                        ),
                        "value": _text(
                            raw_field.get("value"),
                            field=f"projection.fields[{index}].value",
                            limit=120,
                        ),
                    }
                )
            normalized_projection["fields"] = normalized_fields

            raw_executor = values.get("executor")
            origin_goal_ref = None
            if isinstance(raw_executor, Mapping) and raw_executor.get("kind") in {
                "agent_session",
                "managed_turn",
            }:
                from ..control_plane.collaboration.goal_instance_scope import (
                    collaboration_goal_scope,
                )
                from ..control_plane.effect_runtime import (
                    EffectRuntimeRejected,
                    effect_runtime_result,
                )
                from ..control_plane.goals.activation import goal_is_stopped
                from ..thread_agent_binding import resolve_registry_thread_agent_binding

                try:
                    executor = dict(
                        effect_runtime_result(
                            "operation.agent_executor.normalize",
                            {"executor": dict(raw_executor)},
                        )
                    )
                except EffectRuntimeRejected as exc:
                    raise ValueError(str(exc)) from exc
                binding = (
                    resolve_registry_thread_agent_binding(
                        registry_path=self.registry_path,
                        host_surface=str(executor.get("host_surface", "")),
                        thread_id=str(executor.get("thread_id", "")),
                    )
                    if executor["kind"] == "agent_session"
                    else None
                )
                if executor["kind"] == "agent_session" and (
                    binding.get("status") != "bound"
                    or (
                        binding.get("goal_id"),
                        binding.get("agent_id"),
                    )
                    != (goal_id, agent_id)
                ):
                    raise ValueError(
                        "agent operation requires the original registered session"
                    )
                if normalized_projection["simulated"] is not False:
                    raise ValueError(
                        "agent execution handoff cannot masquerade as simulation"
                    )
                with collaboration_goal_scope(
                    self.registry_path,
                    goal_id=goal_id,
                    agents=(agent_id,),
                    require_active=True,
                ) as scope:
                    if goal_is_stopped(scope.goal):
                        raise ValueError("agent operation Goal is stopped")
                    origin_goal_ref = scope.current_goal_ref
                    if executor["kind"] == "managed_turn":
                        from ..control_plane.collaboration.operation_handoff import (
                            managed_operation_binding_current,
                        )

                        if not managed_operation_binding_current(
                            self.store.root.parent.parent,
                            {
                                "goal_id": goal_id,
                                "agent_id": agent_id,
                                "executor": executor,
                                "origin_goal_ref": origin_goal_ref,
                            },
                        ):
                            raise ValueError(
                                "managed operation requires its current Turn session and profile"
                            )
            elif not isinstance(raw_executor, Mapping) or set(raw_executor) != {
                "extension_id",
                "protocol",
                "permission",
                "revision",
            }:
                raise ValueError("operation executor binding is invalid")
            else:
                executor = {
                    field: _opaque(raw_executor.get(field), field=f"executor.{field}")
                    for field in ("extension_id", "protocol", "permission", "revision")
                }
            managed_source = executor.get("kind") == "managed_turn"
            if not managed_source and "source_route" in values:
                raise ValueError("source route selection requires a managed executor")
            source_route = None
            if managed_source:
                from ..control_plane.effect_runtime import effect_runtime_result
                from ..thread_agent_binding import (
                    collect_accepted_bindings,
                    resolve_thread_agent_binding,
                )

                selected_route = values.get("source_route")
                if isinstance(selected_route, Mapping):
                    selected_binding = resolve_thread_agent_binding(
                        goal,
                        host_surface=selected_route.get("host_surface"),
                        thread_id=selected_route.get("thread_id"),
                    )
                    selected_route = {
                        **selected_route,
                        "host_surface": selected_binding["host_surface"],
                        "thread_id": selected_binding["thread_id"],
                    }

                source_route = effect_runtime_result(
                    "operation.source_route.resolve",
                    {
                        "goal_id": goal_id,
                        "agent_id": agent_id,
                        "bindings": collect_accepted_bindings([goal]),
                        "selected_route": selected_route,
                    },
                )["source_route"]
            expires_at = parse_timestamp(
                _text(values.get("expires_at"), field="expires_at", limit=80)
            )
            if expires_at is None:
                raise ValueError("operation expires_at must be an ISO-8601 timestamp")
            current = now_utc()
            if not current < expires_at <= current + timedelta(days=7):
                raise ValueError("operation expiry must be within the next seven days")
            raw_principals = values.get("authorized_principals")
            if (
                not isinstance(raw_principals, list)
                or not 1 <= len(raw_principals) <= 20
            ):
                raise ValueError(
                    "operation authorized_principals must contain 1-20 identities"
                )
            principals: list[str] = []
            for raw_principal in raw_principals:
                principal = str(raw_principal or "").strip()
                if not _AUTHORITY_PRINCIPAL.fullmatch(principal):
                    raise ValueError(
                        "operation authorized_principals must use provider:subject values"
                    )
                if principal not in principals:
                    principals.append(principal)
            return {
                "schema_version": "loopx_operation_request_v0",
                "goal_id": goal_id,
                "agent_id": agent_id,
                "domain": _opaque(values.get("domain"), field="domain"),
                "operation_kind": _opaque(
                    values.get("operation_kind"), field="operation_kind"
                ),
                "operation_schema": _opaque(
                    values.get("operation_schema"), field="operation_schema"
                ),
                "payload_ref": _opaque(values.get("payload_ref"), field="payload_ref"),
                "payload": dict(payload),
                "payload_digest": payload_digest,
                "projection": normalized_projection,
                "projection_digest": _digest(normalized_projection),
                "destination_account_ref": _opaque(
                    values.get("destination_account_ref"),
                    field="destination_account_ref",
                ),
                "expires_at": utc_isoformat(expires_at),
                "authorized_principals": principals,
                "executor": executor,
                **(
                    {"source_route": source_route}
                    if executor.get("kind") == "managed_turn"
                    else {}
                ),
                **(
                    {"origin_goal_ref": origin_goal_ref}
                    if origin_goal_ref is not None
                    else {}
                ),
            }
        if action_kind == "todo.create":
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "goal_id",
                    "text",
                    "priority",
                    "agent_id",
                    "endpoint_id",
                    "start_execution",
                },
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            goal = resolve_chat_todo_source(self, goal_id).goal
            result = {
                "goal_id": goal_id,
                "text": _text(values.get("text"), field="text", limit=400),
            }
            if "priority" in values:
                result["priority"] = values["priority"]
            if values.get("endpoint_id"):
                endpoint_id = _opaque(values.get("endpoint_id"), field="endpoint_id")
                result["endpoint_id"] = endpoint_id
                result["agent_id"] = self._resolve_goal_agent(goal_id, endpoint_id, goal=goal)
            elif values.get("agent_id"):
                agent_id = _opaque(values.get("agent_id"), field="agent_id")
                if agent_id not in registered_agent_ids_for_goal(goal):
                    raise ProtectedActionGate(
                        "agent.bind",
                        gate={
                            "kind": "agent_binding_required",
                            "summary": "所选 Agent 身份尚未绑定到这个 Goal。",
                            "next_action": "先确认 Agent 绑定预览，再继续创建 Todo。",
                            "agent_id": agent_id,
                            "goal_id": goal_id,
                        },
                    )
                result["agent_id"] = agent_id
            if values.get("start_execution") is not None:
                if not isinstance(values["start_execution"], bool):
                    raise ValueError("start_execution must be true or false")
                result["start_execution"] = values["start_execution"]
            if result.get("start_execution") and not result.get("agent_id"):
                raise ValueError("start_execution requires an assigned Agent")
            return result
        if action_kind == "todo.update":
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "goal_id",
                    "todo_id",
                    "role",
                    "text",
                    "priority",
                    "clear_priority",
                    "status",
                    "note",
                    "evidence",
                    "agent_id",
                    "endpoint_id",
                    "operation",
                    "resume_when",
                    "successor_todo_ids",
                    "no_followup",
                    "task_lease_idempotency_key",
                    "task_lease_expected_version",
                    "review_basis",
                },
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            goal = resolve_chat_todo_source(self, goal_id).goal
            result: dict[str, Any] = {
                "goal_id": goal_id,
                "todo_id": _opaque(values.get("todo_id"), field="todo_id"),
            }
            operation = str(values.get("operation") or "edit").strip().lower()
            if operation not in {
                "edit",
                "reassign",
                "block",
                "defer",
                "complete",
                "supersede",
                "successor",
                "archive",
            }:
                raise ValueError(
                    "todo.update operation must be edit, reassign, block, defer, complete, supersede, successor, or archive"
                )
            result["operation"] = operation
            if values.get("role") is not None:
                todo_role = str(values["role"]).strip().lower()
                if todo_role not in {"agent", "user"}:
                    raise ValueError("todo.update role must be agent or user")
                result["role"] = todo_role
            if "review_basis" in values:
                basis = values["review_basis"]
                if (operation != "edit" or not values.get("text") or not isinstance(basis, dict)
                        or set(basis) - {"source_identity"} != {
                            "schema_version", "provider_revision", "source_authority", "registry_sha256",
                        }
                        or basis.get("schema_version") != "loopx_chat_canonical_update_basis_v0"
                        or any(not isinstance(x, str) or not x for x in basis.values())
                        or not BARE_SHA256_PATTERN.fullmatch(basis["registry_sha256"])
                        or ("source_identity" in basis and not BARE_SHA256_PATTERN.fullmatch(basis["source_identity"]))):
                    raise ValueError("Task edit requires its complete current source basis")
                result["review_basis"] = dict(basis)
            if values.get("text"):
                # Source-bound requirements use the existing journal's 8,000
                # character envelope, never the 400-character quick-action copy.
                result["text"] = _text(values["text"], field="text", limit=8000 if "review_basis" in result else 400)
            if values.get("status"):
                status = str(values["status"]).strip().lower()
                if status not in {"open", "blocked", "deferred"}:
                    raise ValueError(
                        "todo.update status must be open, blocked, or deferred"
                    )
                result["status"] = status
            if values.get("note"):
                result["note"] = _text(values["note"], field="note", limit=600)
            if values.get("evidence"):
                if operation != "complete":
                    raise ValueError("todo.update evidence requires operation=complete")
                result["evidence"] = _text(values["evidence"], field="evidence", limit=600)
            if "priority" in values:
                result["priority"] = values["priority"]
            if values.get("endpoint_id"):
                endpoint_id = _opaque(values["endpoint_id"], field="endpoint_id")
                result["endpoint_id"] = endpoint_id
                result["agent_id"] = self._resolve_goal_agent(goal_id, endpoint_id, goal=goal)
            elif values.get("agent_id"):
                result["agent_id"] = _opaque(values["agent_id"], field="agent_id")
            if values.get("resume_when"):
                result["resume_when"] = require_supported_todo_resume_when(
                    _text(values["resume_when"], field="resume_when", limit=240)
                )
            if values.get("successor_todo_ids") is not None:
                if not isinstance(values["successor_todo_ids"], list):
                    raise ValueError("successor_todo_ids must be a list")
                result["successor_todo_ids"] = [
                    _opaque(item, field="successor_todo_ids")
                    for item in values["successor_todo_ids"][:20]
                ]
            if values.get("no_followup") is not None:
                if not isinstance(values["no_followup"], bool):
                    raise ValueError("no_followup must be true or false")
                result["no_followup"] = values["no_followup"]
            proof_fields = {"task_lease_idempotency_key", "task_lease_expected_version"}
            if proof_fields.intersection(values):
                if operation != "complete":
                    raise ValueError("execution proof requires todo.update operation=complete")
                if not proof_fields.issubset(values) or not result.get("agent_id"):
                    raise ValueError("completion execution proof requires agent_id, key and version")
                key = values["task_lease_idempotency_key"]
                version = values["task_lease_expected_version"]
                if not isinstance(key, str):
                    raise ValueError("task_lease_idempotency_key must be a compact opaque id")
                if isinstance(version, bool) or not isinstance(version, int) or version < 0:
                    raise ValueError("task_lease_expected_version must be a non-negative integer")
                result["task_lease_idempotency_key"] = _opaque(key, field="task_lease_idempotency_key")
                result["task_lease_expected_version"] = version
            if "clear_priority" in values:
                if not isinstance(values["clear_priority"], bool):
                    raise ValueError("clear_priority must be true or false")
                result["clear_priority"] = values["clear_priority"]
            if operation != "edit" and ("priority" in result or result.get("clear_priority")):
                raise ValueError("priority changes require todo.update operation=edit")
            required_by_operation = {
                "reassign": "agent_id",
                "defer": "resume_when",
                "supersede": "successor_todo_ids",
                "successor": "successor_todo_ids",
            }
            required = required_by_operation.get(operation)
            if required and not result.get(required):
                raise ValueError(f"todo.update {operation} requires {required}")
            if operation == "block" and not result.get("note"):
                raise ValueError("todo.update block requires note")
            if operation == "edit" and len(result) == 3:
                raise ValueError("todo.update requires text, priority, status, or note")
            return result
        if action_kind == "run.correct":
            values = self._allowed_parameters(
                parameters,
                allowed={"goal_id", "session_id", "message", "client_turn_id"},
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            self._goal(goal_id)
            session_id = _opaque(values.get("session_id"), field="session_id")
            client_turn_id = values.get("client_turn_id")
            normalized = {
                "goal_id": goal_id,
                "session_id": session_id,
                "message": _text(values.get("message"), field="message", limit=4000),
            }
            if client_turn_id:
                normalized["client_turn_id"] = _opaque(
                    client_turn_id, field="client_turn_id"
                )
            return normalized
        if action_kind == "goal.create":
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "goal_id",
                    "title",
                    "objective",
                    "completion_criteria",
                    "execution_boundary",
                    "agent_id",
                    "managed_agent_id",
                    "workspace_ref",
                    "workspace_path",
                    "workspace_root_ref",
                    "workspace_subpath",
                    "permission",
                    "heartbeat",
                    "stop_condition",
                    "initial_todos",
                    "native_token_budget",
                    "start_execution",
                    "open_session",
                },
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            if any(
                str(goal.get("id") or "") == goal_id
                for goal in registry_goals(self._registry())
            ):
                raise ValueError("goal_id already exists in the active LoopX registry")
            result: dict[str, Any] = {
                "goal_id": goal_id,
                "title": _text(values.get("title"), field="title", limit=200),
            }
            if "open_session" in values:
                # Only the explicit opt-out is retained: a caller that owns its own
                # conversation layer opens the first Session itself.
                if type(values["open_session"]) is not bool:
                    raise ValueError("open_session must be true or false")
                if values["open_session"] is False:
                    result["open_session"] = False
            if values.get("native_token_budget") is not None:
                budget = values["native_token_budget"]
                if type(budget) is not int or not 1 <= budget <= 999_999_999:
                    raise ValueError("native_token_budget must be an explicit positive token allowance")
                if values.get("agent_id") != "codex":
                    raise ValueError("native continuation requires the Codex endpoint")
                result["native_token_budget"] = budget
            for field in (
                "objective",
                "completion_criteria",
                "execution_boundary",
                "stop_condition",
            ):
                if values.get(field):
                    result[field] = _text(values[field], field=field, limit=1000)
            if "permission" in values or "start_execution" in values or "managed_agent_id" in values:
                from ..control_plane.effect_runtime import effect_runtime_result
                result.update(effect_runtime_result("goal.creation.execution.normalize", values))
            if result.get("open_session") is False and result.get("start_execution"):
                # start_execution queues the original task as the first Turn of the Session the
                # core opens; with open_session=false there is no such Session to carry it.
                raise ValueError("start_execution cannot be combined with open_session=false")
            for field in ("agent_id", "workspace_ref"):
                if values.get(field):
                    result[field] = _opaque(values[field], field=field)
            if "workspace_path" in values and values["workspace_path"] is not None:
                if result.get("open_session") is not False:
                    raise ValueError("workspace_path requires open_session=false")
                if values.get("workspace_root_ref") is not None or values.get("workspace_subpath") is not None:
                    raise ValueError("workspace_path cannot be combined with workspace_root_ref or workspace_subpath")
                raw_workspace_path = values["workspace_path"]
                if (
                    not isinstance(raw_workspace_path, str)
                    or not raw_workspace_path.strip()
                    or "\x00" in raw_workspace_path
                ):
                    raise ValueError("workspace_path must be an existing absolute directory")
                candidate_path = Path(raw_workspace_path.strip()).expanduser()
                if not candidate_path.is_absolute():
                    raise ValueError("workspace_path must be an absolute directory")
                try:
                    resolved_path = candidate_path.resolve(strict=True)
                except OSError as exc:
                    raise ValueError("workspace_path does not exist") from exc
                if not resolved_path.is_dir():
                    raise ValueError("workspace_path must be an existing directory")
                allowed_root = self._match_configured_workspace_root(resolved_path)
                if allowed_root is None:
                    raise WorkspaceNotGranted(
                        "workspace_path must lie within a server-configured workspace root (--scan-path)"
                    )
                expected_ref = goal_workspace_ref(resolved_path)
                if result.get("workspace_ref") and result["workspace_ref"] != expected_ref:
                    raise ValueError("workspace_ref does not match workspace_path")
                # Persist only server-root-relative references so raw local paths never
                # enter the public-safe proposal and resolution survives Core restarts.
                result["workspace_ref"] = expected_ref
                if resolved_path != allowed_root:
                    result["workspace_root_ref"] = goal_workspace_ref(allowed_root)
                    result["workspace_subpath"] = resolved_path.relative_to(allowed_root).as_posix()
            elif values.get("workspace_root_ref") is not None or values.get("workspace_subpath") is not None:
                if result.get("open_session") is not False:
                    raise ValueError("workspace_subpath requires open_session=false")
                if values.get("workspace_root_ref") is None or values.get("workspace_subpath") is None:
                    raise ValueError("workspace_root_ref and workspace_subpath must be provided together")
                root_ref = _opaque(values["workspace_root_ref"], field="workspace_root_ref")
                subpath = self._validate_workspace_subpath(values["workspace_subpath"])
                allowed_root = next(
                    (root for root in self._configured_workspace_roots() if goal_workspace_ref(root) == root_ref),
                    None,
                )
                if allowed_root is None:
                    raise ValueError(
                        "workspace_root_ref must match a server-configured workspace root (--scan-path)"
                    )
                try:
                    resolved_path = (allowed_root / subpath).resolve(strict=True)
                except OSError as exc:
                    raise ValueError("workspace_subpath does not exist") from exc
                if not resolved_path.is_dir():
                    raise ValueError("workspace_subpath must be an existing directory")
                if not resolved_path.is_relative_to(allowed_root):
                    raise ValueError("workspace_subpath must stay within its configured workspace root")
                expected_ref = goal_workspace_ref(resolved_path)
                if result.get("workspace_ref") and result["workspace_ref"] != expected_ref:
                    raise ValueError("workspace_ref does not match workspace_subpath")
                result["workspace_ref"] = expected_ref
                if resolved_path != allowed_root:
                    result["workspace_root_ref"] = root_ref
                    result["workspace_subpath"] = resolved_path.relative_to(allowed_root).as_posix()
            if result.get("completion_criteria") and not result.get("agent_id"):
                raise ValueError("completion_criteria require the Goal's selected Agent")
            if result.get("agent_id"):
                # A creation's Agent is refused as a typed gate, so a fresh install
                # learns which Agent is missing instead of reading a protocol sentence.
                self._creation_agent_eligibility(
                    str(result["agent_id"]), host_session=result.get("open_session") is False
                )
            if values.get("heartbeat") is not None:
                if not isinstance(values["heartbeat"], Mapping):
                    raise ValueError("heartbeat must be an object")
                heartbeat = self._allowed_parameters(
                    values["heartbeat"], allowed={"enabled", "cadence", "timezone"}
                )
                enabled = heartbeat.get("enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("heartbeat.enabled must be true or false")
                normalized_heartbeat: dict[str, Any] = {"enabled": enabled}
                if heartbeat.get("cadence"):
                    normalized_heartbeat["cadence"] = _normalize_cadence(
                        heartbeat["cadence"]
                    )
                if heartbeat.get("timezone"):
                    normalized_heartbeat["timezone"] = _text(
                        heartbeat["timezone"], field="heartbeat.timezone", limit=80
                    )
                result["heartbeat"] = normalized_heartbeat
            if values.get("initial_todos") is not None:
                if not isinstance(values["initial_todos"], list):
                    raise ValueError("initial_todos must be a list")
                result["initial_todos"] = [
                    _text(item, field="initial_todos", limit=400)
                    for item in values["initial_todos"][:20]
                ]
            return result
        if action_kind == "goal.update":
            if "reason" in parameters or "source_ref" in parameters or "prepared_by" in parameters:
                values = self._allowed_parameters(parameters, allowed={"goal_id", "objective", "reason", "source_ref", "prepared_by"})
                goal_id = _opaque(values.get("goal_id"), field="goal_id")
                goal = self._goal(goal_id)
                actor = values.get("prepared_by")
                if actor is not None and actor not in registered_agent_ids_for_goal(goal):
                    raise ValueError("the preparing Agent must be registered for this Goal")
                return {"goal_id": goal_id, "objective": _text(values.get("objective"), field="objective", limit=4096),
                    "reason": _text(values.get("reason"), field="reason", limit=1024),
                    "source_ref": _text(values.get("source_ref"), field="source_ref", limit=256), "prepared_by": actor}
            values = self._allowed_parameters(
                parameters,
                allowed={"goal_id", "title", "objective", "status", "write_scope"},
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            self._goal(goal_id)
            if set(values) == {"goal_id", "title"}:
                title = _text(values.get("title"), field="title", limit=200)
                if not isinstance(values["title"], str) or not any(c.isprintable() and not c.isspace() for c in title):
                    raise ValueError("title must be bounded visible text")
                return {"goal_id": goal_id, "title": title}
            # Keep every supplied field so a mixed request cannot become a rename.
            result = {"goal_id": goal_id}
            for field in ("title", "objective", "status"):
                if field in values:
                    result[field] = _text(values[field], field=field, limit=1000) if values[field] else None
            if "write_scope" in values and values["write_scope"] is None:
                result["write_scope"] = None
            elif "write_scope" in values:
                if not isinstance(values["write_scope"], list):
                    raise ValueError("write_scope must be a list")
                result["write_scope"] = [
                    _text(item, field="write_scope", limit=160)
                    for item in values["write_scope"][:20]
                ]
            if len(result) == 1:
                raise ValueError("goal.update requires at least one change")
            return result
        if action_kind == "goal.lifecycle":
            return self._normalize_goal_lifecycle(parameters)
        if action_kind == "agent.bind":
            values = self._allowed_parameters(
                parameters, allowed={"goal_id", "agent_id"}
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            self._goal(goal_id)
            agent_id = _opaque(values.get("agent_id"), field="agent_id")
            self._agent_eligibility(agent_id)
            return {
                "goal_id": goal_id,
                "agent_id": agent_id,
            }
        if action_kind == "heartbeat.bind":
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "goal_id",
                    "agent_id",
                    "cadence",
                    "timezone",
                    "stop_condition",
                    "notification_policy",
                    "operation",
                },
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            self._goal(goal_id)
            operation = str(values.get("operation") or "bind").strip().lower()
            if operation not in {"bind", "edit", "pause", "resume", "stop"}:
                raise ValueError(
                    "heartbeat operation must be bind, edit, pause, resume, or stop"
                )
            agent_id = _opaque(values.get("agent_id"), field="agent_id")
            self._agent_eligibility(agent_id)
            result: dict[str, Any] = {
                "goal_id": goal_id,
                "agent_id": agent_id,
                "operation": operation,
            }
            if values.get("cadence"):
                result["cadence"] = _normalize_cadence(values["cadence"])
            if values.get("timezone"):
                result["timezone"] = _text(
                    values["timezone"], field="timezone", limit=80
                )
            if values.get("stop_condition"):
                result["stop_condition"] = _text(
                    values["stop_condition"], field="stop_condition", limit=160
                ).lower()
            if values.get("notification_policy"):
                result["notification_policy"] = _opaque(
                    values["notification_policy"], field="notification_policy"
                )
            if operation == "bind" and not all(
                result.get(field) for field in ("cadence", "timezone", "stop_condition")
            ):
                raise ValueError(
                    "heartbeat bind requires cadence, timezone, and stop_condition"
                )
            if operation == "edit" and len(result) == 3:
                raise ValueError("heartbeat edit requires a configuration change")
            return result
        if action_kind == "team.plan":
            from ..control_plane.todos.contract import (
                TODO_ACTION_KIND_ADVANCEMENT_VALUES,
            )
            from ..control_plane.work_items.governed_transition_proposal import (
                validate_steward_team_plan_preview,
            )

            values = self._allowed_parameters(
                parameters,
                allowed={"goal_id", "plan", "requested_by"},
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            goal = self._goal(goal_id)
            plan = values.get("plan")
            if not isinstance(plan, Mapping):
                raise ValueError("team.plan requires the validated plan object")
            if str(plan.get("goal_id") or "") != goal_id:
                raise ValueError("team.plan Goal must match the plan's own Goal")
            # The plan is validated here against this Goal's registered Agents
            # and the host's shipped action kinds, and the apply re-validates the
            # same payload with the host's own facts before it creates anything,
            # so the stored parameters are never the thing that authorizes work.
            admitted = validate_steward_team_plan_preview(
                plan,
                registered_agent_ids=registered_agent_ids_for_goal(goal),
                supported_action_kinds=sorted(TODO_ACTION_KIND_ADVANCEMENT_VALUES),
            )
            return {
                "goal_id": goal_id,
                "plan": admitted,
                "requested_by": _opaque(
                    values.get("requested_by") or "owner", field="requested_by"
                ),
            }
        if action_kind == "monitor.create":
            from ..capabilities.native_chat.steward_monitor import normalize_steward_monitor_scope
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "goal_id",
                    "agent_id",
                    "target",
                    "target_key",
                    "task_repository",
                    "cadence",
                    "timezone",
                    "stop_condition",
                    "notification_rule",
                    "signal_scope",
                },
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            self._goal(goal_id)
            result = {
                "goal_id": goal_id,
                "agent_id": _opaque(values.get("agent_id"), field="agent_id"),
                "target": _text(values.get("target"), field="target", limit=400),
                "target_key": _opaque(values.get("target_key"), field="target_key"),
                "cadence": _normalize_cadence(values.get("cadence")),
                "timezone": _text(values.get("timezone"), field="timezone", limit=80),
            }
            if values.get("signal_scope") is not None:
                if not isinstance(values["signal_scope"], Mapping):
                    raise ValueError("signal_scope must be an object")
                result["signal_scope"] = normalize_steward_monitor_scope(values["signal_scope"])
            if values.get("task_repository"):
                raw_repo = _text(values["task_repository"], field="task_repository", limit=200)
                if _REPO_PATTERN.fullmatch(raw_repo):
                    raw_repo = f"git:github.com/{raw_repo}"
                result["task_repository"] = raw_repo
            stop_cond_raw = values.get("stop_condition")
            if stop_cond_raw:
                raw_text = _text(stop_cond_raw, field="stop_condition", limit=160)
                parsed_ts = parse_timestamp(raw_text)
                result["stop_condition"] = (
                    utc_isoformat(parsed_ts)
                    if parsed_ts is not None
                    else raw_text.lower()
                )
            if values.get("notification_rule"):
                result["notification_rule"] = _text(
                    values["notification_rule"], field="notification_rule", limit=400
                )
            return result
        if action_kind == "monitor.update":
            from ..capabilities.native_chat.steward_monitor import normalize_steward_monitor_scope
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "goal_id",
                    "todo_id",
                    "agent_id",
                    "operation",
                    "target",
                    "target_key",
                    "task_repository",
                    "cadence",
                    "stop_condition",
                    "session_id",
                    "endpoint_id",
                    "signal_scope",
                    "claim_operation_id",
                },
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            goal = resolve_chat_todo_source(self, goal_id).goal
            operation = str(values.get("operation") or "").strip().lower()
            if operation not in {"pause", "resume", "stop", "run_now", "edit"}:
                raise ValueError(
                    "monitor.update operation must be pause, resume, stop, run_now, or edit"
                )
            result = {
                "goal_id": goal_id,
                "todo_id": _opaque(values.get("todo_id"), field="todo_id"),
                "agent_id": _opaque(values.get("agent_id"), field="agent_id"),
                "operation": operation,
            }
            if values.get("signal_scope") is not None:
                if not isinstance(values["signal_scope"], Mapping):
                    raise ValueError("signal_scope must be an object")
                result["signal_scope"] = normalize_steward_monitor_scope(values["signal_scope"])
            if values.get("endpoint_id"):
                endpoint_id = _opaque(values["endpoint_id"], field="endpoint_id")
                result["endpoint_id"] = endpoint_id
                result["agent_id"] = self._resolve_goal_agent(goal_id, endpoint_id, goal=goal)
            if values.get("target"):
                result["target"] = _text(values["target"], field="target", limit=400)
            if values.get("target_key"):
                result["target_key"] = _opaque(values["target_key"], field="target_key")
            if values.get("task_repository"):
                raw_repo = _text(values["task_repository"], field="task_repository", limit=200)
                if _REPO_PATTERN.fullmatch(raw_repo):
                    raw_repo = f"git:github.com/{raw_repo}"
                result["task_repository"] = raw_repo
            if values.get("cadence"):
                result["cadence"] = _normalize_cadence(values["cadence"])
            if values.get("stop_condition"):
                raw_stop = _text(
                    values["stop_condition"], field="stop_condition", limit=160
                )
                parsed_ts = parse_timestamp(raw_stop)
                result["stop_condition"] = (
                    utc_isoformat(parsed_ts)
                    if parsed_ts is not None
                    else raw_stop.lower()
                )
            if values.get("session_id"):
                result["session_id"] = _opaque(values["session_id"], field="session_id")
            if operation == "edit" and len(result) == 4:
                raise ValueError(
                    "monitor edit requires target, target_key, cadence, stop_condition, or signal_scope"
                )
            if "claim_operation_id" in values:
                claim = values["claim_operation_id"]
                if operation != "edit" or not isinstance(claim, str):
                    raise ValueError("claim_operation_id requires a monitor edit and an opaque claim reference")
                result["claim_operation_id"] = _opaque(claim, field="claim_operation_id")
            return result
        if action_kind == "pr.merge":
            values = self._allowed_parameters(
                parameters,
                allowed={
                    "repository",
                    "pr_number",
                    "merge_method",
                    "admin_bypass",
                    "head_oid",
                    "base_ref",
                    "pr_url",
                    "approval_review",
                    "bypassed_gates",
                },
            )
            repository = str(values.get("repository") or "").strip()
            if not _REPO_PATTERN.fullmatch(repository):
                raise ValueError("pr.merge repository must be <owner>/<repo>")
            raw_num = values.get("pr_number")
            if isinstance(raw_num, bool) or not isinstance(raw_num, int) or raw_num < 1:
                raise ValueError("pr.merge pr_number must be a positive integer")
            method = str(values.get("merge_method") or "squash").strip().lower()
            if method not in {"squash", "merge", "rebase"}:
                raise ValueError("pr.merge merge_method must be squash, merge, or rebase")
            admin_bypass = values.get("admin_bypass", False)
            if not isinstance(admin_bypass, bool):
                raise ValueError("pr.merge admin_bypass must be true or false")
            result: dict[str, Any] = {
                "repository": repository,
                "pr_number": raw_num,
                "merge_method": method,
                "admin_bypass": admin_bypass,
            }
            for optional_text, limit in (("head_oid", 80), ("base_ref", 160), ("pr_url", 300)):
                if values.get(optional_text) is not None:
                    result[optional_text] = _text(values[optional_text], field=optional_text, limit=limit)
            if values.get("approval_review") is not None:
                if not isinstance(values["approval_review"], Mapping):
                    raise ValueError("pr.merge approval_review must be an object")
                result["approval_review"] = dict(values["approval_review"])
            if values.get("bypassed_gates") is not None:
                if not isinstance(values["bypassed_gates"], list) or not all(
                    isinstance(item, str) for item in values["bypassed_gates"]
                ):
                    raise ValueError("pr.merge bypassed_gates must be a list of gate labels")
                result["bypassed_gates"] = [item.strip() for item in values["bypassed_gates"] if item.strip()]
            return result
        if action_kind == "gate.resolve":
            values = self._allowed_parameters(
                parameters,
                allowed={"goal_id", "todo_id", "decision", "note", "agent_id"},
            )
            goal_id = _opaque(values.get("goal_id"), field="goal_id")
            self._goal(goal_id)
            decision = str(values.get("decision") or "").strip().lower()
            if decision not in {"approve", "reject", "cancel", "defer"}:
                raise ValueError(
                    "gate decision must be approve, reject, cancel, or defer"
                )
            result = {
                "goal_id": goal_id,
                "todo_id": _opaque(values.get("todo_id"), field="todo_id"),
                "decision": decision,
            }
            if values.get("note"):
                result["note"] = _text(values["note"], field="note", limit=600)
            if values.get("agent_id"):
                result["agent_id"] = _opaque(values["agent_id"], field="agent_id")
            return result
        raise ValueError(f"unsupported action_kind: {action_kind}")
