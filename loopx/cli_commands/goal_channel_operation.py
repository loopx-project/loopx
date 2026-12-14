"""Registration and dispatch for Goal Channel operation commands."""

from __future__ import annotations

import argparse
import json
import os
import stat
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, ClassVar, Self

from ..chat_action_store import ActionConflictError, ChatActionStore
from ..chat_actions import ChatActionService
from ..control_plane.collaboration.operation_delivery_journal import (
    OperationDeliveryJournal, OperationDeliveryJournalRouteConflict, OperationDeliveryJournalUnavailable,
)
from ..control_plane.effect_runtime import (
    EffectRuntimeConflict,
    EffectRuntimeRejected,
    effect_runtime_result,
)
from ..extensions.lark.goal_channel import (
    default_goal_channel_target_path,
    deliver_goal_channel_operation_card,
    goal_channel_target_for_name,
    read_goal_channel_binding,
    read_goal_channel_targets,
)
from ..extensions.lark.goal_channel_contracts import binding_for_goal, operation_packet
from ..extensions.lark.goal_channel_message_delivery import (
    GoalChannelDeliveryStageError,
)
from ..extensions.lark.goal_channel_operation import (
    OperationExecutorDriftError,
    confirmed_operation_executor,
)

_MAX_OPERATION_JSON_BYTES = 16 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True, slots=True)
class GoalChannelOperationContext:
    invoked_runtime_root: Path
    source_registry_path: Path
    source_runtime_root: Path
    binding_path: Path


class _GoalChannelOperationCommand(str, Enum):
    PREPARE = "prepare-operation"
    DELIVER = "deliver-operation"
    INSPECT = "inspect-operation"
    CONSUME = "consume-operation"
    REPORT = "report-operation"

    @classmethod
    def parse(cls, value: object) -> Self | None:
        try:
            return cls(str(value))
        except ValueError:
            return None


@dataclass(frozen=True, slots=True)
class _PrepareOperation:
    goal_id: str
    agent_id: str
    summary: str
    idempotency_key: str
    request_path: Path
    execute: bool
    target_path_override: Path | None
    command: ClassVar[_GoalChannelOperationCommand] = (
        _GoalChannelOperationCommand.PREPARE
    )


@dataclass(frozen=True, slots=True)
class _DeliverOperation:
    goal_id: str
    proposal_id: str
    execute: bool
    target_path_override: Path | None
    command: ClassVar[_GoalChannelOperationCommand] = (
        _GoalChannelOperationCommand.DELIVER
    )


@dataclass(frozen=True, slots=True)
class _AgentOperation:
    command: _GoalChannelOperationCommand
    goal_id: str
    agent_id: str
    proposal_id: str
    host_surface: str
    thread_id: str
    execute: bool
    consumption_id: str | None = None
    outcome_path: Path | None = None
    target_path_override: Path | None = None


_OperationRequest = _PrepareOperation | _DeliverOperation | _AgentOperation


def register_goal_channel_operation_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
    add_common_args: Callable[[argparse.ArgumentParser], None],
) -> None:
    prepare = subparsers.add_parser(
        "prepare-operation",
        help=(
            "Validate and persist one canonical typed-operation proposal. "
            "Dry-run unless --execute."
        ),
    )
    add_subcommand_format(prepare)
    add_common_args(prepare)
    prepare.add_argument("--agent-id", required=True)
    prepare.add_argument("--summary", required=True)
    prepare.add_argument("--idempotency-key", required=True)
    prepare.add_argument("--request-json", required=True)
    prepare.add_argument("--execute", action="store_true")

    deliver = subparsers.add_parser(
        "deliver-operation",
        help=(
            "Deliver one canonical typed-operation confirmation card through "
            "the bound project Bot. Dry-run unless --execute."
        ),
    )
    add_subcommand_format(deliver)
    add_common_args(deliver)
    deliver.add_argument("--proposal-id", required=True)
    deliver.add_argument("--execute", action="store_true")

    for name, help_text in (
        (
            "inspect-operation",
            "Read the original confirmed operation; never grants execution.",
        ),
        (
            "consume-operation",
            "Atomically consume the original Agent's authorization once. Requires --execute.",
        ),
        (
            "report-operation",
            "Record original external outcome evidence. Does not execute the operation.",
        ),
    ):
        parser = subparsers.add_parser(name, help=help_text)
        add_subcommand_format(parser)
        add_common_args(parser)
        parser.add_argument("--agent-id", required=True)
        parser.add_argument("--proposal-id", required=True)
        parser.add_argument("--host-surface", required=True)
        parser.add_argument("--thread-id", required=True)
        if name != "inspect-operation":
            parser.add_argument("--execute", action="store_true")
        if name == "consume-operation":
            parser.add_argument("--consumption-id", required=True)
        if name == "report-operation":
            parser.add_argument("--outcome-json", required=True)


