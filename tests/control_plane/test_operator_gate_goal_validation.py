from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.operator_gate import record_operator_gate


def _seed_project(tmp_path: Path, *, relative_runtime_root: bool = False) -> dict[str, Path]:
    project = tmp_path / "project"
    runtime_root = project / ".local" / "runtime" if relative_runtime_root else tmp_path / "runtime"
    registry_path = project / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True, exist_ok=True)

    state_file = ".loopx/goals/registered-goal/ACTIVE_GOAL_STATE.md"
    state_path = project / state_file
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        "---\nstatus: active\nupdated_at: 2026-12-14T00:00:00Z\n---\n\n# Registered Goal\n",
        encoding="utf-8",
    )

    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "updated_at": "2026-12-14T00:00:00Z",
                "common_runtime_root": ".local/runtime" if relative_runtime_root else str(runtime_root),
                "goals": [
                    {
                        "id": "registered-goal",
                        "status": "active",
                        "repo": str(project),
                        "state_file": state_file,
                        "adapter": {"kind": "generic_project_goal_v0", "status": "connected"},
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    runs_dir = runtime_root / "goals" / "registered-goal" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "index.jsonl").write_text(
        json.dumps(
            {
                "generated_at": "2026-12-14T01:00:00Z",
                "goal_id": "registered-goal",
                "classification": "validated_baseline_progress",
                "recommended_action": "Continue verification.",
                "health_check": "ok",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    return {
        "project": project,
        "runtime_root": runtime_root,
        "registry_path": registry_path,
    }


@pytest.mark.parametrize("dry_run", [True, False])
def test_operator_gate_rejects_unregistered_goal_without_creating_runtime_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    dry_run: bool,
) -> None:
    paths = _seed_project(tmp_path)
    missing_goal_dir = paths["runtime_root"] / "goals" / "nonexistent-goal-xyz"

    argv = [
        "--format",
        "json",
        "--registry",
        str(paths["registry_path"]),
        "operator-gate",
        "--goal-id",
        "nonexistent-goal-xyz",
        "--decision",
        "approve",
        "--reason-summary",
        "Approve test gate.",
        "--no-global-sync",
    ]
    if dry_run:
        argv.append("--dry-run")

    assert main(argv) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["appended"] is False
    assert payload["dry_run"] is dry_run
    assert "goal_id not found in registry: nonexistent-goal-xyz" in payload["error"]
    assert not missing_goal_dir.exists()


def test_operator_gate_markdown_renders_unregistered_goal_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_project(tmp_path)

    rc = main(
        [
            "--format",
            "markdown",
            "--registry",
            str(paths["registry_path"]),
            "operator-gate",
            "--goal-id",
            "nonexistent-goal-xyz",
            "--decision",
            "defer",
            "--reason-summary",
            "Defer test gate.",
            "--dry-run",
            "--no-global-sync",
        ]
    )
    assert rc == 1
    markdown = capsys.readouterr().out
    assert "- ok: `False`" in markdown
    assert "goal_id not found in registry: nonexistent-goal-xyz" in markdown


@pytest.mark.parametrize(
    ("goal_id", "gate", "reason_summary", "expected_fragment"),
    [
        ("", "read_only_map_opt_in", "Reason.", "goal id is required"),
        ("   ", "read_only_map_opt_in", "Reason.", "goal id is required"),
        ("../escape", "read_only_map_opt_in", "Reason.", "single path segment"),
        ("nested/goal", "read_only_map_opt_in", "Reason.", "single path segment"),
        ("registered-goal", "", "Reason.", "gate is required"),
        ("registered-goal", "   ", "Reason.", "gate is required"),
        ("registered-goal", "read_only_map_opt_in", "", "reason_summary is required"),
        ("registered-goal", "read_only_map_opt_in", "   ", "reason_summary is required"),
    ],
)
def test_operator_gate_rejects_blank_or_traversal_inputs(
    tmp_path: Path,
    goal_id: str,
    gate: str,
    reason_summary: str,
    expected_fragment: str,
) -> None:
    paths = _seed_project(tmp_path)
    with pytest.raises(ValueError, match=expected_fragment):
        record_operator_gate(
            registry_path=paths["registry_path"],
            runtime_root_override=str(paths["runtime_root"]),
            goal_id=goal_id,
            gate=gate,
            decision="approve",
            operator_question=None,
            reason_summary=reason_summary,
            follow_up=None,
            agent_command=None,
            recommended_action=None,
            recorded_at="2026-12-14T02:00:00Z",
            dry_run=False,
            sync_global=False,
        )


def test_operator_gate_resolves_relative_common_runtime_root_from_other_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_project(tmp_path, relative_runtime_root=True)
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "operator-gate",
            "--goal-id",
            "  registered-goal  ",
            "--gate",
            "  read_only_map_opt_in  ",
            "--decision",
            "approve",
            "--reason-summary",
            "  Approve from outside project cwd.  ",
            "--no-global-sync",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["appended"] is True
    assert payload["goal_id"] == "registered-goal"
    assert payload["operator_gate"]["gate"] == "read_only_map_opt_in"
    assert payload["operator_gate"]["reason_summary"] == "Approve from outside project cwd."
    assert Path(payload["runtime_root"]).resolve() == paths["runtime_root"].resolve()
    assert "validated_baseline_progress" in payload["operator_gate_resume_contract"]["latest_state_ref"]
    assert Path(payload["json_path"]).exists()
    assert not (other_cwd / ".local").exists()
