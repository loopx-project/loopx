"""Local squad storage and typed Core calls. Only the host can read or commit this file."""

import json
from pathlib import Path

from ..control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..file_lock import exclusive_file_lock, write_json_atomic


def core(method: str, **params):
    try:
        return effect_runtime_result(f"collaboration.{method}", params)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc


def _read(path: Path):
    if not path.exists():
        return {"version": 1, "items": []}
    if path.stat().st_size > 1_000_000:
        raise ValueError("squad library too large")
    return json.loads(path.read_text(encoding="utf-8"))


def _plan(path, intent, body, settings, directory, **context):
    return core("squad.library", intent=intent, body=body, library=_read(path),
                settings={k: settings.get(k) for k in ("agent_id", "config_digest", "token_budget")},
                agents=[b["agent_id"] for b in directory["bindings"]] if directory else [],
                **context)


def library(root: Path, body, *, source, settings, directory=None):
    path = root / "steward-squads.json"
    with exclusive_file_lock(path):
        result = _plan(path, "library", body, settings, directory, source=source)
        if "write" in result:
            record = result["write"]
            if len(json.dumps(record, ensure_ascii=False).encode()) > 999_900:
                raise ValueError("squad library too large")
            write_json_atomic(path, record, mode=0o600, directory_mode=0o700, indent=None)
        return result["items"]


def for_start(root: Path, squad_id, settings, prior, directory, *, paused_agents):
    return _plan(root / "steward-squads.json", "start",
                 {"squad_id": squad_id, "paused_agents": paused_agents}, settings, directory,
                 prior={k: prior.get(k) for k in ("agent_id", "config_digest")})["squad"]
