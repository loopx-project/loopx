from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..capabilities.configuration_backup import capture_configuration_backup, compare_configuration_backups, restore_configuration_backup, verify_configuration_backup
from ..history import load_registry
from ..paths import resolve_runtime_root


def register_configuration_backup(subparsers, add_format):
    parser = subparsers.add_parser("configuration-backup", help="Back up machine and source-owned Goal configuration; restore into an isolated checkpoint.")
    commands = parser.add_subparsers(dest="configuration_backup_command", required=True)
    export = commands.add_parser("export")
    add_format(export)
    export.add_argument("--goal-id", action="append", help="Select Goal ids; omit to capture all Goals in the invoked registry.")
    export.add_argument("--output", required=True)
    export.add_argument("--execute", action="store_true")
    compare = commands.add_parser("compare", help="Compare two verified configuration snapshots without changing live settings.")
    add_format(compare)
    compare.add_argument("--before", required=True)
    compare.add_argument("--after", required=True)
    for name in ("verify", "restore"):
        command = commands.add_parser(name)
        add_format(command)
        command.add_argument("--input", required=True)
        if name == "restore":
            command.add_argument("--destination", required=True)
            command.add_argument("--expected-sha256", required=True)
            command.add_argument("--execute", action="store_true")


def render_configuration_backup(payload):
    if payload.get("status") == "compared":
        from .configuration_backup_compare import render_configuration_comparison
        return render_configuration_comparison(payload)
    return "\n".join(["# Configuration Backup", ""] + [f"- {key}: `{payload[key]}`" for key in
        ("ok", "status", "sha256", "goal_count", "machine_configuration_present", "written", "readback_verified", "activation_performed", "error") if key in payload]) + "\n"


def _require_non_empty_path(value: str | Path, flag: str) -> Path:
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must be a non-empty path")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} could not expand home directory: {exc}") from exc


def _validate_path_ancestors(path: Path, flag: str) -> None:
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.exists():
            raise ValueError(f"{flag} parent must not be a broken symbolic link")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"{flag} parent must be a directory, not a regular file")


def _validate_dir_candidate(path: Path, flag: str) -> Path:
    _validate_path_ancestors(path, flag)
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{flag} must not be a broken symbolic link")
    if path.exists() and not path.is_dir():
        raise ValueError(f"{flag} must be a directory path, not a regular file")
    return path


def _validate_file_candidate(path: Path, flag: str) -> Path:
    _validate_path_ancestors(path, flag)
    if path.is_symlink() and not path.exists():
        raise ValueError(f"{flag} must not be a broken symbolic link")
    if path.exists() and path.is_dir():
        raise ValueError(f"{flag} must be a file path, not a directory")
    return path


def _resolve_export_runtime_root(
    registry_path: Path, runtime_root_arg: str | None
) -> Path:
    expanded_registry = _require_non_empty_path(registry_path, "--registry")
    _validate_path_ancestors(expanded_registry, "--registry")
    if expanded_registry.is_symlink() and not expanded_registry.exists():
        raise FileNotFoundError(f"registry path is a broken symlink: {registry_path}")
    if runtime_root_arg is not None:
        _validate_dir_candidate(
            _require_non_empty_path(runtime_root_arg, "--runtime-root"),
            "--runtime-root",
        )
    registry = load_registry(registry_path) if expanded_registry.exists() else {}
    if runtime_root_arg is None:
        raw_common = registry.get("common_runtime_root")
        if raw_common is not None and (
            not isinstance(raw_common, str) or not raw_common.strip()
        ):
            raise ValueError("registry common_runtime_root must be a non-empty path")
    resolved = resolve_runtime_root(
        registry, runtime_root_arg, registry_path=registry_path
    )
    return _validate_dir_candidate(resolved, "--runtime-root")


def _read_json_file(value: str, flag: str) -> Any:
    path = _validate_file_candidate(_require_non_empty_path(value, flag), flag)
    return json.loads(path.read_text(encoding="utf-8"))


def handle_configuration_backup(args, *, registry_path, print_payload, output_format):
    try:
        if args.configuration_backup_command == "export":
            path = _validate_file_candidate(
                _require_non_empty_path(args.output, "--output"), "--output"
            )
            if args.goal_id and any(not str(item).strip() for item in args.goal_id):
                raise ValueError("--goal-id must be non-empty")
            runtime = _resolve_export_runtime_root(registry_path, args.runtime_root)
            backup = capture_configuration_backup(registry_path=registry_path, runtime_root=runtime, goal_ids=args.goal_id)
            payload = {**verify_configuration_backup(backup), "status": "preview", "written": False}
            if args.execute:
                # Keep backups immutable, including dangling symlink destinations.
                path.parent.mkdir(parents=True, exist_ok=True)
                stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
                staging = Path(stream.name)
                try:
                    with stream:
                        stream.write(json.dumps(backup, ensure_ascii=False, indent=2) + "\n")
                        stream.flush()
                        os.fsync(stream.fileno())
                    # Publish only after closing the file: Windows cannot unlink
                    # an open staging file, and the hard link never replaces a peer.
                    os.link(staging, path)
                finally:
                    staging.unlink(missing_ok=True)
                if json.loads(path.read_text(encoding="utf-8")) != backup:
                    raise RuntimeError("configuration backup export readback mismatch")
                payload.update(status="exported", written=True)
        elif args.configuration_backup_command == "compare":
            before = _read_json_file(args.before, "--before")
            after = _read_json_file(args.after, "--after")
            payload = compare_configuration_backups(before, after)
        else:
            backup = _read_json_file(args.input, "--input")
            if args.configuration_backup_command == "verify":
                payload = verify_configuration_backup(backup)
            else:
                destination = _validate_dir_candidate(
                    _require_non_empty_path(args.destination, "--destination"),
                    "--destination",
                )
                if not str(args.expected_sha256).strip():
                    raise ValueError("--expected-sha256 must not be empty")
                payload = restore_configuration_backup(
                    backup,
                    destination=destination,
                    expected_sha256=args.expected_sha256,
                    execute=args.execute,
                )
    except Exception as exc:
        payload = {"ok": False, "error": str(exc), "activation_performed": False}
    print_payload(payload, output_format(args), render_configuration_backup)
    return 0 if payload.get("ok") else 1
