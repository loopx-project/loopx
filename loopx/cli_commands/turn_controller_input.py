"""An explicit operator write scoped to one previously observed C1 Worker call."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.goals.activation_service import goal_activation_source_fingerprint
from ..control_plane.runtime.runtime_projection_route import resolve_goal_command_source
from ..control_plane.runtime.status_projection_cache import resolve_status_projection_cache_runtime_root
from ..control_plane.turn_driver.journal_store import turn_journal_path, turn_runtime_artifact_mutation
from ..control_plane.turn_driver.recovery import inspect_loopx_turn_journal
from .turn_inspection import FormatSelector, PrintPayload
from .turn_validation import (
    public_safe_turn_error,
    read_bounded_regular_bytes,
    require_turn_identifier,
    validate_turn_directory_path,
    validate_turn_file_path,
    validate_turn_goal_id,
    validate_turn_runtime_root_arg,
)


def _render(payload: dict[str, Any]) -> str:
    if not payload["ok"]:
        return f"Controller input refused: {payload['error']}"
    return f"Controller input queued for the original Turn ({payload['operation_id']})."


def handle_controller_input(
    args: argparse.Namespace, *, registry_path: Path, runtime_root_arg: str | None,
    output_format: FormatSelector, print_payload: PrintPayload,
) -> int:
    try:
        goal_id = validate_turn_goal_id(args.goal_id)
        agent_id = require_turn_identifier(args.agent_id, flag="--agent-id")
        turn_key = require_turn_identifier(args.turn_key, flag="--turn-key")
        controller_session = require_turn_identifier(
            args.match_codex_controller_session,
            flag="--match-codex-controller-session",
        )
        operation_id = require_turn_identifier(args.operation_id, flag="--operation-id")
        if isinstance(args.worker_sequence, bool) or not isinstance(args.worker_sequence, int) or args.worker_sequence < 1:
            raise ValueError("--worker-sequence must be a positive integer")
        validated_registry = validate_turn_file_path(registry_path, flag="--registry")
        validated_runtime_root_arg = validate_turn_runtime_root_arg(runtime_root_arg)

        data = sys.stdin.buffer.read(4097)
        if not data or len(data) > 4096:
            raise ValueError("Controller input must contain 1 to 4096 UTF-8 bytes")
        text = data.decode("utf-8")
        registry, runtime_override = resolve_goal_command_source(
            validated_registry, validated_runtime_root_arg, goal_id
        )
        registry = validate_turn_file_path(registry, flag="--registry").resolve()
        runtime_root = validate_turn_directory_path(
            resolve_status_projection_cache_runtime_root(
                registry_path=registry, runtime_root_override=runtime_override,
            ),
            flag="--runtime-root",
        )
        subject = {"goal_id": goal_id, "agent_id": agent_id, "turn_key": turn_key}
        source_bytes = read_bounded_regular_bytes(registry, flag="--registry")
        inspection = inspect_loopx_turn_journal(
            runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_key=turn_key,
            controller_attachment=(registry, controller_session),
        )
        activation = inspection.get("controller_goal_activation")
        source_fingerprint = goal_activation_source_fingerprint(
            goal_id=goal_id, source_registry=registry, source_bytes=source_bytes,
        )
        if not isinstance(activation, dict) or activation.get("source_fingerprint") != source_fingerprint:
            raise ValueError("The original Goal activation could not be verified")
        if activation.get("state") == "stopped":
            raise ValueError("The original Goal is stopped")
        path = turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)
        with turn_runtime_artifact_mutation(path):
            result = effect_runtime_result("turn_journal.controller_input", {
                **subject, "runtime_root": str(runtime_root.resolve()),
                "controller_session_id": controller_session,
                "registry_source": {"path": str(registry), "sha256": hashlib.sha256(source_bytes).hexdigest()},
                "controller_execution_lost": inspection.get("controller_execution_lost") is True,
                "worker_sequence": args.worker_sequence, "operation_id": operation_id, "text": text,
            })
    except (OSError, ValueError, RuntimeError) as exc:
        result = {
            "ok": False,
            "error": public_safe_turn_error(
                exc, default_os_message="controller input filesystem operation failed"
            ),
            "error_code": getattr(exc, "diagnostic_code", None) or "controller_input_unavailable",
        }
    print_payload(result, output_format(args), _render)
    return 0 if result.get("ok") else 1
