from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.dreaming import build_dreaming_dry_run_proposal, record_dreaming_proposal_decision


def _write_run_index(runs_dir: Path, rows: list[dict[str, object]]) -> None:
    runs_dir.mkdir(parents=True, exist_ok=True)
    with (runs_dir / "index.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, sort_keys=True) + "\n")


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
                    },
                    {
                        "id": "zero-run-goal",
                        "status": "active",
                        "repo": str(project),
                        "state_file": state_file,
                    },
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    registered_runs = runtime_root / "goals" / "registered-goal" / "runs"
    _write_run_index(
        registered_runs,
        [
            {
                "generated_at": "2026-12-14T01:00:00Z",
                "goal_id": "registered-goal",
                "classification": "docs_refactor_warning",
                "recommended_action": "Consolidate repeated refactor drift.",
                "delivery_outcome": "outcome_progress",
            },
            {
                "generated_at": "2026-12-14T02:00:00Z",
                "goal_id": "registered-goal",
                "classification": "dreaming_refactor_warning",
                "recommended_action": "Review advisory proposal before promotion.",
                "dreaming": {
                    "schema_version": "dreaming_proposal_v0",
                    "proposal_id": "dreaming_rel_fixture",
                    "proposal_type": "refactor_warning",
                    "evidence_window": "last_1_non_neutral_runs",
                },
            },
        ],
    )

    legacy_runs = runtime_root / "goals" / "legacy-only-goal" / "runs"
    _write_run_index(
        legacy_runs,
        [
            {
                "generated_at": "2026-12-14T01:30:00Z",
                "goal_id": "legacy-only-goal",
                "classification": "memory_lesson_recorded",
                "recommended_action": "Consolidate repeated playbook lessons.",
            }
        ],
    )

    outside_runs = runtime_root / "outside-sibling" / "runs"
    _write_run_index(
        outside_runs,
        [
            {
                "generated_at": "2026-12-14T01:45:00Z",
                "goal_id": "outside-sibling",
                "classification": "docs_refactor_warning",
                "recommended_action": "External decoy should never be read.",
            }
        ],
    )

    return {
        "project": project,
        "runtime_root": runtime_root,
        "registry_path": registry_path,
    }


def test_dreaming_dry_run_rejects_missing_goal_placeholder_in_json_and_markdown(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_project(tmp_path)

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "dreaming",
            "dry-run",
            "--goal-id",
            "nonexistent-goal-xyz",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["dry_run"] is True
    assert payload["goal_id"] == "nonexistent-goal-xyz"
    assert "not found in history payload" in payload["error"]
    assert "proposal_id" not in payload
    assert payload["side_effects"]["runtime_history_appended"] is False

    rc_md = main(
        [
            "--format",
            "markdown",
            "--registry",
            str(paths["registry_path"]),
            "dreaming",
            "dry-run",
            "--goal-id",
            "nonexistent-goal-xyz",
        ]
    )
    assert rc_md == 1
    markdown = capsys.readouterr().out
    assert "- OK: `False`" in markdown
    assert "not found in history payload" in markdown


@pytest.mark.parametrize(
    "bad_goal_id",
    ["", "   ", ".", "..", "../outside-sibling", "nested/goal", "nested\\goal"],
)
def test_dreaming_dry_run_rejects_blank_and_traversal_goal_ids(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    bad_goal_id: str,
) -> None:
    paths = _seed_project(tmp_path)

    with pytest.raises(ValueError):
        build_dreaming_dry_run_proposal({"goals": []}, goal_id=bad_goal_id)

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "dreaming",
            "dry-run",
            "--goal-id",
            bad_goal_id,
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["error"]
    assert "proposal_id" not in payload


def test_dreaming_dry_run_preserves_registered_zero_run_legacy_and_minimal_fixtures(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_project(tmp_path)

    # Registered Goal with no run index yet remains valid.
    assert (
        main(
            [
                "--format",
                "json",
                "--registry",
                str(paths["registry_path"]),
                "dreaming",
                "dry-run",
                "--goal-id",
                "  zero-run-goal  ",
            ]
        )
        == 0
    )
    zero_run = json.loads(capsys.readouterr().out)
    assert zero_run["ok"] is True
    assert zero_run["goal_id"] == "zero-run-goal"
    assert zero_run["recent_evidence"] == []

    # Real legacy runtime Goal with an existing run index remains valid.
    assert (
        main(
            [
                "--format",
                "json",
                "--registry",
                str(paths["registry_path"]),
                "dreaming",
                "dry-run",
                "--goal-id",
                "legacy-only-goal",
            ]
        )
        == 0
    )
    legacy = json.loads(capsys.readouterr().out)
    assert legacy["ok"] is True
    assert legacy["proposal_type"] == "memory_consolidation"
    assert len(legacy["recent_evidence"]) == 1

    # Minimal unit-test fixture without registry_member/index_exists remains valid.
    minimal = build_dreaming_dry_run_proposal(
        {
            "goals": [
                {
                    "id": "minimal-fixture",
                    "latest_runs": [
                        {
                            "generated_at": "2026-12-14T00:00:00Z",
                            "classification": "state_refactor_warning",
                            "recommended_action": "Reduce duplicate helper logic.",
                        }
                    ],
                }
            ]
        },
        goal_id="minimal-fixture",
    )
    assert minimal["ok"] is True
    assert minimal["proposal_type"] == "refactor_warning"


def test_dreaming_resolves_relative_common_runtime_root_from_other_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_project(tmp_path, relative_runtime_root=True)
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()
    monkeypatch.chdir(other_cwd)

    rc_dry = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "dreaming",
            "dry-run",
            "--goal-id",
            "registered-goal",
        ]
    )
    assert rc_dry == 0
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["ok"] is True
    assert dry_payload["proposal_type"] == "refactor_warning"
    assert len(dry_payload["recent_evidence"]) == 1

    rc_decide = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "dreaming",
            "decide",
            "--goal-id",
            "registered-goal",
            "--proposal-id",
            "dreaming_rel_fixture",
            "--decision",
            "defer",
            "--reason-summary",
            "Deferring until after the current delivery slice.",
            "--dry-run",
            "--no-global-sync",
        ]
    )
    assert rc_decide == 0
    decide_payload = json.loads(capsys.readouterr().out)
    assert decide_payload["ok"] is True
    assert Path(decide_payload["runtime_root"]).resolve() == paths["runtime_root"].resolve()


def test_dreaming_decide_approve_rejects_whitespace_only_todo_text(tmp_path: Path) -> None:
    paths = _seed_project(tmp_path)
    with pytest.raises(ValueError, match="--todo-text is required"):
        record_dreaming_proposal_decision(
            registry_path=paths["registry_path"],
            runtime_root_override=str(paths["runtime_root"]),
            goal_id="registered-goal",
            proposal_id="dreaming_rel_fixture",
            decision="approve",
            reason_summary="Approve with missing todo text.",
            todo_text="   ",
            claimed_by=None,
            dry_run=True,
            sync_global=False,
        )
