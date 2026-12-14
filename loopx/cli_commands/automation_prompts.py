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


def _validate_path_ancestors(path: Path, flag: str) -> None:
    for ancestor in path.parents:
        if ancestor.is_symlink() and not ancestor.exists():
            raise ValueError(f"{flag} parent must not be a broken symbolic link")
        if ancestor.exists() and not ancestor.is_dir():
            raise ValueError(f"{flag} parent must be a directory, not a regular file")


def _resolve_codex_home(raw: str | Path | None) -> Path:
    candidate = (
        _expand_path(raw, "--codex-home")
        if raw is not None
        else codex_home().expanduser()
    )
    _validate_path_ancestors(candidate, "--codex-home")
    if candidate.is_symlink() and not candidate.exists():
        raise ValueError("--codex-home must not be a broken symbolic link")
    if candidate.exists() and not candidate.is_dir():
        raise ValueError("--codex-home must be a directory path, not a regular file")
    return candidate.resolve()


def _resolve_plan_file(raw: str | Path) -> Path:
    path = _expand_path(raw, "--plan-file")
    _validate_path_ancestors(path, "--plan-file")
    if path.is_symlink() and not path.exists():
        raise ValueError("--plan-file must not be a broken symbolic link")
    if path.exists() and path.is_dir():
        raise ValueError("--plan-file must be a file path, not a directory")
    return path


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
        runtime_root_path = _expand_path(args.runtime_root, "--runtime-root")
        _validate_path_ancestors(runtime_root_path, "--runtime-root")
        if runtime_root_path.is_symlink() and not runtime_root_path.exists():
            raise ValueError("--runtime-root must not be a broken symbolic link")
        if runtime_root_path.exists() and not runtime_root_path.is_dir():
            raise ValueError("--runtime-root must be a directory path, not a regular file")
    expanded_registry = _expand_path(registry, "--registry")
    _validate_path_ancestors(expanded_registry, "--registry")
    if expanded_registry.is_symlink() and not expanded_registry.exists():
        raise ValueError("--registry must not be a broken symbolic link")
    if expanded_registry.exists() and expanded_registry.is_dir():
        raise ValueError("--registry must be a file path, not a directory")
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
