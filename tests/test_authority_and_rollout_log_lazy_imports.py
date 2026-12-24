from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_authority_and_rollout_event_log_defers_heavy_modules() -> None:
    result = _run_fresh(
        """
import json, sys
from pathlib import Path
from loopx import authority, rollout_event_log

summary = authority.authority_registry_summary({})
log_path = rollout_event_log.rollout_event_log_path(Path("/tmp/demo-runtime"), "g1")
forbidden = [
    "loopx.control_plane.projects.registry_codec",
    "loopx.control_plane.runtime.time",
    "loopx.public_safe_text",
    "loopx.file_lock",
]
print(json.dumps({
    "has_summary": isinstance(summary, dict),
    "kind_count": len(rollout_event_log.ROLLOUT_EVENT_KINDS),
    "log_name": log_path.name,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["has_summary"] is True
    assert result["kind_count"] >= 10
    assert result["log_name"] == "rollout-event-log.jsonl"
    assert result["loaded_forbidden"] == []


def test_authority_and_rollout_event_log_lazy_wrappers_remain_compatible() -> None:
    from loopx import authority, public_safe_text, rollout_event_log

    assert authority.TEXT_OWNER_CATEGORIES == public_safe_text.TEXT_OWNER_CATEGORIES
    assert callable(rollout_event_log.exclusive_cross_runtime_file_lock)
    authority.validate_public_safe_text("project_material.note", "ordinary public prose")
    stamp = authority.now_local_iso(timespec="microseconds")
    assert isinstance(stamp, str) and "." in stamp
    from unittest.mock import create_autospec
    import pytest

    spec_lock = create_autospec(rollout_event_log.exclusive_cross_runtime_file_lock)
    with pytest.raises(TypeError):
        spec_lock()
