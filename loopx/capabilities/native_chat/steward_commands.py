"""In-process transport to the existing native command owners.

No stdout redirection or subprocess: original Chat workers can run concurrently.
Arguments are constructed by the host, never accepted from a model or HTTP body.
"""
from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Mapping
from datetime import timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...agent_registry import load_goal_from_registry
from ...control_plane.todos.list_readback import list_goal_todos
from .project_context import GoalSourceController, native_goal_source
from .steward_triage import (
    StewardFastPathError,
    build_portfolio_triage_projection,
    execute_steward_fast_path,
    parse_steward_fast_path_intent,
    resolve_all_registered_goal_ids,
)


class NativeStewardCommandError(ValueError):
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        super().__init__("the native steward operation was not committed: " + str(
            payload.get("error_code") or "unavailable") + ": " + str(
            payload.get("error") or payload.get("reason") or payload.get("message") or "inspect the native receipt"))


def _triage_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="steward-triage", add_help=False)
    parser.add_argument("--goal-id", action="append", default=[])
    parser.add_argument("--all-goals", action="store_true")
    parser.add_argument("--focus", default="all")
    parser.add_argument("--max-gates", type=int, default=8)
    parser.add_argument("--max-todos", type=int, default=8)
    parser.add_argument("--max-progress", type=int, default=5)
    return parser


