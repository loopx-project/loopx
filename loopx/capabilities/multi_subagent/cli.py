"""Provider-neutral, Turn-scoped native child receipt commands."""

from __future__ import annotations

import argparse
import os
import stat
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from ...agent_registry import load_goal_from_registry, registered_agent_ids_for_goal
from ...control_plane.goals.first_party_host_admission import (
    capture_first_party_host_goal_ref,
)
from ...control_plane.goals.source_session_registry_state import exact_goal_ref
from ...orchestration import compact_orchestration_policy
from ...paths import validate_goal_id_path_segment
from .native_child_receipts import load_native_child_activity, record_native_child
from .native_child_result_inbox import acknowledge_native_child_result


def _require_identifier(value: object, *, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must be non-empty")
    if "\x00" in value or "\n" in value or "\r" in value:
        raise ValueError(f"{flag} must not contain control characters")
    if value != value.strip():
        raise ValueError(f"{flag} must not have leading or trailing whitespace")
    return value


def _validate_goal_id(value: object) -> str:
    return validate_goal_id_path_segment(_require_identifier(value, flag="--goal-id"))


def _stat_symlink_or_entry(
    path: Path, *, broken_message: str, access_message: str
) -> os.stat_result | None:
    try:
        lstat_info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError(access_message) from exc
    if not stat.S_ISLNK(lstat_info.st_mode):
        return lstat_info
    try:
        return path.stat()
    except OSError as exc:
        raise ValueError(broken_message) from exc


def _validate_directory_target(path: Path, *, flag: str) -> Path:
    try:
        expanded = path.expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory could not be resolved") from exc
    for parent in expanded.parents:
        parent_stat = _stat_symlink_or_entry(
            parent,
            broken_message=f"{flag} parent path must not be a broken symlink",
            access_message=f"{flag} parent path is not accessible",
        )
        if parent_stat is not None and not stat.S_ISDIR(parent_stat.st_mode):
            raise ValueError(f"{flag} parent path must be a directory")
    target_stat = _stat_symlink_or_entry(
        expanded,
        broken_message=f"{flag} must not be a broken symlink",
        access_message=f"{flag} is not accessible",
    )
    if target_stat is not None and not stat.S_ISDIR(target_stat.st_mode):
        raise ValueError(f"{flag} must be a directory")
    return expanded


def _validate_runtime_root_input(args: argparse.Namespace, runtime_root: Path) -> Path:
    raw_runtime_root = getattr(args, "runtime_root", None)
    if raw_runtime_root is not None:
        if not isinstance(raw_runtime_root, str) or not raw_runtime_root.strip():
            raise ValueError("--runtime-root must be a non-empty directory path")
        if "\x00" in raw_runtime_root or "\n" in raw_runtime_root or "\r" in raw_runtime_root:
            raise ValueError("--runtime-root must not contain control characters")
    return _validate_directory_target(runtime_root, flag="--runtime-root")


def register_native_child_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "native-child", help="Record or read typed host-native child activity for an admitted Turn."
    )
    add_format(parser)
    parser.add_argument("native_child_action", choices=("record", "read", "acknowledge-result"))
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--turn-instance-id", required=True)
    parser.add_argument("--goal-instance-id", help=argparse.SUPPRESS)
    parser.add_argument("--operation-id", help="Stable identity for one host-native child operation.")
    parser.add_argument("--stage", choices=("decision", "result", "review"))
    parser.add_argument("--operation", choices=("spawn", "followup", "skip"),
                        help="Required for decision; optional matching decision identity for result/review.")
    parser.add_argument("--outcome", help="Decision: started/capacity_rejected/host_failed/skipped; "
                        "result: completed/failed/cancelled; review: accepted/deferred/rejected.")
    parser.add_argument("--entrypoint-id", help="Opaque host entrypoint identity; required for decision, "
                        "optional matching echo for result/review.")
    parser.add_argument("--reason-code", help="Typed decision reason, or optional opaque diagnostic code "
                        "for result/deferred/rejected. Accepted reviews use evidence/validation refs instead.")
    parser.add_argument("--evidence-ref", help="Public-safe opaque reference for accepted evidence.")
    parser.add_argument("--validation-ref", help="Public-safe opaque reference for parent validation.")
    parser.add_argument("--result-id", help="Stable native child result identity returned by manager-inbox read.")
    parser.add_argument("--disposition", choices=("accepted", "deferred", "rejected"),
                        help="Parent disposition after the result was delivered and reviewed.")
    parser.add_argument("--execute", action="store_true", help="Append the receipt; otherwise preview only.")