def _validate_required_text(
    value: object,
    flag_name: str,
    *,
    allow_newlines: bool = False,
) -> str:
    text = "" if value is None else str(value)
    if not text.strip() or "\x00" in text:
        raise ValueError(f"{flag_name} must be non-empty")
    for character in text:
        code = ord(character)
        if allow_newlines and character in "\r\n\t":
            continue
        if code < 32 or code == 127:
            raise ValueError(f"{flag_name} contains invalid control characters")
    return text


def _expand_cli_file_path(value: object, flag_name: str) -> Path:
    raw = "" if value is None else os.fspath(value) if isinstance(value, os.PathLike) else str(value)
    if not raw.strip() or "\x00" in raw:
        raise ValueError(f"{flag_name} must be a non-empty file path")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag_name} home directory could not be resolved") from exc


def _validate_optional_existing_regular_file(path: Path, flag_name: str) -> Path:
    expanded = _expand_cli_file_path(path, flag_name)
    try:
        info = os.lstat(expanded)
    except FileNotFoundError:
        return expanded
    except OSError as exc:
        raise ValueError(f"{flag_name} path is invalid") from exc
    if stat.S_ISLNK(info.st_mode):
        try:
            info = os.stat(expanded)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag_name} symlink target is missing") from exc
        except OSError as exc:
            raise ValueError(f"{flag_name} path is invalid") from exc
    if stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{flag_name} must be a regular file, not a directory")
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{flag_name} must be a regular file")
    return expanded


def _read_bounded_regular_json_object(
    path: Path,
    *,
    flag_name: str,
    max_bytes: int | None = None,
) -> dict[str, Any]:
    limit = _MAX_OPERATION_JSON_BYTES if max_bytes is None else max_bytes
    expanded = _expand_cli_file_path(path, flag_name)
    try:
        lstat_info = os.lstat(expanded)
    except FileNotFoundError as exc:
        raise ValueError(f"{flag_name} file does not exist") from exc
    except OSError as exc:
        raise ValueError(f"{flag_name} path is invalid") from exc
    if stat.S_ISLNK(lstat_info.st_mode):
        try:
            target_info = os.stat(expanded)
        except FileNotFoundError as exc:
            raise ValueError(f"{flag_name} symlink target is missing") from exc
        except OSError as exc:
            raise ValueError(f"{flag_name} path is invalid") from exc
        if stat.S_ISDIR(target_info.st_mode):
            raise ValueError(f"{flag_name} must be a regular file, not a directory")
        if not stat.S_ISREG(target_info.st_mode):
            raise ValueError(f"{flag_name} must be a regular file")
    elif stat.S_ISDIR(lstat_info.st_mode):
        raise ValueError(f"{flag_name} must be a regular file, not a directory")
    elif not stat.S_ISREG(lstat_info.st_mode):
        raise ValueError(f"{flag_name} must be a regular file")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NONBLOCK", 0)
        | getattr(os, "O_BINARY", 0)
    )
    try:
        fd = os.open(expanded, flags)
    except FileNotFoundError as exc:
        raise ValueError(f"{flag_name} file does not exist") from exc
    except IsADirectoryError as exc:
        raise ValueError(f"{flag_name} must be a regular file, not a directory") from exc
    except OSError as exc:
        raise ValueError(f"{flag_name} file could not be read") from exc
    chunks: list[bytes] = []
    total = 0
    try:
        info = os.fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            raise ValueError(f"{flag_name} must be a regular file, not a directory")
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{flag_name} must be a regular file")
        if info.st_size > limit:
            raise ValueError(f"{flag_name} exceeds maximum allowed size")
        while True:
            chunk = os.read(fd, _READ_CHUNK_BYTES)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise ValueError(f"{flag_name} exceeds maximum allowed size")
            chunks.append(chunk)
    except OSError as exc:
        raise ValueError(f"{flag_name} file could not be read") from exc
    finally:
        os.close(fd)
    try:
        text = b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{flag_name} must be valid UTF-8") from exc
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{flag_name} must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("operation request JSON must be an object")
    return parsed