def native_fast_path_triage(
    controller: Any,
    *,
    text: str,
    binding_id: str,
    source_ref: str,
    sender_ref: str,
    bindings: Any = None,
    private_human_message: bool = True,
    origin: str | None = None,
    session_context: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Execute a read-only Steward Fast-Path triage query without leases or Turns."""

    active_bindings = bindings if bindings is not None else getattr(controller, "conversation_bindings", None)
    if active_bindings is None:
        raise StewardFastPathError(
            "steward conversation bindings are unavailable",
            code="steward_bindings_unavailable",
        )
    return execute_steward_fast_path(
        text=text,
        bindings=active_bindings,
        binding_id=binding_id,
        source_ref=source_ref,
        sender_ref=sender_ref,
        registry_path=controller.registry_path,
        runtime_root_arg=str(controller.coordination_runtime_root),
        private_human_message=private_human_message,
        origin=origin,
        session_context=session_context,
    )


def native_agent_todos(
    controller: GoalSourceController, actor: Mapping[str, object], execution_holds: set[str] | None = None,
) -> list[dict[str, object]]:
    return native_agent_inventory(controller, actor, execution_holds, None)["todos"]


def native_agent_inventory(
    controller: GoalSourceController, actor: Mapping[str, object], execution_holds: set[str] | None,
    continuation: dict[str, Any] | None,
) -> dict[str, Any]:
    """Read the agent's existing Todo view from its declared Goal source."""
    goal_id = str(actor["goal_id"])
    registry_path, root = native_goal_source(controller, goal_id)
    result = list_goal_todos(
        registry_path=registry_path,
        runtime_root_arg=str(root),
        goal_id=goal_id,
        agent_id=str(actor["agent_id"]),
        role="agent", execution_holds=execution_holds, continuation=continuation,
    )
    rows = result["todos"]
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise TypeError("expected a list of Todo records")
    workspace = actor.get("workspace_path")
    if execution_holds is not None and isinstance(workspace, str) and workspace:
        from ...control_plane.agents.workspace_guard import repository_execution_holds

        targets = [row for row in rows if row.get("task_repository") and row.get("todo_id")
                   and row.get("claimed_by") == actor["agent_id"] and row.get("status") == "open"
                   and row.get("task_class") == "advancement_task"]
        if targets:
            goal = load_goal_from_registry(registry_path, goal_id)
            if goal is None:
                raise ValueError("the managed Goal is unavailable")
            execution_holds.update(repository_execution_holds(goal, str(actor["agent_id"]), targets, Path(workspace)))
    return result


def native_goal_periodic_report_config(controller: GoalSourceController, goal_id: str) -> Mapping[str, object]:
    registry_path, _ = native_goal_source(controller, goal_id)
    goal = load_goal_from_registry(registry_path, goal_id)
    control_plane = goal.get("control_plane") if isinstance(goal, Mapping) else None
    report_config = control_plane.get("periodic_report") if isinstance(control_plane, Mapping) else None
    return report_config if isinstance(report_config, Mapping) else {}


def native_command(
    controller: Any,
    argv: list[str],
    *,
    operator_inbox_urgency_projector: Callable[..., dict[str, Any]] | None = None,
    guard_workspace: Path | None = None,
    guard_turn_host: str | None = None,
    bound_turn_instance_id: str | None = None,
    claim_expected_provider_revision: str | None = None,
    claim_expected_registry_sha256: str | None = None,
) -> dict[str, Any]:
    if argv and argv[0] == "triage":
        try:
            parsed = _triage_parser().parse_args(argv[1:])
            authorized = (
                resolve_all_registered_goal_ids(controller.registry_path)
                if parsed.all_goals
                else list(parsed.goal_id)
            )
            return build_portfolio_triage_projection(
                registry_path=controller.registry_path,
                runtime_root_arg=str(controller.coordination_runtime_root),
                authorized_goal_ids=authorized,
                requested_goal_ids=list(parsed.goal_id) or None,
                focus=parsed.focus,
                max_gates=parsed.max_gates,
                max_todos=parsed.max_todos,
                max_progress=parsed.max_progress,
            )
        except (StewardFastPathError, SystemExit, ValueError) as exc:
            error_code = getattr(exc, "code", "invalid_triage_command")
            raise NativeStewardCommandError(
                {"ok": False, "error_code": error_code, "error": str(exc)}
            ) from exc

    if not argv or argv[0] not in {"quota", "todo", "task-lease"}:
        raise ValueError("unsupported native steward operation")

    from ...cli_runtime import _build_selected_parser
    from ...cli_rollout import append_cli_rollout_event
    from ...cli_commands.quota import handle_quota_command
    from ...cli_commands.todo import handle_todo_command
    from ...cli_commands.task_lease import handle_task_lease_command

    args = _build_selected_parser(argv[0]).parse_args(["--format", "json", *argv])
    goal_id = getattr(args, "goal_id", None)
    if goal_id:
        registry_path, runtime_root = native_goal_source(controller, goal_id)
    else:
        registry_path, runtime_root = controller.registry_path, controller.coordination_runtime_root
    code: int | None
    result: dict[str, Any] = {}
    kwargs: dict[str, Any] = {"registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "print_payload": lambda payload, *_args: result.update(payload)}
    if args.command == "todo":
        code = handle_todo_command(
            args, **kwargs, format_name="json",
            append_cli_rollout_event=append_cli_rollout_event,
            claim_expected_provider_revision=claim_expected_provider_revision,
            claim_expected_registry_sha256=claim_expected_registry_sha256,
        )
    elif args.command == "quota":
        if guard_turn_host is not None:
            from ...control_plane.scheduler.execution_context import scheduler_execution_context_for_turn

            args._turn_scheduler_context = scheduler_execution_context_for_turn(
                host=guard_turn_host, execution_mode="isolated-headless",
            )
        code = handle_quota_command(
            args,
            guard_workspace=guard_workspace,
            **kwargs,
            append_cli_rollout_event=append_cli_rollout_event,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        )
    else:
        code = handle_task_lease_command(args, **kwargs, bound_turn_instance_id=bound_turn_instance_id, output_format=lambda *_a, **_kw: "json")
    if code or result.get("ok") is not True:
        raise NativeStewardCommandError(result)
    return result


def _adopt_same_agent_claim_lease(
    controller: Any,
    *,
    todo_args: list[str],
    owner: str,
    retained: Mapping[str, Any],
    new_idempotency_key: str,
) -> dict[str, Any]:
    """Atomically transfer the calling agent's preparation claim lease to this Turn's execution key."""
    existing_key = str(retained.get("idempotency_key") or "").strip()
    if not existing_key:
        raise ValueError("active task lease is missing its idempotency_key")
    transferred = native_command(
        controller,
        [
            "task-lease",
            "transfer",
            *todo_args,
            "--owner",
            owner,
            "--idempotency-key",
            existing_key,
            "--new-owner",
            owner,
            "--new-idempotency-key",
            new_idempotency_key,
            "--expected-version",
            str(retained["version"]),
        ],
    ).get("lease")
    if not isinstance(transferred, dict):
        raise ValueError("native task lease transfer did not return a lease")
    return transferred


_CLAIM_PREPARATION_LEASE_KEY_RE = re.compile(r"^claim-[0-9a-f]{64}$")


def is_preparation_lease_key(key: object) -> bool:
    return _CLAIM_PREPARATION_LEASE_KEY_RE.fullmatch(str(key or "").strip()) is not None


def _is_adoptable_same_agent_claim_lease(
    request: Mapping[str, Any],
    observed: Mapping[str, Any],
    retained: Any,
    *,
    owner: str,
) -> bool:
    """Return True only for the same agent's canonical `todo claim` preparation lease."""
    if request.get("work_kind") == "report":
        return False
    if observed.get("active") is not True or not isinstance(retained, dict):
        return False
    if retained.get("owner") != owner:
        return False
    return "bound_turn_instance_id" not in retained and is_preparation_lease_key(retained.get("idempotency_key"))


def _has_active_unsettled_turn_for_claim(
    controller: Any,
    request: Mapping[str, Any],
    *,
    owner: str,
    registry_path: Path | None = None,
    runtime_root: Path | None = None,
) -> bool:
    """Fail closed when another unsettled Turn already owns this agent's claimed Todo."""
    from ...control_plane.quota.unsettled_host_turn import owed_host_turn_recovery

    goal_id = str(request["actor"]["goal_id"])
    todo_id = str(request["todo_id"])
    target_turn = str(request["turn_instance_id"])
    if registry_path is None or runtime_root is None:
        registry_path, runtime_root = native_goal_source(controller, goal_id)
    owed = owed_host_turn_recovery(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        agent_id=owner,
    )
    if not isinstance(owed, Mapping):
        return False
    prior_turn = str(owed.get("prior_turn_instance_id") or owed.get("turn_instance_id") or "").strip()
    if prior_turn and prior_turn == target_turn:
        return False
    prior_todo = str(owed.get("todo_id") or "").strip()
    return not prior_todo or prior_todo == todo_id


def _try_adopt_claim_lease(
    controller: Any,
    request: Mapping[str, Any],
    *,
    todo_args: list[str],
    owner: str,
    expected_claim_key: str | None = None,
) -> dict[str, Any] | None:
    """Atomically check unsettled Turn ownership and CAS-transfer a claim lease under the admission lock."""
    from ...file_lock import exclusive_cross_runtime_file_lock
    from ...rollout_event_log import rollout_event_log_path

    goal_id = str(request["actor"]["goal_id"])
    target_key = str(request["turn_instance_id"])
    registry_path, runtime_root = native_goal_source(controller, goal_id)
    log_path = rollout_event_log_path(runtime_root, goal_id)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_cross_runtime_file_lock(log_path, operation="steward_adopt_claim_lease"):
        observed = native_command(controller, ["task-lease", "inspect", *todo_args])
        retained = observed.get("lease")
        if not isinstance(retained, dict):
            return None
        if (
            observed.get("active") is True
            and retained.get("owner") == owner
            and retained.get("idempotency_key") == target_key
        ):
            return retained
        if not _is_adoptable_same_agent_claim_lease(request, observed, retained, owner=owner):
            return None
        if (
            expected_claim_key is not None
            and str(retained.get("idempotency_key") or "").strip() != expected_claim_key
        ):
            return None
        if _has_active_unsettled_turn_for_claim(
            controller,
            request,
            owner=owner,
            registry_path=registry_path,
            runtime_root=runtime_root,
        ):
            return None
        # Adoption changes the execution key before the managed Turn runs
        # its normal guard. Check the receiver using the same preparation
        # owner now, while a refusal still leaves the original lease intact.
        if retained.get("write_workspace") is not None:
            from ...control_plane.quota.execution_preparation import project_selected_todo_execution_preparation

            workspace = request["actor"].get("workspace_path")
            if not isinstance(workspace, str) or not Path(workspace).is_absolute():
                raise ValueError("a worktree-bound claim requires the managed session workspace")
            preparation = project_selected_todo_execution_preparation(
                runtime_root=runtime_root, registry_path=registry_path, goal_id=goal_id, agent_id=owner,
                selected_todo={"todo_id": request["todo_id"]}, workspace_path=Path(workspace),
            )
            if preparation is None:
                raise ValueError("the original task lease could not be verified")
            if preparation["delivery_allowed"] is not True:
                raise NativeStewardCommandError({
                    "ok": False, "error_code": preparation["reason_code"], "error": preparation.get("reason"),
                })
            if preparation.get("lease_epoch") != retained["lease_epoch"] or preparation.get("lease_proof") != {
                "idempotency_key": retained["idempotency_key"], "expected_version": retained["version"],
            }:
                raise ValueError("the original task execution lease changed")
        return _adopt_same_agent_claim_lease(
            controller,
            todo_args=todo_args,
            owner=owner,
            retained=retained,
            new_idempotency_key=target_key,
        )


def _bind_native_claim_lease(
    controller: Any,
    request: Mapping[str, Any],
    *,
    todo_args: list[str],
    owner: str,
    claimed_lease: dict[str, Any],
) -> dict[str, Any]:
    """Bind a freshly claimed preparation lease to this Turn's execution key before handoff."""
    target_key = str(request["turn_instance_id"])
    claim_key = str(claimed_lease.get("idempotency_key") or "").strip()
    if request.get("work_kind") == "report":
        return claimed_lease
    if claim_key == target_key:
        return claimed_lease
    if not is_preparation_lease_key(claim_key):
        raise NativeStewardCommandError({
            "ok": False,
            "error_code": "todo_lease_conflict",
            "error": "Todo already has an active execution lease held by another Turn",
        })
    adopted = _try_adopt_claim_lease(
        controller,
        request,
        todo_args=todo_args,
        owner=owner,
        expected_claim_key=claim_key,
    )
    if adopted is not None:
        return adopted
    raise NativeStewardCommandError({
        "ok": False,
        "error_code": "todo_lease_conflict",
        "error": "claim preparation lease is already bound to an unsettled or competing Turn",
    })


def native_claim_operation(turn_id: str) -> str:
    return f"todo-claim:native-turn:{turn_id}"


def _acquire_claim_args_lease(
    controller: Any,
    request: Mapping[str, Any],
    turn_id: str,
    *,
    goal_args: list[str],
    todo_args: list[str],
    claim_args: list[str],
) -> dict[str, Any]:
    """Only prepare a task against the same snapshot that admitted the claim."""
    from ...control_plane.coordination.authority_source_capture import authority_registry_source

    actor = request["actor"]
    owner = str(actor["agent_id"])
    registry_path, _ = native_goal_source(controller, str(actor["goal_id"]))
    # A local mutex cannot fence independent CLI claims or explicit Turns.
    # The canonical Todo transaction guards both the provider and its routing.
    with authority_registry_source(registry_path) as registry:
        observed = native_command(controller, ["task-lease", "inspect", *todo_args])
    lease = observed.get("lease")
    if observed.get("active") is True:
        if isinstance(lease, dict) and lease.get("owner") == owner:
            if lease.get("idempotency_key") == request["turn_instance_id"]:
                return lease
            if _is_adoptable_same_agent_claim_lease(request, observed, lease, owner=owner):
                return _bind_native_claim_lease(
                    controller, request, todo_args=todo_args, owner=owner, claimed_lease=lease,
                )
        raise NativeStewardCommandError({
            "ok": False,
            "error_code": "todo_lease_conflict",
            "error": "Todo already has an active execution lease held by another Turn or owner",
        })
    revision = observed.get("provider_revision")
    if observed.get("active") is not False or not isinstance(revision, str) or not revision:
        raise ValueError("native task preparation requires a versioned lease inspection")
    operation_id = native_claim_operation(turn_id)
    try:
        claim = native_command(
            controller, [*claim_args, "--claim-operation-id", operation_id],
            claim_expected_provider_revision=revision,
            claim_expected_registry_sha256=str(registry["sha256"]),
        )
    except NativeStewardCommandError as exc:
        # Only a refused compare-and-set proves we never acquired the lease.
        # Receipt and transfer errors below may follow a committed claim.
        if exc.payload.get("error_code") != "provider_revision_mismatch":
            raise
        from ...control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError

        raise StaleCanonicalQuotaSourceError("The task snapshot changed before claim. Recheck admission.") from exc
    if claim.get("claim_operation_id") != operation_id:
        raise ValueError("native task preparation did not return its original claim")
    receipts = native_command(controller, ["todo", "receipt", *goal_args, "--operation-id", operation_id])["receipts"]
    lease = receipts[0]["result"].get("lease") if len(receipts) == 1 else None
    if not isinstance(lease, dict):
        raise ValueError("native task preparation could not read back its original lease")
    return _bind_native_claim_lease(
        controller,
        request,
        todo_args=todo_args,
        owner=owner,
        claimed_lease=lease,
    )


def acquire_steward_task_lease(
    controller: Any,
    request: Mapping[str, Any],
    turn_id: str,
    *,
    recovery: bool,
    admission_retry: bool,
    claim_args: list[str] | None,
    recovery_binding: tuple[Mapping[str, object], str] | None = None,
) -> dict[str, Any]:
    """Use the original claim or lease for native Steward work."""
    actor = request["actor"]
    goal_args = ["--goal-id", actor["goal_id"]]
    todo_args = [*goal_args, "--todo-id", request["todo_id"]]
    if claim_args is not None:
        return _acquire_claim_args_lease(
            controller,
            request,
            turn_id,
            goal_args=goal_args,
            todo_args=todo_args,
            claim_args=claim_args,
        )

    observed = native_command(controller, ["task-lease", "inspect", *todo_args])
    retained = observed.get("lease")
    if recovery_binding is not None:
        expected, key = recovery_binding
        if not recovery or not key or not isinstance(retained, dict) or retained != expected:
            raise ValueError("the original task lease changed during settlement recovery")
        if observed.get("active") is not False:
            if observed.get("active") is True and retained.get("idempotency_key") == key:
                return retained
            raise ValueError("another execution holds the task lease")
    if request.get("resume_turn_key") and not recovery:
        # The launch guard independently verifies the original generation.
        if (observed.get("active") is not True or not isinstance(retained, dict)
                or retained.get("owner") != actor["agent_id"]
                or retained.get("idempotency_key") != request["turn_instance_id"]):
            raise ValueError("the original report launch lease is no longer active")
        return retained
    if (
        not recovery
        and not request.get("resume_turn_key")
        and _is_adoptable_same_agent_claim_lease(
            request,
            observed,
            retained,
            owner=str(actor["agent_id"]),
        )
    ):
        adopted = _try_adopt_claim_lease(
            controller,
            request,
            todo_args=todo_args,
            owner=str(actor["agent_id"]),
        )
        if adopted is not None:
            return adopted

    version = retained["version"] if retained else 0
    suffix = (".validation-recovery." + str(version) if recovery else
        ".admission-retry." + turn_id if admission_retry else "")
    idempotency_key = recovery_binding[1] if recovery_binding else request["turn_instance_id"] + suffix
    if (
        not suffix
        and observed.get("active") is not True
        and isinstance(retained, Mapping)
        and int(version) > 0
        and retained.get("idempotency_key") == idempotency_key
    ):
        idempotency_key = f"{request['turn_instance_id']}.admission-retry.{turn_id}"

    def _acquire(key: str) -> Any:
        return native_command(
            controller,
            [
                "task-lease",
                "acquire",
                *todo_args,
                "--owner",
                actor["agent_id"],
                "--idempotency-key",
                key,
                "--expected-version",
                str(version),
            ],
            bound_turn_instance_id=request["turn_instance_id"],
        ).get("lease")

    try:
        acquired = _acquire(idempotency_key)
    except NativeStewardCommandError as exc:
        retry_key = f"{request['turn_instance_id']}.admission-retry.{turn_id}"
        if (
            exc.payload.get("error_code") == "coordination_operation_identity_mismatch"
            and not suffix
            and observed.get("active") is not True
            and int(version) > 0
            and idempotency_key != retry_key
        ):
            acquired = _acquire(retry_key)
        else:
            raise
    if not isinstance(acquired, dict):
        raise ValueError("native task lease unavailable")
    return acquired


_AUDIENCE_KEYS = ("binding_id", "source_ref", "provider_ref", "operator_ref", "project_ref")


def _commission_goal_identity(goal: Mapping[str, Any]) -> dict[str, str]:
    identity: dict[str, str] = {}
    for field in ("goal_instance_id", "creation_operation_id"):
        value = str(goal.get(field) or "").strip()
        if value:
            identity[field] = value
    return identity


def _steward_proposal_context(context: Mapping[str, Any], created_at: str, *, dt_cls: Any) -> dict[str, Any]:
    expiry = (dt_cls.fromisoformat(created_at) + timedelta(minutes=15)).isoformat()
    audience = {key: context[key] for key in _AUDIENCE_KEYS}
    return {"kind": "manager", "goal_id": "loopx-manager", **audience, "expires_at": expiry}


class ExternalStewardCommissionMixin:
    if TYPE_CHECKING:
        controller: Any
        bindings: Any
        root: Path
        actions: Any | None

        def _recovery_rows(self) -> list[dict[str, Any]]: ...
        def native_result_reply(self, request_ref: str) -> str | None: ...

    def commission_evidence(self, session: dict[str, Any]) -> list[dict[str, Any]]:
        """Read original Core execution facts for this exact bound audience.

        Native terminal status/result delivery is separate from Goal/Todo
        acceptance. A portfolio reader must not infer one from the other.
        """
        saved = session["steward_context"]
        allowed = set(self.bindings.steward_scope(session) or [])
        latest: dict[str, dict[str, Any]] = {}
        for row in sorted(self._recovery_rows(), key=lambda row: row.get("created_at", "")):
            resources = row.get("commission_resources") or {}
            if (resources.get("goal_id") in allowed
                    and row["binding_id"] == saved["binding_id"]
                    and row["source"]["source_ref"] == saved["source_ref"]):
                latest[resources["goal_id"]] = row
        facts = []
        for goal_id, row in latest.items():
            resources = row["commission_resources"]
            current = self.controller.store.load_session(resources["session_id"])
            turn = self.controller.store.load_turn(resources["session_id"], resources["turn_id"])
            if self.actions is None:
                continue
            try:
                goal_identity = _commission_goal_identity(self.actions._goal(goal_id))
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if (not goal_identity or not current or not turn or current.get("goal_id") != goal_id
                    or any(resources.get(key) != value for key, value in goal_identity.items())
                    or ("goal_instance_id" in goal_identity and current.get("goal_instance_id") != goal_identity["goal_instance_id"])):
                continue
            facts.append({"goal_id": goal_id, **goal_identity, "turn_status": turn["status"],
                "native_execution": current.get("native_goal"),
                "result_delivery_verified": row.get("delivery_verified") is True,
                "result_excerpt": str((turn.get("response") or {}).get("message") or "")[:500],
                "canonical_acceptance_attested": False})
        return facts

    def todo_confirmation_reply(
        self, request_ref: str, response: dict[str, Any], *, terminal_delivery_started: bool = False,
        reply_view: Mapping[str, Any] | None = None,
    ) -> str:
        """Project the completed reply and optional Todo or PR-merge preview through Core.

        The original request journal freezes expiry and idempotency before IO.
        This creates an action preview only; the authenticated /confirm worker
        remains the sole route to canonical writes and protected actions.
        """
        from . import external_conversations as _ext, steward_pr_merge

        message = str(response.get("message") or "")
        if not message.strip():
            message = self.native_result_reply(request_ref) or ""
        proposals = [p for p in response.get("proposals") or [] if p.get("kind") == "todo"]
        protected = steward_pr_merge.merge_protected_action(response)
        if not proposals and protected is None:
            return message
        path = self.root / f"{request_ref}.json"
        with _ext.exclusive_file_lock(path, operation="offer_external_todo_confirmation"):
            row = _ext._read_json(path)
            selected = self.bindings.resolve(binding_id=row["binding_id"], **row["source"])
            if selected["binding"]["context_kind"] != "steward":
                return message
            cached_reply = row.get("todo_confirmation_reply")
            if protected is not None and terminal_delivery_started and cached_reply is not None:
                return str(cached_reply)
            if self.actions is None:
                if protected is not None:
                    return "当前宿主的确认入口不可用，无法创建预览。"
                return message + "\n\n待办尚未写入：当前宿主的确认入口不可用。"
            if cached_reply is not None:
                reply = str(cached_reply)
                if protected is None or row.get("todo_confirmation_reply_host_only") is True:
                    return reply
                # The old producer joined the exact stored model reply and host blocks
                # with a blank line. Recover the host blocks without issuing a new preview.
                host_reply = reply.removeprefix(f"{message}\n\n")
                if host_reply == reply or not host_reply.strip():
                    host_reply = "无法核对旧合并预览的宿主结果。请在原对话重新生成预览。"
                row.update(todo_confirmation_reply=host_reply, todo_confirmation_reply_host_only=True)
                _ext._atomic_write_json(path, row)
                return host_reply
            context = selected["context"]
            if "todo_confirmation_created_at" not in row:
                row["todo_confirmation_created_at"] = _ext.datetime.now(timezone.utc).isoformat()
                _ext._atomic_write_json(path, row)
            created = row["todo_confirmation_created_at"]
            proposal_context = _steward_proposal_context(context, created, dt_cls=_ext.datetime)
            # A model proposal precedes validation. Only the host can report its outcome.
            lines = [message] if protected is None else []
            for index, todo in enumerate(proposals):
                try:
                    request = {"action_kind": "todo.create", "summary": str(todo["text"]),
                        "idempotency_key": f"external-todo-{request_ref}-{index}",
                        "context": proposal_context,
                        "normalized_parameters": {"goal_id": todo.get("goal_id"), "text": todo["text"],
                                                  "priority": todo.get("priority", "P1")}}
                    self.bindings._core("collaboration.steward.authorize_creation", {
                        "context": context, "proposal": {**request, "created_at": created},
                        "now": _ext.datetime.now(timezone.utc).isoformat(), "operation": "preview"})
                except (OSError, ValueError, KeyError, RuntimeError):
                    lines.append("待办尚未写入：目标 Goal、当前授权或规范预览不可用；请在原对话核对目标后重新准备预览。")
                    continue
                # An uncertain preview-store write is safe to recover by this
                # same idempotency key. Do not cache a failure and strand a
                # successfully persisted preview without its confirmation route.
                proposal = self.actions.preview(request)
                goal = self.actions._goal(str(todo["goal_id"]))
                title = str(goal.get("title") or todo["goal_id"])
                lines.append(f"目标：{title}\n待记录：{todo['text']}\n尚未写入，也未启动执行。"
                    f"请在本私聊于预览生成后 15 分钟内发送 /confirm {proposal['proposal_id']}；"
                    f"取消：/cancel {proposal['proposal_id']}。")
            if protected is not None:
                lines.append(steward_pr_merge.preview_reply_block(
                    self, request_ref=request_ref, context=context, reply_view=reply_view,
                    source_text=str(row.get("message") or ""),
                    audience={key: context[key] for key in _AUDIENCE_KEYS},
                    created=created, expiry=proposal_context["expires_at"], protected=protected))
            reply_text = "\n\n".join(lines)
            row["todo_confirmation_reply"] = reply_text
            if protected is not None:
                row["todo_confirmation_reply_host_only"] = True
            _ext._atomic_write_json(path, row)
            return reply_text

    def _run_steward_action(self, row: dict[str, Any]) -> None:
        """The existing service worker advances a journaled native operation.

        No provider owns Goal authority or a second scheduler. Confirmation is
        persisted before the canonical action service performs any write.
        """
        from ...chat.actions import ProtectedActionGate, goal_workspace_ref
        from ...control_plane.effect_runtime import effect_runtime_result
        from . import external_conversations as _ext, steward_pr_merge

        if self.actions is None:
            return
        path = self.root / f"{row['request_ref']}.json"
        with _ext.exclusive_file_lock(path, operation="advance_steward_action"):
            row = _ext._read_json(path)
            if row["status"] != "command_queued":
                return
            try:
                selected = self.bindings.resolve(binding_id=row["binding_id"], **row["source"])
                context = selected["context"]
                argument = row["command_argument"]["argument"]
                if row.get("commission_adoption_pending"):
                    applied = self.actions.load(row["proposal_id"])
                    self.bindings._core("collaboration.steward.authorize_creation", {
                        "context": context, "proposal": applied, "now": row["created_at"], "operation": "confirm"})
                    if (applied.get("status") != "applied"
                            or applied["receipt"]["resource_ids"] != row["commission_resources"]):
                        raise ValueError("the applied commission receipt changed")
                    self._adopt_commission(row, applied)
                elif row["command"] == "commission":
                    key = f"steward-commission-{row['request_ref']}"
                    existing = next((p for p in self.actions.store.list() if p["idempotency_key"] == key), None)
                    workspace = context["workspace_path"]
                    proposal_context = _steward_proposal_context(context, row["created_at"], dt_cls=_ext.datetime)
                    proposal = existing or self.actions.preview({"action_kind": "goal.create",
                        "summary": f"新管家委托：{argument[:180]}", "idempotency_key": key,
                        "context": proposal_context,
                        "normalized_parameters": {"goal_id": f"steward-{row['request_ref']}", "title": argument[:180],
                            "objective": argument, "completion_criteria": "按明确委托返回可核验结果；原生执行结束不代表 LoopX 验收。",
                            "execution_boundary": "只读所选工作区；不继承旧目标，不自动调度，不扩大宿主策略。",
                            "agent_id": selected["binding"]["executor_endpoint_id"],
                            "workspace_ref": goal_workspace_ref(Path(workspace)),
                            "heartbeat": {"enabled": False},
                            "native_token_budget": row["command_argument"]["native_token_budget"]}})
                    row.update(proposal_id=proposal["proposal_id"], response=(
                        f"待确认的新委托：{argument}\n只读执行；总 token 上限 {row['command_argument']['native_token_budget']}，运行中请求可能超过该上限。"
                        "不自动设置长期调度；未继承旧目标。确认后创建 Goal 并启动原生持续执行；其完成状态不等于 LoopX 验收。"
                        f"\n15 分钟内发送 /confirm {proposal['proposal_id']}；取消请发送 /cancel {proposal['proposal_id']}。"))
                else:
                    proposal = self.actions.load(argument)
                    if proposal is None:
                        raise ValueError("the exact commission preview is unavailable")
                    if proposal.get("action_kind") == "pr.merge":
                        steward_pr_merge.run_steward_pr_merge_command(
                            self, path=path, row=row, context=context, proposal=proposal,
                            write_json=_ext._atomic_write_json, gate_cls=ProtectedActionGate)
                        return
                    effect_runtime_result("collaboration.steward.authorize_creation", {
                        "context": context, "proposal": proposal, "now": row["created_at"],
                        "operation": "stop" if row["command"] == "stop_commission" else
                                     "resume" if row["command"] == "resume_commission" else "confirm"})
                    # An authenticated, canonical source selected this exact
                    # preview; crash replay retains the same confirmation.
                    row.update(proposal_id=argument, confirmation_recorded=True)
                    _ext._atomic_write_json(path, row)
                    if row["command"] == "stop_commission":
                        if row.get("target_turn_id"):
                            self.controller.interrupt_turn(session_id=row["target_session_id"], turn_id=row["target_turn_id"])
                        row["response"] = "已对受理时记录的确切执行请求停止；没有停止其它委托或改变 Goal 验收状态。" if row.get("target_turn_id") else "受理此停止请求时，该委托没有正在执行的消息。"
                    elif row["command"] == "resume_commission":
                        goal = self.actions._goal(row["target_goal_id"])
                        turn, _ = self.controller.submit_turn(session_id=row["target_session_id"],
                            client_turn_id=f"commission-resume-{row['request_ref']}",
                            message=f"/goal resume --tokens {row['command_argument']['native_token_budget']}",
                            work_dir=Path(goal["repo"]), objective=str(goal.get("objective") or ""))
                        row.update(commission_resources={
                            "goal_id": row["target_goal_id"],
                            **_commission_goal_identity(goal),
                            "session_id": row["target_session_id"],
                            "turn_id": turn["turn_id"],
                        }, response=f"已受理原委托的恢复，保留原生线程、目标及累计用量。总 token 上限 {row['command_argument']['native_token_budget']}；结果会返回此私聊。\n停止：/stop-commission {argument}")
                    elif row["command"] == "cancel_commission":
                        self.actions.cancel(argument)
                        row["response"] = ("已取消待办预览；没有写入待办或启动执行。"
                            if proposal["action_kind"] == "todo.create" else
                            "已取消这份新委托预览；没有创建或启动 Goal。")
                    else:
                        result = self.actions.apply(argument, steward_context=context, steward_confirmed_at=row["created_at"])
                        applied = result["proposal"]
                        if applied["action_kind"] == "todo.create":
                            row.update(todo_confirmation_readback(applied, argument))
                        else:
                            if applied.get("status") != "applied":
                                raise ValueError("the creation preview became stale; prepare a new preview")
                            resources = applied["receipt"]["resource_ids"]
                            # Persist a committed creation before fallible adoption.
                            row.update(commission_resources=resources, commission_adoption_pending=True,
                                       commission_gate=bool(result.get("gate")))
                            _ext._atomic_write_json(path, row)
                            self._adopt_commission(row, applied)
                row["status"] = "command_completed"
            except (OSError, ValueError, KeyError, RuntimeError) as exc:
                # No automatic wider permission, regenerated preview or new
                # native thread is used to hide an unavailable operation.
                if row["command"] == "confirm_commission" and row.get("commission_resources"):
                    row.update(status="command_queued", commission_adoption_pending=True,
                               failure_kind=type(exc).__name__,
                               response="已持久受理此管家操作；正在核验原生操作与回执。")
                else:
                    row.update(status="command_completed", failure_kind=type(exc).__name__,
                        response="管家操作未完成：原工作区、授权、预览有效期或原生执行入口没有通过核验。原操作已保留；请在本机核对回执后再决定是否重试。")
            _ext._atomic_write_json(path, row)

    def _adopt_commission(self, row: dict[str, Any], applied: dict[str, Any]) -> None:
        if self.actions is None:
            raise ValueError("the native commission owner is unavailable")
        resources = row["commission_resources"]
        goal = self.actions._goal(resources["goal_id"])
        self.bindings.adopt_created_goal(binding_id=row["binding_id"], source=row["source"], proposal=applied, goal=goal)
        row.update(commission_adoption_pending=False, response=(
            f"原生委托已创建：{resources['goal_id']}。操作回执已读回；处理结果会回到此私聊。没有自动设置调度。"
            f"\n停止此执行：/stop-commission {row['proposal_id']}"))
        row.pop("failure_kind", None)
        if row.get("commission_gate"):
            row["response"] += "首轮执行有待处理 Gate；请在本机查看该 Goal 的操作回执。"


def todo_confirmation_readback(proposal: dict[str, Any], proposal_id: str) -> dict[str, Any]:
    failure = proposal.get("failure") or {}
    if (proposal.get("status") == "failed" and failure.get("error_code") == "canonical_create_projection_pending"
            and (failure.get("details") or {}).get("canonical_committed") is True):
        return {"response": ("待办已创建，展示尚未更新。请在原确认有效期内"
                             f"重试 /confirm {proposal_id} 以完成更新。")}
    if proposal.get("status") != "applied":
        raise ValueError("the creation preview became stale; prepare a new preview")
    receipt = proposal["receipt"]
    return {"todo_receipt": receipt, "response": (
        f"已记录待办：{proposal['normalized_parameters']['text']}\n"
        f"目标：{receipt['resource_ids']['goal_id']}；规范写入回执已读回。本次没有启动执行。")}


__all__ = [
    "ExternalStewardCommissionMixin",
    "NativeStewardCommandError",
    "execute_steward_fast_path",
    "native_command",
    "native_fast_path_triage",
    "parse_steward_fast_path_intent",
    "todo_confirmation_readback",
]
