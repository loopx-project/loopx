from __future__ import annotations

import json
from pathlib import Path
import subprocess

from loopx.control_plane.effect_runtime import effect_runtime_result


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_python_bridge_calls_ts_git_turn_snapshot_handlers(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "app.txt").write_text("line1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial")

    base = effect_runtime_result("chat.turn.git_baseline", {"work_dir": str(repo)})
    assert isinstance(base, dict) and base.get("baseline") is not None

    (repo / "app.txt").write_text("line1\nline2\n", encoding="utf-8")
    res = effect_runtime_result("chat.turn.git_changes", {"baseline": base["baseline"]})
    changes = res.get("git_changes") if isinstance(res, dict) else None
    assert isinstance(changes, dict)
    assert changes["branch"] == "main"
    assert changes["total_files"] == 1
    assert changes["added"] == 1
    assert changes["removed"] == 0
    assert str(tmp_path) not in json.dumps(changes)
