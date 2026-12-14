from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path

from ..chat.endpoints import AgentEndpointRegistry
from ..history import load_registry
from ..paths import resolve_runtime_root


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
AddFormat = Callable[[argparse.ArgumentParser], None]


def register_chat_endpoint_command(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    parser = subparsers.add_parser(
        "chat-endpoint",
        help="Manage owner-local ACP Agent bindings used by LoopX Chat.",
    )
    add_subcommand_format(parser)
    parser.add_argument(
        "action", choices=("list", "add", "remove", "inspect-steward")
    )
    parser.add_argument(
        "--config", help="Private JSON endpoint definition used by the add action."
    )
    parser.add_argument("--agent-id", help="Custom Agent id used by the remove action.")


def _require_non_empty_text(raw: str, *, flag: str) -> str:
    stripped = raw.strip()
    if not stripped:
        raise ValueError(f"{flag} must not be blank")
    return stripped


def _expand_path(raw: str, *, flag: str) -> Path:
    text = _require_non_empty_text(raw, flag=flag)
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"invalid {flag}: {exc}") from exc


def _validate_runtime_root_dir(path: Path) -> Path:
    if path.is_symlink() and not path.is_dir():
        raise ValueError(
            f"runtime_root must be a directory, not a non-directory or broken symlink: {path}"
        )
    if path.exists() and not path.is_dir():
        raise ValueError(f"runtime_root must be a directory, not a file: {path}")
    for parent in path.parents:
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"runtime_root parent must be a directory: {parent}")
    return path


def _resolve_chat_endpoint_runtime_root(
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> Path:
    if runtime_root_arg is not None:
        expanded = _expand_path(runtime_root_arg, flag="--runtime-root")
        if expanded.is_symlink() and not expanded.is_dir():
            raise ValueError(
                f"--runtime-root must be a directory, not a non-directory or broken symlink: {expanded}"
            )
        resolved = resolve_runtime_root(
            {},
            str(expanded),
            registry_path=registry_path,
        )
        return _validate_runtime_root_dir(resolved)

    if registry_path.is_symlink() and not registry_path.exists():
        raise ValueError(f"registry symlink is broken: {registry_path}")
    registry = load_registry(registry_path) if registry_path.exists() else {}
    raw_common = registry.get("common_runtime_root")
    if raw_common is not None:
        if not isinstance(raw_common, str):
            raise ValueError("registry common_runtime_root must be a string path")
        expanded_common = _expand_path(raw_common, flag="registry common_runtime_root")
        if expanded_common.is_symlink() and not expanded_common.is_dir():
            raise ValueError(
                f"registry common_runtime_root must be a directory, not a non-directory or broken symlink: {expanded_common}"
            )
        registry = {**registry, "common_runtime_root": str(expanded_common)}
    resolved = resolve_runtime_root(
        registry,
        None,
        registry_path=registry_path,
    )
    return _validate_runtime_root_dir(resolved)


def handle_chat_endpoint_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    print_payload: PrintPayload,
) -> int:
    try:
        if args.action != "add" and args.config is not None:
            raise ValueError("--config is only valid for chat-endpoint add")
        if args.action != "remove" and args.agent_id is not None:
            raise ValueError("--agent-id is only valid for chat-endpoint remove")
        runtime_root = _resolve_chat_endpoint_runtime_root(
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
        )
        endpoints = AgentEndpointRegistry(runtime_root / "chat")
        if args.action == "add":
            if args.config is None:
                raise ValueError("--config is required for chat-endpoint add")
            config_path = _expand_path(args.config, flag="--config").resolve()
            definition = json.loads(config_path.read_text(encoding="utf-8"))
            if not isinstance(definition, dict):
                raise ValueError("Agent endpoint config must be a JSON object")
            endpoint = endpoints.upsert(definition)
            payload: dict[str, object] = {
                "ok": True,
                "schema_version": "loopx_chat_endpoint_binding_v1",
                "action": "added",
                "endpoint": endpoint.public_summary(),
            }
        elif args.action == "remove":
            if args.agent_id is None:
                raise ValueError("--agent-id is required for chat-endpoint remove")
            agent_id = _require_non_empty_text(args.agent_id, flag="--agent-id")
            deleted = endpoints.delete(agent_id)
            payload = {
                "ok": deleted,
                "schema_version": "loopx_chat_endpoint_binding_v1",
                "action": "removed" if deleted else "not_found",
                "agent_id": agent_id,
            }
        elif args.action == "inspect-steward":
            from ..capabilities.steward_executor import (
                load_effective_steward_executor_defaults,
            )
            from ..chat_manager import manager_channel_binding, manager_channel_session
            from ..chat_store import ChatSessionStore
            from ..control_plane.operator_provider import (
                operator_credential_source,
                operator_provider_environ,
            )

            store = ChatSessionStore(runtime_root)
            payload = {
                "ok": True,
                "schema_version": "loopx_steward_executor_readback_v0",
                "binding": manager_channel_binding(
                    operator_provider_environ(runtime_root),
                    machine_defaults=load_effective_steward_executor_defaults(
                        runtime_root
                    ),
                    session=manager_channel_session(store),
                    credential_source=operator_credential_source(runtime_root),
                ),
            }
        else:
            payload = {
                "ok": True,
                "schema_version": "loopx_chat_endpoint_list_v1",
                "endpoints": [
                    endpoint.public_summary() for endpoint in endpoints.list()
                ],
            }
    except Exception as exc:
        payload = {
            "ok": False,
            "schema_version": "loopx_chat_endpoint_binding_v1",
            "error": str(exc),
        }
    print_payload(
        payload,
        args.format,
        lambda item: json.dumps(item, ensure_ascii=False, indent=2),
    )
    return 0 if payload.get("ok") else 1
