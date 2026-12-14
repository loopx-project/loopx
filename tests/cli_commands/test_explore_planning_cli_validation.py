"""Regression tests for fail-closed CLI validation across `loopx explore` planning subcommands."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

from loopx.cli import main
from loopx.cli_commands import explore_planning_commands as epc


def _write_minimal_registry(tmp_path: Path, *, goal_id: str = "demo-goal") -> tuple[Path, Path]:
    project_dir = tmp_path / "project"
    project_dir.mkdir(parents=True, exist_ok=True)
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True, exist_ok=True)
    state_file = project_dir / ".loopx" / "goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(
        "---\nstatus: active\nowner_mode: goal\nobjective: test\n---\n\n# Active Goal State\n",
        encoding="utf-8",
    )
    registry_path = project_dir / ".loopx" / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "status": "active",
                        "repo": str(project_dir),
                        "state_file": str(state_file),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry_path, runtime_root


def _run_explore_cli(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    *,
    registry_path: Path | None = None,
    runtime_root: Path | None = None,
) -> tuple[int, dict[str, object]]:
    full_argv: list[str] = ["--format", "json"]
    if registry_path is not None:
        full_argv.extend(["--registry", str(registry_path)])
    if runtime_root is not None:
        full_argv.extend(["--runtime-root", str(runtime_root)])
    full_argv.extend(["explore", *argv])
    rc = main(full_argv)
    out = capsys.readouterr().out
    return rc, json.loads(out)


def _write_profiles(tmp_path: Path, payload: object, name: str = "profiles.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _valid_profiles_payload() -> dict[str, object]:
    return {
        "node_id": "node:test",
        "authoritative": {
            "metric": "score",
            "unit": "points",
            "higher_is_better": True,
            "comparison_scope": "validation:fixed",
            "input_revision": "rev-1",
            "evaluation_ref": "eval:v1",
        },
    }


@pytest.mark.parametrize("subcmd", ["budgeted-plan", "counterfactual-eval"])
@pytest.mark.parametrize("bad_doc", ["", "   "])
def test_stateless_document_rejects_blank_path(
    capsys: pytest.CaptureFixture[str], subcmd: str, bad_doc: str
) -> None:
    rc, payload = _run_explore_cli(capsys, [subcmd, "--document", bad_doc])
    assert rc == 1
    assert payload["ok"] is False
    assert "--document must not be empty" in str(payload["error"])


@pytest.mark.parametrize("subcmd", ["budgeted-plan", "counterfactual-eval"])
def test_stateless_document_rejects_directory_missing_non_object_and_bad_utf8(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, subcmd: str
) -> None:
    rc, payload = _run_explore_cli(capsys, [subcmd, "--document", str(tmp_path)])
    assert rc == 1
    assert payload["ok"] is False
    assert "not a directory" in str(payload["error"])

    rc, payload = _run_explore_cli(capsys, [subcmd, "--document", str(tmp_path / "missing.json")])
    assert rc == 1
    assert payload["ok"] is False
    assert "does not exist" in str(payload["error"])

    arr_file = tmp_path / "array.json"
    arr_file.write_text("[1, 2, 3]", encoding="utf-8")
    rc, payload = _run_explore_cli(capsys, [subcmd, "--document", str(arr_file)])
    assert rc == 1
    assert payload["ok"] is False
    assert "JSON object" in str(payload["error"])

    bad_utf8 = tmp_path / "bad.bin"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    rc, payload = _run_explore_cli(capsys, [subcmd, "--document", str(bad_utf8)])
    assert rc == 1
    assert payload["ok"] is False
    assert "UTF-8" in str(payload["error"])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO and ~user home expansion")
def test_stateless_document_rejects_fifo_and_unknown_tilde_user(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fifo_path = tmp_path / "doc.fifo"
    os.mkfifo(fifo_path)
    rc, payload = _run_explore_cli(capsys, ["budgeted-plan", "--document", str(fifo_path)])
    assert rc == 1
    assert payload["ok"] is False
    assert "regular JSON file" in str(payload["error"])

    rc, payload = _run_explore_cli(
        capsys, ["budgeted-plan", "--document", "~nonexistent_loopx_user_1214/doc.json"]
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "unknown user home directory" in str(payload["error"])


def test_load_json_object_file_enforces_size_limit_and_expands_tilde(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    doc_path = tmp_path / "small.json"
    doc_path.write_text('{"hello": "world"}', encoding="utf-8")
    loaded = epc._load_json_object_file("~/small.json", flag="--document")
    assert loaded == {"hello": "world"}

    with pytest.raises(ValueError, match="exceeds maximum size"):
        epc._load_json_object_file(str(doc_path), flag="--document", max_bytes=4)


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (["--goal-id", "   "], "--goal-id"),
        (["--goal-id", "demo-goal", "--agent-id", "   "], "--agent-id"),
        (["--goal-id", "demo-goal", "--width", "0"], "--width"),
        (["--goal-id", "demo-goal", "--width", "-2"], "--width"),
        (["--goal-id", "demo-goal", "--scheduler-load", "nan"], "--scheduler-load"),
        (["--goal-id", "demo-goal", "--scheduler-load", "inf"], "--scheduler-load"),
        (["--goal-id", "demo-goal", "--scheduler-load", "-0.1"], "--scheduler-load"),
        (["--goal-id", "demo-goal", "--scheduler-load", "1.5"], "--scheduler-load"),
        (["--goal-id", "demo-goal", "--finding-limit", "-1"], "--finding-limit"),
        (["--goal-id", "demo-goal", "--mermaid-node-limit", "0"], "--mermaid-node-limit"),
    ],
)
def test_todo_branch_plan_rejects_invalid_args_before_disabled_short_circuit(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    extra_args: list[str],
    expected_error: str,
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    rc, payload = _run_explore_cli(
        capsys,
        ["todo-branch-plan", *extra_args],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_error in str(payload["error"])


def test_todo_branch_plan_valid_disabled_goal_succeeds(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    rc, payload = _run_explore_cli(
        capsys,
        ["todo-branch-plan", "--goal-id", "demo-goal", "--width", "2", "--scheduler-load", "0.5"],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 0
    assert payload["ok"] is True
    assert payload["enabled"] is False


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (["--goal-id", "   "], "--goal-id"),
        (["--goal-id", "demo-goal", "--agent-id", ""], "--agent-id"),
        (["--goal-id", "demo-goal", "--worker-width", "0"], "--worker-width"),
        (["--goal-id", "demo-goal", "--worker-width", "-1"], "--worker-width"),
        (["--goal-id", "demo-goal", "--max-todos-per-branch", "0"], "--max-todos-per-branch"),
        (["--goal-id", "demo-goal", "--marginal-score-floor", "nan"], "--marginal-score-floor"),
        (["--goal-id", "demo-goal", "--marginal-score-floor", "1.2"], "--marginal-score-floor"),
        (["--goal-id", "demo-goal", "--marginal-score-floor", "-0.1"], "--marginal-score-floor"),
        (["--goal-id", "demo-goal", "--scheduler-load", "nan"], "--scheduler-load"),
        (["--goal-id", "demo-goal", "--scheduler-load", "1.1"], "--scheduler-load"),
        (["--goal-id", "demo-goal", "--router-state", ""], "--router-state"),
        (["--goal-id", "demo-goal", "--load-profile", "   "], "--load-profile"),
        (["--goal-id", "demo-goal", "--finding-limit", "-1"], "--finding-limit"),
        (["--goal-id", "demo-goal", "--mermaid-node-limit", "0"], "--mermaid-node-limit"),
    ],
)
def test_worker_branch_plan_rejects_invalid_args_before_disabled_short_circuit(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    extra_args: list[str],
    expected_error: str,
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    rc, payload = _run_explore_cli(
        capsys,
        ["worker-branch-plan", *extra_args],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_error in str(payload["error"])


def test_worker_branch_plan_rejects_non_object_router_and_load_profile_files(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    bad_json = _write_profiles(tmp_path, [1, 2], name="list.json")
    for flag in ("--router-state", "--load-profile"):
        rc, payload = _run_explore_cli(
            capsys,
            ["worker-branch-plan", "--goal-id", "demo-goal", flag, str(bad_json)],
            registry_path=registry_path,
            runtime_root=runtime_root,
        )
        assert rc == 1
        assert payload["ok"] is False
        assert "JSON object" in str(payload["error"])

    rc, payload = _run_explore_cli(
        capsys,
        ["worker-branch-plan", "--goal-id", "demo-goal", "--worker-width", "2"],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 0
    assert payload["ok"] is True
    assert payload["enabled"] is False


@pytest.mark.parametrize(
    ("subcmd", "extra_args", "expected_error"),
    [
        ("yardstick-fidelity", ["--profiles-json", ""], "--profiles-json"),
        ("yardstick-fidelity", ["--profiles-json", "   "], "--profiles-json"),
        ("yardstick-fidelity", ["--frontier-k", "0"], "--frontier-k"),
        ("yardstick-fidelity", ["--frontier-k", "1"], "--frontier-k"),
        ("yardstick-fidelity", ["--node-id", "   "], "--node-id"),
        ("yardstick-fidelity", ["--todo-id", "   "], "--todo-id"),
        ("yardstick-fidelity", ["--agent-id", "   "], "--agent-id"),
        ("evolutionary-plan", ["--profiles-json", ""], "--profiles-json"),
        ("evolutionary-plan", ["--elite-limit", "1"], "--elite-limit"),
        ("evolutionary-plan", ["--elite-limit", "13"], "--elite-limit"),
        ("evolutionary-plan", ["--crossover-limit", "-1"], "--crossover-limit"),
        ("evolutionary-plan", ["--crossover-limit", "7"], "--crossover-limit"),
        ("evolutionary-plan", ["--mutation-limit", "-1"], "--mutation-limit"),
        ("evolutionary-plan", ["--mutation-limit", "7"], "--mutation-limit"),
        ("evolutionary-plan", ["--node-id", ""], "--node-id"),
        ("plateau-gate", ["--profiles-json", ""], "--profiles-json"),
        ("plateau-gate", ["--min-stall-steps", "1"], "--min-stall-steps"),
        ("plateau-gate", ["--min-stall-steps", "17"], "--min-stall-steps"),
        ("plateau-gate", ["--theoretical-bound", "nan"], "--theoretical-bound"),
        ("plateau-gate", ["--theoretical-bound", "inf"], "--theoretical-bound"),
        ("plateau-gate", ["--agent-id", "   "], "--agent-id"),
    ],
)
def test_quantitative_read_commands_reject_invalid_flags_even_with_empty_log(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    subcmd: str,
    extra_args: list[str],
    expected_error: str,
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    rc, payload = _run_explore_cli(
        capsys,
        [subcmd, "--goal-id", "demo-goal", *extra_args],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_error in str(payload["error"])


@pytest.mark.parametrize("subcmd", ["yardstick-fidelity", "evolutionary-plan", "plateau-gate"])
def test_quantitative_read_commands_valid_empty_goal_succeeds(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, subcmd: str
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    rc, payload = _run_explore_cli(
        capsys,
        [subcmd, "--goal-id", "demo-goal"],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 0
    assert payload["ok"] is True


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (["--checkpoint-id", "   "], "--checkpoint-id"),
        (["--node-id", "   "], "--node-id"),
        (["--workspace-dir", ""], "--workspace-dir"),
        (["--workspace-dir", "   "], "--workspace-dir"),
        (["--candidate-ref", "   "], "--candidate-ref"),
        (["--todo-id", "   "], "--todo-id"),
        (["--agent-id", "   "], "--agent-id"),
        (["--mechanism-family", "   "], "--mechanism-family"),
        (["--summary", "   "], "--summary"),
        (["--eval-cmd-json", ""], "--eval-cmd-json"),
        (["--eval-cmd-json", "[]"], "--eval-cmd-json"),
        (["--eval-cmd-json", '["   "]'], "--eval-cmd-json"),
        (["--eval-cmd-json", '{"a": 1}'], "--eval-cmd-json"),
        (["--eval-cmd-json", "not-json"], "--eval-cmd-json"),
        (["--eval-timeout-seconds", "0"], "--eval-timeout-seconds"),
        (["--eval-timeout-seconds", "-1"], "--eval-timeout-seconds"),
        (["--eval-timeout-seconds", "601"], "--eval-timeout-seconds"),
        (["--eval-timeout-seconds", "nan"], "--eval-timeout-seconds"),
        (["--authoritative-value", "nan"], "--authoritative-value"),
        (["--repeat-authoritative-value", "inf"], "--repeat-authoritative-value"),
        (["--proxy-value=-inf"], "--proxy-value"),
        (["--token-cost", "-1"], "--token-cost"),
        (["--token-cost", "nan"], "--token-cost"),
        (["--open-todos-remaining", "-1"], "--open-todos-remaining"),
        (["--min-stall-steps", "1"], "--min-stall-steps"),
        (["--min-stall-steps", "17"], "--min-stall-steps"),
        (["--theoretical-bound", "nan"], "--theoretical-bound"),
    ],
)
def test_checkpoint_ratchet_rejects_invalid_cli_flags(
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    extra_args: list[str],
    expected_error: str,
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    profiles = _write_profiles(tmp_path, _valid_profiles_payload())
    base_args = [
        "checkpoint-ratchet",
        "--goal-id",
        "demo-goal",
        "--profiles-json",
        str(profiles),
        "--checkpoint-id",
        "cp:1",
        "--verification-passed",
    ]
    if "--checkpoint-id" in extra_args:
        idx = base_args.index("--checkpoint-id")
        del base_args[idx : idx + 2]
    rc, payload = _run_explore_cli(
        capsys,
        [*base_args, *extra_args],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert expected_error in str(payload["error"])


def test_checkpoint_ratchet_rejects_invalid_profiles_json_fields(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)

    bad_node = _write_profiles(
        tmp_path, {**_valid_profiles_payload(), "node_id": "   "}, name="bad_node.json"
    )
    rc, payload = _run_explore_cli(
        capsys,
        [
            "checkpoint-ratchet",
            "--goal-id",
            "demo-goal",
            "--profiles-json",
            str(bad_node),
            "--checkpoint-id",
            "cp:1",
            "--verification-passed",
        ],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "node_id" in str(payload["error"])

    bool_bound = _write_profiles(
        tmp_path, {**_valid_profiles_payload(), "theoretical_bound": True}, name="bool_bound.json"
    )
    rc, payload = _run_explore_cli(
        capsys,
        [
            "checkpoint-ratchet",
            "--goal-id",
            "demo-goal",
            "--profiles-json",
            str(bool_bound),
            "--checkpoint-id",
            "cp:1",
            "--verification-passed",
        ],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "theoretical_bound" in str(payload["error"])


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ~user home expansion")
def test_checkpoint_ratchet_rejects_unknown_tilde_workspace_dir(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    registry_path, runtime_root = _write_minimal_registry(tmp_path)
    profiles = _write_profiles(tmp_path, _valid_profiles_payload())
    rc, payload = _run_explore_cli(
        capsys,
        [
            "checkpoint-ratchet",
            "--goal-id",
            "demo-goal",
            "--profiles-json",
            str(profiles),
            "--checkpoint-id",
            "cp:1",
            "--workspace-dir",
            "~nonexistent_loopx_user_1214/repo",
            "--verification-passed",
        ],
        registry_path=registry_path,
        runtime_root=runtime_root,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "unknown user home directory" in str(payload["error"])
