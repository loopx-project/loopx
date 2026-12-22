"""An explicit operator write scoped to one previously observed C1 Worker call."""
from __future__ import annotations

import argparse
import hashlib
import importlib
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .turn_inspection import FormatSelector, PrintPayload

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "effect_runtime_result": ("..control_plane.effect_runtime", "effect_runtime_result"),
    "goal_activation_source_fingerprint": ("..control_plane.goals.activation_service", "goal_activation_source_fingerprint"),
    "resolve_goal_command_source": ("..control_plane.runtime.runtime_projection_route", "resolve_goal_command_source"),
    "resolve_status_projection_cache_runtime_root": (
        "..control_plane.runtime.status_projection_cache",
        "resolve_status_projection_cache_runtime_root",
    ),
    "turn_journal_path": ("..control_plane.turn_driver.journal_store", "turn_journal_path"),
    "turn_runtime_artifact_mutation": ("..control_plane.turn_driver.journal_store", "turn_runtime_artifact_mutation"),
    "inspect_loopx_turn_journal": ("..control_plane.turn_driver.recovery", "inspect_loopx_turn_journal"),
    "FormatSelector": (".turn_inspection", "FormatSelector"),
    "PrintPayload": (".turn_inspection", "PrintPayload"),
}


def _resolve(name: str) -> object:
    module_globals = globals()
    if name in module_globals:
        return module_globals[name]
    spec = _LAZY_IMPORTS.get(name)
    if spec is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = spec
    return getattr(importlib.import_module(module_name, __package__), attr_name)


def __getattr__(name: str) -> object:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def _render(payload: dict[str, object]) -> str:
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
        registry, runtime_override = _resolve("resolve_goal_command_source")(
            registry_path, runtime_root_arg, args.goal_id,
        )
        registry = registry.expanduser().resolve()
        runtime_root = _resolve("resolve_status_projection_cache_runtime_root")(
            registry_path=registry, runtime_root_override=runtime_override,
        )
        subject = {"goal_id": args.goal_id, "agent_id": args.agent_id, "turn_key": args.turn_key}
        source_bytes = registry.read_bytes()
        inspection = _resolve("inspect_loopx_turn_journal")(
            runtime_root, **subject,
            controller_attachment=(registry, args.match_codex_controller_session),
        )
        activation = inspection.get("controller_goal_activation")
        source_fingerprint = _resolve("goal_activation_source_fingerprint")(
            goal_id=args.goal_id, source_registry=registry, source_bytes=source_bytes,
        )
        if not isinstance(activation, dict) or activation.get("source_fingerprint") != source_fingerprint:
            raise ValueError("The original Goal activation could not be verified")
        if activation.get("state") == "stopped":
            raise ValueError("The original Goal is stopped")
        path = _resolve("turn_journal_path")(runtime_root, goal_id=args.goal_id, turn_key=args.turn_key)
        with _resolve("turn_runtime_artifact_mutation")(path):
            result = _resolve("effect_runtime_result")("turn_journal.controller_input", {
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
