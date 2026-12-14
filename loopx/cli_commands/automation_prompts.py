"""One reviewed migration; subsequent runtime upgrades need no host-store write."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

from loopx.control_plane.heartbeat.automation_upgrade import (
    SCHEMA, _atomic, apply_offline, build_plan, recover_offline,
)
from loopx.upgrade import codex_home
from loopx.control_plane.heartbeat.installed_prompt_update import require_closed_app as _require_offline


def register_automation_prompts(subparsers, add_format) -> None:
    parser = subparsers.add_parser("automation-prompts", help="Preview and migrate existing Codex heartbeats to live LoopX rules.")
    add_format(parser)
    parser.add_argument("action", choices=("plan", "apply", "recover", "rollback", "sync-installed"))
    parser.add_argument("--codex-home", help="One explicit host home; never discovers or migrates other homes.")
    parser.add_argument("--plan-file", help="Private reviewed plan file; plan saves it, apply reads it.")
    parser.add_argument("--automation-id", action="append", default=[])
    parser.add_argument("--cli-bin", default="loopx", help="Stable installed executable; choose a canary binary for a single-task trial.")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--offline", action="store_true", help="Acknowledge the Codex App is closed; use its automation API while running.")


def _expand_path(value: str | Path, flag: str) -> Path:
    text = str(value)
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


def _resolve_codex_home(raw: str | Path | None) -> Path:
    candidate = (
        _expand_path(raw, "--codex-home")
        if raw is not None
        else codex_home().expanduser()
    )
    return _validate_resolved_path(candidate, "--codex-home", expect_dir=True).resolve()


def _resolve_plan_file(raw: str | Path) -> Path:
    return _validate_resolved_path(_expand_path(raw, "--plan-file"), "--plan-file", expect_dir=False)


def _load_json_object(path: Path, flag: str) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{flag} must contain a JSON object")
    return payload


def _validate_entries(payload: dict[str, Any], *, require_present: bool) -> list[dict[str, Any]]:
    raw_entries = payload.get("entries")
    if raw_entries is None and not require_present:
        return []
    if not isinstance(raw_entries, list) or any(
        not isinstance(entry, dict) or not isinstance(entry.get("automation_id"), str)
        for entry in raw_entries
    ):
        raise ValueError("--plan-file entries must be a list of automation objects")
    return raw_entries


def run(args: argparse.Namespace, registry: Path) -> dict[str, Any]:
    if not str(args.cli_bin).strip():
        raise ValueError("--cli-bin must not be empty")
    if any(not str(item).strip() for item in (args.automation_id or [])):
        raise ValueError("--automation-id must not be empty")
    if args.runtime_root is not None:
        _validate_resolved_path(
            _expand_path(args.runtime_root, "--runtime-root"),
            "--runtime-root",
            expect_dir=True,
        )
    expanded_registry = _validate_resolved_path(
        _expand_path(registry, "--registry"),
        "--registry",
        expect_dir=False,
    )
    home = _resolve_codex_home(args.codex_home)
    if args.action == "sync-installed":
        from loopx.control_plane.heartbeat.installed_prompt_update import reconcile, snapshot
        if not args.execute:
            return snapshot(registry=expanded_registry, home=home, runtime_root=args.runtime_root, cli_bin=args.cli_bin)
        if args.plan_file is None:
            raise ValueError("sync-installed --execute requires the private pre-update --plan-file")
        plan_file = _resolve_plan_file(args.plan_file)
        before = _load_json_object(plan_file, "--plan-file")
        if args.automation_id:
            entries = _validate_entries(before, require_present=False)
            before["entries"] = [entry for entry in entries
                                 if entry["automation_id"] in args.automation_id]
        return reconcile(before=before, registry=expanded_registry,
                         home=home, runtime_root=args.runtime_root, cli_bin=args.cli_bin)
    if args.action == "plan":
        if args.execute:
            raise ValueError("plan cannot execute")
        output_plan_file = (
            _resolve_plan_file(args.plan_file)
            if args.plan_file is not None
            else None
        )
        payload = build_plan(registry=expanded_registry, home=home, runtime_root=args.runtime_root, cli_bin=args.cli_bin)
        if args.automation_id:
            payload["entries"] = [entry for entry in payload["entries"] if entry["automation_id"] in args.automation_id]
        if output_plan_file is not None:
            _atomic(output_plan_file, json.dumps(payload, ensure_ascii=False, indent=2))
        return payload
    if not args.execute or not args.offline:
        raise ValueError("use the App API, or close the App and explicitly pass --offline --execute")
    _require_offline()
    if args.action in ("recover", "rollback"):
        if not args.automation_id:
            raise ValueError("recovery requires explicit --automation-id")
        return {"ok": True, "results": [recover_offline(home=home, automation_id=identifier,
                rollback=args.action == "rollback") for identifier in args.automation_id]}
    if args.plan_file is None:
        raise ValueError("apply requires a reviewed --plan-file")
    plan_file = _resolve_plan_file(args.plan_file)
    plan = _load_json_object(plan_file, "--plan-file")
    if plan.get("schema_version") != SCHEMA or plan.get("codex_home") != str(home):
        raise ValueError("plan schema or host-home mismatch")
    plan_entries = _validate_entries(plan, require_present=True)
    # Regenerate using current registry/profile inputs: a saved plan is not a
    # license to install stale rules or execute arbitrary prompt text.
    current = {entry["automation_id"]: entry for entry in build_plan(
        registry=expanded_registry, home=home, runtime_root=args.runtime_root, cli_bin=args.cli_bin)["entries"]}
    results = []
    for entry in plan_entries:
        identifier = entry["automation_id"]
        if args.automation_id and identifier not in args.automation_id:
            continue
        if entry["status"] != "adoption_required":
            continue
        now = current.get(identifier)
        if not now or any(now.get(key) != entry.get(key) for key in
                          ("prompt_sha256", "source_sha256", "desired_prompt", "target_thread_id")):
            results.append({"automation_id": identifier, "ok": False, "status": "preview_stale"})
            continue
        try:
            results.append(apply_offline(home=home, automation_id=identifier,
                expected_prompt_sha256=entry["prompt_sha256"], desired_prompt=entry["desired_prompt"],
                expected_source_sha256=entry["source_sha256"],
                expected_database=plan.get("database_name", "codex-dev.db")))
        except (ValueError, OSError, sqlite3.Error) as error:
            results.append({"automation_id": identifier, "ok": False, "status": "failed", "reason": str(error)})
    return {"ok": all(item["ok"] for item in results), "results": results,
            "scope": "per-automation commit; other automations and sessions unchanged"}


def render(payload: dict) -> str:
    return "# Automation prompt upgrade\n\n```json\n" + json.dumps(payload, ensure_ascii=False, indent=2) + "\n```"
