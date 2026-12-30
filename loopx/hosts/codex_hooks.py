"""Install the Codex App delta lifecycle without changing native hook trust."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import sys
import tomllib
from typing import Any

from ..command_invocation import resolve_command_path, validate_cli_bin
from ..paths import DEFAULT_PROJECT_REGISTRY
from .codex_capabilities import CODEX_APP_HOST_CAPABILITIES
from .slash_command_config_io import write_json_atomic


def _handler(cli: str) -> dict[str, Any]:
    # Codex shares the user hook file across clients. Avoid starting LoopX in
    # unrelated workspaces and let the CLI resolve the project's machine route.
    command = shlex.join([
        validate_cli_bin(cli), "--format", "json", "quota", "context-hook", "--codex-app", "--delta-hook-only",
    ])
    guard = 'test ! -f "${LOOPX_REGISTRY:-' + str(DEFAULT_PROJECT_REGISTRY) + '}" || exec '
    return {"hooks": [{"type": "command", "command": guard + command, "timeout": 10}]}


def _launcher(cli_bin: str) -> str:
    # Keep the stable shim, not a versioned release or a GUI-dependent PATH.
    if cli_bin == "loopx":
        shim = os.environ.get("LOOPX_CLI_SHIM") or sys.argv[0]
        if Path(shim).name == "loopx" and Path(shim).is_file():
            return str(Path(shim).absolute())
    path = resolve_command_path(cli_bin)
    return str(path.absolute()) if path else cli_bin


def _has_context_hook(groups: list[Any]) -> bool:
    for group in groups:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            raise ValueError("invalid Codex hook group")
        for handler in group["hooks"]:
            if not isinstance(handler, dict):
                raise ValueError("invalid Codex hook")
            command = handler.get("command")
            if isinstance(command, str):
                tokens = shlex.split(command)
                if ("quota", "context-hook") in zip(tokens, tokens[1:]):
                    return True
    return False


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate keys in Codex hooks")
    return result


def sync_codex_context_hooks(path: Path, *, cli_bin: str, execute: bool, uninstall: bool) -> str:
    """Manage only exact groups recorded by this installer, preserving user overrides."""
    marker = path.with_name(".loopx-codex-context-v1.json")
    config = path.with_name("config.toml")
    events = CODEX_APP_HOST_CAPABILITIES.hook_events
    if path.is_symlink() or marker.is_symlink():
        return "skipped_user_file"
    try:
        raw = json.loads(path.read_bytes(), object_pairs_hook=_unique_keys) if path.exists() else {}
        if not isinstance(raw, dict) or not isinstance(raw.setdefault("hooks", {}), dict):
            return "blocked_invalid_codex_hooks"
        hooks = raw["hooks"]
        previous = None
        if marker.exists():
            prior = json.loads(marker.read_bytes(), object_pairs_hook=_unique_keys)
            if not isinstance(prior, dict) or set(prior) != {"cli_bin"} or not isinstance(prior["cli_bin"], str):
                return "skipped_user_file"
            previous = _handler(prior["cli_bin"])
        if uninstall and previous is None:
            return "absent"
        cli = _launcher(cli_bin) if not uninstall else None
        desired = _handler(cli) if cli else None
        inline = {}
        if not uninstall and config.is_file():
            inline = tomllib.loads(config.read_text(encoding="utf-8")).get("hooks", {})
        changed = False
        for event in events:
            groups = hooks.get(event, [])
            if not isinstance(groups, list) or not isinstance(inline, dict):
                return "blocked_invalid_codex_hooks"
            owned = previous is not None and groups.count(previous) == 1
            if uninstall:
                if owned:
                    groups.remove(previous)
                    if not groups:
                        del hooks[event]
                    changed = True
                continue
            # A hand-edited, removed or separately configured hook wins.
            if ((previous is not None and not owned)
                    or _has_context_hook(inline.get(event, []))
                    or _has_context_hook([group for group in groups if group != previous])):
                return "skipped_user_file"
            if not owned:
                hooks.setdefault(event, []).append(desired)
                changed = True
            elif previous != desired:
                groups[groups.index(previous)] = desired
                changed = True
    except (OSError, ValueError, TypeError):
        return "blocked_invalid_codex_hooks"
    if not changed:
        return "absent" if uninstall else "unchanged"
    if not execute:
        return "would_retire" if uninstall else "would_write"
    write_json_atomic(path, raw)
    if uninstall:
        marker.unlink()
        return "retired"
    write_json_atomic(marker, {"cli_bin": cli})
    return "updated" if previous else "created"
