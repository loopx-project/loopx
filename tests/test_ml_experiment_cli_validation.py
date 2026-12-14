from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands.ml_experiment import handle_ml_experiment_command
from loopx.domain_state import (
    default_domain_state_file_path,
    upsert_domain_state_jsonl,
)

REPO_ROOT = Path(__file__).parents[1]


def _run_ml_cli(
    argv: list[str],
    *,
    cwd: Path,
) -> tuple[int, dict[str, Any], str]:
    env = dict(os.environ)
    env["LOOPX_USAGE_PING"] = "0"
    existing_pp = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)
    )
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", "ml-experiment", *argv],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "Traceback" not in completed.stderr
    assert "Traceback" not in completed.stdout
    payload = json.loads(completed.stdout)
    return completed.returncode, payload, completed.stderr


def _base_task_args() -> list[str]:
    return [
        "volc-task-packet",
        "--task-id",
        "task-candidate-1",
        "--task-name",
        "external_slice_screen",
        "--train-window",
        "20260101-20260131",
        "--eval-window",
        "20260201-20260207",
        "--code-ref",
        "codex/example@abc1234",
        "--model-name",
        "candidate_model",
    ]


def _base_result_args() -> list[str]:
    return [
        "volc-result-ledger",
        "--experiment-id",
        "exp-slice-1",
        "--task-id",
        "task-candidate-1",
        "--task-name",
        "external_slice_screen",
        "--train-window",
        "20260101-20260131",
        "--eval-window",
        "20260201-20260207",
        "--code-ref",
        "codex/example@abc1234",
        "--model-name",
        "candidate_model",
    ]


@pytest.mark.parametrize("blank_value", ["", "   "])
@pytest.mark.parametrize("subcommand_args", [_base_task_args(), _base_result_args()])
def test_ml_experiment_cli_rejects_blank_ledger_path_without_fallback(
    tmp_path: Path,
    blank_value: str,
    subcommand_args: list[str],
) -> None:
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    rc, payload, _ = _run_ml_cli(
        [
            *subcommand_args,
            "--ledger-path",
            blank_value,
            "--goal-id",
            "goal-a",
            "--project",
            str(project_dir),
        ],
        cwd=tmp_path,
    )

    assert rc == 1
    assert payload["ok"] is False
    assert "--ledger-path" in payload["error"]
    assert not (tmp_path / "   ").exists()
    assert not (project_dir / ".loopx").exists()


