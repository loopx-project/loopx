"""Shell access to the same bound work used by the collaboration MCP tools.

An existing attached Agent can use its current shell without replacing its
conversation or installing tools into an already running host session.
"""

from __future__ import annotations

import json
import argparse
from collections.abc import Callable
from pathlib import Path

from ..control_plane.effect_runtime import EffectRuntimeRemoteError


def register_delegation(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    parser = subparsers.add_parser(
        "delegation", help="Launch and recover authorized peer work; returns JSON."
    )
    add_format(parser)
    parser.add_argument("delegation_action", choices=("list", "operations", "inspect", "start", "read", "wait", "resume", "revalidate", "adopt", "stop"))
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True, help="Calling registered Agent, not the worker.")
    parser.add_argument("--execution-config", required=True,
                        help="Existing operator-owned local delegation bindings.")
    parser.add_argument("--operation-id", help="Stable request identity; reuse after a lost response.")
    parser.add_argument("--consumer-operation-id", help="For adopt: accepted downstream execution with a version-bound uses input.")
    parser.add_argument("--binding-id", help="For start/inspect: an authorized binding from list.")
    parser.add_argument("--brief-file", help="For start: collaboration_brief_v0 JSON file.")
    parser.add_argument("--parent-request-id", help="For start: the request received by this coordinator.")
    parser.add_argument("--limit", type=int, help="For operations: page size, 1–50 (default 20).")
    parser.add_argument("--cursor", help="For operations: next_cursor returned by the previous page.")
    parser.add_argument("--execute", action="store_true", help="Required for start/resume/revalidate/adopt/stop; grants no additional authority.")


def _require_non_blank(value: object, flag: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{flag} must not be empty")
    return value


def _expand_path(value: object, flag: str) -> Path:
    text = str(value) if isinstance(value, (str, Path)) else ""
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} could not expand home directory: {exc}") from exc


def _validate_resolved_path(path: Path, flag: str, *, expect_dir: bool) -> Path:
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
            if is_final and not expect_dir:
                if target.is_dir():
                    raise ValueError(f"{flag} must be a file path, not a directory")
                current = target
            else:
                if not target.is_dir():
                    msg = (
                        f"{flag} must be a directory path, not a regular file"
                        if is_final
                        else f"{flag} parent must be a directory, not a regular file"
                    )
                    raise ValueError(msg)
                current = target
        elif next_path.exists():
            if is_final and not expect_dir:
                if next_path.is_dir():
                    raise ValueError(f"{flag} must be a file path, not a directory")
                current = next_path
            else:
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
    if not missing_stack and current.exists():
        if expect_dir and not current.is_dir():
            raise ValueError(f"{flag} must be a directory path, not a regular file")
        if not expect_dir and current.is_dir():
            raise ValueError(f"{flag} must be a file path, not a directory")
    for part in missing_stack:
        current = current / part
    return current


def _expand_file_path(value: object, flag: str) -> Path:
    return _validate_resolved_path(_expand_path(value, flag), flag, expect_dir=False)


def _expand_dir_path(value: object, flag: str) -> Path:
    return _validate_resolved_path(_expand_path(value, flag), flag, expect_dir=True)


