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


def _render(payload: dict[str, Any]) -> str:
    if not payload["ok"]:
        return f"Controller input refused: {payload['error']}"
    return f"Controller input queued for the original Turn ({payload['operation_id']})."


def handle_controller_input(
    args: argparse.Namespace, *, registry_path: Path, runtime_root_arg: str | None,
    output_format: FormatSelector, print_payload: PrintPayload,
) -> int:
    try:
        data = sys.stdin.buffer.read(4097)
        if not data or len(data) > 4096:
            raise ValueError("Controller input must contain 1 to 4096 UTF-8 bytes")
        text = data.decode("utf-8")
        registry, runtime_override = resolve_goal_command_source(registry_path, runtime_root_arg, args.goal_id)
        registry = registry.expanduser().resolve()
        runtime_root = resolve_status_projection_cache_runtime_root(
            registry_path=registry, runtime_root_override=runtime_override,
        )
        subject = {"goal_id": args.goal_id, "agent_id": args.agent_id, "turn_key": args.turn_key}
        source_bytes = registry.read_bytes()
        inspection = inspect_loopx_turn_journal(
            runtime_root, **subject,
            controller_attachment=(registry, args.match_codex_controller_session),
        )
        activation = inspection.get("controller_goal_activation")
        source_fingerprint = goal_activation_source_fingerprint(
            goal_id=args.goal_id, source_registry=registry, source_bytes=source_bytes,
        )
        if not isinstance(activation, dict) or activation.get("source_fingerprint") != source_fingerprint:
            raise ValueError("The original Goal activation could not be verified")
        if activation.get("state") == "stopped":
            raise ValueError("The original Goal is stopped")
        path = turn_journal_path(runtime_root, goal_id=args.goal_id, turn_key=args.turn_key)
        with turn_runtime_artifact_mutation(path):
            result = effect_runtime_result("turn_journal.controller_input", {
                **subject, "runtime_root": str(runtime_root.resolve()),
                "controller_session_id": args.match_codex_controller_session,
                "registry_source": {"path": str(registry), "sha256": hashlib.sha256(source_bytes).hexdigest()},
                "controller_execution_lost": inspection.get("controller_execution_lost") is True,
                "worker_sequence": args.worker_sequence, "operation_id": args.operation_id, "text": text,
            })
    except (OSError, ValueError, RuntimeError) as exc:
        result = {
            "ok": False, "error": str(exc),
            "error_code": getattr(exc, "diagnostic_code", None) or "controller_input_unavailable",
        }
    print_payload(result, output_format(args), _render)
    return 0 if result.get("ok") else 1