def _parse_operation_request(args: argparse.Namespace) -> _OperationRequest | None:
    command = _GoalChannelOperationCommand.parse(
        getattr(args, "goal_channel_command", None)
    )
    if command is None:
        return None
    target_path_arg = getattr(args, "target_path", None)
    target_path_override = (
        _expand_cli_file_path(target_path_arg, "--target-path")
        if target_path_arg is not None
        else None
    )
    goal_id = _validate_required_text(getattr(args, "goal_id", None), "--goal-id")
    if command in {
        _GoalChannelOperationCommand.INSPECT,
        _GoalChannelOperationCommand.CONSUME,
        _GoalChannelOperationCommand.REPORT,
    }:
        outcome_raw = getattr(args, "outcome_json", None)
        outcome_path = (
            _expand_cli_file_path(outcome_raw, "--outcome-json")
            if command is _GoalChannelOperationCommand.REPORT or outcome_raw is not None
            else None
        )
        consumption_raw = getattr(args, "consumption_id", None)
        consumption_id = (
            _validate_required_text(consumption_raw, "--consumption-id")
            if command is _GoalChannelOperationCommand.CONSUME or consumption_raw is not None
            else None
        )
        return _AgentOperation(
            command=command,
            goal_id=goal_id,
            agent_id=_validate_required_text(getattr(args, "agent_id", None), "--agent-id"),
            proposal_id=_validate_required_text(getattr(args, "proposal_id", None), "--proposal-id"),
            host_surface=_validate_required_text(getattr(args, "host_surface", None), "--host-surface"),
            thread_id=_validate_required_text(getattr(args, "thread_id", None), "--thread-id"),
            execute=bool(getattr(args, "execute", False)),
            consumption_id=consumption_id,
            outcome_path=outcome_path,
            target_path_override=target_path_override,
        )
    if command is _GoalChannelOperationCommand.PREPARE:
        return _PrepareOperation(
            goal_id=goal_id,
            agent_id=_validate_required_text(getattr(args, "agent_id", None), "--agent-id"),
            summary=_validate_required_text(
                getattr(args, "summary", None),
                "--summary",
                allow_newlines=True,
            ),
            idempotency_key=_validate_required_text(
                getattr(args, "idempotency_key", None), "--idempotency-key"
            ),
            request_path=_expand_cli_file_path(
                getattr(args, "request_json", None), "--request-json"
            ),
            execute=bool(getattr(args, "execute", False)),
            target_path_override=target_path_override,
        )
    return _DeliverOperation(
        goal_id=goal_id,
        proposal_id=_validate_required_text(getattr(args, "proposal_id", None), "--proposal-id"),
        execute=bool(getattr(args, "execute", False)),
        target_path_override=target_path_override,
    )


def _operation_target_path(
    request: _OperationRequest,
    context: GoalChannelOperationContext,
) -> Path:
    if request.target_path_override is not None:
        return request.target_path_override
    runtime_root = (
        context.invoked_runtime_root
        if request.command is _GoalChannelOperationCommand.PREPARE
        else context.source_runtime_root
    )
    return default_goal_channel_target_path(runtime_root)


