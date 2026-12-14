"""Registration and dispatch for the promotion-gate, promotion-readiness, and
upgrade-plan commands.

Refs GH-C06. This group was carved out of `support_control.py`, which registers
seven unrelated top-level commands in one module that sits just under the
1000-line default budget in
`examples/cli-command-module-size-ownership-command-modularization-smoke.py`.
The three commands are one group -- canary promotion readiness and the local
default upgrade plan that follows it -- so their parser flags and their
dispatch branches move together and the public invocation is unchanged.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import json
from pathlib import Path

from ..paths import registry_project_root, validate_goal_id_path_segment
from ..promotion_gate import (
    build_promotion_gate,
    record_promotion_readiness,
    render_promotion_gate_markdown,
    render_promotion_readiness_record_markdown,
)
from ..upgrade import build_upgrade_plan, render_upgrade_plan_markdown

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]

PROMOTION_CONTROL_COMMANDS = {
    "promotion-gate",
    "promotion-readiness",
    "upgrade-plan",
}


def register_promotion_control_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    promotion_gate_parser = subparsers.add_parser(
        "promotion-gate",
        help="Emit a compact machine-readable canary promotion readiness gate result.",
    )
    add_subcommand_format(promotion_gate_parser)

    promotion_readiness_parser = subparsers.add_parser(
        "promotion-readiness",
        help="Record release-scoped canary promotion-readiness evidence.",
    )
    promotion_readiness_subparsers = promotion_readiness_parser.add_subparsers(
        dest="promotion_readiness_command",
        required=True,
    )
    promotion_readiness_record_parser = promotion_readiness_subparsers.add_parser(
        "record",
        help="Append one runtime-level readiness event after the canary checks pass.",
    )
    add_subcommand_format(promotion_readiness_record_parser)
    promotion_readiness_record_parser.add_argument(
        "--dashboard-readiness",
        choices=("passed", "skipped"),
        required=True,
        help="Whether dashboard readiness ran successfully or was explicitly skipped.",
    )
    promotion_readiness_record_parser.add_argument(
        "--execute",
        action="store_true",
        help="Append the evidence event. Without this flag, emit a dry-run plan.",
    )

    upgrade_plan_parser = subparsers.add_parser(
        "upgrade-plan",
        help="Plan local default upgrade propagation for managed heartbeat automations.",
    )
    add_subcommand_format(upgrade_plan_parser)
    upgrade_plan_parser.add_argument(
        "--goal-id",
        action="append",
        default=[],
        help="Only include one goal id. Repeatable.",
    )
    upgrade_plan_parser.add_argument(
        "--installed-manifest",
        help=(
            "Optional JSON manifest of installed automations with goal_id, mode, automation_id, and "
            "prompt_sha256/task_body. If omitted, upgrade-plan auto-discovers Codex App heartbeat "
            "automations from $CODEX_HOME/automations or ~/.codex/automations."
        ),
    )
    upgrade_plan_parser.add_argument(
        "--cli-bin",
        default="loopx",
        help="CLI command embedded in generated heartbeat prompts for the promoted default.",
    )
    upgrade_plan_parser.add_argument(
        "--mode",
        action="append",
        choices=["thin", "brief", "compact"],
        default=[],
        help="Prompt mode to compare. Repeatable; defaults to the thin installed heartbeat contract.",
    )

def _expand_path(raw_path: str, *, option_name: str) -> Path:
    try:
        return Path(raw_path).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {option_name} path: {exc}") from exc


def _require_directory_candidate(path: Path, *, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} is a broken symlink: {path}")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory path, not a file: {path}")
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.exists():
            raise ValueError(f"{label} has a broken symlink ancestor: {ancestor}")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(
                f"{label} has a non-directory ancestor: {ancestor}"
            )
    return path


def _validate_registry_and_runtime_root(
    args: argparse.Namespace,
    registry_path: Path,
) -> tuple[Path, str | None]:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None:
        registry_text = str(raw_registry)
        if not registry_text.strip():
            raise ValueError("--registry must be a non-empty file path")
        effective_registry = _expand_path(registry_text, option_name="--registry")
        if effective_registry.is_symlink() and not effective_registry.exists():
            raise ValueError(f"--registry is a broken symlink: {effective_registry}")
        if effective_registry.is_dir():
            raise ValueError(
                f"--registry must be a file path, not a directory: {effective_registry}"
            )
    else:
        effective_registry = registry_path
        if effective_registry.is_symlink() and not effective_registry.exists():
            raise ValueError(f"registry path is a broken symlink: {effective_registry}")
        if effective_registry.is_dir():
            raise ValueError(
                f"registry path must be a file path, not a directory: {effective_registry}"
            )

    raw_runtime_root = getattr(args, "runtime_root", None)
    if raw_runtime_root is not None:
        runtime_text = str(raw_runtime_root)
        if not runtime_text.strip():
            raise ValueError("--runtime-root must be a non-empty directory path")
        expanded_runtime = _expand_path(runtime_text, option_name="--runtime-root")
        anchored_runtime = (
            expanded_runtime
            if expanded_runtime.is_absolute()
            else registry_project_root(effective_registry) / expanded_runtime
        )
        _require_directory_candidate(anchored_runtime, label="--runtime-root")
        return effective_registry, str(anchored_runtime)

    if effective_registry.is_file():
        registry_data = json.loads(effective_registry.read_text(encoding="utf-8"))
        if not isinstance(registry_data, dict):
            raise ValueError(
                f"registry must contain a JSON object: {effective_registry}"
            )
        if (
            "common_runtime_root" in registry_data
            and registry_data["common_runtime_root"] is not None
        ):
            raw_common = registry_data["common_runtime_root"]
            if not isinstance(raw_common, str) or not raw_common.strip():
                raise ValueError(
                    "registry common_runtime_root must be a non-empty string path"
                )
            expanded_common = _expand_path(
                raw_common, option_name="common_runtime_root"
            )
            anchored_common = (
                expanded_common
                if expanded_common.is_absolute()
                else registry_project_root(effective_registry) / expanded_common
            )
            _require_directory_candidate(
                anchored_common, label="common_runtime_root"
            )
            return effective_registry, str(anchored_common)

    return effective_registry, None


def _validate_upgrade_plan_inputs(
    args: argparse.Namespace,
) -> tuple[Path | None, str, list[str] | None]:
    raw_manifest = getattr(args, "installed_manifest", None)
    manifest_path: Path | None = None
    if raw_manifest is not None:
        manifest_text = str(raw_manifest)
        if not manifest_text.strip():
            raise ValueError("--installed-manifest must be a non-empty file path")
        manifest_path = _expand_path(
            manifest_text, option_name="--installed-manifest"
        )
        if manifest_path.is_symlink() and not manifest_path.exists():
            raise ValueError(
                f"--installed-manifest is a broken symlink: {manifest_path}"
            )
        if manifest_path.is_dir():
            raise ValueError(
                f"--installed-manifest must be a file path, not a directory: {manifest_path}"
            )

    cli_bin = str(getattr(args, "cli_bin", "") or "").strip()
    if not cli_bin:
        raise ValueError("--cli-bin must be a non-empty command name")

    raw_goal_ids = getattr(args, "goal_id", None) or []
    validated_goal_ids = [
        validate_goal_id_path_segment(str(item)) for item in raw_goal_ids
    ] or None
    return manifest_path, cli_bin, validated_goal_ids


def handle_promotion_control_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
    output_format: Callable[[argparse.Namespace], str],
) -> int | None:
    if args.command not in PROMOTION_CONTROL_COMMANDS:
        return None

    if args.command == "promotion-gate":
        try:
            effective_registry, effective_runtime_root = (
                _validate_registry_and_runtime_root(args, registry_path)
            )
            payload = build_promotion_gate(
                registry_path=effective_registry,
                runtime_root_override=effective_runtime_root,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "registry": str(registry_path),
                "runtime_root": args.runtime_root,
                "gate": "promotion_readiness",
                "gate_state": "error",
                "can_promote": False,
                "should_warn": True,
                "non_blocking": True,
                "error": str(exc),
                "recommended_action": "fix promotion readiness gate collection before promotion",
            }
        print_payload(payload, output_format(args), render_promotion_gate_markdown)
        return 0 if payload.get("ok") else 1

    if args.command == "promotion-readiness":
        try:
            effective_registry, effective_runtime_root = (
                _validate_registry_and_runtime_root(args, registry_path)
            )
            payload = record_promotion_readiness(
                registry_path=effective_registry,
                runtime_root_override=effective_runtime_root,
                dashboard_readiness=args.dashboard_readiness,
                execute=args.execute,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "dry_run": not args.execute,
                "appended": False,
                "registry": str(registry_path),
                "runtime_root": args.runtime_root,
                "evidence_scope": "runtime_release",
                "error": str(exc),
            }
        print_payload(
            payload,
            output_format(args),
            render_promotion_readiness_record_markdown,
        )
        return 0 if payload.get("ok") else 1

    if args.command == "upgrade-plan":
        try:
            effective_registry, effective_runtime_root = (
                _validate_registry_and_runtime_root(args, registry_path)
            )
            manifest_path, cli_bin, goal_ids = _validate_upgrade_plan_inputs(args)
            payload = build_upgrade_plan(
                registry_path=effective_registry,
                runtime_root_override=effective_runtime_root,
                installed_manifest=manifest_path,
                cli_bin=cli_bin,
                modes=args.mode or None,
                goal_ids=goal_ids,
            )
        except Exception as exc:
            payload = {
                "ok": False,
                "mode": "upgrade-plan",
                "registry": str(registry_path),
                "runtime_root": args.runtime_root,
                "error": str(exc),
                "summary": {
                    "managed_goal_count": 0,
                    "current_prompt_count": 0,
                    "stale_prompt_count": 0,
                    "unknown_prompt_count": 0,
                    "not_installed_prompt_count": 0,
                    "stage_deferred_goal_count": 0,
                    "ready_for_default_promotion": False,
                    "installed_manifest_available": False,
                    "installed_manifest_source": None,
                    "installed_manifest_entry_count": 0,
                    "installed_manifest_task_body_count": 0,
                    "installed_manifest_has_task_body": False,
                },
                "recommended_action": "fix upgrade-plan collection before default promotion",
            }
        print_payload(payload, output_format(args), render_upgrade_plan_markdown)
        return 0 if payload.get("ok") else 1

    return None
