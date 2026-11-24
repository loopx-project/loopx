"""Prepare and recover reviewed Chat Todo and Monitor creation."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..agent_registry import registered_agent_ids_for_goal
from ..chat import todo_create_was_duplicate
from ..chat_action_store import action_checkpoint_steps, is_todo_create_recovery
from ..control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
from ..control_plane.todos.mutation_api import add_goal_todo
from ..file_lock import LOCK_HOLDER_DEAD, LOCK_HOLDER_RELEASED, lock_holder_liveness, try_exclusive_file_lock
from .todo_action_create import (
    ReviewedCreateAuthority,
    create_confirmation_conflict,
    create_no_write,
    prepared_create_arguments,
    read_reviewed_create_authority,
    save_create_plan,
)
from .todo_source import ChatTodoSource, resolve_chat_todo_source


class ChatTodoCreationMixin:
    """Own the confirmation checkpoint; canonical storage owns the write."""

    @staticmethod
    def _create_authority(source: ChatTodoSource, goal_id: str) -> ReviewedCreateAuthority:
        return read_reviewed_create_authority(source, goal_id)

    @staticmethod
    def _monitor_create_fingerprint(source: ChatTodoSource, authority: ReviewedCreateAuthority) -> str:
        from ..chat_actions import _digest

        return _digest({
            "source_identity": source.source_identity,
            "registry_sha256": source.registry_sha256,
            "store_identity": authority["store_identity"],
            "provider_revision": authority["provider_revision"],
        })

    def _save_create_plan(
        self, proposal: dict[str, Any], source: ChatTodoSource, authority: ReviewedCreateAuthority,
        *, fingerprint: str, **metadata: Any,
    ) -> dict[str, Any]:
        return save_create_plan(
            self.store, proposal, source, authority, fingerprint=fingerprint, metadata=metadata,
        )

    @staticmethod
    def _prepared_create_arguments(
        proposal: dict[str, Any], source: ChatTodoSource,
    ) -> dict[str, str]:
        return prepared_create_arguments(proposal, source)

    def _create_no_write(
        self, proposal: dict[str, Any], fingerprint: str,
    ) -> dict[str, Any]:
        return create_no_write(self, proposal, fingerprint)

    def _create_confirmation_conflict(
        self, proposal: dict[str, Any], error: LocalCoordinationAuthorityUnavailable,
    ) -> dict[str, Any]:
        return create_confirmation_conflict(self, proposal, error)

    def _creation_lock_path(self, proposal_id: str) -> Path:
        from ..chat_actions import _opaque

        key = _opaque(proposal_id, field="proposal_id")
        return self.store.root / "task-starts" / f"{key}.json"

    def _creation_lock(self, proposal_id: str):
        return try_exclusive_file_lock(self._creation_lock_path(proposal_id), operation="confirm_task_start")

    def _project_creation_recovery(self, proposal: dict[str, Any]) -> dict[str, Any]:
        if proposal.get("status") != "applying" or proposal.get("checkpoint") is not None:
            return proposal
        if not is_todo_create_recovery(proposal) or (proposal.get("context") or {}).get("binding_id"):
            return proposal
        # Read the holder record without acquiring the lock. Apply still takes
        # the same kernel fence and validates the current reviewed source.
        liveness, _ = lock_holder_liveness(self._creation_lock_path(proposal["proposal_id"]))
        if liveness in {LOCK_HOLDER_DEAD, LOCK_HOLDER_RELEASED}:
            return {**proposal, "creation_retry_available": True}
        return proposal

    def _apply_monitor_create(
        self, proposal_id: str, proposal: dict[str, Any], parameters: dict[str, Any]
    ) -> dict[str, Any]:
        from ..chat_actions import _as_dict, _monitor_metadata, _monitor_text, _opaque, _receipt_id

        goal_id = str(parameters["goal_id"])
        source = resolve_chat_todo_source(self, goal_id)
        steps = action_checkpoint_steps(proposal)
        if "todo_create_prepared" not in steps:
            authority = self._create_authority(source, goal_id)
            fingerprint = self._monitor_create_fingerprint(source, authority)
            if fingerprint != proposal["expected_state_fingerprint"]:
                return self._create_no_write(proposal, fingerprint)
        agent_id = str(parameters["agent_id"])
        if agent_id not in registered_agent_ids_for_goal(source.goal):
            raise ValueError("monitor Agent must be registered for the Goal")
        if "todo_create_prepared" not in steps:
            metadata = _monitor_metadata(parameters)
            stop = str(parameters.get("stop_condition") or "").strip()
            resume_when = stop if stop and not (metadata.get("expires_at") or metadata.get("watch_only")) else None
            if not (metadata.get("expires_at") or resume_when or metadata.get("watch_only")):
                metadata["watch_only"] = "true"
            proposal = self._save_create_plan(proposal, source, authority, fingerprint=fingerprint,
                resume_when=resume_when, monitor_metadata=metadata)
        arguments = self._prepared_create_arguments(proposal, source)
        plan = action_checkpoint_steps(proposal)["todo_create_prepared"]
        try:
            result = add_goal_todo(
                **source.writer_scope(), goal_id=goal_id, role="agent",
                routing_registry_witness=source.routing_registry_witness,
                text=_monitor_text(parameters) or str(parameters["target"]),
                task_class="continuous_monitor", action_kind="observe",
                task_repository=str(parameters["task_repository"]) if parameters.get("task_repository") else None,
                claimed_by=agent_id, agent_id=agent_id, resume_when=plan["resume_when"],
                monitor_metadata=plan["monitor_metadata"], dry_run=False, **arguments,
            )
        except LocalCoordinationAuthorityUnavailable as error:
            return self._create_confirmation_conflict(proposal, error)
        todo_id = _opaque(result.get("todo_id"), field="todo_id")
        signal_scope = parameters.get("signal_scope")
        if signal_scope is not None:
            if not isinstance(signal_scope, Mapping):
                raise ValueError("signal_scope must be a mapping")
            from ..capabilities.native_chat.steward_monitor import write_steward_monitor_scope
            target_key = str(parameters.get("target_key") or "").strip()
            if not target_key:
                raise ValueError("signal_scope requires target_key")
            write_steward_monitor_scope(source.runtime_root, goal_id, target_key, _as_dict(signal_scope))
        receipt = {
            "receipt_id": _receipt_id({"proposal_id": proposal_id, "goal_id": goal_id, "todo_id": todo_id}),
            "outcome": "monitor_already_exists" if todo_create_was_duplicate(result) else "monitor_created",
            "projection_verified": True,
            "resource_ids": {"goal_id": goal_id, "todo_id": todo_id, "agent_id": agent_id},
        }
        stored = self.store.apply(proposal_id,
            current_state_fingerprint=proposal["expected_state_fingerprint"], receipt=receipt)
        return {"proposal": stored, "turn": None}
