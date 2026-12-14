"""Real CLI validation regressions for `loopx lark-inbox`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.extensions.lark.presentation import PRESET_CARD_TEMPLATES

GOAL = "lark-inbox-cli-val"


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "Traceback (most recent call last):" not in proc.stderr, proc.stderr
    assert "Traceback (most recent call last):" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _seed_registry(base: Path) -> tuple[Path, Path, Path, Path]:
    project = base / "project"
    project.mkdir(parents=True, exist_ok=True)
    runtime = project / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    state = project / "state.md"
    state.write_text("# Lark Inbox Validation\n", encoding="utf-8")
    registry_dir = project / ".loopx"
    registry_dir.mkdir(parents=True, exist_ok=True)
    registry = registry_dir / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": GOAL,
                        "repo": str(project),
                        "state_file": state.name,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    elsewhere = base / "elsewhere"
    elsewhere.mkdir(parents=True, exist_ok=True)
    return project, runtime, registry, elsewhere


@pytest.mark.parametrize(
    "extra_args,expected_flag",
    [
        (["--template", "human_review_closed_loop"], "--template"),
        (["--template", ""], "--template"),
        (["--payload-file", "payload.json"], "--payload-file"),
        (["--payload-json", "{}"], "--payload-json"),
        (["--out", "card.json"], "--out"),
        (["--out", ""], "--out"),
    ],
)
def test_card_templates_list_rejects_cross_action_flags(
    tmp_path: Path, extra_args: list[str], expected_flag: str
) -> None:
    rc, payload, _ = _run_cli(
        ["--format", "json", "lark-inbox", "card-templates", "list", *extra_args],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["schema_version"] == "lark_event_inbox_error_v0"
    assert expected_flag in payload["error"]


@pytest.mark.parametrize(
    "extra_args,expected_text",
    [
        (["--template", "human_review_closed_loop", "--include-examples"], "--include-examples"),
        (["--template", "human_review_closed_loop", "--payload-file", "p.json"], "--payload-file"),
        (["--template", "human_review_closed_loop", "--payload-json", "{}"], "--payload-json"),
        (["--template", "human_review_closed_loop", "--out", "out.json"], "--out"),
        (["--template", ""], "--template"),
        (["--template", "   "], "--template"),
    ],
)
def test_card_templates_describe_rejects_invalid_and_cross_action_flags(
    tmp_path: Path, extra_args: list[str], expected_text: str
) -> None:
    rc, payload, _ = _run_cli(
        ["--format", "json", "lark-inbox", "card-templates", "describe", *extra_args],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_text in payload["error"]


def test_card_templates_render_rejects_invalid_flags_and_paths(tmp_path: Path) -> None:
    example = json.dumps(
        PRESET_CARD_TEMPLATES["milestone_progress_digest"].example_payload,
        ensure_ascii=False,
    )
    valid_payload_file = tmp_path / "valid.json"
    valid_payload_file.write_text(example, encoding="utf-8")
    existing_dir = tmp_path / "existing-dir"
    existing_dir.mkdir()
    regular_file = tmp_path / "blocker-file"
    regular_file.write_text("file", encoding="utf-8")

    cases: list[tuple[list[str], str]] = [
        (["--template", "milestone_progress_digest", "--payload-json", example, "--include-examples"], "--include-examples"),
        (["--template", "", "--payload-json", example], "--template"),
        (["--template", "   ", "--payload-json", example], "--template"),
        (["--template", "milestone_progress_digest", "--payload-json", ""], "--payload-json"),
        (["--template", "milestone_progress_digest", "--payload-json", "   "], "--payload-json"),
        (["--template", "milestone_progress_digest", "--payload-json", "[]"], "JSON object"),
        (["--template", "milestone_progress_digest", "--payload-file", ""], "--payload-file"),
        (["--template", "milestone_progress_digest", "--payload-file", "   "], "--payload-file"),
        (["--template", "milestone_progress_digest", "--payload-file", str(existing_dir)], "not a directory"),
        (["--template", "milestone_progress_digest", "--payload-file", str(regular_file / "p.json")], "must be a directory"),
        (["--template", "milestone_progress_digest", "--payload-file", str(valid_payload_file), "--out", ""], "--out"),
        (["--template", "milestone_progress_digest", "--payload-file", str(valid_payload_file), "--out", "   "], "--out"),
        (["--template", "milestone_progress_digest", "--payload-file", str(valid_payload_file), "--out", str(existing_dir)], "not a directory"),
        (["--template", "milestone_progress_digest", "--payload-file", str(valid_payload_file), "--out", str(regular_file / "card.json")], "must be a directory"),
    ]
    if sys.platform in {"darwin", "linux"}:
        broken_in = tmp_path / "broken-in.json"
        broken_in.symlink_to(tmp_path / "missing-in.json")
        broken_out = tmp_path / "broken-out.json"
        broken_out.symlink_to(tmp_path / "missing-out.json")
        cases.extend(
            [
                (["--template", "milestone_progress_digest", "--payload-file", str(broken_in)], "broken symlink"),
                (["--template", "milestone_progress_digest", "--payload-file", "~loopx-missing-account/p.json"], "home directory expansion failed"),
                (["--template", "milestone_progress_digest", "--payload-file", str(valid_payload_file), "--out", str(broken_out)], "broken symlink"),
                (["--template", "milestone_progress_digest", "--payload-file", str(valid_payload_file), "--out", "~loopx-missing-account/out.json"], "home directory expansion failed"),
            ]
        )

    for extra_args, expected in cases:
        rc, payload, _ = _run_cli(
            ["--format", "json", "lark-inbox", "card-templates", "render", *extra_args],
            cwd=tmp_path,
        )
        assert rc == 1, (extra_args, payload)
        assert payload["ok"] is False
        assert payload["schema_version"] == "lark_event_inbox_error_v0"
        assert expected in payload["error"], (extra_args, payload)


def test_card_templates_render_tilde_and_trailing_space_paths_work(tmp_path: Path) -> None:
    home = tmp_path / "fake-home"
    home.mkdir()
    example = json.dumps(
        PRESET_CARD_TEMPLATES["milestone_progress_digest"].example_payload,
        ensure_ascii=False,
    )
    (home / "payload.json").write_text(example, encoding="utf-8")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()

    rc, payload, _ = _run_cli(
        [
            "--format",
            "json",
            "lark-inbox",
            "card-templates",
            "render",
            "--template",
            "milestone_progress_digest",
            "--payload-file",
            "~/payload.json",
            "--out",
            "~/cards/rendered.json",
        ],
        cwd=elsewhere,
        env={"HOME": str(home)},
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert (home / "cards" / "rendered.json").is_file()

    # Preserve valid trailing-space directory names verbatim.
    spaced_dir = tmp_path / "out dir "
    spaced_dir.mkdir()
    spaced_out = spaced_dir / "card.json"
    rc, payload, _ = _run_cli(
        [
            "--format",
            "json",
            "lark-inbox",
            "card-templates",
            "render",
            "--template",
            "milestone_progress_digest",
            "--payload-file",
            str(home / "payload.json"),
            "--out",
            str(spaced_out),
        ],
        cwd=elsewhere,
    )
    assert rc == 0, payload
    assert spaced_out.is_file()


@pytest.mark.parametrize(
    "global_flags,sub_args,expected",
    [
        (["--runtime-root", ""], ["drain", "--goal-id", GOAL], "--runtime-root"),
        (["--runtime-root", "   "], ["drain", "--goal-id", GOAL], "--runtime-root"),
        (["--registry", ""], ["drain", "--goal-id", GOAL], "--registry"),
        (["--registry", "   "], ["drain", "--goal-id", GOAL], "--registry"),
        ([], ["drain", "--goal-id", GOAL, "--limit", "0"], "--limit"),
        ([], ["drain", "--goal-id", GOAL, "--limit", "-5"], "--limit"),
        ([], ["drain", "--goal-id", ""], "--goal-id"),
        ([], ["drain", "--goal-id", "   "], "--goal-id"),
        ([], ["drain", "--goal-id", "../escape"], "single path segment"),
        ([], ["drain", "--goal-id", GOAL, "--agent-id", "   "], "--agent-id"),
        ([], ["drain", "--goal-id", GOAL, "--expect-material-page", "   "], "--expect-material-page"),
        ([], ["drain", "--config", ""], "--config"),
        ([], ["drain", "--config", "   "], "--config"),
        ([], ["drain", "--config", "/tmp/c.json", "--project", ""], "--project"),
        ([], ["drain", "--config", "/tmp/c.json", "--project", "   "], "--project"),
        ([], ["ack", "--goal-id", GOAL, "--message-id", "   "], "--message-id"),
        ([], ["material-read", "--goal-id", GOAL, "--message-id", "m1", "--route-key", "   "], "--route-key"),
        (
            [],
            ["history-catch-up", "--goal-id", GOAL, "--route-key", "r1", "--start", "2026-01-01", "--page-size", "0"],
            "--page-size",
        ),
        (
            [],
            ["history-catch-up", "--goal-id", GOAL, "--route-key", "r1", "--start", "   "],
            "--start",
        ),
    ],
)
def test_inbox_commands_reject_blank_and_invalid_cli_flags(
    tmp_path: Path, global_flags: list[str], sub_args: list[str], expected: str
) -> None:
    _project, _runtime, registry, elsewhere = _seed_registry(tmp_path)
    base_global = [] if "--registry" in global_flags else ["--registry", str(registry)]
    rc, payload, _ = _run_cli(
        [*base_global, *global_flags, "--format", "json", "lark-inbox", *sub_args],
        cwd=elsewhere,
    )
    assert rc == 1, payload
    assert payload["ok"] is False
    assert payload["schema_version"] == "lark_event_inbox_error_v0"
    assert expected in payload["error"]


def test_inbox_invalid_filesystem_targets_and_unknown_tilde_fail_closed(tmp_path: Path) -> None:
    _project, _runtime, registry, elsewhere = _seed_registry(tmp_path)
    regular_file = tmp_path / "blocker-file"
    regular_file.write_text("file", encoding="utf-8")

    cases: list[tuple[list[str], list[str], str]] = [
        (["--runtime-root", str(regular_file)], ["drain", "--goal-id", GOAL], "--runtime-root"),
        (["--runtime-root", str(regular_file / "rt")], ["drain", "--goal-id", GOAL], "--runtime-root"),
        ([], ["drain", "--config", "/tmp/c.json", "--project", str(regular_file)], "--project"),
        ([], ["collector-status", "--config", "/tmp/c.json", "--project", str(regular_file)], "--project"),
    ]
    if sys.platform in {"darwin", "linux"}:
        broken = tmp_path / "broken-dir"
        broken.symlink_to(tmp_path / "missing-dir")
        cases.extend(
            [
                (["--runtime-root", str(broken)], ["drain", "--goal-id", GOAL], "broken symlink"),
                (["--runtime-root", "~loopx-missing-account/rt"], ["drain", "--goal-id", GOAL], "home directory expansion failed"),
                ([], ["drain", "--config", "/tmp/c.json", "--project", str(broken)], "broken symlink"),
                ([], ["drain", "--config", "/tmp/c.json", "--project", "~loopx-missing-account/proj"], "home directory expansion failed"),
                ([], ["drain", "--config", "~loopx-missing-account/config.json"], "home directory expansion failed"),
            ]
        )

    for global_flags, sub_args, expected in cases:
        rc, payload, _ = _run_cli(
            ["--registry", str(registry), *global_flags, "--format", "json", "lark-inbox", *sub_args],
            cwd=elsewhere,
        )
        assert rc == 1, (global_flags, sub_args, payload)
        assert payload["ok"] is False
        assert payload["schema_version"] == "lark_event_inbox_error_v0"
        assert expected in payload["error"], (global_flags, sub_args, payload)


def test_valid_unconfigured_goal_drain_with_relative_runtime_root_succeeds_from_other_cwd(
    tmp_path: Path,
) -> None:
    _project, _runtime, registry, elsewhere = _seed_registry(tmp_path)
    # Place a colliding file in caller's CWD; relative --runtime-root anchors to project root.
    (elsewhere / "runtime").write_text("cwd collision", encoding="utf-8")

    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "runtime",
            "--format",
            "json",
            "lark-inbox",
            "drain",
            "--goal-id",
            GOAL,
        ],
        cwd=elsewhere,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["enabled"] is False
    assert (elsewhere / "runtime").is_file()
