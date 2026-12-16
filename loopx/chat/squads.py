"""Private, immutable Goal steward presets. Never store execution bindings or grant access."""

import hashlib
import json
from pathlib import Path

from ..file_lock import exclusive_file_lock, write_json_atomic


def _text(value, limit, *, optional=False):
    if not isinstance(value, str) or (not optional and not value.strip()) or len(value) > limit or "\0" in value:
        raise ValueError("invalid squad text")
    return value.strip()


def _snapshot(name, source, coordinator, budget, members):
    if not isinstance(members, list) or not 1 <= len(members) <= 12:
        raise ValueError("a squad requires 1 to 12 members")
    if type(budget) is not int or not 0 < budget <= 2147483647:
        raise ValueError("invalid squad budget")
    rows = []
    for member in members:
        if not isinstance(member, dict) or set(member) != {"agent_id", "role", "lesson"}:
            raise ValueError("invalid squad member")
        rows.append({
            "agent_id": _text(member["agent_id"], 160),
            "role": _text(member["role"], 160, optional=True),
            "lesson": _text(member["lesson"], 600, optional=True),
        })
    if len({m["agent_id"] for m in rows}) != len(rows):
        raise ValueError("duplicate squad member")
    payload = {"name": _text(name, 60), "source_goal": _text(source, 200),
               "coordinator": _text(coordinator, 160), "budget": budget, "members": rows}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return {"id": digest, **payload}


def _load(path: Path) -> list[dict]:
    if not path.exists():
        return []
    if path.stat().st_size > 1_000_000:
        raise ValueError("squad library too large")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("version") != 1:
        raise ValueError("invalid squad library")
    items = record.get("items")
    if not isinstance(items, list) or len(items) > 20:
        raise ValueError("invalid squad library")
    for item in items:
        if not isinstance(item, dict) or item != _snapshot(
            item.get("name"), item.get("source_goal"), item.get("coordinator"),
            item.get("budget"), item.get("members"),
        ):
            raise ValueError("invalid squad revision")
    return items


def _check_members(item, directory):
    if {m["agent_id"] for m in item["members"]} != {m["agent_id"] for m in directory["bindings"]}:
        raise ValueError("squad members differ from authorized Goal members")


def library(root: Path, body, *, source, settings, directory=None):
    path = root / "steward-squads.json"
    operation = body["operation"]
    with exclusive_file_lock(path):
        items = _load(path)
        if operation == "list_squads" and set(body) == {"operation"}:
            return items
        if operation == "save_squad" and set(body) == {"operation", "name", "members"}:
            item = _snapshot(body["name"], source, settings.get("agent_id"),
                             settings.get("token_budget"), body["members"])
            _check_members(item, directory)
            if item in items:
                return items
            if len(items) >= 20:
                raise ValueError("squad library is full")
            items.insert(0, item)
        elif operation == "delete_squad" and set(body) == {"operation", "squad_id"}:
            items = [item for item in items if item["id"] != body["squad_id"]]
        else:
            raise ValueError("invalid squad operation")
        if len(json.dumps(items, ensure_ascii=False).encode()) > 990_000:
            raise ValueError("squad library too large")
        write_json_atomic(path, {"version": 1, "items": items}, mode=0o600, directory_mode=0o700, indent=None)
        return items


def for_start(root: Path, squad_id, settings, prior, directory):
    item = next((row for row in _load(root / "steward-squads.json") if row["id"] == squad_id), None)
    if not item or item["coordinator"] != settings["agent_id"]:
        raise ValueError("squad unavailable for this coordinator")
    if prior.get("agent_id") != settings["agent_id"] or prior.get("config_digest") != settings["config_digest"]:
        raise ValueError("execution bindings changed; configure and review the current members")
    _check_members(item, directory)
    return item
