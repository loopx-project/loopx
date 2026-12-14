"""CLI argument and path validation helpers for `loopx lark-inbox`."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from ..paths import registry_project_root, validate_goal_id_path_segment


def require_non_blank_text(value: str | None, flag: str) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    if not stripped:
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    return stripped


def expand_non_blank_path(value: str | Path | None, flag: str) -> Path | None:
    if value is None:
        return None
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory expansion failed") from exc


def require_directory_candidate(path: Path, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} must not be a broken symlink")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{label} must be a directory")
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.exists():
            raise ValueError(f"{label} must not traverse a broken symlink")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"{label} must be a directory")
    return path


def require_file_candidate(path: Path, label: str) -> Path:
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{label} must not be a broken symlink")
    if path.exists() and path.is_dir():
        raise ValueError(f"{label} must be a file, not a directory")
    require_directory_candidate(path.parent, f"{label} parent")
    return path


def validate_runtime_root_override(
    runtime_root_arg: str | None, *, registry_path: Path
) -> str | None:
    if runtime_root_arg is None:
        return None
    expanded = expand_non_blank_path(runtime_root_arg, "--runtime-root")
    assert expanded is not None
    anchored = (
        expanded
        if expanded.is_absolute()
        else registry_project_root(registry_path) / expanded
    )
    require_directory_candidate(anchored, "--runtime-root")
    return str(anchored)


def validate_card_templates_cli_inputs(args: argparse.Namespace) -> dict[str, Any]:
    action = str(args.card_template_action)
    if action == "list":
        unsupported = [
            flag
            for flag, attr in (
                ("--template", "template"),
                ("--payload-file", "payload_file"),
                ("--payload-json", "payload_json"),
                ("--out", "out"),
            )
            if getattr(args, attr, None) is not None
        ]
        if unsupported:
            raise ValueError(
                f"card-templates list does not accept {', '.join(unsupported)}"
            )
        return {"action": action, "include_examples": bool(args.include_examples)}

    if action == "describe":
        unsupported = [
            flag
            for flag, present in (
                ("--include-examples", bool(getattr(args, "include_examples", False))),
                ("--payload-file", getattr(args, "payload_file", None) is not None),
                ("--payload-json", getattr(args, "payload_json", None) is not None),
                ("--out", getattr(args, "out", None) is not None),
            )
            if present
        ]
        if unsupported:
            raise ValueError(
                f"card-templates describe does not accept {', '.join(unsupported)}"
            )
        template_id = require_non_blank_text(getattr(args, "template", None), "--template")
        if template_id is None:
            raise ValueError("card-templates describe requires --template")
        return {"action": action, "template_id": template_id}

    if bool(getattr(args, "include_examples", False)):
        raise ValueError("card-templates render does not accept --include-examples")
    template_id = require_non_blank_text(getattr(args, "template", None), "--template")
    if template_id is None:
        raise ValueError("card-templates render requires --template")

    raw_payload_file = getattr(args, "payload_file", None)
    raw_payload_json = getattr(args, "payload_json", None)
    if raw_payload_file is not None and raw_payload_json is not None:
        raise ValueError("pass only one of --payload-file or --payload-json")
    if raw_payload_file is None and raw_payload_json is None:
        raise ValueError(
            "card-templates render requires --payload-file or --payload-json"
        )

    payload_file: Path | str | None = None
    if raw_payload_file is not None:
        if str(raw_payload_file) == "-":
            payload_file = "-"
        else:
            expanded_payload = expand_non_blank_path(raw_payload_file, "--payload-file")
            assert expanded_payload is not None
            payload_file = require_file_candidate(expanded_payload, "--payload-file")

    payload_json: str | None = None
    if raw_payload_json is not None:
        payload_json = require_non_blank_text(raw_payload_json, "--payload-json")

    out_path: Path | None = None
    raw_out = getattr(args, "out", None)
    if raw_out is not None:
        expanded_out = expand_non_blank_path(raw_out, "--out")
        assert expanded_out is not None
        out_path = require_file_candidate(expanded_out, "--out")

    return {
        "action": action,
        "template_id": template_id,
        "payload_file": payload_file,
        "payload_json": payload_json,
        "out_path": out_path,
    }


def validate_lark_inbox_common_inputs(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
) -> str | None:
    raw_registry = getattr(args, "registry", None)
    if raw_registry is not None and not str(raw_registry).strip():
        raise ValueError("--registry must not be empty or whitespace-only")
    validated_runtime_root = validate_runtime_root_override(
        runtime_root_arg, registry_path=registry_path
    )
    if args.lark_inbox_command == "card-templates":
        return validated_runtime_root

    raw_config = getattr(args, "config", None)
    if raw_config is not None:
        expand_non_blank_path(raw_config, "--config")
    raw_project = getattr(args, "project", None)
    if raw_project is not None:
        expanded_project = expand_non_blank_path(raw_project, "--project")
        assert expanded_project is not None
        require_directory_candidate(expanded_project, "--project")
    raw_goal_id = getattr(args, "goal_id", None)
    if raw_goal_id is not None:
        goal_id = require_non_blank_text(raw_goal_id, "--goal-id")
        assert goal_id is not None
        validate_goal_id_path_segment(goal_id)

    for attr, flag in (
        ("agent_id", "--agent-id"),
        ("route_key", "--route-key"),
        ("expect_material_page", "--expect-material-page"),
        ("reviewed_guidance_digest", "--reviewed-guidance-digest"),
        ("start", "--start"),
        ("root_message_id", "--root-message-id"),
        ("chat_id", "--chat-id"),
        ("event_inbox_config", "--event-inbox-config"),
        ("lark_cli_executable", "--lark-cli-executable"),
        ("node_executable", "--node-executable"),
    ):
        raw_value = getattr(args, attr, None)
        if raw_value is not None:
            require_non_blank_text(raw_value, flag)

    raw_message_id = getattr(args, "message_id", None)
    if isinstance(raw_message_id, list):
        for item in raw_message_id:
            require_non_blank_text(item, "--message-id")
    elif raw_message_id is not None:
        require_non_blank_text(raw_message_id, "--message-id")

    if args.lark_inbox_command == "drain":
        limit = getattr(args, "limit", None)
        if limit is not None and int(limit) < 1:
            raise ValueError("--limit must be a positive integer")
    elif args.lark_inbox_command == "history-catch-up":
        page_size = getattr(args, "page_size", None)
        if page_size is not None and int(page_size) < 1:
            raise ValueError("--page-size must be a positive integer")

    return validated_runtime_root
