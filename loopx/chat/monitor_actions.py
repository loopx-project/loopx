"""Typed Chat actions for updating continuous monitors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
    check_canonical_todo_commit_current,
    inspect_canonical_todo_commit_current,
)
from ..control_plane.runtime.time import now_utc, parse_timestamp
from ..control_plane.todos.list_readback import list_goal_todos
from ..control_plane.todos.mutation_api import complete_goal_todo, update_goal_todo
from ..control_plane.work_items.task_lease import (
    acquire_task_lease,
    inspect_task_lease,
    release_task_lease,
)
from .todo_source import resolve_chat_todo_source


_MAX_RUN_NOW_DUE_RESTORE_ATTEMPTS = 4
_RUN_NOW_DUE_WATCHED_FIELDS = ("next_due_at",)


@dataclass(frozen=True)
class _MonitorRunNowDueAdvance:
    effective_due: str | None
    previous_due: str | None = None
    expected_provider_revision: str | None = None
    commit_cursor: str | None = None
    commit_operation_id: str | None = None
    owner_id: str | None = None


class ChatMonitorActionMixin:
    """Keep monitor execution policy separate from the general action service."""

    def _run_monitor_update(
        self, parameters: dict[str, Any], *, dry_run: bool,
        basis: dict[str, Any] | None = None, operation_id: str | None = None,
    ) -> dict[str, Any]:
        from .actions import _monitor_metadata, _monitor_text

        goal_id = str(parameters["goal_id"])
        operation = str(parameters["operation"])
        source = resolve_chat_todo_source(self, goal_id)
        if basis is not None:
            source.require_review(basis)
        if operation == "stop":
            result = complete_goal_todo(
                **source.writer_scope(),
                routing_registry_witness=source.routing_registry_witness,
                goal_id=goal_id,
                todo_id=str(parameters["todo_id"]),
                evidence="Owner stopped the continuous monitor from typed Chat action.",
                **self._reviewed_terminal_options(basis, operation_id),
                no_followup=True,
                claimed_by=str(parameters["agent_id"]),
                agent_id=str(parameters["agent_id"]),
                authority_reason="owner-confirmed typed Chat action",
                dry_run=dry_run,
            )
        else:
            kwargs: dict[str, Any] = {
                **source.writer_scope(),
                "routing_registry_witness": source.routing_registry_witness,
                "goal_id": goal_id,
                "todo_id": str(parameters["todo_id"]),
                "agent_id": str(parameters["agent_id"]),
                "authority_reason": "owner-confirmed typed Chat action",
                "dry_run": dry_run,
                **self._reviewed_update_options(basis, operation_id),
            }
            if operation == "pause":
                kwargs.update(
                    status="blocked",
                    note="Owner paused this continuous monitor from typed Chat action.",
                )
            elif operation == "resume":
                kwargs.update(status="open")
            else:
                if "claim_operation_id" in parameters:
                    kwargs["claim_operation_id"] = parameters["claim_operation_id"]
                stop_condition_raw = parameters.get("stop_condition")
                if parameters.get("task_repository"):
                    kwargs["task_repository"] = parameters["task_repository"]
                # Canonical intent contains the cadence, not a fresh timestamp
                # on every retry. The TS planner derives the due date exactly
                # once when a new operation commits; receipt recovery skips it.
                base_metadata = _monitor_metadata(parameters, schedule=basis is None)
                if stop_condition_raw is not None:
                    stop_condition = str(stop_condition_raw).strip()
                    if parse_timestamp(stop_condition) is not None:
                        kwargs.update(
                            text=_monitor_text(parameters),
                            resume_when=None,
                            clear_resume_when=True,
                            monitor_metadata={
                                **base_metadata,
                                "expires_at": stop_condition,
                                "watch_only": None,
                            },
                        )
                    elif stop_condition.lower() in {"watch_only", "watch-only", "watch", "continuous", "never"}:
                        kwargs.update(
                            text=_monitor_text(parameters),
                            resume_when=None,
                            clear_resume_when=True,
                            monitor_metadata={
                                **base_metadata,
                                "expires_at": None,
                                "watch_only": "true",
                            },
                        )
                    elif stop_condition:
                        kwargs.update(
                            text=_monitor_text(parameters),
                            resume_when=stop_condition,
                            clear_resume_when=False,
                            monitor_metadata={
                                **base_metadata,
                                "expires_at": None,
                                "watch_only": None,
                            },
                        )
                    else:
                        kwargs.update(
                            text=_monitor_text(parameters),
                            resume_when=None,
                            clear_resume_when=True,
                            monitor_metadata={
                                **base_metadata,
                                "expires_at": None,
                                "watch_only": "true",
                            },
                        )
                else:
                    kwargs.update(
                        text=_monitor_text(parameters),
                        monitor_metadata=base_metadata,
                    )
            # Scope follows the existing monitor when the edit leaves its routing
            # key alone. Provider update receipts need not contain the Todo body.
            target_key = str(parameters.get("target_key") or "").strip()
            implicit_key = parameters.get("signal_scope") is not None and not target_key
            if implicit_key:
                todo = list_goal_todos(
                    **source.writer_scope(), goal_id=goal_id, role="agent", todo_id=str(parameters["todo_id"]),
                ).get("todo")
                if (not isinstance(todo, Mapping) or todo.get("todo_id") != parameters["todo_id"]
                        or todo.get("task_class") != "continuous_monitor"
                        or not isinstance(todo.get("target_key"), str) or not todo["target_key"].strip()):
                    raise ValueError("signal_scope update requires an existing monitor target_key")
                target_key = todo["target_key"].strip()
                # Scope lives outside the Todo. A filter-only edit still needs
                # a reviewed commit witness, subject to the usual lease checks.
                if operation == "edit" and not kwargs.get("text") and not kwargs.get("monitor_metadata"):
                    kwargs["monitor_metadata"] = {"target_key": target_key}
            result = update_goal_todo(**kwargs)
            if not dry_run and parameters.get("signal_scope") is not None:
                from ..capabilities.native_chat.steward_monitor import (
                    normalize_steward_monitor_scope,
                    write_steward_monitor_scope_if,
                )

                raw_signal_scope = parameters["signal_scope"]
                if not isinstance(raw_signal_scope, Mapping):
                    raise ValueError("signal_scope must be a mapping")
                requested_scope = normalize_steward_monitor_scope(dict(raw_signal_scope))
                if requested_scope is None:
                    raise ValueError("signal_scope cannot be empty")
                todo_id = str(result.get("todo_id") or parameters.get("todo_id") or "").strip()
                commit_revision = result.get("provider_revision")
                commit_cursor = result.get("cursor")
                raw_original = result.get("original_receipt")
                commit_operation_id = (
                    raw_original.get("operation_id")
                    if isinstance(raw_original, Mapping) and isinstance(raw_original.get("operation_id"), str)
                    else (result.get("operation_id") if isinstance(result.get("operation_id"), str) else None)
                )
                require_commit_witness = implicit_key or result.get("status") in {"replayed", "recovered"}
                commit_state = "unavailable"

                def _should_write_update_scope(_current: dict[str, object] | None) -> bool:
                    nonlocal commit_state
                    if (
                        isinstance(commit_revision, str)
                        and commit_revision
                        and isinstance(commit_cursor, str)
                        and commit_cursor
                        and todo_id
                    ):
                        commit_state = check_canonical_todo_commit_current(
                            runtime_root=source.runtime_root,
                            goal_id=goal_id,
                            todo_id=todo_id,
                            provider_revision=commit_revision,
                            cursor=commit_cursor,
                            operation_id=commit_operation_id,
                        )
                        return commit_state == "current"
                    commit_state = "unavailable" if require_commit_witness else "current"
                    return commit_state == "current"

                wrote, persisted_scope = write_steward_monitor_scope_if(
                    source.runtime_root,
                    goal_id,
                    target_key,
                    requested_scope,
                    predicate=_should_write_update_scope,
                    operation="monitor_update_write_scope",
                )
                if wrote and persisted_scope is not None:
                    result["signal_scope_status"] = "applied"
                    result["current_signal_scope"] = persisted_scope
                elif commit_state == "superseded" and persisted_scope is not None:
                    result["signal_scope_status"] = "preserved_current"
                    result["current_signal_scope"] = persisted_scope
                else:
                    result["signal_scope_status"] = "unverified"
                    if persisted_scope is not None:
                        result["current_signal_scope"] = persisted_scope
        return result

    def _resolve_steward_native_monitor(
        self, goal_id: str, todo_id: str
    ) -> tuple[str, dict[str, Any]] | None:
        if self.runtime_controller is None:
            return None
        bindings_reader = getattr(
            getattr(self.runtime_controller, "project_contexts", None),
            "conversation_bindings",
            None,
        )
        if bindings_reader is None:
            return None
        from ..capabilities.native_chat.steward_turn_common import (
            steward_monitor_for,
        )

        state = bindings_reader.read()
        bindings = state.get("bindings") if isinstance(state, Mapping) else None
        if not isinstance(bindings, list):
            return None
        for row in bindings:
            if not isinstance(row, Mapping) or row.get("enabled") is not True:
                continue
            actor = row.get("managed_actor")
            if not isinstance(actor, Mapping) or actor.get("goal_id") != goal_id:
                continue
            binding_id = str(row.get("binding_id") or "").strip()
            if not binding_id:
                continue
            todos = steward_monitor_for(self.runtime_controller).todos(dict(actor))
            for item in todos:
                if (
                    isinstance(item, Mapping)
                    and item.get("todo_id") == todo_id
                    and item.get("task_class") == "continuous_monitor"
                    and item.get("status") == "open"
                    and isinstance(item.get("next_due_at"), str)
                    and item["next_due_at"].strip()
                ):
                    return binding_id, dict(item)
            return None
        return None

    def _read_monitor_todo_for_run_now(
        self, goal_id: str, todo_id: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        if getattr(self, "registry_path", None) is None:
            return None, None
        source = resolve_chat_todo_source(self, goal_id)
        snapshot = list_goal_todos(
            registry_path=source.registry_path,
            goal_id=goal_id,
            runtime_root_arg=str(source.runtime_root),
            limit=None,
        )
        authority_read = snapshot.get("authority_read")
        raw_revision = (
            authority_read.get("provider_revision")
            if isinstance(authority_read, Mapping)
            else None
        )
        provider_revision = (
            raw_revision.strip()
            if isinstance(raw_revision, str) and raw_revision.strip()
            else None
        )
        todos = snapshot.get("todos")
        if not isinstance(todos, list):
            return None, provider_revision
        for row in todos:
            if (
                isinstance(row, Mapping)
                and row.get("todo_id") == todo_id
                and row.get("task_class") == "continuous_monitor"
                and row.get("status") == "open"
            ):
                return dict(row), provider_revision
        return None, provider_revision

    def _steward_carrier_is_busy(self, background_session_id: str) -> bool:
        store = self.chat_store
        if store is None:
            return False
        load_session = getattr(store, "load_session", None)
        if callable(load_session):
            session = load_session(background_session_id)
            if isinstance(session, Mapping) and (
                session.get("status") == "busy" or bool(session.get("active_turn_id"))
            ):
                return True
        queued_turns = getattr(store, "queued_turns", None)
        if callable(queued_turns):
            queued = queued_turns(background_session_id)
            if isinstance(queued, list) and len(queued) > 0:
                return True
        return False

    def _update_monitor_due_with_optional_lease(
        self,
        *,
        source: Any,
        goal_id: str,
        todo_id: str,
        owner_id: str,
        next_due_at: str,
        operation_id: str,
        expected_revision: str,
        expected_current_due: str | None = None,
        require_commit_current: tuple[str, str, str | None] | None = None,
        require_commit_fields: tuple[str, ...] | None = None,
        lease_idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Update monitor next_due_at, acquiring/releasing a task lease on hard_lease or leased Todos."""
        inspected = inspect_task_lease(
            registry_path=source.registry_path,
            runtime_root=source.runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
        )
        retained = inspected.get("lease") if isinstance(inspected, Mapping) else None
        needs_lease = bool(
            isinstance(inspected, Mapping)
            and (inspected.get("handoff_mode") == "hard_lease" or retained is not None)
        )
        if not needs_lease:
            return update_goal_todo(
                **source.writer_scope(),
                routing_registry_witness=source.routing_registry_witness,
                goal_id=goal_id,
                todo_id=todo_id,
                agent_id=owner_id,
                authority_reason="owner-confirmed typed Chat action",
                monitor_metadata={"next_due_at": next_due_at},
                update_operation_id=operation_id,
                update_expected_provider_revision=expected_revision,
                dry_run=False,
            )
        if inspected.get("active") is True:
            raise ValueError("monitor task lease is currently active; wait and retry")
        expected_version = (
            int(retained["version"])
            if isinstance(retained, Mapping) and isinstance(retained.get("version"), int)
            else 0
        )
        effective_lease_key = lease_idempotency_key or operation_id
        acquired = acquire_task_lease(
            registry_path=source.registry_path,
            runtime_root=source.runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
            owner=owner_id,
            idempotency_key=effective_lease_key,
            expected_version=expected_version,
        )
        lease_row = acquired.get("lease") if isinstance(acquired, Mapping) else None
        if not isinstance(lease_row, Mapping) or not isinstance(lease_row.get("version"), int):
            raise ValueError("monitor task lease unavailable for run_now due update")
        lease_version = int(lease_row["version"])
        try:
            verified_revision: str | None = None
            if require_commit_current is not None:
                req_rev, req_cursor, req_op = require_commit_current
                commit_check = inspect_canonical_todo_commit_current(
                    runtime_root=source.runtime_root,
                    goal_id=goal_id,
                    todo_id=todo_id,
                    provider_revision=req_rev,
                    cursor=req_cursor,
                    operation_id=req_op,
                    fields=require_commit_fields,
                )
                raw_verified = commit_check.get("provider_revision")
                if (
                    commit_check.get("status") != "current"
                    or not isinstance(raw_verified, str)
                    or not raw_verified
                ):
                    raise LocalCoordinationAuthorityUnavailable(
                        "monitor next_due_at was superseded by a newer canonical commit",
                        code="todo_commit_superseded",
                        payload={"ok": False, "error_code": "todo_commit_superseded"},
                    )
                verified_revision = raw_verified
            if verified_revision is not None:
                effective_revision = verified_revision
            else:
                fresh_todo, post_acquire_revision = self._read_monitor_todo_for_run_now(
                    goal_id, todo_id
                )
                if expected_current_due is not None and (
                    not isinstance(fresh_todo, Mapping)
                    or str(fresh_todo.get("next_due_at") or "").strip() != expected_current_due
                ):
                    raise LocalCoordinationAuthorityUnavailable(
                        "monitor next_due_at changed concurrently before run_now due update",
                        code="provider_revision_mismatch",
                        payload={"ok": False, "error_code": "provider_revision_mismatch"},
                    )
                effective_revision = post_acquire_revision or expected_revision
            return update_goal_todo(
                **source.writer_scope(),
                routing_registry_witness=source.routing_registry_witness,
                goal_id=goal_id,
                todo_id=todo_id,
                agent_id=owner_id,
                authority_reason="owner-confirmed typed Chat action",
                monitor_metadata={"next_due_at": next_due_at},
                update_operation_id=operation_id,
                update_expected_provider_revision=effective_revision,
                task_lease_idempotency_key=effective_lease_key,
                task_lease_expected_version=lease_version,
                dry_run=False,
            )
        finally:
            try:
                release_task_lease(
                    registry_path=source.registry_path,
                    runtime_root=source.runtime_root,
                    goal_id=goal_id,
                    todo_id=todo_id,
                    owner=owner_id,
                    idempotency_key=effective_lease_key,
                    expected_version=lease_version,
                )
            except Exception:
                pass

    def _ensure_monitor_due_for_run_now(
        self,
        *,
        proposal_id: str,
        goal_id: str,
        todo_id: str,
        agent_id: str,
        monitor_todo: Mapping[str, Any] | None = None,
    ) -> _MonitorRunNowDueAdvance:
        """Advance a future next_due_at to now via revision-guarded canonical Todo update."""
        has_registry = getattr(self, "registry_path", None) is not None
        if has_registry:
            current, observed_revision = self._read_monitor_todo_for_run_now(goal_id, todo_id)
        else:
            current = dict(monitor_todo) if isinstance(monitor_todo, Mapping) else None
            observed_revision = None
        if current is None:
            return _MonitorRunNowDueAdvance(effective_due=None)
        raw_due = current.get("next_due_at")
        raw_due_str = raw_due.strip() if isinstance(raw_due, str) and raw_due.strip() else None
        if raw_due_str is None:
            return _MonitorRunNowDueAdvance(effective_due=None)
        parsed_due = parse_timestamp(raw_due_str)
        now = now_utc()
        if parsed_due is None or parsed_due <= now or not has_registry:
            return _MonitorRunNowDueAdvance(effective_due=raw_due_str)
        if not observed_revision:
            raise ValueError(
                "canonical monitor provider_revision is required to advance next_due_at for run_now"
            )
        due_now_iso = now.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        source = resolve_chat_todo_source(self, goal_id)
        owner_id = str(current.get("claimed_by") or agent_id).strip()
        updated = self._update_monitor_due_with_optional_lease(
            source=source,
            goal_id=goal_id,
            todo_id=todo_id,
            owner_id=owner_id,
            next_due_at=due_now_iso,
            operation_id=f"action-{proposal_id}-due-now",
            expected_revision=observed_revision,
            expected_current_due=raw_due_str,
        )
        if updated.get("ok") is not True:
            raise ValueError(
                str(updated.get("error") or "failed to advance monitor next_due_at for run_now")
            )
        persisted_todo = updated.get("todo")
        persisted_due = (
            str(persisted_todo.get("next_due_at") or "").strip()
            if isinstance(persisted_todo, Mapping)
            else ""
        )
        raw_advanced_revision = updated.get("provider_revision")
        advanced_revision = (
            raw_advanced_revision.strip()
            if isinstance(raw_advanced_revision, str) and raw_advanced_revision.strip()
            else None
        )
        raw_advanced_cursor = updated.get("cursor")
        advanced_cursor = (
            raw_advanced_cursor.strip()
            if isinstance(raw_advanced_cursor, str) and raw_advanced_cursor.strip()
            else None
        )
        raw_original = updated.get("original_receipt")
        commit_operation_id = (
            raw_original.get("operation_id")
            if isinstance(raw_original, Mapping) and isinstance(raw_original.get("operation_id"), str)
            else (
                updated.get("operation_id")
                if isinstance(updated.get("operation_id"), str)
                else f"action-{proposal_id}-due-now"
            )
        )
        if updated.get("changed") is not True or not advanced_revision:
            return _MonitorRunNowDueAdvance(effective_due=persisted_due or due_now_iso)
        return _MonitorRunNowDueAdvance(
            effective_due=persisted_due or due_now_iso,
            previous_due=raw_due_str,
            expected_provider_revision=advanced_revision,
            commit_cursor=advanced_cursor,
            commit_operation_id=commit_operation_id,
            owner_id=owner_id,
        )

    def _restore_monitor_due_after_failed_run_now(
        self,
        *,
        proposal_id: str,
        goal_id: str,
        todo_id: str,
        agent_id: str,
        due_advance: _MonitorRunNowDueAdvance,
        monitor_todo: Mapping[str, Any] | None = None,
    ) -> None:
        if (
            not due_advance.previous_due
            or not due_advance.expected_provider_revision
            or getattr(self, "registry_path", None) is None
        ):
            return
        try:
            source = resolve_chat_todo_source(self, goal_id)
            owner_id = str(
                due_advance.owner_id
                or (monitor_todo.get("claimed_by") if isinstance(monitor_todo, Mapping) else None)
                or agent_id
            ).strip()
            expected_revision = due_advance.expected_provider_revision
            commit_guard = (
                (
                    due_advance.expected_provider_revision,
                    due_advance.commit_cursor,
                    due_advance.commit_operation_id,
                )
                if due_advance.commit_cursor
                else None
            )
            for attempt in range(_MAX_RUN_NOW_DUE_RESTORE_ATTEMPTS):
                restore_op = f"action-{proposal_id}-due-restore"
                lease_key = restore_op if attempt == 0 else f"{restore_op}-r{attempt}"
                try:
                    self._update_monitor_due_with_optional_lease(
                        source=source,
                        goal_id=goal_id,
                        todo_id=todo_id,
                        owner_id=owner_id,
                        next_due_at=due_advance.previous_due,
                        operation_id=restore_op,
                        expected_revision=expected_revision,
                        require_commit_current=commit_guard,
                        require_commit_fields=_RUN_NOW_DUE_WATCHED_FIELDS,
                        lease_idempotency_key=lease_key,
                    )
                    return
                except LocalCoordinationAuthorityUnavailable as exc:
                    if exc.code != "provider_revision_mismatch":
                        return
                    if (
                        attempt + 1 >= _MAX_RUN_NOW_DUE_RESTORE_ATTEMPTS
                        or not due_advance.commit_cursor
                    ):
                        return
                    commit_check = inspect_canonical_todo_commit_current(
                        runtime_root=source.runtime_root,
                        goal_id=goal_id,
                        todo_id=todo_id,
                        provider_revision=due_advance.expected_provider_revision,
                        cursor=due_advance.commit_cursor,
                        operation_id=due_advance.commit_operation_id,
                        fields=_RUN_NOW_DUE_WATCHED_FIELDS,
                    )
                    if commit_check.get("status") != "current":
                        # Target monitor's next_due_at was explicitly written by a
                        # newer canonical commit (even with the same timestamp) or
                        # currency could not be verified; preserve its current schedule.
                        return
                    fresh_revision = commit_check.get("provider_revision")
                    if (
                        not isinstance(fresh_revision, str)
                        or not fresh_revision
                        or fresh_revision == expected_revision
                    ):
                        return
                    expected_revision = fresh_revision
        except Exception:
            pass

    def _apply_monitor_update(
        self, proposal_id: str, proposal: dict[str, Any], parameters: dict[str, Any]
    ) -> dict[str, Any]:
        from .actions import (
            ProtectedActionGate,
            _digest,
            _opaque,
        )

        goal_id = str(parameters["goal_id"])
        operation = str(parameters["operation"])
        if proposal.get("canonical_update_basis") is not None:
            return self._apply_reviewed_todo_edit(proposal_id, proposal, parameters)
        current_fingerprint = self._goal_state_fingerprint(goal_id)
        if operation == "run_now":
            if self.runtime_controller is None or self.chat_store is None:
                raise ProtectedActionGate(
                    "monitor.update",
                    gate={
                        "kind": "runtime_unavailable",
                        "summary": "A recoverable Agent runtime is required to run this monitor now.",
                        "next_action": "Open the Goal channel, establish a Session, and regenerate the preview.",
                    },
                )
            expected = str(proposal.get("expected_state_fingerprint") or "")
            session_id = str(parameters.get("session_id") or "")
            composite = current_fingerprint
            if session_id:
                session_fingerprint = self._session_fingerprint(session_id, goal_id)
                composite = _digest(
                    {"goal": current_fingerprint, "session": session_fingerprint}
                )
            if composite != expected:
                stale = self.store.apply(
                    proposal_id, current_state_fingerprint=composite, receipt={}
                )
                return {"proposal": stale, "turn": None}
            steward_target = (
                self._resolve_steward_native_monitor(
                    goal_id, str(parameters["todo_id"])
                )
                if not session_id
                else None
            )
            if steward_target is not None:
                binding_id, monitor_todo = steward_target
                from ..capabilities.native_chat.steward_monitor_pump import (
                    clear_steward_monitor_check_hints,
                )
                from ..capabilities.native_chat.steward_turn import StewardTurnHost
                from ..control_plane.effect_runtime import EffectRuntimeRejected

                bg_session_id = StewardTurnHost.background_session_id(binding_id)
                recover_fn = getattr(
                    self.runtime_controller, "recover_exited_turn", None
                )
                if callable(recover_fn):
                    recover_fn(bg_session_id)
                if self._steward_carrier_is_busy(bg_session_id):
                    raise ProtectedActionGate(
                        "monitor.update",
                        gate={
                            "kind": "monitor_carrier_busy",
                            "summary": "the steward background watch carrier is busy; retain its current observation",
                            "next_action": "Wait for the active background monitor turn to finish, then retry.",
                        },
                    )
                due_advance = self._ensure_monitor_due_for_run_now(
                    proposal_id=proposal_id,
                    goal_id=goal_id,
                    todo_id=str(parameters["todo_id"]),
                    agent_id=str(parameters["agent_id"]),
                    monitor_todo=monitor_todo,
                )
                try:
                    turn, created = StewardTurnHost(self.runtime_controller).submit(
                        binding_id,
                        turn_instance_id=f"manual-run-now.{proposal_id}",
                        todo_id=str(parameters["todo_id"]),
                        work_kind="monitor",
                        monitor_deadline=str(
                            due_advance.effective_due or monitor_todo["next_due_at"]
                        ),
                    )
                except (ValueError, EffectRuntimeRejected) as exc:
                    self._restore_monitor_due_after_failed_run_now(
                        proposal_id=proposal_id,
                        goal_id=goal_id,
                        todo_id=str(parameters["todo_id"]),
                        agent_id=str(parameters["agent_id"]),
                        due_advance=due_advance,
                        monitor_todo=monitor_todo,
                    )
                    raise ProtectedActionGate(
                        "monitor.update",
                        gate={
                            "kind": "monitor_carrier_busy",
                            "summary": str(exc),
                            "next_action": "Wait for the active background monitor turn to finish, then retry.",
                        },
                    ) from exc
                except Exception:
                    self._restore_monitor_due_after_failed_run_now(
                        proposal_id=proposal_id,
                        goal_id=goal_id,
                        todo_id=str(parameters["todo_id"]),
                        agent_id=str(parameters["agent_id"]),
                        due_advance=due_advance,
                        monitor_todo=monitor_todo,
                    )
                    raise
                clear_steward_monitor_check_hints(self.runtime_controller, binding_id)
                session_id = _opaque(turn.get("session_id"), field="session_id")
            else:
                goal = self._goal(goal_id)
                project = Path(str(goal.get("repo") or "")).expanduser().resolve()
                if not session_id:
                    execution_agent_id = str(
                        parameters.get("endpoint_id") or parameters["agent_id"]
                    )
                    self._agent_eligibility(execution_agent_id, project=project)
                    session, _resumed = self.runtime_controller.open_session(
                        goal_id=goal_id,
                        agent_id=execution_agent_id,
                        work_dir=project,
                        objective=str(
                            parameters.get("target")
                            or f"Run monitor {parameters['todo_id']}"
                        ),
                        mode="resume_latest",
                        channel_id=f"task.{parameters['todo_id']}",
                        agent_goal_id=goal_id,
                    )
                    session_id = _opaque(session.get("session_id"), field="session_id")
                due_advance = self._ensure_monitor_due_for_run_now(
                    proposal_id=proposal_id,
                    goal_id=goal_id,
                    todo_id=str(parameters["todo_id"]),
                    agent_id=str(parameters["agent_id"]),
                )
                try:
                    turn, created = self.runtime_controller.submit_turn(
                        session_id=session_id,
                        client_turn_id=f"action-{proposal_id}",
                        message=(
                            f"Run continuous monitor Todo {parameters['todo_id']} now and "
                            "write back only verified material change."
                        ),
                        work_dir=project,
                        objective=str(goal.get("domain") or goal_id),
                    )
                except Exception:
                    self._restore_monitor_due_after_failed_run_now(
                        proposal_id=proposal_id,
                        goal_id=goal_id,
                        todo_id=str(parameters["todo_id"]),
                        agent_id=str(parameters["agent_id"]),
                        due_advance=due_advance,
                    )
                    raise
            turn_id = _opaque(turn.get("turn_id"), field="turn_id")
            receipt = {
                "receipt_id": _digest(
                    {"proposal_id": proposal_id, "turn_id": turn_id}
                )[:32],
                "outcome": (
                    "monitor_turn_created"
                    if created
                    else "monitor_turn_already_exists"
                ),
                "projection_verified": True,
                "resource_ids": {
                    "goal_id": goal_id,
                    "todo_id": str(parameters["todo_id"]),
                    "session_id": session_id,
                    "turn_id": turn_id,
                },
            }
            stored = self.store.apply(
                proposal_id, current_state_fingerprint=composite, receipt=receipt
            )
            return {
                "proposal": stored,
                "turn": {
                    "turn_id": turn_id,
                    "status": str(turn.get("status") or "queued"),
                    "created": created,
                },
            }
        if current_fingerprint != proposal.get("expected_state_fingerprint"):
            stale = self.store.apply(
                proposal_id, current_state_fingerprint=current_fingerprint, receipt={}
            )
            return {"proposal": stale, "turn": None}
        result = self._run_monitor_update(parameters, dry_run=False, operation_id=f"action-{proposal_id}")
        outcome = {"stop": "monitor_stopped", "pause": "monitor_paused",
                   "resume": "monitor_resumed", "edit": "monitor_updated"}[operation]
        todo_id = _opaque(result.get("todo_id"), field="todo_id")
        signal_scope_status = result.get("signal_scope_status")
        if signal_scope_status == "unverified":
            failed = self.store.mark_failed(
                proposal_id,
                error_code="monitor_signal_scope_unverified",
                message=(
                    "The monitor edit was committed, but its signal scope could not be verified. "
                    "Retry this proposal to apply or read back the current signal scope."
                ),
                details={
                    "operation_id": f"action-{proposal_id}",
                    "todo_id": todo_id,
                    "canonical_committed": True,
                    "signal_scope_status": "unverified",
                },
            )
            return {"proposal": failed, "turn": None}
        receipt = {
            "receipt_id": _digest(
                {
                    "proposal_id": proposal_id,
                    "todo_id": todo_id,
                    "operation": operation,
                }
            )[:32],
            "outcome": outcome,
            "projection_verified": True,
            "resource_ids": {"goal_id": goal_id, "todo_id": todo_id},
        }
        if isinstance(signal_scope_status, str) and signal_scope_status:
            receipt["signal_scope_status"] = signal_scope_status
            current_signal_scope = result.get("current_signal_scope")
            if isinstance(current_signal_scope, Mapping):
                receipt["current_signal_scope"] = dict(current_signal_scope)
        stored = self.store.apply(
            proposal_id, current_state_fingerprint=current_fingerprint, receipt=receipt
        )
        return {"proposal": stored, "turn": None}
