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


def _lesson_key(item, member) -> str:
    """The same method is shared only across matching named squad, member and role."""
    return hashlib.sha256(json.dumps([item["name"], member], sort_keys=True).encode()).hexdigest()


def _present(items, paused):
    rows = []
    for item in items:
        disabled = sorted(m["agent_id"] for m in item["members"] if m["lesson"] and _lesson_key(item, m) in paused)
        rows.append({**item, "paused_agents": disabled} if disabled else item)
    return rows


def _load(path: Path) -> tuple[list[dict], set[str]]:
    if not path.exists():
        return [], set()
    if path.stat().st_size > 1_000_000:
        raise ValueError("squad library too large")
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict) or record.get("version") not in (1, 2):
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
    raw = record.get("paused") if record["version"] == 2 else []
    known = {_lesson_key(s, m) for s in items for m in s["members"] if m["lesson"]}
    if not isinstance(raw, list) or not all(isinstance(key, str) and key in known for key in raw):
        raise ValueError("invalid paused lessons")
    return items, set(raw)


def _check_members(item, directory):
    if {m["agent_id"] for m in item["members"]} != {m["agent_id"] for m in directory["bindings"]}:
        raise ValueError("squad members differ from authorized Goal members")


def library(root: Path, body, *, source, settings, directory=None):
    path = root / "steward-squads.json"
    operation = body["operation"]
    with exclusive_file_lock(path):
        items, paused = _load(path)
        if operation == "list_squads" and set(body) == {"operation"}:
            return _present(items, paused)
        if operation == "save_squad" and set(body) == {"operation", "name", "members"}:
            item = _snapshot(body["name"], source, settings.get("agent_id"),
                             settings.get("token_budget"), body["members"])
            _check_members(item, directory)
            if item in items:
                return _present(items, paused)
            if len(items) >= 20:
                raise ValueError("squad library is full")
            items.insert(0, item)
        elif operation == "set_lesson_paused" and set(body) == {"operation", "squad_id", "agent_id", "paused"}:
            item = next((s for s in items if s["id"] == body["squad_id"]), None)
            if not item or type(body["paused"]) is not bool:
                raise ValueError("invalid squad lesson selection")
            member = next((m for m in item["members"] if m["agent_id"] == body["agent_id"]), None)
            if not member or not member["lesson"]:
                raise ValueError("no lesson for this member")
            key = _lesson_key(item, member)
            if body["paused"]:
                paused.add(key)
            else:
                paused.discard(key)
        elif operation == "delete_squad" and set(body) == {"operation", "squad_id"}:
            items = [item for item in items if item["id"] != body["squad_id"]]
        else:
            raise ValueError("invalid squad operation")
        paused.intersection_update(_lesson_key(s, m) for s in items for m in s["members"] if m["lesson"])
        record = {"version": 2, "items": items, "paused": sorted(paused)} if paused else {"version": 1, "items": items}
        if len(json.dumps(record, ensure_ascii=False).encode()) > 999_900:
            raise ValueError("squad library too large")
        write_json_atomic(path, record, mode=0o600, directory_mode=0o700, indent=None)
        return _present(items, paused)


def for_start(root: Path, squad_id, settings, prior, directory, *, paused_agents):
    items, paused = _load(root / "steward-squads.json")
    item = next((row for row in _present(items, paused) if row["id"] == squad_id), None)
    if not item or item["coordinator"] != settings["agent_id"]:
        raise ValueError("squad unavailable for this coordinator")
    if prior.get("agent_id") != settings["agent_id"] or prior.get("config_digest") != settings["config_digest"]:
        raise ValueError("execution bindings changed; configure and review the current members")
    _check_members(item, directory)
    # The caller attests to a preview. Only the library determines which text is sent.
    disabled = item.get("paused_agents", [])
    if paused_agents != disabled:
        raise ValueError("lesson selection changed; reload the template before starting")
    if disabled:
        return {**item, "members": [
            {**m, "lesson": ""} if m["agent_id"] in disabled else m for m in item["members"]
        ]}
    return item
