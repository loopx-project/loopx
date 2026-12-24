"""Prepare and recover reviewed Chat Todo and Monitor creation."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
    from .todo_action_contracts import ChatTodoActionHost
    from .todo_action_create import ReviewedCreateAuthority
    from .todo_source import ChatTodoSource

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "registered_agent_ids_for_goal": ("loopx.agent_registry", "registered_agent_ids_for_goal"),
    "todo_create_was_duplicate": ("loopx.chat", "todo_create_was_duplicate"),
    "action_checkpoint_steps": ("loopx.control_plane.collaboration.action_store", "action_checkpoint_steps"),
    "is_todo_create_recovery": ("loopx.control_plane.collaboration.action_store", "is_todo_create_recovery"),
    "LocalCoordinationAuthorityUnavailable": (
        "loopx.control_plane.coordination.local_authority",
        "LocalCoordinationAuthorityUnavailable",
    ),
    "check_canonical_todo_commit_current": (
        "loopx.control_plane.coordination.local_authority",
        "check_canonical_todo_commit_current",
    ),
    "add_goal_todo": ("loopx.control_plane.todos.mutation_api", "add_goal_todo"),
    "projection_delivery_requires_ack": (
        "loopx.control_plane.todos.provider_projection",
        "projection_delivery_requires_ack",
    ),
    "LOCK_HOLDER_DEAD": ("loopx.file_lock", "LOCK_HOLDER_DEAD"),
    "LOCK_HOLDER_RELEASED": ("loopx.file_lock", "LOCK_HOLDER_RELEASED"),
    "lock_holder_liveness": ("loopx.file_lock", "lock_holder_liveness"),
    "try_exclusive_file_lock": ("loopx.file_lock", "try_exclusive_file_lock"),
    "ChatTodoActionHost": ("loopx.chat.todo_action_contracts", "ChatTodoActionHost"),
    "ReviewedCreateAuthority": ("loopx.chat.todo_action_create", "ReviewedCreateAuthority"),
    "create_confirmation_conflict": ("loopx.chat.todo_action_create", "create_confirmation_conflict"),
    "create_no_write": ("loopx.chat.todo_action_create", "create_no_write"),
    "pending_create_projection": ("loopx.chat.todo_action_create", "pending_create_projection"),
    "prepared_create_arguments": ("loopx.chat.todo_action_create", "prepared_create_arguments"),
    "read_reviewed_create_authority": ("loopx.chat.todo_action_create", "read_reviewed_create_authority"),
    "recover_create_display": ("loopx.chat.todo_action_create", "recover_create_display"),
    "save_create_plan": ("loopx.chat.todo_action_create", "save_create_plan"),
    "ChatTodoSource": ("loopx.chat.todo_source", "ChatTodoSource"),
    "ChatTodoSourceChanged": ("loopx.chat.todo_source", "ChatTodoSourceChanged"),
    "resolve_chat_todo_source": ("loopx.chat.todo_source", "resolve_chat_todo_source"),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


class ChatTodoCreationMixin:
    """Own the confirmation checkpoint; canonical storage owns the write."""

    @staticmethod
    def _create_authority(source: ChatTodoSource, goal_id: str) -> ReviewedCreateAuthority:
        return _resolve("read_reviewed_create_authority")(source, goal_id)

    @staticmethod
    def _monitor_create_fingerprint(source: ChatTodoSource, authority: ReviewedCreateAuthority) -> str:
        from .actions import _digest

        return _digest({
            "source_identity": source.source_identity,
            "registry_sha256": source.registry_sha256,
            "store_identity": authority["store_identity"],
            "provider_revision": authority["provider_revision"],
        })

    def _save_create_plan(
        self: ChatTodoActionHost,
        proposal: dict[str, Any],
        source: ChatTodoSource,
        authority: ReviewedCreateAuthority,
        *,
        fingerprint: str,
        **metadata: Any,
    ) -> dict[str, Any]:
        return _resolve("save_create_plan")(
            self.store, proposal, source, authority, fingerprint=fingerprint, metadata=metadata,
        )

    @staticmethod
    def _prepared_create_arguments(
        proposal: dict[str, Any], source: ChatTodoSource,
    ) -> dict[str, str]:
        return _resolve("prepared_create_arguments")(proposal, source)

    def _create_no_write(
        self: ChatTodoActionHost, proposal: dict[str, Any], fingerprint: str,
    ) -> dict[str, Any]:
        return _resolve("create_no_write")(self, proposal, fingerprint)

    def _create_confirmation_conflict(
        self: ChatTodoActionHost, proposal: dict[str, Any], error: LocalCoordinationAuthorityUnavailable,
    ) -> dict[str, Any]:
        return _resolve("create_confirmation_conflict")(self, proposal, error)

    def _creation_lock_path(self: ChatTodoActionHost, proposal_id: str) -> Path:
        from .actions import _opaque

        key = _opaque(proposal_id, field="proposal_id")
        root = getattr(self.store, "root")
        if not isinstance(root, Path):
            raise ValueError("action store root path is unavailable")
        return root / "task-starts" / f"{key}.json"

    def _creation_lock(self: ChatTodoActionHost, proposal_id: str) -> AbstractContextManager[Path | None]:
        return _resolve("try_exclusive_file_lock")(
            ChatTodoCreationMixin._creation_lock_path(self, proposal_id),
            operation="confirm_task_start",
        )

    def _project_creation_recovery(self: ChatTodoActionHost, proposal: dict[str, Any]) -> dict[str, Any]:
        if proposal.get("status") != "applying" or proposal.get("checkpoint") is not None:
            return proposal
        if not _resolve("is_todo_create_recovery")(proposal) or (proposal.get("context") or {}).get("binding_id"):
            return proposal
        # Read the holder record without acquiring the lock. Apply still takes
        # the same kernel fence and validates the current reviewed source.
        liveness, _ = _resolve("lock_holder_liveness")(
            ChatTodoCreationMixin._creation_lock_path(self, str(proposal["proposal_id"]))
        )
        if liveness in {_resolve("LOCK_HOLDER_DEAD"), _resolve("LOCK_HOLDER_RELEASED")}:
            return {**proposal, "creation_retry_available": True}
        return proposal

    def _reconcile_monitor_create_scope(
        self: ChatTodoActionHost,
        *,
        proposal_id: str,
        proposal: dict[str, Any],
        source: ChatTodoSource,
        goal_id: str,
        todo_id: str,
        parameters: Mapping[str, Any],
        result: Mapping[str, Any],
    ) -> tuple[str | None, dict[str, object] | None]:
        from .actions import _as_dict

        signal_scope = parameters.get("signal_scope")
        if signal_scope is None:
            return None, None
        if not isinstance(signal_scope, Mapping):
            raise ValueError("signal_scope must be a mapping")
        target_key = str(parameters.get("target_key") or "").strip()
        if not target_key:
            raise ValueError("signal_scope requires target_key")
        from ..capabilities.native_chat.steward_monitor import (
            normalize_steward_monitor_scope,
            read_steward_monitor_scope,
            write_steward_monitor_scope_if,
        )

        requested_scope = normalize_steward_monitor_scope(_as_dict(signal_scope))
        if requested_scope is None:
            raise ValueError("signal_scope cannot be empty")
        steps = _resolve("action_checkpoint_steps")(proposal)
        scope_step = steps.get("monitor_scope_written")
        if isinstance(scope_step, dict):
            if scope_step.get("todo_id") != todo_id or scope_step.get("target_key") != target_key:
                raise ValueError("Monitor signal scope checkpoint is malformed")
            current_scope = read_steward_monitor_scope(source.runtime_root, goal_id, target_key)
            if current_scope == requested_scope:
                return "applied", current_scope
            return "preserved_current", current_scope
        if _resolve("todo_create_was_duplicate")(result):
            current_scope = read_steward_monitor_scope(source.runtime_root, goal_id, target_key)
            if current_scope is None:
                return "not_applied", None
            return ("matched_existing" if current_scope == requested_scope else "preserved_current"), current_scope
        commit_revision = result.get("provider_revision")
        commit_cursor = result.get("cursor")
        raw_original = result.get("original_receipt")
        commit_operation_id = (
            raw_original.get("operation_id")
            if isinstance(raw_original, Mapping) and isinstance(raw_original.get("operation_id"), str)
            else (result.get("operation_id") if isinstance(result.get("operation_id"), str) else None)
        )
        has_commit_witness = (
            isinstance(commit_revision, str)
            and bool(commit_revision)
            and isinstance(commit_cursor, str)
            and bool(commit_cursor)
        )

        def _commit_ownership() -> str:
            if not has_commit_witness:
                return "unavailable"
            return _resolve("check_canonical_todo_commit_current")(
                runtime_root=source.runtime_root,
                goal_id=goal_id,
                todo_id=todo_id,
                provider_revision=str(commit_revision),
                cursor=str(commit_cursor),
                operation_id=commit_operation_id,
            )

        if result.get("status") == "applied":
            commit_state = "current" if not has_commit_witness else "unavailable"

            def _should_write_initial_scope(_current: dict[str, object] | None) -> bool:
                nonlocal commit_state
                if not has_commit_witness:
                    commit_state = "current"
                    return True
                commit_state = _commit_ownership()
                return commit_state == "current"

            wrote, persisted_scope = write_steward_monitor_scope_if(
                source.runtime_root,
                goal_id,
                target_key,
                requested_scope,
                predicate=_should_write_initial_scope,
                operation="monitor_create_write_scope",
            )
            if wrote and persisted_scope is not None:
                self.store.save_checkpoint(
                    proposal_id,
                    step="monitor_scope_written",
                    once=True,
                    receipt={
                        "todo_id": todo_id,
                        "target_key": target_key,
                        "signal_scope": persisted_scope,
                        **({"provider_revision": commit_revision} if isinstance(commit_revision, str) and commit_revision else {}),
                    },
                )
                return "applied", persisted_scope
            if commit_state == "superseded" and persisted_scope is not None:
                return "preserved_current", persisted_scope
            return "unverified", None
        # A replayed/recovered creation only proves the original Todo commit.
        # Backfill the initial scope atomically under the per-target scope lock
        # only if no scope exists yet and no later canonical transaction has
        # touched this Monitor Todo (unrelated Goal Todos do not supersede it).
        commit_state = "unavailable"

        def _should_backfill(current_scope: dict[str, object] | None) -> bool:
            nonlocal commit_state
            commit_state = _commit_ownership()
            return current_scope is None and commit_state == "current"

        wrote, persisted_scope = write_steward_monitor_scope_if(
            source.runtime_root,
            goal_id,
            target_key,
            requested_scope,
            predicate=_should_backfill,
            operation="monitor_create_backfill_scope",
        )
        if wrote and persisted_scope is not None:
            self.store.save_checkpoint(
                proposal_id,
                step="monitor_scope_written",
                once=True,
                receipt={
                    "todo_id": todo_id,
                    "target_key": target_key,
                    "provider_revision": commit_revision,
                    "signal_scope": persisted_scope,
                },
            )
            return "applied", persisted_scope
        if persisted_scope == requested_scope and commit_state == "current":
            self.store.save_checkpoint(
                proposal_id,
                step="monitor_scope_written",
                once=True,
                receipt={
                    "todo_id": todo_id,
                    "target_key": target_key,
                    "provider_revision": commit_revision,
                    "signal_scope": persisted_scope,
                },
            )
            return "applied", persisted_scope
        if persisted_scope is not None and (
            commit_state == "superseded" or persisted_scope != requested_scope
        ):
            return "preserved_current", persisted_scope
        return "unverified", None

    def _apply_monitor_create(
        self: ChatTodoActionHost, proposal_id: str, proposal: dict[str, Any], parameters: dict[str, Any]
    ) -> dict[str, Any]:
        from .actions import _monitor_metadata, _monitor_text, _opaque, _receipt_id

        goal_id = str(parameters["goal_id"])
        source = _resolve("resolve_chat_todo_source")(self, goal_id)
        checkpoint_steps = _resolve("action_checkpoint_steps")
        steps = checkpoint_steps(proposal)
        if "todo_create_prepared" not in steps:
            authority = _resolve("read_reviewed_create_authority")(source, goal_id)
            fingerprint = ChatTodoCreationMixin._monitor_create_fingerprint(source, authority)
            if fingerprint != proposal["expected_state_fingerprint"]:
                return _resolve("create_no_write")(self, proposal, fingerprint)
        agent_id = str(parameters["agent_id"])
        if agent_id not in _resolve("registered_agent_ids_for_goal")(source.goal):
            raise ValueError("monitor Agent must be registered for the Goal")
        if "todo_create_prepared" not in steps:
            metadata = _monitor_metadata(parameters)
            stop = str(parameters.get("stop_condition") or "").strip()
            resume_when = stop if stop and not (metadata.get("expires_at") or metadata.get("watch_only")) else None
            if not (metadata.get("expires_at") or resume_when or metadata.get("watch_only")):
                metadata["watch_only"] = "true"
            proposal = _resolve("save_create_plan")(
                self.store,
                proposal,
                source,
                authority,
                fingerprint=fingerprint,
                metadata={"resume_when": resume_when, "monitor_metadata": metadata},
            )
        arguments = _resolve("prepared_create_arguments")(proposal, source)
        operation_id = arguments["operation_id"]
        steps = checkpoint_steps(proposal)
        created = steps.get("todo_created")
        if isinstance(created, dict):
            binding = created.get("source")
            if not isinstance(binding, dict) or binding.get("operation_id") != operation_id:
                raise _resolve("ChatTodoSourceChanged")("Restore the original Goal source to recover this Monitor confirmation.")
            source.require_review(binding)
            todo_id = _opaque(created.get("todo_id"), field="todo_id")
            duplicate = created.get("already_exists") is True
            delivery, op_result = _resolve("recover_create_display")(
                source,
                goal_id=goal_id,
                todo_id=todo_id,
                operation_id=operation_id,
                binding=binding,
                duplicate=duplicate,
            )
            op_receipts = op_result.get("receipts") if isinstance(op_result, dict) else None
            op_original_receipt = (
                op_receipts[0]
                if isinstance(op_receipts, list) and len(op_receipts) == 1 and isinstance(op_receipts[0], dict)
                else None
            )
            op_created_todo = (
                op_original_receipt.get("todo")
                if isinstance(op_original_receipt, dict)
                else None
            )
            result: dict[str, Any] = {
                "status": "replayed",
                "already_exists": duplicate,
                "todo_id": todo_id,
                "operation_id": operation_id,
                **(
                    {"provider_revision": op_result["provider_revision"]}
                    if isinstance(op_result, dict) and isinstance(op_result.get("provider_revision"), str)
                    else {}
                ),
                **(
                    {"cursor": op_result["cursor"]}
                    if isinstance(op_result, dict) and isinstance(op_result.get("cursor"), str)
                    else {}
                ),
                **({"original_receipt": op_original_receipt} if isinstance(op_original_receipt, dict) else {}),
                **({"todo": op_created_todo} if isinstance(op_created_todo, dict) else {}),
            }
        else:
            raw_plan = steps.get("todo_create_prepared")
            if not isinstance(raw_plan, Mapping):
                raise ValueError("The original confirmation has no complete create plan")
            plan_resume_when = raw_plan.get("resume_when")
            plan_monitor_metadata = raw_plan.get("monitor_metadata")
            try:
                result = _resolve("add_goal_todo")(
                    registry_path=source.registry_path,
                    runtime_root_arg=str(source.runtime_root),
                    goal_id=goal_id,
                    role="agent",
                    routing_registry_witness=source.routing_registry_witness,
                    text=_monitor_text(parameters) or str(parameters["target"]),
                    task_class="continuous_monitor",
                    action_kind="observe",
                    task_repository=str(parameters["task_repository"]) if parameters.get("task_repository") else None,
                    claimed_by=agent_id,
                    agent_id=agent_id,
                    resume_when=str(plan_resume_when) if isinstance(plan_resume_when, str) else None,
                    monitor_metadata=dict(plan_monitor_metadata) if isinstance(plan_monitor_metadata, Mapping) else None,
                    dry_run=False,
                    operation_id=arguments["operation_id"],
                    expected_provider_revision=arguments["expected_provider_revision"],
                    expected_registry_sha256=arguments["expected_registry_sha256"],
                    expected_store_identity=arguments["expected_store_identity"],
                )
            except _resolve("LocalCoordinationAuthorityUnavailable") as error:
                return _resolve("create_confirmation_conflict")(self, proposal, error)
            todo_id = _opaque(result.get("todo_id"), field="todo_id")
            duplicate = _resolve("todo_create_was_duplicate")(result)
            delivery = str(result["projection_delivery"])
            proposal = self.store.save_checkpoint(
                proposal_id,
                step="todo_created",
                once=True,
                receipt={
                    "todo_id": todo_id,
                    "already_exists": duplicate,
                    "projection_delivery": delivery,
                    "source": {
                        "source_identity": source.source_identity,
                        "source_authority": result["source_authority"],
                        "store_identity": arguments["expected_store_identity"],
                        "operation_id": operation_id,
                    },
                },
            )
        signal_scope_status, current_signal_scope = ChatTodoCreationMixin._reconcile_monitor_create_scope(
            self,
            proposal_id=proposal_id,
            proposal=proposal,
            source=source,
            goal_id=goal_id,
            todo_id=todo_id,
            parameters=parameters,
            result=result,
        )
        if not _resolve("projection_delivery_requires_ack")(delivery):
            return _resolve("pending_create_projection")(self.store, proposal_id, todo_id=todo_id, operation_id=operation_id)
        if signal_scope_status == "unverified":
            failed = self.store.mark_failed(
                proposal_id,
                error_code="monitor_signal_scope_unverified",
                message=(
                    "The monitor was created, but its signal scope could not be verified. "
                    "Retry this proposal to apply or read back the current signal scope."
                ),
                details={
                    "operation_id": operation_id,
                    "todo_id": todo_id,
                    "canonical_committed": True,
                    "signal_scope_status": "unverified",
                },
            )
            return {"proposal": failed, "turn": None}
        receipt: dict[str, Any] = {
            "receipt_id": _receipt_id({"proposal_id": proposal_id, "goal_id": goal_id, "todo_id": todo_id}),
            "outcome": "monitor_already_exists" if duplicate else "monitor_created",
            "projection_verified": True,
            "projection_delivery": delivery,
            "resource_ids": {"goal_id": goal_id, "todo_id": todo_id, "agent_id": agent_id},
        }
        if signal_scope_status is not None:
            receipt["signal_scope_status"] = signal_scope_status
            if current_signal_scope is not None:
                receipt["current_signal_scope"] = current_signal_scope
        stored = self.store.apply(proposal_id,
            current_state_fingerprint=proposal["expected_state_fingerprint"], receipt=receipt)
        return {"proposal": stored, "turn": None}
