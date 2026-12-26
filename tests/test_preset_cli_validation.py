from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.presets import PRESET_IDS


def _run_cli(
    args: list[str],
    *,
    tmp_path: Path,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env["HOME"] = str(home)
    env.pop("LOOPX_REGISTRY", None)
    cwd = tmp_path / "cwd"
    cwd.mkdir(exist_ok=True)
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "base_args",
    [
        ["preset", "list"],
        ["preset", "show", PRESET_IDS[0]],
    ],
)
@pytest.mark.parametrize("bad_cli_bin", ["", "   ", "-loopx", "loopx\necho"])
def test_preset_rejects_invalid_cli_bin_in_list_and_show(
    tmp_path: Path,
    base_args: list[str],
    bad_cli_bin: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", *base_args, f"--cli-bin={bad_cli_bin}"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_beginner_preset_picker_v0"
    assert "--cli-bin" in payload["error"]


@pytest.mark.parametrize(
    "base_args",
    [
        ["preset", "list"],
        ["preset", "show", PRESET_IDS[0]],
    ],
)
@pytest.mark.parametrize(
    "flag",
    ["--project", "--goal-id", "--agent-id", "--agent-scope"],
)
@pytest.mark.parametrize("bad_value", ["", "   ", "bad\nvalue"])
def test_preset_rejects_blank_or_control_char_rendered_fields(
    tmp_path: Path,
    base_args: list[str],
    flag: str,
    bad_value: str,
) -> None:
    proc = _run_cli(
        ["--format", "json", *base_args, f"{flag}={bad_value}"],
        tmp_path=tmp_path,
    )
    assert proc.returncode == 1, proc.stderr
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_beginner_preset_picker_v0"
    assert flag in payload["error"]


def test_preset_markdown_error_and_valid_default_render(tmp_path: Path) -> None:
    err_md = _run_cli(
        ["--format", "markdown", "preset", "list", "--cli-bin", "   "],
        tmp_path=tmp_path,
    )
    assert err_md.returncode == 1, err_md.stderr
    assert "Traceback" not in err_md.stderr
    assert "# LoopX beginner preset picker" in err_md.stdout
    assert "- ok: `False`" in err_md.stdout
    assert "--cli-bin" in err_md.stdout

    ok_list = _run_cli(["--format", "json", "preset", "list"], tmp_path=tmp_path)
    assert ok_list.returncode == 0, ok_list.stderr
    list_payload = json.loads(ok_list.stdout)
    assert list_payload["ok"] is True
    assert list_payload["schema_version"] == "loopx_beginner_preset_picker_v0"

    ok_show = _run_cli(
        [
            "--format",
            "json",
            "preset",
            "show",
            PRESET_IDS[0],
            "--goal-id",
            "demo-goal",
            "--agent-id",
            "agent-1",
            "--agent-scope",
            "backend",
        ],
        tmp_path=tmp_path,
    )
    assert ok_show.returncode == 0, ok_show.stderr
    show_payload = json.loads(ok_show.stdout)
    assert show_payload["ok"] is True
    assert len(show_payload["presets"]) == 1


def test_preset_succeeds_as_json_with_dual_default_registries_while_status_fails_closed(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    (home / ".loopx").mkdir(parents=True, exist_ok=True)
    (home / ".codex" / "loopx").mkdir(parents=True, exist_ok=True)
    (home / ".loopx" / "registry.global.json").write_text('{"goals": []}\n', encoding="utf-8")
    (home / ".codex" / "loopx" / "registry.json").write_text('{"goals": []}\n', encoding="utf-8")

    for cmd in (["--format", "json", "preset", "list"], ["--format", "json", "preset", "show", PRESET_IDS[0]]):
        proc = _run_cli(cmd, tmp_path=tmp_path)
        assert proc.returncode == 0, proc.stderr
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is True
        assert payload["schema_version"] == "loopx_beginner_preset_picker_v0"

    # Negative: stateful commands that require authoritative registry routing
    # must still fail closed when both default registries exist.
    stateful = _run_cli(["--format", "json", "status"], tmp_path=tmp_path)
    assert stateful.returncode != 0
    combined = f"{stateful.stdout}\n{stateful.stderr}"
    assert "Both default LoopX" in combined
