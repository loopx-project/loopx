"""Regression tests for update lineage diagnostics and coarse-stage stall semantics."""

from __future__ import annotations

import io
import json

import pytest

from loopx.cli_commands import update_source
from loopx.cli_commands.support_control_update_progress import (
    ProgressEmitter,
    UpdateProgress,
)
from loopx.self_update import build_update_plan
from test_self_update_runtime_activation import doctor_payload


@pytest.mark.parametrize(
    "direction,installed_commit,expected_substring,unexpected_substring",
    [
        (
            "behind",
            "1" * 40,
            "older than the installed commit (downgrade)",
            "could not be verified against GitHub",
        ),
        (
            "diverged",
            "1" * 40,
            "diverged from the installed commit",
            "older than the installed commit",
        ),
        (
            "unknown",
            None,
            "no full source commit SHA to verify lineage",
            "gh auth login",
        ),
        (
            "unknown",
            "1" * 40,
            "could not be verified against GitHub",
            "older than the installed commit",
        ),
    ],
)
def test_blocked_direction_reports_specific_cause_instead_of_conflating_downgrade_and_unknown(
    monkeypatch,
    direction,
    installed_commit,
    expected_substring,
    unexpected_substring,
):
    artifact = {"source_revision": "2" * 40, "package_version": "2.4.3"}
    monkeypatch.setattr(update_source, "resolve_artifact", lambda *_: artifact)
    monkeypatch.setattr(update_source, "target_direction", lambda *_: direction)

    plan = build_update_plan(
        action="apply",
        doctor_payload=doctor_payload(installed_commit=installed_commit),
        resolve_remote=True,
    )
    assert plan["plan"]["apply_supported"] is False
    assert plan["source"]["direction"] == direction
    assert expected_substring in plan["error"]
    assert unexpected_substring not in plan["error"]
    assert "--allow-downgrade" in plan["error"]

    override = build_update_plan(
        action="apply",
        doctor_payload=doctor_payload(installed_commit=installed_commit),
        resolve_remote=True,
        allow_downgrade=True,
    )
    assert override["plan"]["apply_supported"] is True


def test_coarse_subprocess_stage_never_false_stalls_while_preserving_truthful_timestamps(tmp_path):
    stream = io.StringIO()
    clock = [0.0]
    progress = UpdateProgress(
        enabled=True,
        json_output=False,
        status_path=tmp_path / "status.json",
    )
    progress._emitter = ProgressEmitter(
        enabled=True,
        json_output=False,
        stream=stream,
        is_tty=False,
        monotonic=lambda: clock[0],
    )
    try:
        progress.report("Installing or updating LoopX Workbench for Desktop App")
        progress.changed -= 180
        clock[0] = 35.0
        progress._write()
        snapshot = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
        assert snapshot["received"] is None
        assert snapshot["stalled"] is False
        assert snapshot["last_progress_at"] < snapshot["updated_at"] - 170
        rendered = stream.getvalue()
        assert "Installing or updating LoopX Workbench for Desktop App" in rendered
        assert "no new progress for >=10s" not in rendered
        assert "elapsed" in rendered
    finally:
        progress.stop()


def test_download_stalls_only_while_bytes_are_in_flight(tmp_path):
    progress = UpdateProgress(
        enabled=False,
        status_path=tmp_path / "status.json",
    )
    try:
        progress.report({"stage": "download", "received": 1024, "total": 4096})
        progress.changed -= 11
        in_flight = progress.snapshot()
        assert in_flight["stalled"] is True

        progress.report({"stage": "download", "received": 4096, "total": 4096})
        progress.changed -= 11
        completed = progress.snapshot()
        assert completed["stalled"] is False

        progress.report({"stage": "download", "received": 2048, "total": None})
        progress.changed -= 11
        unknown_total = progress.snapshot()
        assert unknown_total["stalled"] is True

        progress.report("verify")
        progress.changed -= 60
        coarse = progress.snapshot()
        assert coarse["received"] is None
        assert coarse["stalled"] is False
    finally:
        progress.stop()
