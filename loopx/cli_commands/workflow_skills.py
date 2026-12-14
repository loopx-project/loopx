from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..workflow_skill_install import (
    WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
    render_workflow_skill_install_markdown,
    workflow_skill_install,
)


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]


def register_workflow_skills_command(
    subparsers: argparse._SubParsersAction,
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "workflow-skills",
        help="Inspect, install, or uninstall the packaged LoopX workflow skills.",
    )
    add_subcommand_format(parser)
    mutation = parser.add_mutually_exclusive_group()
    mutation.add_argument(
        "--install",
        action="store_true",
        help="Install workflow skills and refresh continuation guidance for an already installed Ego skill.",
    )
    mutation.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove unchanged LoopX-managed skills and restore any managed Ego skill to its upstream link.",
    )
    parser.add_argument(
        "--skills-dir",
        help="Target host skill root. Defaults to CODEX_HOME/skills or ~/.codex/skills.",
    )
    parser.add_argument(
        "--cli-bin",
        help="Executable embedded in the $loopx entry. Defaults to the existing managed "
             "Antigravity command, or loopx for a new install.",
    )
    parser.add_argument(
        "--host-surface",
        choices=[
            "ark-managed-agent",
            "deepseek-harness-native",
            "agy",
            "antigravity-app",
        ],
        help="Generate the managed $loopx entry for one exact host surface.",
    )
    parser.add_argument(
        "--agy-home",
        help=(
            "Antigravity config home (defaults to AGY_HOME or ~/.gemini/config); "
            "selects <agy_home>/skills when --skills-dir is omitted."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect the requested operation without writing files.",
    )


def _require_non_empty_path(value: object, flag: str) -> Path:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} could not expand home directory: {exc}") from exc


def _require_directory_candidate(path: Path, flag: str) -> Path:
    absolute = path if path.is_absolute() else Path.cwd() / path
    current = Path(absolute.anchor)
    missing_stack: list[str] = []
    parts = [part for part in absolute.parts[1:] if part not in ("", ".")]
    for index, part in enumerate(parts):
        if part == "..":
            if missing_stack:
                missing_stack.pop()
            else:
                current = current.parent
            continue
        if missing_stack:
            missing_stack.append(part)
            continue
        is_final = index == len(parts) - 1
        next_path = current / part
        if next_path.is_symlink():
            if not next_path.exists():
                msg = (
                    f"{flag} must not be a broken symbolic link"
                    if is_final
                    else f"{flag} parent must not be a broken symbolic link"
                )
                raise ValueError(msg)
            target = next_path.resolve()
            if not target.is_dir():
                msg = (
                    f"{flag} must be a directory path, not a regular file"
                    if is_final
                    else f"{flag} parent must be a directory, not a regular file"
                )
                raise ValueError(msg)
            current = target
        elif next_path.exists():
            if not next_path.is_dir():
                msg = (
                    f"{flag} must be a directory path, not a regular file"
                    if is_final
                    else f"{flag} parent must be a directory, not a regular file"
                )
                raise ValueError(msg)
            current = next_path
        else:
            missing_stack.append(part)
    if not missing_stack and current.exists() and not current.is_dir():
        raise ValueError(f"{flag} must be a directory path, not a regular file")
    for part in missing_stack:
        current = current / part
    return current


def handle_workflow_skills_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "workflow-skills":
        return None
    execute = bool((args.install or args.uninstall) and not args.dry_run)
    uninstall = bool(args.uninstall)
    operation = (
        ("uninstall" if execute else "uninstall_preview")
        if uninstall
        else ("install" if execute else "inspect")
    )
    resolved_skills_dir: Path | None = None
    try:
        if args.skills_dir is not None:
            resolved_skills_dir = _require_directory_candidate(
                _require_non_empty_path(args.skills_dir, "--skills-dir"),
                "--skills-dir",
            )
        raw_agy_home = getattr(args, "agy_home", None)
        agy_home: str | None = None
        if raw_agy_home is not None:
            agy_home = str(
                _require_directory_candidate(
                    _require_non_empty_path(raw_agy_home, "--agy-home"),
                    "--agy-home",
                )
            )
        cli_bin: str | None = None
        if args.cli_bin is not None:
            if not str(args.cli_bin).strip():
                raise ValueError("--cli-bin must not be empty")
            cli_bin = str(args.cli_bin)
        payload = workflow_skill_install(
            skills_dir=resolved_skills_dir,
            execute=execute,
            uninstall=uninstall,
            cli_bin=cli_bin,
            host_surface=args.host_surface,
            agy_home=agy_home,
        )
    except (ValueError, OSError) as exc:
        payload = {
            "ok": False,
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": operation,
            "skills_dir": (
                str(resolved_skills_dir) if resolved_skills_dir is not None else None
            ),
            "reason": str(exc),
        }
    print_payload(
        payload,
        output_format(args),
        render_workflow_skill_install_markdown,
    )
    return 0 if payload.get("ok") is True else 1