def handle_native_child_command(
    args: argparse.Namespace,
    registry_path: Path,
    runtime_root: Path,
    print_payload: Callable[..., None],
    output_format: Callable[..., str],
) -> int | None:
    if args.command != "native-child":
        return None
    try:
        goal_id = _validate_goal_id(args.goal_id)
        agent_id = _require_identifier(args.agent_id, flag="--agent-id")
        turn_instance_id = _require_identifier(
            args.turn_instance_id, flag="--turn-instance-id"
        )
        raw_goal_instance_id = getattr(args, "goal_instance_id", None)
        goal_instance_id = (
            _require_identifier(raw_goal_instance_id, flag="--goal-instance-id")
            if raw_goal_instance_id is not None
            else ""
        )
        validated_runtime_root = _validate_runtime_root_input(args, runtime_root)
        goal_ref = (
            exact_goal_ref(goal_id, goal_instance_id)
            if goal_instance_id
            else capture_first_party_host_goal_ref(
                registry_path=registry_path,
                goal_id=goal_id,
            )
        )
        goal = load_goal_from_registry(registry_path, goal_id)
        if goal is None or agent_id not in registered_agent_ids_for_goal(goal):
            raise ValueError("coordinator is not registered for this Goal")
        record_flags = (
            args.operation_id,
            args.stage,
            args.operation,
            args.outcome,
            args.entrypoint_id,
            args.reason_code,
            args.evidence_ref,
            args.validation_ref,
        )
        ack_flags = (args.result_id, args.disposition)
        if args.native_child_action == "acknowledge-result":
            if (
                any(flag is not None for flag in record_flags)
                or args.result_id is None
                or args.disposition is None
            ):
                raise ValueError("acknowledge-result requires only result-id and disposition")
            result_id = _require_identifier(args.result_id, flag="--result-id")
            if not args.execute:
                payload: dict[str, Any] = {
                    "ok": True,
                    "preview": True,
                    "result_id": result_id,
                    "disposition": args.disposition,
                }
            else:
                payload = acknowledge_native_child_result(
                    runtime_root=validated_runtime_root,
                    goal_id=goal_id,
                    agent_id=agent_id,
                    turn_instance_id=turn_instance_id,
                    result_id=result_id,
                    disposition=args.disposition,
                    goal_ref=goal_ref,
                )
        else:
            orchestration = compact_orchestration_policy(goal.get("spawn_policy"))
            if not (
                orchestration.get("mode") == "multi_subagent"
                and orchestration.get("spawn_allowed") is True
                and int(orchestration.get("max_children") or 0) > 0
            ):
                raise ValueError("native child receipts require enabled multi_subagent policy")
            configured_limit = int(orchestration["max_children"])
            if args.native_child_action == "read":
                if (
                    any(flag is not None for flag in (*record_flags, *ack_flags))
                    or bool(args.execute)
                ):
                    raise ValueError("read accepts only goal, agent and Turn identity")
                payload = {
                    "ok": True,
                    "native_child_activity": load_native_child_activity(
                        validated_runtime_root,
                        goal_id=goal_id,
                        agent_id=agent_id,
                        turn_instance_id=turn_instance_id,
                        configured_limit=configured_limit,
                        registry_path=registry_path,
                        goal_ref=goal_ref,
                    ),
                }
            else:
                if any(flag is not None for flag in ack_flags):
                    raise ValueError("record does not accept result acknowledgement fields")
                if args.operation_id is None or args.stage is None or args.outcome is None:
                    raise ValueError("record requires operation-id, stage and outcome")
                operation_id = _require_identifier(args.operation_id, flag="--operation-id")
                outcome = _require_identifier(args.outcome, flag="--outcome")
                entrypoint_id = (
                    _require_identifier(args.entrypoint_id, flag="--entrypoint-id")
                    if args.entrypoint_id is not None
                    else None
                )
                reason_code = (
                    _require_identifier(args.reason_code, flag="--reason-code")
                    if args.reason_code is not None
                    else None
                )
                evidence_ref = (
                    _require_identifier(args.evidence_ref, flag="--evidence-ref")
                    if args.evidence_ref is not None
                    else None
                )
                validation_ref = (
                    _require_identifier(args.validation_ref, flag="--validation-ref")
                    if args.validation_ref is not None
                    else None
                )
                payload = record_native_child(
                    runtime_root=validated_runtime_root,
                    goal_id=goal_id,
                    agent_id=agent_id,
                    turn_instance_id=turn_instance_id,
                    operation_id=operation_id,
                    configured_limit=configured_limit,
                    stage=args.stage,
                    operation=args.operation,
                    outcome=outcome,
                    entrypoint_id=entrypoint_id,
                    reason_code=reason_code,
                    evidence_ref=evidence_ref,
                    validation_ref=validation_ref,
                    execute=args.execute,
                    registry_path=registry_path,
                    goal_ref=goal_ref,
                )
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        error_message = (
            "native child filesystem operation failed"
            if isinstance(exc, OSError)
            else str(exc)
        )
        payload = {"ok": False, "error": error_message}
    print_payload(payload, output_format(args), render_native_child)
    return 0 if payload["ok"] else 1


def render_native_child(payload: Mapping[str, Any]) -> str:
    if not payload["ok"]:
        return str(payload["error"])
    if "native_child_activity" not in payload:
        return (
            f"Native child result {payload['result_id']} "
            f"{'would be ' if payload.get('preview') else ''}{payload['disposition']}."
        )
    activity = payload["native_child_activity"]
    return (
        f"Native child activity for {activity['turn_instance_id']}: "
        f"{activity['observation']}; {activity['launched_count']} reported starts, "
        f"{activity['skipped_count']} skips, "
        f"{activity['capacity_rejected_count']} capacity rejections, "
        f"{activity['host_failed_count']} host failures."
    )
