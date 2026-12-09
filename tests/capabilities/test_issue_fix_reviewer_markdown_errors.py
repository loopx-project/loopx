from __future__ import annotations

import json

import pytest

from loopx.capabilities.issue_fix import cli as issue_fix_cli
from loopx.capabilities.issue_fix.reviewer_cli import REVIEWER_COMMANDS
from loopx.cli import main as cli_main


@pytest.mark.parametrize(
    "command", ["reviewer-feedback-inbox", "reviewer-notification-drain"]
)
def test_markdown_failure_keeps_the_reason_json_reports(command, tmp_path, capsys):
    registry = tmp_path / "registry.json"
    argv = ["--registry", str(registry), "issue-fix", command, "--goal-id", "missing"]

    assert cli_main(["--format", "json", *argv]) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert "missing" in error

    assert cli_main(["--format", "markdown", *argv]) == 1
    markdown = capsys.readouterr().out
    assert f"- error: {error}" in markdown


@pytest.mark.parametrize(
    "command",
    [None, *sorted(REVIEWER_COMMANDS | set(issue_fix_cli._ERROR_RENDERERS))],
)
def test_every_failure_renderer_shows_the_reason_once(command):
    payload = {"ok": False, "mode": "issue-fix", "error": "reason-for-this-failure"}
    assert issue_fix_cli._failure_renderer(command)(payload).count("reason-for-this-failure") == 1
