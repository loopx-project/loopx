"""CLI surface for the managed-step consumer of same-Turn continuation.

Split from ``turn.py`` to respect the CLI command-owner size budget. The
subcommand reads the canonical Turn journal and a fresh control-plane envelope,
then sends both to the typed controller for qualification and continuation.
It prints the existing managed-step answer. It never launches a
host, writes state, or spends quota.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import os
from pathlib import Path
import stat
from typing import cast

from ..control_plane.runtime.runtime_projection_route import resolve_goal_command_source
from ..control_plane.runtime.status_projection_cache import (
    resolve_status_projection_cache_runtime_root,
)
from ..control_plane.turn_driver import (
    load_turn_journal,
    turn_journal_path,
)
from ..control_plane.turn_driver.managed_step import (
    LOOPX_TURN_MANAGED_STEP_SCHEMA_VERSION,
    decide_managed_step,
)
from ..paths import validate_goal_id_path_segment
from .turn_decision import build_fresh_envelope_for_managed_step
from .turn_rendering import render_loopx_turn_managed_step_markdown

MAX_REGISTRY_FILE_BYTES = 16 * 1024 * 1024

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]


def _require_non_blank(flag: str, value: str) -> str:
    if "\0" in value:
        raise ValueError(f"{flag} must not contain NUL bytes")
    if not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value


def _validate_positive_int_opt(flag: str, value: int | None) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or value < 1:
        raise ValueError(f"{flag} must be a positive integer")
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


def _validate_registry_file_if_present(path: Path) -> None:
    try:
        lstat_result = os.lstat(path)
    except FileNotFoundError:
        return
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
        return
    except IsADirectoryError:
        raise ValueError("--registry must be a regular file") from None
    except OSError:
        raise ValueError("--registry cannot be opened") from None
    try:
        file_stat = os.fstat(fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise ValueError("--registry must be a regular file")
        if file_stat.st_size > MAX_REGISTRY_FILE_BYTES:
            raise ValueError(
                f"--registry exceeds maximum size of {MAX_REGISTRY_FILE_BYTES} bytes"
            )
    finally:
        os.close(fd)


def _load_journal(
    runtime_root: Path,
    *,
    goal_id: str,
    turn_key: str,
) -> dict[str, object]:
    """Read the canonical journal, or refuse when it does not exist."""

    path = turn_journal_path(runtime_root, goal_id=goal_id, turn_key=turn_key)
    journal = load_turn_journal(path)
    if journal is None:
        raise ValueError("LoopX Turn journal does not exist")
    return cast(dict[str, object], journal)


def handle_turn_managed_step(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    """Handle ``loopx turn managed-step`` and return its exit code."""

    if args.turn_command != "managed-step":
        return None
    try:
        goal_id = validate_goal_id_path_segment(
            _require_non_blank("--goal-id", str(args.goal_id))
        )
        agent_id = _require_non_blank("--agent-id", str(args.agent_id))
        turn_key = _require_non_blank("--turn-key", str(args.turn_key))
        observed_attempt = _validate_positive_int_opt(
            "--observed-attempt", getattr(args, "observed_attempt", None)
        )
        observed_max_attempts = _validate_positive_int_opt(
            "--observed-max-attempts", getattr(args, "observed_max_attempts", None)
        )
        validated_runtime_override: str | None = None
        if runtime_root_arg is not None:
            expanded_override = _expand_user_path(
                runtime_root_arg, field="--runtime-root"
            )
            _validate_directory_target(expanded_override, field="--runtime-root")
            validated_runtime_override = str(expanded_override)
        expanded_registry = _expand_user_path(registry_path, field="--registry")
        _validate_registry_file_if_present(expanded_registry)
        resolved_registry_path, resolved_runtime_override = resolve_goal_command_source(
            expanded_registry, validated_runtime_override, goal_id,
        )
        runtime_root = resolve_status_projection_cache_runtime_root(
            registry_path=resolved_registry_path,
            runtime_root_override=resolved_runtime_override,
        )
        _validate_directory_target(runtime_root, field="--runtime-root")
        journal = _load_journal(
            runtime_root,
            goal_id=goal_id,
            turn_key=turn_key,
        )
        fresh_decision = build_fresh_envelope_for_managed_step(
            args,
            registry_path=resolved_registry_path,
            runtime_root=runtime_root,
            runtime_root_arg=resolved_runtime_override,
        )
        payload: dict[str, object] = {
            "ok": True,
            **decide_managed_step(
                journal,
                fresh_decision,
                goal_id=goal_id,
                agent_id=agent_id,
                turn_key=turn_key,
                observed_attempt=observed_attempt,
                observed_max_attempts=observed_max_attempts,
            ),
        }
    except OSError as exc:
        payload = {
            "ok": False,
            "schema_version": LOOPX_TURN_MANAGED_STEP_SCHEMA_VERSION,
            "error": f"filesystem error: {exc.strerror or type(exc).__name__}",
        }
    except RuntimeError:
        payload = {
            "ok": False,
            "schema_version": LOOPX_TURN_MANAGED_STEP_SCHEMA_VERSION,
            "error": "runtime path resolution failed",
        }
    except Exception as exc:  # noqa: BLE001 - typed CLI failure boundary
        payload = {
            "ok": False,
            "schema_version": LOOPX_TURN_MANAGED_STEP_SCHEMA_VERSION,
            "error": str(exc),
        }
    print_payload(
        payload,
        output_format(args),
        render_loopx_turn_managed_step_markdown,
    )
    return 0 if payload.get("ok") else 1
