"""Owner-local failure reporting for the quota CLI command.

Keeping the honest failure and validation payloads beside the command handler
pushed that module over its size budget. They form one cohesive unit: what gets
logged, what the operator sees, and how a rejected request is reported without
inventing success.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from ..command_invocation import (
    compact_context_reader_route,
    current_loopx_cli_argv,
    loopx_cli_argv,
    resolve_command_path,
)
from ..control_plane.coordination.legacy_writer_fence import (
    LegacyCoordinationWriterFenced,
)
from ..control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable,
)
from ..control_plane.effect_runtime import (
    EffectRuntimeHostPermissionError,
    EffectRuntimeRemoteError,
    EffectRuntimeStartupError,
)
from ..control_plane.quota.effective_action import EffectiveAction
from ..control_plane.quota.error_codes import (
    CloseoutQueryUnavailableError,
    HeartbeatReceiptIdentityConflictError,
    QuotaActionSelectionConflictError,
    QuotaCommandValidationError,
    QuotaDecisionTransportError,
    QuotaIdentityPreconditionError,
    QuotaRunIndexConflict,
    quota_error_code,
)
from ..control_plane.runtime.effect_client_errors import node_probe_diagnostic_fields
from ..file_lock import lock_timeout_error_fields
from ..install_contract import render_host_cli_command
from ..paths import validate_goal_id_path_segment

QUOTA_EVENT_KINDS = {
    "should-run": "quota_should_run",
    "monitor-poll": "quota_monitor_poll",
    "scheduler-ack": "quota_scheduler_ack",
    "scheduler-ack-current": "quota_scheduler_ack",
    "scheduler-fail-current": "quota_scheduler_failure",
    "spend-slot": "quota_spend",
    "void-slot": "quota_void",
}


def _has_valid_goal_id_for_log(payload: Mapping[str, object]) -> bool:
    goal_id = payload.get("goal_id")
    if not isinstance(goal_id, str) or not goal_id.strip():
        return False
    try:
        normalized = validate_goal_id_path_segment(goal_id)
    except ValueError:
        return False
    return not any(ord(ch) < 32 or ord(ch) == 127 for ch in normalized)


def should_log_quota(command: str, payload: Mapping[str, object]) -> bool:
    if command not in QUOTA_EVENT_KINDS:
        return False
    if command == "should-run":
        if payload.get("error_code") == "QUOTA_VALIDATION_FAILED" and not _has_valid_goal_id_for_log(payload):
            return False
        return True
    return bool(payload.get("ok")) and (
        bool(payload.get("appended"))
        or bool(payload.get("receipt_repair_required"))
    )


def verbose_debug_fields(error: Exception, *, verbose: bool) -> dict[str, object]:
    if not verbose:
        return {}
    return {
        "verbose_debug": {
            "error_type": type(error).__name__,
            "error": str(error),
        }
    }


def quota_failure_payload(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    error: Exception,
    resolved_runtime_root: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    command = args.quota_command
    lock_timeout_fields = lock_timeout_error_fields(error)
    verbose_debug = verbose_debug_fields(
        error, verbose=bool(getattr(args, "verbose", False))
    )
    node_diagnostic = node_probe_diagnostic_fields(error)
    recommended_action = (
        error.recommended_action
        if isinstance(error, EffectRuntimeHostPermissionError)
        else node_diagnostic.get(
            "recommended_action", "fix quota/status collection before spending automatic compute"
        )
    )
    # Observation and execution callers consume the same authority rejection.
    # Preserve its typed recovery instead of losing it at the early read return.
    authority_failure = (
        {"error_code": error.code, "reason": str(error), **error.payload}
        if isinstance(error, (LegacyCoordinationWriterFenced, LocalCoordinationAuthorityUnavailable))
        else {}
    )
    if command not in QUOTA_EVENT_KINDS:
        return {
            "ok": False,
            "mode": command,
            "registry": str(registry_path),
            "runtime_root": runtime_root_arg,
            "error_code": quota_error_code(error),
            "error": "quota collection failed",
            "summary": {
                "registered_goals": 0,
                "health_blockers": 1,
                "next_automatic_turn": None,
                "states": {},
            },
            "groups": {},
            "health_items": [
                {
                    "goal_id": "loopx-quota",
                    "status": "quota_collection_failed",
                    "waiting_on": "codex",
                    "severity": "high",
                    "recommended_action": recommended_action,
                    "source": "quota",
                }
            ],
            **verbose_debug,
            **lock_timeout_fields,
            **authority_failure,
            **node_diagnostic,
        }

    # A managed-runtime failure already carries a bounded, public-safe message
    # (which method could not be reached and how long it was given, or the typed
    # TS owner's own refusal), so publish it instead of a generic line the caller
    # cannot act on. Other exceptions may carry private paths: class name only.
    public_reason = (
        str(error)
        if isinstance(
            error,
            (CloseoutQueryUnavailableError, HeartbeatReceiptIdentityConflictError,
             EffectRuntimeStartupError, EffectRuntimeRemoteError),
        )
        else "quota collection failed"
    )
    payload: dict[str, object] = {
        "ok": False,
        "mode": command,
        "goal_id": args.goal_id,
        "decision": "skip",
        "should_run": False,
        "error_code": quota_error_code(error),
        "reason": public_reason,
        "state": "blocked_health",
        "waiting_on": "codex",
        "status": "quota_collection_failed",
        "source": "quota",
        "recommended_action": recommended_action,
        **verbose_debug,
        **lock_timeout_fields,
        **node_diagnostic,
    }
    if payload["error_code"] == "quota_unexpected_collection_error":
        payload["error_class"] = type(error).__name__
        diagnostic_code = getattr(error, "diagnostic_code", None)
        if isinstance(error, EffectRuntimeRemoteError) and isinstance(diagnostic_code, str):
            payload["diagnostic_code"] = diagnostic_code
    if isinstance(error, QuotaRunIndexConflict):
        payload.update(
            status=error.reason_code,
            reason="the quota run index changed before the spend could commit",
            appended=False,
            recommended_action=(
                "for a bound spend, rerun quota should-run with the same Turn "
                "identity and follow its returned settlement command. For an "
                "unbound spend, obtain a fresh preview before retrying."
            ),
        )
        if error.settlement_identity is not None and resolved_runtime_root is not None:
            from .refresh_recovery import original_turn_guard_command

            identity = error.settlement_identity
            guard_command = original_turn_guard_command(
                identity, registry_path=registry_path, runtime_root=resolved_runtime_root,
                goal_ref=goal_ref, available_capabilities=args.available_capabilities or (),
            )
            payload["settlement_recovery"] = {
                "required": True,
                "settlement_identity": identity.as_dict(),
                "next_cli_actions": [guard_command],
                "instruction": (
                    "Read the original Turn. Execute only its settlement_owed command if present. "
                    "If none is returned, stop this spend retry."
                ),
            }
    if isinstance(error, HeartbeatReceiptIdentityConflictError):
        payload.update({
            "status": "heartbeat_receipt_identity_conflict",
            "effective_action": EffectiveAction.QUOTA_SKIP.value,
            "recommended_action": (
                "If the conflict reports a replaced task lease generation, wait for the next real host Turn "
                "to project execution-loss closeout without quota spend. A replacement lease cannot resume "
                "the original Turn. For other binding conflicts, rerun quota should-run with the same "
                "--turn-instance-id and without --todo-id or --replan-obligation-id to read the bound Turn's "
                "recovery contract. Keep the committed binding and receipt storage intact."
            ),
        })
    if isinstance(error, CloseoutQueryUnavailableError):
        payload.update({
            "status": error.diagnostic_code,
            "effective_action": EffectiveAction.CONTROL_PLANE_HEALTH_REPAIR.value,
            "recommended_action": (
                "check runtime health, then retry quota should-run with the same "
                "Turn identity to read the closeout state; do not infer settlement "
                "or replay work from a missing query response"
            ),
        })
    if isinstance(error, QuotaActionSelectionConflictError):
        # The requested Todo could not be reconciled with the projection. Report
        # the real conflict and the next read to make, rather than the generic
        # "quota collection failed" and a pointer at receipt writeback.
        selection_conflict: dict[str, object] = {
            "kind": error.kind.value,
            "requested_todo_id": error.requested_todo_id,
            "selected_todo_id": error.selected_todo_id,
            "qualification_state": error.qualification_state,
        }
        if error.unsettled_prior_turn_instance_id:
            selection_conflict["unsettled_prior_turn_instance_id"] = (
                error.unsettled_prior_turn_instance_id
            )
        if error.unsettled_repair:
            selection_conflict["unsettled_repair"] = error.unsettled_repair
        if (
            error.admission_must_attempt is not None
            or error.admission_delivery_allowed is not None
        ):
            selection_conflict["admission"] = {
                "agent_must_attempt": error.admission_must_attempt,
                "delivery_allowed": error.admission_delivery_allowed,
            }
        preparation = error.execution_preparation
        if preparation is not None:
            selection_conflict["execution_preparation"] = preparation
            if preparation["reason_code"] == "lease_workspace_divergence" and error.requested_todo_id:
                inspect_argv = [*current_loopx_cli_argv(), "--registry", str(registry_path), "--format", "json"]
                inspect_root = resolved_runtime_root or runtime_root_arg
                if inspect_root is not None:
                    inspect_argv.extend(["--runtime-root", str(inspect_root)])
                inspect_argv.extend(["task-lease", "inspect", "--goal-id", args.goal_id,
                                     "--todo-id", error.requested_todo_id])
                selection_conflict["lease_inspect_command"] = render_host_cli_command(inspect_argv)
        if error.retained_selection:
            selection_conflict["retained_selection"] = True
            selection_conflict["retained_selection_todo_id"] = error.selected_todo_id
        if error.receipt_replan_obligation_id:
            selection_conflict["receipt_replan_obligation_id"] = (
                error.receipt_replan_obligation_id
            )
        payload.update(
            {
                "reason": str(error),
                "status": "quota_action_selection_conflict",
                "recommended_action": error.recommended_action,
                "action_selection_conflict": selection_conflict,
            }
        )
    if isinstance(error, QuotaIdentityPreconditionError):
        payload.update(
            {
                "reason": str(error),
                "status": "quota_identity_precondition_failed",
                "identity_precondition": error.precondition.value,
                "recommended_action": error.recommended_action,
            }
        )
        if error.agent_id is not None:
            payload["agent_id"] = error.agent_id
    elif isinstance(error, (LegacyCoordinationWriterFenced, LocalCoordinationAuthorityUnavailable)):
        payload.update(authority_failure)
    if lock_timeout_fields:
        payload["recommended_action"] = "inspect the lock holder before retrying"
    if command == "monitor-poll":
        payload.update(
            {
                "source": args.source,
                "agent_id": args.agent_id,
                "todo_id": args.todo_id,
                "target_key": args.target_key,
                "result_hash": args.result_hash,
                "material_change": bool(args.material_change),
            }
        )
    elif command in {"scheduler-ack", "scheduler-ack-current"}:
        payload.update(
            {
                "agent_id": args.agent_id,
                "surface": args.surface,
                "state_key": args.state_key,
                "applied_rrule": args.applied_rrule,
            }
        )
    elif command == "scheduler-fail-current":
        payload.update(
            {
                "agent_id": args.agent_id,
                "surface": args.surface,
                "state_key": args.state_key,
                "failed_rrule": args.failed_rrule,
                "failure_kind": args.failure_kind,
            }
        )
    return payload


def captured_quota_failure_view(
    payload: Mapping[str, object], *, capture_directory: Path,
    max_page_output_bytes: int | None = None,
) -> dict[str, object]:
    """Bound an opted-in refusal without entering native delivery continuity.

    The rejected decision remains immutable diagnostic detail. Its current
    error, receipt and recovery are useful input; unrelated Goal history is not
    a prerequisite for following that recovery. No field is silently truncated.
    """
    from ..control_plane.turn_driver.decision_capture import (
        context_capture_read_command, native_context_page_budget,
    )

    page_bytes, limit = native_context_page_budget()
    if max_page_output_bytes is not None:
        limit = min(limit, max_page_output_bytes)
    saved = capture_directory / "decision.json"
    digest = hashlib.sha256(saved.read_bytes()).hexdigest()
    fields = ("ok", "goal_id", "decision", "should_run", "error_code", "reason",
              "recommended_action", "heartbeat_receipt", "action_selection_conflict")
    result = {key: payload[key] for key in fields if key in payload}
    interaction = payload.get("interaction_contract")
    cli = interaction.get("cli_channel") if isinstance(interaction, Mapping) else None
    if isinstance(cli, Mapping) and "next_cli_actions" in cli:
        result["next_cli_actions"] = cli["next_cli_actions"]
    result["captured_decision"] = {"path": str(saved), "sha256": digest,
        "command": context_capture_read_command(saved, digest,
            page_bytes=min(page_bytes, limit), max_page_output_bytes=limit)}
    result["instruction"] = (
        "The guard refused this request. Follow its recovery using the original Turn identity. "
        "The saved decision is optional diagnostic detail; read only facts needed for recovery. "
        "This response does not establish a context baseline or grant execution authority."
    )
    def fits(value: dict[str, object]) -> bool:
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= limit

    if not fits(result):
        # Exceptional large diagnostics still use the shared digest-checked
        # selected reader, never an eager replay of the full failed packet.
        pointers = ["/" + key for key in fields if key in payload]
        if isinstance(cli, Mapping) and "next_cli_actions" in cli:
            pointers.append("/interaction_contract/cli_channel/next_cli_actions")
        result = {"ok": False, "captured_decision": result["captured_decision"],
            "instruction": "Read the selected failure and recovery fields before acting; "
                "the original decision and Turn identity remain unchanged. No execution authority or context baseline was granted.",
            "command": context_capture_read_command(saved, digest, select=pointers,
                page_bytes=min(page_bytes, limit), max_page_output_bytes=limit)}
        if not fits(result):
            raise QuotaDecisionTransportError("Failure recovery metadata exceeds the output limit; read the saved original decision.")
    return result


def _compact_quota_failure(
    command: str | None = None, *, receipt: Mapping[str, object] | None = None,
) -> dict[str, object]:
    result: dict[str, object] = {"ok": False, "error_code": QuotaDecisionTransportError.error_code,
        "instruction": "Do not rerun."}
    if command is not None:
        result["command"] = command
    if receipt is not None:
        result["heartbeat_receipt"] = receipt
    return result


def _failure_output_size(payload: dict[str, object]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()) + len(os.linesep)


@dataclass(frozen=True)
class _QuotaFailureReader:
    """One private, compact route reserved before a size-limited guard."""

    reference: Path
    command: str
    reader_argv: list[str]


def _quota_failure_reader_route(cli_bin: str | None) -> list[str]:
    if cli_bin is None:
        route = current_loopx_cli_argv()
        if os.path.isabs(route[0]):
            return route
        cli_bin = route[0]
    executable = resolve_command_path(cli_bin)
    if executable is None:
        raise QuotaCommandValidationError("Recovery CLI could not be resolved; no guard was run.")
    # Keep the executable's invocation path. A wrapper or symlink can use
    # its own filename to select behavior.
    return loopx_cli_argv(str(executable.absolute()))


def _prepare_quota_failure_reader(limit: int, *, cli_bin: str | None = None) -> _QuotaFailureReader:
    from tempfile import mkdtemp

    from .quota_context_reader import validate_compact_recovery_budget
    from ..control_plane.turn_driver.decision_capture import (
        context_capture_read_command, private_capture_uid,
    )

    # Use a short same-user POSIX directory because caller-selected capture and
    # launcher paths can otherwise consume the entire reply.
    uid = private_capture_uid()
    route = _quota_failure_reader_route(cli_bin)
    try:
        directory = Path(mkdtemp(prefix="lx-", dir="/tmp"))
    except OSError:
        # A workspace-only host can deny /tmp and supply a separate temp
        # directory. Never let tempfile fall back to the working directory.
        scratch = Path(os.environ.get("TMPDIR", ""))
        if not scratch.is_absolute():
            raise
        scratch = scratch.resolve(strict=True)
        parent = scratch.stat()
        if parent.st_uid != uid or parent.st_mode & 0o022:
            raise
        directory = Path(mkdtemp(prefix="lx-", dir=scratch))
    reference = directory / "r"
    route = compact_context_reader_route(route, bound=True)
    try:
        validate_compact_recovery_budget(reference, limit, route)
        command = context_capture_read_command(reference, "", reference_file=reference,
            reader_argv=route, compact=True, max_page_output_bytes=limit)
        if _failure_output_size(_compact_quota_failure(command)) > limit:
            raise ValueError("Output limit cannot fit a recovery command.")
    except ValueError as exc:
        directory.rmdir()
        raise QuotaCommandValidationError("Output limit cannot fit recovery metadata; no guard was run.") from exc
    return _QuotaFailureReader(reference, command, route)


def _quota_budget_failure_payload(reason: str, limit: int) -> dict[str, object]:
    payload: dict[str, object] = {"ok": False, "error_code": "QUOTA_VALIDATION_FAILED", "reason": reason}
    if _failure_output_size(payload) <= limit:
        return payload
    minimal: dict[str, object] = {"ok": False}
    if _failure_output_size(minimal) <= limit:
        return minimal
    return {}


def run_with_quota_failure_reader(
    args: argparse.Namespace, limit: int, *,
    print_payload: Callable[..., None], run: Callable[[], int],
) -> int:
    """Keep one recovery locator for the guard and any inline selection reentry."""
    try:
        reader = _prepare_quota_failure_reader(limit, cli_bin=getattr(args, "control_cli_bin", None))
    except (OSError, ValueError) as error:
        reason = (str(error) if isinstance(error, QuotaCommandValidationError)
            else "Cannot prepare a private recovery reference; no guard was run.")
        minimum_json_bytes = 2 + len(os.linesep)
        if limit >= minimum_json_bytes:
            print_payload(_quota_budget_failure_payload(reason, limit), "json", str)
        return 1
    args._quota_failure_reader = reader
    try:
        return run()
    finally:
        try:
            reader.reference.parent.rmdir()
        except OSError:
            pass  # Keep published diagnostics available for same-Turn reads.


def _bounded_quota_transport_failure(
    failure: dict[str, object], limit: int, reader: _QuotaFailureReader | None,
    path: Path | None, digest: str | None,
) -> dict[str, object]:
    from ..control_plane.turn_driver.decision_capture import write_context_read_reference, write_decision_capture

    if digest is None and _failure_output_size(failure) <= limit:
        return failure
    receipt = failure.get("heartbeat_receipt")
    command = None
    if reader is not None:
        try:
            if path is None or digest is None:
                # Preserve the committed receipt when decision.json could
                # not be published. Keep these bytes if the reference fails.
                path = reader.reference.with_name("failure.json")
                digest = write_decision_capture(path, failure)
            write_context_read_reference(
                path, digest, reference_file=reader.reference, reader_argv=reader.reader_argv,
            )
        except (OSError, ValueError):
            pass
        else:
            command = reader.command
    locator = None
    if path is not None and digest is not None:
        capture: dict[str, object] = {"path": str(path), "sha256": digest}
        if command is not None:
            capture["command"] = command
        else:
            # The direct reader can need more space than the opening reply.
            # Expose its saved identity without advertising unqualified argv.
            locator = {
                **_compact_quota_failure(),
                "captured_decision": capture,
                "instruction": "Use a larger output channel to read the saved capture by its path and SHA-256. "
                "Do not rerun admission.",
            }
            failure = {**failure, "instruction": locator["instruction"]}
        failure = {**failure, "captured_decision": capture}
    if _failure_output_size(failure) <= limit:
        return failure
    if locator is not None and _failure_output_size(locator) <= limit:
        return locator
    if command is not None or isinstance(receipt, Mapping):
        compact = _compact_quota_failure(command, receipt=receipt if command is None else None)
        guided = {**compact, "instruction": "Read the original Turn receipt before recovering. Do not rerun admission."}
        if _failure_output_size(guided) <= limit:
            return guided
        if _failure_output_size(compact) <= limit:
            return compact
    result = _compact_quota_failure()
    if isinstance(receipt, Mapping):
        result["heartbeat_receipt"] = {key: receipt[key] for key in ("status", "event_id", "turn_instance_id") if key in receipt}
    result["reason"] = "Recovery reference could not be published. Inspect the original receipt. Do not rerun admission."
    if _failure_output_size(result) <= limit:
        return result
    result.pop("reason")
    return result if _failure_output_size(result) <= limit else _compact_quota_failure()


def quota_decision_transport_diagnostic(
    args: argparse.Namespace,
    committed: Mapping[str, object],
    error: Exception,
) -> dict[str, object]:
    """Keep receipt evidence from a failed delivery without projecting work."""
    typed_transport = isinstance(error, QuotaDecisionTransportError)
    reason = (
        " ".join(str(error).split())[:500] if typed_transport
        else "The guard committed, but its result could not be presented."
    )
    failure: dict[str, object] = {
        "ok": False,
        "mode": args.quota_command,
        "goal_id": args.goal_id,
        "decision": "skip",
        "should_run": False,
        "error_code": QuotaDecisionTransportError.error_code,
        "reason": reason,
        "state": "blocked_health",
        "waiting_on": "codex",
        "status": "decision_transport_failed",
        "source": "quota",
        "recommended_action": (
            "Inspect this Turn's receipt before recovering the result. Do not rerun admission."
        ),
    }
    for key in ("heartbeat_receipt", "rollout_event", "host_poll_receipt"):
        if key in committed:
            failure[key] = committed[key]
    if not typed_transport:
        failure["error_class"] = type(error).__name__
        failure.update(verbose_debug_fields(error, verbose=bool(getattr(args, "verbose", False))))
    return failure


def quota_decision_transport_failure_payload(
    args: argparse.Namespace,
    committed: Mapping[str, object],
    error: Exception,
    *,
    capture_directory: Path | None,
    capture_sha256: str | None = None,
) -> dict[str, object]:
    """Report the failure with the digest returned by the capture writer."""
    failure = quota_decision_transport_diagnostic(args, committed, error)
    limit = getattr(args, "max_page_output_bytes", None) if args.format == "json" else None
    reader = getattr(args, "_quota_failure_reader", None)
    if limit is not None:
        return _bounded_quota_transport_failure(
            failure, limit, reader,
            capture_directory / "decision.json" if capture_directory is not None else None,
            capture_sha256,
        )
    if capture_directory is not None and capture_sha256 is not None:
        from ..control_plane.turn_driver.decision_capture import context_capture_read_command

        saved = capture_directory / "decision.json"
        failure["captured_decision"] = {
            "path": str(saved),
            "sha256": capture_sha256,
            "command": context_capture_read_command(saved, capture_sha256, reader_argv=current_loopx_cli_argv()),
        }
    return failure


def quota_validation_failure_payload(
    args: argparse.Namespace,
    exc: QuotaCommandValidationError,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    max_output_bytes: int | None = None,
) -> dict[str, object]:
    command = args.quota_command
    if command not in QUOTA_EVENT_KINDS:
        return {
            "ok": False,
            "mode": command,
            "registry": str(registry_path),
            "runtime_root": runtime_root_arg,
            "error_code": "QUOTA_VALIDATION_FAILED",
            "error": str(exc),
            "reason": str(exc),
            "recommended_action": "fix the command arguments before retrying",
            "summary": {
                "registered_goals": 0,
                "health_blockers": 0,
                "next_automatic_turn": None,
                "states": {},
            },
            "groups": {},
            "health_items": [],
        }
    failure: dict[str, object] = {
        "ok": False,
        "mode": command,
        "goal_id": args.goal_id,
        "decision": "skip",
        "should_run": False,
        "error_code": "QUOTA_VALIDATION_FAILED",
        "reason": str(exc),
        "state": "blocked_validation",
        "waiting_on": "codex",
        "status": "quota_validation_failed",
        "source": "quota",
        "recommended_action": "fix the command arguments before retrying",
    }
    if max_output_bytes is not None and _failure_output_size(failure) > max_output_bytes:
        return _quota_budget_failure_payload(str(exc), max_output_bytes)
    return failure




__all__ = [
    "QUOTA_EVENT_KINDS",
    "quota_decision_transport_failure_payload",
    "quota_failure_payload",
    "quota_validation_failure_payload",
    "should_log_quota",
    "verbose_debug_fields",
]
