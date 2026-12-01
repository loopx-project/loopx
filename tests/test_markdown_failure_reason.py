from __future__ import annotations

import json

import pytest

from loopx.cli import main


@pytest.mark.parametrize("command", ["diagnose", "upgrade-plan"])
def test_markdown_shows_why_collection_failed(command, tmp_path, capsys):
    registry = tmp_path / "project" / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{not json", encoding="utf-8")
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(tmp_path / "runtime"),
        command,
        "--goal-id",
        "g1",
    ]

    assert main(["--format", "json", *argv]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert error

    assert main(["--format", "markdown", *argv]) == 1
    assert f"- error: {error}" in capsys.readouterr().out