@pytest.mark.parametrize("bad_goal_id", ["", "   ", "../escape"])
def test_ml_experiment_cli_rejects_blank_or_invalid_goal_id_even_with_ledger_path(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    ledger = tmp_path / "explicit.jsonl"
    rc, payload, _ = _run_ml_cli(
        [*_base_task_args(), "--goal-id", bad_goal_id, "--ledger-path", str(ledger)],
        cwd=tmp_path,
    )

    assert rc == 1
    assert payload["ok"] is False
    assert "goal" in payload["error"].lower()
    assert not ledger.exists()


@pytest.mark.parametrize("blank_project", ["", "   "])
def test_ml_experiment_cli_rejects_blank_project_with_or_without_goal_id(
    tmp_path: Path,
    blank_project: str,
) -> None:
    for extra in ([], ["--goal-id", "goal-a"]):
        rc, payload, _ = _run_ml_cli(
            [*_base_task_args(), "--project", blank_project, *extra],
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert "--project" in payload["error"]
        assert not (tmp_path / "   ").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_ml_experiment_cli_rejects_invalid_project_targets_without_leaking_paths(
    tmp_path: Path,
) -> None:
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("file\n", encoding="utf-8")
    broken_link = tmp_path / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    for invalid_project in (
        regular_file,
        broken_link,
        broken_link / "nested-proj",
        regular_file / "nested-proj",
    ):
        rc, payload, _ = _run_ml_cli(
            [*_base_task_args(), "--project", str(invalid_project)],
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert "--project" in payload["error"]
        assert str(tmp_path) not in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_ml_experiment_cli_rejects_invalid_ledger_targets_without_leaking_paths(
    tmp_path: Path,
) -> None:
    existing_dir = tmp_path / "dir-target"
    existing_dir.mkdir()
    dir_link = tmp_path / "dir-link"
    dir_link.symlink_to(existing_dir)
    broken_link = tmp_path / "broken-ledger"
    broken_link.symlink_to(tmp_path / "missing-file.jsonl")
    regular_file = tmp_path / "file-parent"
    regular_file.write_text("x\n", encoding="utf-8")
    invalid_utf8 = tmp_path / "bad-utf8.jsonl"
    invalid_utf8.write_bytes(b"\xff\xfe\x00\x01")

    for invalid_ledger in (
        existing_dir,
        dir_link,
        broken_link,
        broken_link / "ledger.jsonl",
        regular_file / "ledger.jsonl",
        invalid_utf8,
    ):
        rc, payload, _ = _run_ml_cli(
            [*_base_result_args(), "--ledger-path", str(invalid_ledger)],
            cwd=tmp_path,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert str(tmp_path) not in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--ledger-path", "~loopx-missing-account/ledger.jsonl"),
        ("--project", "~loopx-missing-account/project"),
    ],
)
def test_ml_experiment_cli_rejects_unknown_tilde_user_without_traceback(
    tmp_path: Path,
    flag: str,
    value: str,
) -> None:
    rc, payload, _ = _run_ml_cli(
        [*_base_task_args(), flag, value],
        cwd=tmp_path,
    )

    assert rc == 1
    assert payload["ok"] is False
    assert f"invalid {flag}" in payload["error"]
    assert "~loopx-missing-account" not in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX trailing-space path names")
def test_ml_experiment_cli_preserves_exact_non_blank_whitespace_paths(
    tmp_path: Path,
) -> None:
    plain_proj = tmp_path / "proj"
    spaced_proj = tmp_path / "proj "
    plain_proj.mkdir()
    spaced_proj.mkdir()

    rc_proj, payload_proj, _ = _run_ml_cli(
        [*_base_task_args(), "--goal-id", "goal-a", "--project", "proj "],
        cwd=tmp_path,
    )
    assert rc_proj == 0
    assert payload_proj["ok"] is True
    assert (
        spaced_proj / ".loopx" / "domain-state" / "goal-a" / "ml_experiment" / "ledger.jsonl"
    ).is_file()
    assert not (plain_proj / ".loopx").exists()

    rc_file, payload_file, _ = _run_ml_cli(
        [*_base_result_args(), "--ledger-path", "ledger.jsonl "],
        cwd=tmp_path,
    )
    assert rc_file == 0
    assert payload_file["ok"] is True
    assert (tmp_path / "ledger.jsonl ").is_file()
    assert not (tmp_path / "ledger.jsonl").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink semantics")
def test_ml_experiment_cli_allows_valid_symlink_parent_directories(
    tmp_path: Path,
) -> None:
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    valid_link = tmp_path / "valid-link"
    valid_link.symlink_to(real_parent)

    rc_proj, payload_proj, _ = _run_ml_cli(
        [*_base_task_args(), "--goal-id", "goal-a", "--project", "valid-link/proj"],
        cwd=tmp_path,
    )
    assert rc_proj == 0
    assert payload_proj["ok"] is True
    assert (
        real_parent
        / "proj"
        / ".loopx"
        / "domain-state"
        / "goal-a"
        / "ml_experiment"
        / "ledger.jsonl"
    ).is_file()

    rc_file, payload_file, _ = _run_ml_cli(
        [*_base_result_args(), "--ledger-path", "valid-link/nested/ledger.jsonl"],
        cwd=tmp_path,
    )
    assert rc_file == 0
    assert payload_file["ok"] is True
    assert (real_parent / "nested" / "ledger.jsonl").is_file()


@pytest.mark.parametrize(
    ("base_args", "flag"),
    [
        (_base_task_args(), "--source-task-id"),
        (_base_task_args(), "--workspace-ref"),
        (_base_task_args(), "--metric-ref"),
        (_base_task_args(), "--next-action"),
        (_base_result_args(), "--baseline-task-id"),
        (_base_result_args(), "--source-task-id"),
        (_base_result_args(), "--workspace-ref"),
        (_base_result_args(), "--metric-ref"),
        (_base_result_args(), "--next-action"),
    ],
)
def test_ml_experiment_cli_rejects_explicit_blank_optional_flags(
    tmp_path: Path,
    base_args: list[str],
    flag: str,
) -> None:
    rc, payload, _ = _run_ml_cli([*base_args, flag, "   "], cwd=tmp_path)

    assert rc == 1
    assert payload["ok"] is False
    assert f"{flag} must not be blank" in payload["error"]


def test_ml_experiment_handler_sanitizes_oserror_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []
    secret_path = str(tmp_path / "private-dir" / "ledger.jsonl")

    def fail_upsert(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise PermissionError(13, "Permission denied", secret_path)

    monkeypatch.setattr(
        "loopx.cli_commands.ml_experiment.upsert_ml_experiment_ledger_jsonl",
        fail_upsert,
    )

    import argparse

    args = argparse.Namespace(
        ml_experiment_command="volc-task-packet",
        task_id="task-1",
        task_name="screen",
        state="Running",
        priority=None,
        retried_times=None,
        train_window="20260101-20260131",
        eval_window="20260201-20260207",
        code_ref="main",
        model_name="m1",
        mechanism_family="unknown",
        source_task_id=None,
        workspace_ref=None,
        metric_ref=[],
        primary_metric="offline_auc",
        guardrail_metric=[],
        next_action="monitor_task_until_terminal_metrics",
        project=str(tmp_path),
        goal_id="goal-a",
        ledger_path=None,
    )
    rc = handle_ml_experiment_command(
        args,
        output_format=lambda _args: "json",
        print_payload=lambda payload, _fmt, _renderer: captured.append(payload),
    )

    assert rc == 1
    assert len(captured) == 1
    assert captured[0]["ok"] is False
    error_text = str(captured[0]["error"])
    assert "Permission denied" in error_text
    assert secret_path not in error_text
    assert str(tmp_path) not in error_text


def test_domain_state_helpers_validate_paths_directly(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="project must be a non-empty path"):
        default_domain_state_file_path(
            project="   ",
            goal_id="goal-a",
            domain_pack="ml_experiment",
            filename="ledger.jsonl",
        )

    regular_file = tmp_path / "file.txt"
    regular_file.write_text("x\n", encoding="utf-8")
    with pytest.raises(ValueError, match="project must be a directory"):
        default_domain_state_file_path(
            project=regular_file,
            goal_id="goal-a",
            domain_pack="ml_experiment",
            filename="ledger.jsonl",
        )

    with pytest.raises(ValueError, match="ledger_path must be a non-empty path"):
        upsert_domain_state_jsonl(
            "   ",
            {"ok": True},
            key={"row_id": "1"},
        )

    existing_dir = tmp_path / "ledger-dir"
    existing_dir.mkdir()
    with pytest.raises(ValueError, match="ledger_path must be a file path, not a directory"):
        upsert_domain_state_jsonl(
            existing_dir,
            {"ok": True},
            key={"row_id": "1"},
        )