def _operation_error_packet_for_command(
    *,
    command: _GoalChannelOperationCommand,
    goal_id: str | None,
    execute: bool,
    blocker: str,
    summary: str,
    external_write_performed: bool = False,
    failure_stage: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    packet = operation_packet(
        ok=False,
        goal_id=goal_id,
        operation=command.value.replace("-", "_"),
        execute=execute,
        status="blocked",
        blocker=blocker,
        public_summary=summary,
        external_write_performed=external_write_performed,
        details=details,
    )
    if failure_stage:
        packet["failure_stage"] = failure_stage
    return packet


def _operation_error_packet(
    *,
    request: _OperationRequest,
    blocker: str,
    summary: str,
    external_write_performed: bool = False,
    failure_stage: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return _operation_error_packet_for_command(
        command=request.command,
        goal_id=request.goal_id,
        execute=request.execute,
        blocker=blocker,
        summary=summary,
        external_write_performed=external_write_performed,
        failure_stage=failure_stage,
        details=details,
    )


def _safe_validation_reason(exc: BaseException) -> str:
    """Return the operator-actionable validation reason without private paths.

    The typed-operation normalizer and proposal helpers raise code-authored
    ValueErrors ("operation payload_digest does not match payload", "operation
    executor binding is invalid", ...). Collapsing every one of them into
    "the Goal Channel configuration is invalid" hides the real cause from the
    operator and from the agent. Keep the message when it is clearly a
    code-authored phrase, and fall back to the exception class otherwise.
    """

    text = str(exc).strip()
    if (
        not text
        or len(text) > 240
        or "/" in text
        or "\\" in text
        or "~" in text
        or any(ord(character) < 32 for character in text)
    ):
        return type(exc).__name__
    return text


def run_goal_channel_operation(
    args: argparse.Namespace,
    *,
    context: GoalChannelOperationContext,
) -> dict[str, Any] | None:
    command = _GoalChannelOperationCommand.parse(
        getattr(args, "goal_channel_command", None)
    )
    if command is None:
        return None
    raw_goal_id = getattr(args, "goal_id", None)
    fallback_goal_id = (
        str(raw_goal_id)
        if isinstance(raw_goal_id, str)
        and raw_goal_id.strip()
        and "\x00" not in raw_goal_id
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_goal_id)
        else None
    )
    fallback_execute = bool(getattr(args, "execute", False))
    try:
        request = _parse_operation_request(args)
    except ValueError as exc:
        return _operation_error_packet_for_command(
            command=command,
            goal_id=fallback_goal_id,
            execute=fallback_execute,
            blocker="invalid_configuration",
            summary="the Goal Channel configuration is invalid",
            details={"validation_reason": _safe_validation_reason(exc)},
        )
    if request is None:
        return None
    try:
        if isinstance(request, _AgentOperation):
            # No independent host identity producer is connected here. Ask the
            # TS owner for the explicit gate before reading private parameters,
            # outcome files or canonical operation state. Never promote an
            # environment id, --thread-id or a local "verified" flag to identity.
            try:
                effect_runtime_result(
                    "operation.agent_handoff.actor",
                    {
                        "requested": {
                            "goal_id": request.goal_id,
                            "agent_id": request.agent_id,
                            "host_surface": request.host_surface,
                            "thread_id": request.thread_id,
                        },
                    },
                )
            except (EffectRuntimeConflict, EffectRuntimeRejected) as exc:
                return _operation_error_packet(
                    request=request,
                    blocker=exc.diagnostic_code,
                    summary=str(exc),
                    details={"execution_allowed": False},
                )
            # An unexpected success from a mismatched/older runtime still may
            # not bypass this adapter's missing authenticated transport.
            raise ActionConflictError("no authenticated host transport is connected")
        target_path = _validate_optional_existing_regular_file(
            _operation_target_path(request, context),
            "--target-path",
        )
        binding_path = _validate_optional_existing_regular_file(
            context.binding_path,
            "--binding-path",
        )
        binding = (
            binding_for_goal(
                read_goal_channel_binding(binding_path),
                request.goal_id,
            )
            or {}
        )
        target_name = str(binding.get("target_ref") or "")
        provider_target = (
            goal_channel_target_for_name(
                read_goal_channel_targets(target_path),
                target_name,
            )
            if target_name
            else None
        )
        if target_name and provider_target is None:
            return _operation_error_packet(
                request=request,
                blocker="provider_target_missing",
                summary="configure the named shared provider target first",
            )
        if isinstance(request, _PrepareOperation):
            return _prepare_goal_channel_operation(
                registry_path=context.source_registry_path,
                runtime_root=context.source_runtime_root,
                goal_id=request.goal_id,
                agent_id=request.agent_id,
                summary=request.summary,
                idempotency_key=request.idempotency_key,
                request_path=request.request_path,
                execute=request.execute,
            )
        return deliver_goal_channel_operation_card(
            proposal_id=request.proposal_id,
            action_store_root=context.source_runtime_root / "chat" / "actions",
            runtime_root=context.source_runtime_root,
            binding_path=binding_path,
            target_path=target_path,
            expected_goal_id=request.goal_id,
            execute=request.execute,
        )
    except OperationExecutorDriftError as exc:
        return _operation_error_packet(
            request=request,
            blocker=exc.blocker,
            summary=str(exc),
            external_write_performed=exc.external_write_performed,
            failure_stage=exc.failure_stage,
            details=exc.details,
        )
    except GoalChannelDeliveryStageError as exc:
        outcome = exc.external_write_performed
        return _operation_error_packet(
            request=request,
            blocker=exc.blocker,
            summary=str(exc),
            # Unknown provider outcomes cannot be projected as clean no-writes.
            external_write_performed=True if outcome is None else outcome,
            failure_stage=exc.failure_stage,
            details=(
                {"external_write_outcome": "unknown"} if outcome is None else None
            ),
        )
    except ActionConflictError as exc:
        return _operation_error_packet(
            request=request,
            blocker="operation_handoff_conflict",
            summary=str(exc),
        )
    except OperationDeliveryJournalRouteConflict as exc:
        return _operation_error_packet(request=request, blocker=exc.blocker, summary=str(exc))
    except OperationDeliveryJournalUnavailable as exc:
        return _operation_error_packet(request=request, blocker="invalid_configuration", summary=str(exc))
    except ValueError as exc:
        # Keep the compatibility blocker, but never discard the real reason the
        # typed-operation owner rejected this request.
        return _operation_error_packet(
            request=request,
            blocker="invalid_configuration",
            summary="the Goal Channel configuration is invalid",
            details={"validation_reason": _safe_validation_reason(exc)},
        )
    except Exception:
        return _operation_error_packet(
            request=request,
            blocker="provider_api_failed",
            summary=(
                "the Goal Channel operation failed before a verified provider receipt"
            ),
        )


def _prepare_goal_channel_operation(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    summary: str,
    idempotency_key: str,
    request_path: Path,
    execute: bool,
    executor_binding_resolver: Callable[[Mapping[str, Any], Path], Mapping[str, Any]]
    | None = None,
) -> dict[str, Any]:
    request = _read_bounded_regular_json_object(
        request_path,
        flag_name="--request-json",
    )
    parameters = {**request, "goal_id": goal_id, "agent_id": agent_id}
    if isinstance(parameters.get("executor"), Mapping):
        # Reject executor drift before a durable proposal or idempotency row exists.
        confirmed_operation_executor(
            parameters, runtime_root, executor_binding_resolver
        )

    def preview(store: ChatActionStore) -> dict[str, Any]:
        return ChatActionService(
            store=store,
            registry_path=registry_path,
        ).preview(
            {
                "action_kind": "operation.execute",
                "summary": summary,
                "idempotency_key": idempotency_key,
                "context": {"kind": "goal", "goal_id": goal_id},
                "normalized_parameters": parameters,
            }
        )

    if execute:
        store = ChatActionStore.for_runtime(runtime_root)
        proposal = preview(store)
        readback = store.load(str(proposal["proposal_id"]))
        readback_verified = bool(
            readback is not None
            and readback.get("request_digest") == proposal.get("request_digest")
            and readback.get("operation") == proposal.get("operation")
        )
        if not readback_verified:
            raise ValueError("operation proposal durable readback did not match")
    else:
        OperationDeliveryJournal(runtime_root).preflight()
        with tempfile.TemporaryDirectory(prefix="loopx-operation-preview-") as root:
            proposal = preview(ChatActionStore(Path(root) / "actions"))
        readback_verified = False
    operation = proposal.get("operation")
    if not isinstance(operation, Mapping):
        raise ValueError("operation preview did not produce a canonical envelope")
    return operation_packet(
        ok=True,
        goal_id=goal_id,
        operation="prepare_operation",
        execute=execute,
        status="awaiting_confirmation" if execute else "preview_ready",
        public_summary=(
            "persisted one canonical operation awaiting card delivery"
            if execute
            else "validated one canonical operation proposal without persistence"
        ),
        external_write_performed=False,
        readback_verified=readback_verified,
        idempotency_key=idempotency_key,
        receipt_id=str(proposal["proposal_id"]) if execute else None,
        details={
            "operation_id": str(proposal["proposal_id"]) if execute else None,
            "lifecycle_state": operation["lifecycle_state"],
            "confirmation_digest": operation["confirmation_digest"],
            "payload_digest": operation["payload_digest"],
            "projection_digest": operation["projection_digest"],
            "durable_proposal_written": execute,
        },
    )
