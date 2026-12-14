"""Filesystem/CLI transport only; no profiler execution or Python diagnosis rules."""
from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, Callable

MAX_INPUT_BYTES = 16 * 1024 * 1024
AddFormat = Callable[[argparse.ArgumentParser], None]
OutputFormat = Callable[..., str]
PrintPayload = Callable[[dict[str, Any], str, Callable[[dict[str, Any]], str]], None]


def _expand_cli_path(raw: str, *, flag: str, preserve_relative: bool = False) -> tuple[str, Path]:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
        raise ValueError(f"{flag} must be a non-empty path without NUL")
    if raw.startswith("~"):
        try:
            expanded = Path(raw).expanduser()
        except RuntimeError as exc:
            raise ValueError(f"invalid {flag}: could not expand user home directory") from exc
        return str(expanded), expanded
    path = Path(raw)
    return (raw if preserve_relative else str(path)), path


def _check_ancestors(target: Path, *, flag: str) -> None:
    for parent in target.parents:
        try:
            parent_lstat = parent.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            raise ValueError(f"{flag} parent path is not accessible: {exc.strerror or 'invalid path'}") from exc
        if stat.S_ISLNK(parent_lstat.st_mode):
            try:
                parent_stat = parent.stat()
            except FileNotFoundError as exc:
                raise ValueError(f"{flag} has a broken symlink parent") from exc
            except NotADirectoryError as exc:
                raise ValueError(f"{flag} has a non-directory parent") from exc
            except OSError as exc:
                raise ValueError(f"{flag} parent path could not be resolved: {exc.strerror or 'invalid path'}") from exc
            if not stat.S_ISDIR(parent_stat.st_mode):
                raise ValueError(f"{flag} has a non-directory parent")
        elif not stat.S_ISDIR(parent_lstat.st_mode):
            raise ValueError(f"{flag} has a non-directory parent")


def _resolve_existing_target(target: Path, *, flag: str, require_exists: bool) -> os.stat_result | None:
    _check_ancestors(target, flag=flag)
    try:
        lstat_res = target.lstat()
    except FileNotFoundError as exc:
        if require_exists:
            raise ValueError(f"{flag} does not exist") from exc
        return None
    except NotADirectoryError as exc:
        raise ValueError(f"{flag} has a non-directory parent") from exc
    except OSError as exc:
        raise ValueError(f"{flag} is not accessible: {exc.strerror or 'invalid path'}") from exc
    if stat.S_ISLNK(lstat_res.st_mode):
        try:
            return target.stat()
        except FileNotFoundError as exc:
            raise ValueError(f"{flag} is a broken symlink") from exc
        except NotADirectoryError as exc:
            raise ValueError(f"{flag} has a non-directory parent") from exc
        except OSError as exc:
            raise ValueError(f"{flag} could not be resolved: {exc.strerror or 'invalid path'}") from exc
    return lstat_res


def _validate_directory_target(raw: str, *, flag: str) -> str:
    normalized, target = _expand_cli_path(raw, flag=flag, preserve_relative=True)
    target_stat = _resolve_existing_target(target, flag=flag, require_exists=False)
    if target_stat is not None and not stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{flag} must be a directory, not a file")
    return normalized


def _validate_profiler_executable(raw: str) -> str:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw:
        raise ValueError("--profiler-executable must be non-empty text without NUL")
    has_path_syntax = (
        raw.startswith("~")
        or raw in {".", ".."}
        or os.sep in raw
        or (os.altsep is not None and os.altsep in raw)
    )
    if not has_path_syntax:
        return raw
    normalized, target = _expand_cli_path(raw, flag="--profiler-executable", preserve_relative=True)
    target_stat = _resolve_existing_target(target, flag="--profiler-executable", require_exists=False)
    if target_stat is not None and stat.S_ISDIR(target_stat.st_mode):
        raise ValueError("--profiler-executable must be an executable file, not a directory")
    return normalized


def _load(path: str, *, flag: str = "input") -> Any:
    _, target = _expand_cli_path(path, flag=flag)
    target_stat = _resolve_existing_target(target, flag=flag, require_exists=True)
    assert target_stat is not None
    if stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{flag} must be a file, not a directory")
    if not stat.S_ISREG(target_stat.st_mode):
        raise ValueError(f"{flag} must be a regular file")
    try:
        with target.open("rb") as source:
            raw = source.read(MAX_INPUT_BYTES + 1)
    except OSError as exc:
        raise ValueError(f"{flag} could not be read: {exc.strerror or 'unreadable file'}") from exc
    if len(raw) > MAX_INPUT_BYTES:
        raise ValueError("profiling input exceeds 16 MiB; select a shorter capture")
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{flag} must be valid UTF-8 JSON") from exc


def register_performance_diagnosis_commands(subparsers: argparse._SubParsersAction[argparse.ArgumentParser], add_format: AddFormat) -> None:
    parser = subparsers.add_parser("performance-diagnosis", help="Plan local profiling and inspect recorded stacks; no execution or upload.")
    actions = parser.add_subparsers(dest="performance_diagnosis_action", required=True)
    plan = actions.add_parser("plan", help="Return profiler argv for an explicitly owned target.")
    plan.add_argument("--tool", required=True)
    plan.add_argument("--command-json", required=True, help="Local JSON argv array; never shell text.")
    plan.add_argument("--output-directory", required=True)
    plan.add_argument("--profiler-executable", help="Optional py-spy executable path.")
    add_format(plan)
    inspect = actions.add_parser("inspect", help="Read local Speedscope or V8 CPU JSON; keep profiles separate.")
    inspect.add_argument("--profile-json", required=True)
    inspect.add_argument("--top", type=int, default=15)
    add_format(inspect)


def _render(payload: dict[str, Any]) -> str:
    # Use the same bounded typed output in both transports; raw profile data is absent.
    return "# Local performance diagnosis\n\n```json\n" + json.dumps(payload, indent=2, ensure_ascii=False) + "\n```\n"


def handle_performance_diagnosis_command(args: argparse.Namespace, *, output_format: OutputFormat, print_payload: PrintPayload) -> int | None:
    if args.command != "performance-diagnosis":
        return None
    from ...control_plane.effect_runtime import effect_runtime_result

    try:
        if args.performance_diagnosis_action == "plan":
            params: dict[str, Any] = {
                "tool": args.tool,
                "command": _load(args.command_json, flag="--command-json"),
                "output_directory": _validate_directory_target(
                    args.output_directory, flag="--output-directory"
                ),
                "platform": sys.platform,
            }
            if args.profiler_executable is not None:
                params["profiler_executable"] = _validate_profiler_executable(
                    args.profiler_executable
                )
            payload = effect_runtime_result("performance_diagnosis.plan", params)
        else:
            payload = effect_runtime_result("performance_diagnosis.inspect", {
                "profile": _load(args.profile_json, flag="--profile-json"), "top": args.top,
            }, large_local_snapshot=True)
    except (ValueError, OSError, RuntimeError) as error:
        print_payload({"ok": False, "error": str(error)}, output_format(args), _render)
        return 1
    print_payload(payload, output_format(args), _render)
    return 0
