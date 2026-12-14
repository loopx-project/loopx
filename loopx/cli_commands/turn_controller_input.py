"""An explicit operator write scoped to one previously observed C1 Worker call."""
from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import stat
import sys
from typing import Any

from ..control_plane.effect_runtime import effect_runtime_result
from ..control_plane.goals.activation_service import goal_activation_source_fingerprint
from ..control_plane.runtime.runtime_projection_route import resolve_goal_command_source
from ..control_plane.runtime.status_projection_cache import resolve_status_projection_cache_runtime_root
from ..control_plane.turn_driver.journal_store import turn_journal_path, turn_runtime_artifact_mutation
from ..control_plane.turn_driver.recovery import inspect_loopx_turn_journal
from ..paths import validate_goal_id_path_segment
from .turn_inspection import FormatSelector, PrintPayload

MAX_REGISTRY_FILE_BYTES = 16 * 1024 * 1024


def _require_non_blank(flag: str, value: str) -> str:
    if "\0" in value:
        raise ValueError(f"{flag} must not contain NUL bytes")
    if not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value


def _expand_user_path(raw: str | Path, *, field: str) -> Path:
    text = os.fspath(raw) if isinstance(raw, Path) else str(raw)
    if "\0" in text:
        raise ValueError(f"{field} must not contain NUL bytes")
    if not text.strip():
        raise ValueError(f"{field} must not be empty")
    try:
        return Path(text).expanduser()
    except (OSError, RuntimeError, ValueError):
        raise ValueError(f"{field} could not resolve user home directory") from None


def _validate_directory_target(path: Path, *, field: str) -> None:
    try:
        lstat_result = os.lstat(path)
    except FileNotFoundError:
        return
    except NotADirectoryError:
        raise ValueError(f"{field} has a non-directory parent path") from None
    except OSError:
        raise ValueError(f"{field} cannot be accessed") from None
    if stat.S_ISLNK(lstat_result.st_mode):
        try:
            target_stat = os.stat(path)
        except FileNotFoundError:
            raise ValueError(f"{field} is a dangling symlink") from None
        except OSError:
            raise ValueError(f"{field} cannot be accessed") from None
    else:
        target_stat = lstat_result
    if not stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{field} must be a directory")


def _read_bounded_registry_bytes(path: Path) -> bytes:
    try:
        lstat_result = os.lstat(path)
    except FileNotFoundError:
        raise ValueError("--registry file does not exist") from None
    except NotADirectoryError:
        raise ValueError("--registry has a non-directory parent path") from None
    except OSError:
        raise ValueError("--registry cannot be accessed") from None
    if stat.S_ISLNK(lstat_result.st_mode):
        try:
            os.stat(path)
        except FileNotFoundError:
            raise ValueError("--registry is a dangling symlink") from None
        except OSError:
            raise ValueError("--registry cannot be accessed") from None
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise ValueError("--registry file does not exist") from None
    except IsADirectoryError:
        raise ValueError("--registry must be a regular file") from None
    except OSError:
        raise ValueError("--registry cannot be opened") from None
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("--registry must be a regular file")
        chunks: list[bytes] = []
        total = 0
        while total <= MAX_REGISTRY_FILE_BYTES:
            chunk = os.read(fd, min(65536, MAX_REGISTRY_FILE_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        if total > MAX_REGISTRY_FILE_BYTES:
            raise ValueError(
                f"--registry exceeds maximum size of {MAX_REGISTRY_FILE_BYTES} bytes"
            )
        return b"".join(chunks)
    finally:
        os.close(fd)


def _render(payload: dict[str, Any]) -> str:
    if not payload["ok"]:
        return f"Controller input refused: {payload['error']}"
    return f"Controller input queued for the original Turn ({payload['operation_id']})."


def handle_controller_input(
    args: argparse.Namespace, *, registry_path: Path, runtime_root_arg: str | None,
    output_format: FormatSelector, print_payload: PrintPayload,
) -> int:
    try:
        goal_id = validate_goal_id_path_segment(
            _require_non_blank("--goal-id", str(args.goal_id))
        )
        agent_id = _require_non_blank("--agent-id", str(args.agent_id))
        turn_key = _require_non_blank("--turn-key", str(args.turn_key))
        controller_session = _require_non_blank(
            "--match-codex-controller-session",
            str(args.match_codex_controller_session),
        )
        operation_id = _require_non_blank("--operation-id", str(args.operation_id))
        if isinstance(args.worker_sequence, bool) or int(args.worker_sequence) < 1:
            raise ValueError("--worker-sequence must be a positive integer")
        worker_sequence = int(args.worker_sequence)
        validated_runtime_override: str | None = None
        if runtime_root_arg is not None:
            expanded_override = _expand_user_path(
                runtime_root_arg, field="--runtime-root"
            )
            _validate_directory_target(expanded_override, field="--runtime-root")
            validated_runtime_override = str(expanded_override)
        expanded_registry = _expand_user_path(registry_path, field="--registry")
        _read_bounded_registry_bytes(expanded_registry)
        data = sys.stdin.buffer.read(4097)
        if not data or len(data) > 4096:
            raise ValueError("Controller input must contain 1 to 4096 UTF-8 bytes")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("Controller input must be valid UTF-8") from None
        if not text.strip():
            raise ValueError("Controller input must not be empty")
        registry, runtime_override = resolve_goal_command_source(
            expanded_registry, validated_runtime_override, goal_id
        )
        registry = _expand_user_path(registry, field="--registry").resolve()
        runtime_root = resolve_status_projection_cache_runtime_root(
            registry_path=registry, runtime_root_override=runtime_override,
        )
        _validate_directory_target(runtime_root, field="--runtime-root")
        subject = {"goal_id": goal_id, "agent_id": agent_id, "turn_key": turn_key}
        source_bytes = _read_bounded_registry_bytes(registry)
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
                "worker_sequence": worker_sequence, "operation_id": operation_id, "text": text,
            })
    except OSError as exc:
        result = {
            "ok": False,
            "error": f"filesystem error: {exc.strerror or type(exc).__name__}",
            "error_code": getattr(exc, "diagnostic_code", None) or "controller_input_unavailable",
        }
    except RuntimeError as exc:
        result = {
            "ok": False,
            "error": "runtime path resolution failed",
            "error_code": getattr(exc, "diagnostic_code", None) or "controller_input_unavailable",
        }
    except ValueError as exc:
        result = {
            "ok": False, "error": str(exc),
            "error_code": getattr(exc, "diagnostic_code", None) or "controller_input_unavailable",
        }
    print_payload(result, output_format(args), _render)
    return 0 if result.get("ok") else 1