def handle_delegation(
    args: argparse.Namespace, registry_path: Path, runtime_root: Path,
) -> int:
    # The shared host is importable without the optional MCP server dependency.
    from ..collaboration_mcp import Delegations
    from ..control_plane.collaboration.delegation_validation import DelegationValidationRejected

    action = args.delegation_action
    try:
        if action in {"start", "resume", "revalidate", "adopt", "stop"} and not args.execute:
            raise ValueError(f"delegation {action} requires --execute")
        if action not in {"start", "resume", "revalidate", "adopt", "stop"} and args.execute:
            raise ValueError("--execute is only valid for start/resume/revalidate/adopt/stop")
        if action in {"list", "operations", "inspect"} and args.operation_id is not None:
            raise ValueError(f"{action} does not select an operation; use read")
        if action not in {"list", "operations", "inspect"} and (
            args.operation_id is None or not str(args.operation_id).strip()
        ):
            raise ValueError(f"delegation {action} requires --operation-id")
        if action != "operations" and (args.limit is not None or args.cursor is not None):
            raise ValueError("limit and cursor are only supplied on operations")
        if action == "operations" and args.cursor is not None and not str(args.cursor).strip():
            raise ValueError("--cursor must not be empty")
        if action not in {"start", "inspect"} and args.binding_id is not None:
            raise ValueError("binding is only supplied on start/inspect")
        if action != "start" and (args.brief_file is not None or args.parent_request_id is not None):
            raise ValueError("brief and parent request are only supplied on start")
        consumer_operation_id: str | None = None
        if action == "adopt":
            if not isinstance(args.consumer_operation_id, str) or not args.consumer_operation_id.strip():
                raise ValueError("--consumer-operation-id is required only for adopt")
            consumer_operation_id = args.consumer_operation_id
        elif args.consumer_operation_id is not None:
            raise ValueError("--consumer-operation-id is required only for adopt")

        goal_id = _require_non_blank(args.goal_id, "--goal-id")
        agent_id = _require_non_blank(args.agent_id, "--agent-id")
        raw_runtime_root = getattr(args, "runtime_root", None)
        if raw_runtime_root is not None:
            _expand_path(raw_runtime_root, "--runtime-root")
        resolved_runtime_root = _expand_dir_path(runtime_root, "--runtime-root")
        resolved_registry = _expand_file_path(registry_path, "--registry")
        execution_config = _expand_file_path(args.execution_config, "--execution-config")

        if action == "start":
            if (
                args.binding_id is None
                or not str(args.binding_id).strip()
                or args.brief_file is None
            ):
                raise ValueError("start requires --binding-id and --brief-file")
            if args.parent_request_id is not None and not str(args.parent_request_id).strip():
                raise ValueError("--parent-request-id must not be empty")
            brief_file = _expand_file_path(args.brief_file, "--brief-file")
        elif action == "inspect":
            if args.binding_id is None or not str(args.binding_id).strip():
                raise ValueError("inspect requires --binding-id")

        service = Delegations(
            resolved_runtime_root,
            resolved_registry,
            goal_id,
            agent_id,
            execution_config,
        )
        if action == "start":
            with brief_file.open("rb") as stream:
                raw = stream.read(128_001)
            if len(raw) > 128_000:
                raise ValueError("delegation brief file exceeds 128000 bytes")
            brief_payload = json.loads(raw)
            if not isinstance(brief_payload, dict):
                raise ValueError("delegation brief file must contain a JSON object")
            result = service.start(args.binding_id, args.operation_id, brief_payload,
                                   args.parent_request_id)
        elif action == "list":
            result = service.directory()
        elif action == "inspect":
            result = service.inspect(args.binding_id)
        elif action == "operations":
            result = service.operations(limit=20 if args.limit is None else args.limit, cursor=args.cursor)
        elif action == "adopt":
            assert consumer_operation_id is not None
            result = service.adopt_result(args.operation_id, consumer_operation_id)
        elif action == "revalidate":
            result = service.revalidate(args.operation_id)
        elif action == "read":
            result = service.read(args.operation_id)
        elif action == "wait":
            result = service.wait(args.operation_id)
        elif action == "stop":
            result = service.stop(args.operation_id, execute=args.execute)
        else:
            result = service.resume(args.operation_id)
        payload = {"ok": True, **result}
    except (OSError, ValueError, KeyError, EffectRuntimeRemoteError) as exc:
        payload = {"ok": False, "error": str(exc)}
        if isinstance(exc, DelegationValidationRejected):
            payload["goal_acceptance_validation_failure"] = exc.failure
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1
