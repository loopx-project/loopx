"""Explicit owner-policy configuration and readback."""

from __future__ import annotations
import argparse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from ..control_plane.effect_runtime import effect_runtime_result
from ..history import load_registry
from ..paths import resolve_runtime_root, validate_goal_id_path_segment


def _require_directory_candidate(path: Path, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} must not be a broken symbolic link")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory path, not a regular file")
    for parent in path.parents:
        if parent.is_symlink() and not parent.exists():
            raise ValueError(f"{label} must not traverse a broken symbolic link")
        if parent.exists():
            if not parent.is_dir():
                raise ValueError(
                    f"{label} parent must be a directory path, not a regular file"
                )
            break
    return path


def _validate_runtime_root_inputs(
    registry: dict[str, Any],
    runtime_root_arg: str | None,
    *,
    registry_path: Path,
) -> Path:
    if runtime_root_arg is not None:
        if not str(runtime_root_arg).strip():
            raise ValueError("--runtime-root must be a non-empty path")
        label = "--runtime-root"
    else:
        raw_common = registry.get("common_runtime_root")
        if raw_common is not None and (
            not isinstance(raw_common, str) or not raw_common.strip()
        ):
            raise ValueError("registry common_runtime_root must be a non-empty string")
        label = "runtime_root"
    try:
        root = resolve_runtime_root(
            registry, runtime_root_arg, registry_path=registry_path
        )
    except RuntimeError as exc:
        raise ValueError(f"{label} home directory could not be resolved") from exc
    return _require_directory_candidate(root, label)


def _render_automation_cadence(result: dict[str, Any]) -> str:
    eligibility = result["eligibility"]
    next_at_ms = eligibility["next_eligible_at_ms"]
    next_at = (
        datetime.fromtimestamp(next_at_ms / 1_000, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
        if next_at_ms is not None
        else "none"
    )
    source_revisions = ", ".join(
        str(source["revision"]) for source in result["sources"]
    ) or "none"
    return (
        f"Automatic execution minimum: {result['min_interval_minutes']} minutes\n"
        f"Configuration revision: {result['configuration_revision']}\n"
        f"Source revisions: {source_revisions}\n"
        f"Minimum-interval condition: {eligibility['state']} ({eligibility['reason']})\n"
        f"Interval threshold time: {next_at}\n"
        f"Enforcement: {result['enforcement']}\n"
        "Host wake cadence and pre-model guarantees must be read back separately."
        + (f"\nCodex heartbeat: {result['codex_heartbeat']['action']}" if "codex_heartbeat" in result else "")
    )


def register_automation_cadence_command(subparsers: Any, add_format: Any) -> None:
    p = subparsers.add_parser(
        "automation-cadence",
        help="Inspect or explicitly configure the minimum automatic execution interval.",
    )
    add_format(p)
    p.add_argument("--goal-id", required=True)
    p.add_argument("--check-codex-heartbeat", action="store_true",
                   help="Check the bound Codex App thread before activation or after readback (read-only).")
    p.add_argument(
        "--agent-id",
        help="Omit for the Goal policy; Goal constraints inherit into every agent lane.",
    )
    p.add_argument(
        "--automation-id", help="Optional narrower automation scope; requires agent-id."
    )
    p.add_argument(
        "--min-interval-minutes",
        type=int,
        help="Minimum interval; 0 removes this scope's constraint without changing parent constraints.",
    )
    p.add_argument(
        "--expected-revision",
        type=int,
        help="Exact configuration revision from readback; required for a change.",
    )
    p.add_argument(
        "--owner-reference",
        help="Reference to the explicit owner instruction; required for a change, never inferred by a scheduler.",
    )
    p.add_argument(
        "--approve-reduction",
        action="store_true",
        help="Record the owner's explicit authorization to reduce this exact scope's floor.",
    )
    p.add_argument(
        "--execute",
        action="store_true",
        help="Apply; otherwise preview the configuration change.",
    )


def handle_automation_cadence_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    print_payload: Any,
    output_format: Any,
) -> int | None:
    if args.command != "automation-cadence":
        return None
    try:
        raw_registry = getattr(args, "registry", None)
        if raw_registry is not None and not str(raw_registry).strip():
            raise ValueError("--registry must be a non-empty path")
        goal_id = validate_goal_id_path_segment(args.goal_id)
        registry = load_registry(registry_path)
        registered_ids = {
            g.get("id") for g in registry.get("goals", []) if isinstance(g, dict)
        }
        if goal_id not in registered_ids:
            raise ValueError("automation cadence requires a registered Goal")
        root = _validate_runtime_root_inputs(
            registry, runtime_root_arg, registry_path=registry_path
        )
        change = args.min_interval_minutes is not None
        if not change and (
            args.execute
            or args.approve_reduction
            or args.owner_reference is not None
            or args.expected_revision is not None
        ):
            raise ValueError("configuration flags require --min-interval-minutes")
        check: dict[str, Any] = {}
        if args.check_codex_heartbeat:
            if change or not args.agent_id or args.automation_id is not None:
                raise ValueError("--check-codex-heartbeat requires an agent-scoped read")
            from ..agent_registry import registered_agent_ids_for_goal
            from ..control_plane.heartbeat.automation_upgrade import observe_thread_heartbeat
            from ..registry import find_registry_goal, goal_activation_state
            from ..thread_agent_binding import ambient_host_thread_id, resolve_thread_agent_binding

            goal = find_registry_goal(registry, goal_id)
            thread = ambient_host_thread_id("codex-app")
            binding = resolve_thread_agent_binding(goal, host_surface="codex-app", thread_id=thread)
            bound = (
                binding["agent_id"] == args.agent_id
                and args.agent_id in registered_agent_ids_for_goal(goal)
                and goal_activation_state(goal).value == "active"
            )
            check["codex_thread"] = {
                "registry": str(registry_path.resolve()),
                **(observe_thread_heartbeat(thread) if thread and bound else {"observed": False}),
            }
        result = effect_runtime_result(
            "quota.automation_cadence.manage",
            {
                "runtime_root": str(root),
                "goal_id": goal_id,
                "agent_id": args.agent_id,
                "automation_id": args.automation_id,
                **check,
                "operation": "configure" if change else "read",
                "min_interval_minutes": args.min_interval_minutes,
                "expected_revision": args.expected_revision,
                "owner_reference": args.owner_reference,
                "approve_reduction": args.approve_reduction,
                "execute": args.execute,
            },
            retry_safe=not change,
        )

    except (OSError, ValueError, RuntimeError) as exc:
        print_payload(
            {"ok": False, "error": str(exc)}, output_format(args), lambda v: v["error"]
        )
        return 1
    print_payload(
        result,
        output_format(args),
        _render_automation_cadence,
    )
    return 0
