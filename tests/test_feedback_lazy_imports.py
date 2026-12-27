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


def test_importing_feedback_defers_reward_rendering_file_lock_paths_and_registry() -> None:
    result = _run_fresh(
        """
import json, sys
from loopx import feedback

validated = feedback.validate_goal_id("demo-goal-1")
forbidden = [
    "loopx.control_plane.actor_identity",
    "loopx.control_plane.runtime.reward_rendering",
    "loopx.control_plane.runtime.time",
    "loopx.file_lock",
    "loopx.paths",
    "loopx.registry",
    "loopx.history",
]
print(json.dumps({
    "validated": validated,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["validated"] == "demo-goal-1"
    assert result["loaded_forbidden"] == []


def test_feedback_lazy_exports_preserve_exact_identity() -> None:
    from loopx import feedback
    from loopx.control_plane.runtime import reward_rendering

    assert feedback.validate_public_safe_text is reward_rendering.validate_public_safe_text
    assert feedback.render_reward_markdown is reward_rendering.render_reward_markdown
    assert feedback.LESSON_KINDS is reward_rendering.LESSON_KINDS
    assert feedback.REWARD_VALUES is reward_rendering.REWARD_VALUES
