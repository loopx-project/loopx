from __future__ import annotations

import argparse
from collections.abc import Callable

from .core import (
    PROJECT_SKILL_SURFACES,
    install_project_skill,
    inspect_project_skill,
    resolve_project_root,
    uninstall_project_skill,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def _render(payload: dict[str, object]) -> str:
    lines = [
        "# LoopX Project Skill",
        "",
        f"- skill_id: `{payload.get('skill_id')}`",
        f"- status: `{payload.get('status')}`",
        f"- mode: `{payload.get('mode') or 'inspect'}`",
        f"- project_connected: `{payload.get('project_connected')}`",
        f"- changed: `{payload.get('changed')}`",
    ]
    surface_items = payload.get("surfaces")
    for item in surface_items if isinstance(surface_items, list) else []:
        if isinstance(item, dict):
            lines.append(
                f"- {item.get('surface')}: `{item.get('status')}` at `{item.get('target')}`"
            )
    worktree_items = payload.get("worktrees")
    for item in worktree_items if isinstance(worktree_items, list) else []:
        if isinstance(item, dict):
            line = f"- worktree skill: `{item['status']}` at `{item['target']}`"
            if item.get("error"):
                line += f" ({item['error']})"
            lines.append(line)
    recovery_copies = payload.get("recovery_copies")
    for item in recovery_copies if isinstance(recovery_copies, list) else []:
        if isinstance(item, dict):
            lines.append(f"- retained copy of `{item['target']}` at `{item['path']}`")
    if payload.get("error"):
        lines.append(f"- error: `{payload.get('error')}`")
    return "\n".join([*lines, ""])


def _add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", default=".")
    parser.add_argument("--skill", required=True)
    parser.add_argument(
        "--all-worktrees", action="store_true",
        help="Share one managed skill across this Git repository's worktrees.",
    )
    parser.add_argument(
        "--surface",
        action="append",
        choices=PROJECT_SKILL_SURFACES,
        help="Repeat to install the same managed skill for multiple agent hosts.",
    )


def register_project_skill_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "project-skill",
        help="Manage release-owned skills in project-local agent host directories.",
    )
    commands = parser.add_subparsers(
        dest="project_skill_command",
        required=True,
    )
    status = commands.add_parser("status", help="Inspect managed project skill copies.")
    _add_common_arguments(status)
    add_subcommand_format(status)
    install = commands.add_parser(
        "install",
        help="Preview or install managed project skill copies.",
    )
    _add_common_arguments(install)
    install.add_argument("--execute", action="store_true")
    add_subcommand_format(install)
    uninstall = commands.add_parser(
        "uninstall",
        help="Preview or uninstall managed project skill copies.",
    )
    _add_common_arguments(uninstall)
    uninstall.add_argument("--execute", action="store_true")
    add_subcommand_format(uninstall)
    sync = commands.add_parser("sync", help="Reconcile shared skills into Git worktrees.")
    sync.add_argument("--project", default=".")
    sync.add_argument("--execute", action="store_true")
    add_subcommand_format(sync)


def handle_project_skill_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int | None:
    if args.command != "project-skill":
        return None
    surfaces = tuple(getattr(args, "surface", None) or ("codex",))
    try:
        project_root = resolve_project_root(args.project, require_exists=True)
        if args.project_skill_command == "sync":
            from .worktrees import sync_repository_skills

            payload = sync_repository_skills(project_root, execute=args.execute)
        elif args.all_worktrees:
            from .worktrees import manage_repository_skill

            payload = manage_repository_skill(
                project_root, args.skill, operation=args.project_skill_command,
                surfaces=surfaces, execute=getattr(args, "execute", False),
            )
        elif args.project_skill_command == "status":
            payload = inspect_project_skill(
                project_root,
                args.skill,
                surfaces=surfaces,
            )
        elif args.project_skill_command == "install":
            payload = install_project_skill(
                project_root,
                args.skill,
                surfaces=surfaces,
                execute=args.execute,
            )
        else:
            payload = uninstall_project_skill(
                project_root,
                args.skill,
                surfaces=surfaces,
                execute=args.execute,
            )
    except (OSError, ValueError) as exc:
        payload = {
            "ok": False,
            "status": "blocked",
            "skill_id": getattr(args, "skill", None),
            "error": str(exc),
            "surfaces": [],
        }
        print_payload(payload, output_format(args), _render)
        return 2
    print_payload(payload, output_format(args), _render)
    return 0
