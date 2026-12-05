from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from ..capabilities.configuration_backup import capture_configuration_backup, compare_configuration_backups, restore_configuration_backup, verify_configuration_backup
from ..control_plane.effect_runtime import effect_runtime_request_scope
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


@effect_runtime_request_scope()
def handle_configuration_backup(args, *, registry_path, print_payload, output_format):
    try:
        if args.configuration_backup_command == "export":
            runtime = resolve_runtime_root(load_registry(registry_path) if registry_path.exists() else {}, args.runtime_root, registry_path=registry_path)
            backup = capture_configuration_backup(registry_path=registry_path, runtime_root=runtime, goal_ids=args.goal_id)
            payload = {**verify_configuration_backup(backup), "status": "preview", "written": False}
            if args.execute:
                path = Path(args.output).expanduser()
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
            before = json.loads(Path(args.before).expanduser().read_text(encoding="utf-8"))
            after = json.loads(Path(args.after).expanduser().read_text(encoding="utf-8"))
            payload = compare_configuration_backups(before, after)
        else:
            backup = json.loads(Path(args.input).expanduser().read_text(encoding="utf-8"))
            payload = (verify_configuration_backup(backup) if args.configuration_backup_command == "verify" else
                restore_configuration_backup(backup, destination=Path(args.destination).expanduser(), expected_sha256=args.expected_sha256, execute=args.execute))
    except Exception as exc:
        payload = {"ok": False, "error": str(exc), "activation_performed": False}
    print_payload(payload, output_format(args), render_configuration_backup)
    return 0 if payload.get("ok") else 1
