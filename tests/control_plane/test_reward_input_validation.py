from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx import feedback


@pytest.mark.parametrize(
    ("kwargs", "error_match"),
    [
        (
            {
                "recorded_at": None,
                "decision": "",
                "reward": "positive",
                "reason_summary": "ok",
                "follow_up": None,
            },
            "decision is required",
        ),
        (
            {
                "recorded_at": None,
                "decision": "   ",
                "reward": "positive",
                "reason_summary": "ok",
                "follow_up": None,
            },
            "decision is required",
        ),
        (
            {
                "recorded_at": None,
                "decision": "continue_route",
                "reward": "positive",
                "reason_summary": "",
                "follow_up": None,
            },
            "reason_summary is required",
        ),
        (
            {
                "recorded_at": None,
                "decision": "continue_route",
                "reward": "positive",
                "reason_summary": "   ",
                "follow_up": None,
            },
            "reason_summary is required",
        ),
        (
            {
                "recorded_at": "   ",
                "decision": "continue_route",
                "reward": "positive",
                "reason_summary": "ok",
                "follow_up": None,
            },
            "recorded_at must not be blank",
        ),
    ],
)
def test_compact_reward_rejects_blank_required_and_timestamp_fields(
    kwargs: dict[str, object],
    error_match: str,
) -> None:
    with pytest.raises(ValueError, match=error_match):
        feedback.compact_reward(**kwargs)  # type: ignore[arg-type]


def test_compact_reward_trims_valid_fields_and_omits_blank_follow_up() -> None:
    compacted = feedback.compact_reward(
        recorded_at="  2026-10-01T01:00:00Z  ",
        decision="  continue_route  ",
        reward="positive",
        reason_summary="  verified acceptance  ",
        follow_up="   ",
    )
    assert compacted == {
        "recorded_at": "2026-10-01T01:00:00Z",
        "decision": "continue_route",
        "reward": "positive",
        "reason_summary": "verified acceptance",
    }
    with pytest.raises(ValueError, match="run_generated_at must not be blank"):
        feedback.select_run([{"generated_at": "2026-10-01T00:00:00Z"}], "   ")
    selected = feedback.select_run(
        [{"generated_at": "2026-10-01T00:00:00Z", "classification": "c1"}],
        "  2026-10-01T00:00:00Z  ",
    )
    assert selected["classification"] == "c1"


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (["--decision", "   ", "--reason-summary", "ok"], "decision is required"),
        (
            ["--decision", "continue_route", "--reason-summary", "   "],
            "reason_summary is required",
        ),
        (
            [
                "--decision",
                "continue_route",
                "--reason-summary",
                "ok",
                "--recorded-at",
                "   ",
            ],
            "recorded_at must not be blank",
        ),
        (
            [
                "--decision",
                "continue_route",
                "--reason-summary",
                "ok",
                "--run-generated-at",
                "   ",
            ],
            "run_generated_at must not be blank",
        ),
        (
            [
                "--decision",
                "continue_route",
                "--reason-summary",
                "ok",
                "--lesson-summary",
                "avoid blind retries",
            ],
            "--lesson-kind is required",
        ),
        (
            [
                "--decision",
                "continue_route",
                "--reason-summary",
                "ok",
                "--lesson-avoid",
                "blind retry",
            ],
            "--lesson-kind is required",
        ),
        (
            [
                "--decision",
                "continue_route",
                "--reason-summary",
                "ok",
                "--lesson-prefer",
                "readback first",
            ],
            "--lesson-kind is required",
        ),
    ],
)
def test_reward_cli_fails_closed_on_blank_and_orphan_lesson_inputs(
    tmp_path: Path,
    extra_args: list[str],
    expected_error: str,
) -> None:
    runtime = tmp_path / "runtime"
    project = tmp_path / "project"
    project.mkdir()
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {"id": "g-cli", "repo": str(project), "state_file": "ACTIVE.md"}
                ],
            }
        ),
        encoding="utf-8",
    )
    index_path = runtime / "goals" / "g-cli" / "runs" / "index.jsonl"
    index_path.parent.mkdir(parents=True)
    index_path.write_text(
        json.dumps(
            {
                "generated_at": "2026-10-01T00:00:00Z",
                "goal_id": "g-cli",
                "classification": "c1",
                "json_path": "r.json",
                "markdown_path": "r.md",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.pop("LOOPX_REGISTRY", None)
    env.pop("LOOPX_RUNTIME_ROOT", None)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry_path),
            "--format",
            "json",
            "reward",
            "--dry-run",
            "--goal-id",
            "g-cli",
            "--reward",
            "positive",
            *extra_args,
        ],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr or proc.stdout
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["appended"] is False
    assert expected_error in payload["error"]
