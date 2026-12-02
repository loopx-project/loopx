from __future__ import annotations

import json

import pytest

from loopx import upgrade
from loopx.cli import main
from loopx.presentation.renderers import upgrade_plan_markdown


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


def test_upgrade_plan_markdown_renderer_reexport_and_success_contract(tmp_path, capsys):
    assert upgrade.render_upgrade_plan_markdown is upgrade_plan_markdown.render_upgrade_plan_markdown

    registry = tmp_path / "project" / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(tmp_path / "runtime"),
        "upgrade-plan",
    ]

    assert main(["--format", "markdown", *argv]) == 0
    output = capsys.readouterr().out
    assert output.startswith("# LoopX Upgrade Plan\n\n- ok: `True`\n")
    assert "\n- error:" not in output
