from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.history import (
    collect_history,
    discover_goal_ids,
    inspect_index_duplicates,
    rebuild_index_artifact_collisions,
    repair_index_duplicates,
)


def _duplicate_index_lines(goal_id: str, runs_dir: Path, *, agent_id: str = "worker-1") -> str:
    row = {
        "generated_at": "2026-12-14T08:00:00Z",
        "goal_id": goal_id,
        "agent_id": agent_id,
        "classification": "validated_progress",
        "recommended_action": "Continue verification.",
        "health_check": "ok",
        "json_path": str(runs_dir / "2026-12-14T08-00-00Z.json"),
        "markdown_path": str(runs_dir / "2026-12-14T08-00-00Z.md"),
    }
    encoded = json.dumps(row, ensure_ascii=False)
    return f"{encoded}\n{encoded}\n"


def _seed_runtime_with_outside_decoy(tmp_path: Path) -> dict[str, Path]:
    runtime_root = (tmp_path / "runtime").resolve()
    outside_goal = (tmp_path / "outside").resolve()
    outside_runs = outside_goal / "runs"
    outside_runs.mkdir(parents=True)
    outside_index = outside_runs / "index.jsonl"
    outside_index.write_text(_duplicate_index_lines("outside", outside_runs), encoding="utf-8")

    sibling_escape = (runtime_root / "outside-sibling").resolve()
    sibling_runs = sibling_escape / "runs"
    sibling_runs.mkdir(parents=True)
    sibling_index = sibling_runs / "index.jsonl"
    sibling_index.write_text(_duplicate_index_lines("outside-sibling", sibling_runs), encoding="utf-8")

    registry_path = tmp_path / "project" / ".loopx" / "registry.json"
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {"id": "goal-a", "status": "active"},
                    {"id": "goal-b", "status": "active"},
                ],
            }
        ),
        encoding="utf-8",
    )

    goal_a_runs = runtime_root / "goals" / "goal-a" / "runs"
    goal_a_runs.mkdir(parents=True)
    goal_a_index = goal_a_runs / "index.jsonl"
    goal_a_index.write_text(
        _duplicate_index_lines("goal-a", goal_a_runs, agent_id="worker-a"),
        encoding="utf-8",
    )

    goal_b_runs = runtime_root / "goals" / "goal-b" / "runs"
    goal_b_runs.mkdir(parents=True)
    goal_b_index = goal_b_runs / "index.jsonl"
    goal_b_index.write_text(
        _duplicate_index_lines("goal-b", goal_b_runs, agent_id="worker-b"),
        encoding="utf-8",
    )

    return {
        "runtime_root": runtime_root,
        "registry_path": registry_path,
        "outside_goal": outside_goal,
        "outside_index": outside_index,
        "sibling_index": sibling_index,
        "goal_a_index": goal_a_index,
        "goal_b_index": goal_b_index,
    }


INVALID_GOAL_IDS = [
    "",
    "   ",
    ".",
    "..",
    "../outside-sibling",
    "../../outside",
    "nested/goal",
    "nested\\goal",
]


@pytest.mark.parametrize("bad_goal_id", INVALID_GOAL_IDS)
def test_history_core_functions_reject_blank_and_traversal_goal_ids(
    tmp_path: Path,
    bad_goal_id: str,
) -> None:
    paths = _seed_runtime_with_outside_decoy(tmp_path)
    registry = json.loads(paths["registry_path"].read_text(encoding="utf-8"))
    outside_before = paths["outside_index"].read_text(encoding="utf-8")
    sibling_before = paths["sibling_index"].read_text(encoding="utf-8")
    goal_a_before = paths["goal_a_index"].read_text(encoding="utf-8")
    goal_b_before = paths["goal_b_index"].read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        discover_goal_ids(paths["runtime_root"], registry, bad_goal_id)

    with pytest.raises(ValueError):
        collect_history(
            registry_path=paths["registry_path"],
            runtime_root=paths["runtime_root"],
            goal_id=bad_goal_id,
            limit=10,
        )

    with pytest.raises(ValueError):
        inspect_index_duplicates(
            registry_path=paths["registry_path"],
            runtime_root_override=str(paths["runtime_root"]),
            goal_id=bad_goal_id,
            limit=10,
        )

    with pytest.raises(ValueError):
        repair_index_duplicates(
            registry_path=paths["registry_path"],
            runtime_root_override=str(paths["runtime_root"]),
            goal_id=bad_goal_id,
            limit=10,
            execute=True,
        )

    with pytest.raises(ValueError):
        rebuild_index_artifact_collisions(
            registry_path=paths["registry_path"],
            runtime_root_override=str(paths["runtime_root"]),
            goal_id=bad_goal_id,
            limit=10,
            reviewed_plan=None,
            execute=False,
        )

    assert paths["outside_index"].read_text(encoding="utf-8") == outside_before
    assert paths["sibling_index"].read_text(encoding="utf-8") == sibling_before
    assert paths["goal_a_index"].read_text(encoding="utf-8") == goal_a_before
    assert paths["goal_b_index"].read_text(encoding="utf-8") == goal_b_before


def test_history_repair_rejects_absolute_goal_id_without_touching_external_index(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_runtime_with_outside_decoy(tmp_path)
    outside_before = paths["outside_index"].read_text(encoding="utf-8")
    lock_file = paths["outside_index"].parent / ".index.jsonl.lock"

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "history",
            "repair-index-duplicates",
            "--goal-id",
            str(paths["outside_goal"]),
            "--execute",
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["dry_run"] is False
    assert "single path segment" in payload["error"]
    assert paths["outside_index"].read_text(encoding="utf-8") == outside_before
    assert not lock_file.exists()


@pytest.mark.parametrize(
    ("action_args", "bad_goal_id"),
    [
        ((), ""),
        ((), "   "),
        ((), "../outside-sibling"),
        (("trajectory-hygiene",), ""),
        (("trajectory-hygiene",), "   "),
        (("trajectory-hygiene",), "../outside-sibling"),
        (("inspect-index-duplicates",), ""),
        (("inspect-index-duplicates",), "   "),
        (("inspect-index-duplicates",), "../outside-sibling"),
        (("repair-index-duplicates", "--execute"), ""),
        (("repair-index-duplicates", "--execute"), "   "),
        (("repair-index-duplicates", "--execute"), "../outside-sibling"),
        (("rebuild-index-collisions",), ""),
        (("rebuild-index-collisions",), "   "),
        (("rebuild-index-collisions",), "../outside-sibling"),
    ],
)
def test_history_cli_fails_closed_on_blank_and_traversal_goal_ids(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    action_args: tuple[str, ...],
    bad_goal_id: str,
) -> None:
    paths = _seed_runtime_with_outside_decoy(tmp_path)
    goal_a_before = paths["goal_a_index"].read_text(encoding="utf-8")
    goal_b_before = paths["goal_b_index"].read_text(encoding="utf-8")
    sibling_before = paths["sibling_index"].read_text(encoding="utf-8")

    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "history",
            *action_args,
            "--goal-id",
            bad_goal_id,
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["goal_filter"] == bad_goal_id
    assert payload["error"]
    assert paths["goal_a_index"].read_text(encoding="utf-8") == goal_a_before
    assert paths["goal_b_index"].read_text(encoding="utf-8") == goal_b_before
    assert paths["sibling_index"].read_text(encoding="utf-8") == sibling_before


@pytest.mark.parametrize(
    ("extra_args", "expected_fragment"),
    [
        (("--goal-id", "goal-a", "--agent-id", ""), "--agent-id must not be blank"),
        (("--goal-id", "goal-a", "--agent-id", "   "), "--agent-id must not be blank"),
        (("--goal-id", "   ", "--agent-id", "worker-a"), "--agent-id requires --goal-id"),
        (
            ("--goal-id", "goal-a", "--agent-id", "worker-a", "--evidence-ref", ""),
            "--evidence-ref must not be blank",
        ),
        (
            ("--goal-id", "goal-a", "--agent-id", "worker-a", "--evidence-ref", "   "),
            "--evidence-ref must not be blank",
        ),
        (
            ("--goal-id", "../outside-sibling", "--agent-id", "worker-a", "--evidence-ref", "ref-1"),
            "single path segment",
        ),
    ],
)
def test_history_cli_rejects_blank_agent_id_and_evidence_ref_selectors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra_args: tuple[str, ...],
    expected_fragment: str,
) -> None:
    paths = _seed_runtime_with_outside_decoy(tmp_path)
    rc = main(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry_path"]),
            "history",
            *extra_args,
        ]
    )
    assert rc == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]


def test_history_cli_preserves_omitted_all_goals_and_normalizes_padded_valid_goal_id(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _seed_runtime_with_outside_decoy(tmp_path)

    assert (
        main(["--format", "json", "--registry", str(paths["registry_path"]), "history"])
        == 0
    )
    all_payload = json.loads(capsys.readouterr().out)
    assert all_payload["ok"] is True
    assert all_payload["goal_filter"] is None
    assert [goal["id"] for goal in all_payload["goals"]] == ["goal-a", "goal-b"]

    assert (
        main(
            [
                "--format",
                "json",
                "--registry",
                str(paths["registry_path"]),
                "history",
                "--goal-id",
                "  goal-a  ",
                "--agent-id",
                "  worker-a  ",
            ]
        )
        == 0
    )
    scoped_payload = json.loads(capsys.readouterr().out)
    assert scoped_payload["ok"] is True
    assert scoped_payload["goal_filter"] == "goal-a"
    assert [goal["id"] for goal in scoped_payload["goals"]] == ["goal-a"]
    assert scoped_payload["run_count"] == 1
    assert scoped_payload["runs"][0]["agent_id"] == "worker-a"

    assert (
        main(
            [
                "--format",
                "markdown",
                "--registry",
                str(paths["registry_path"]),
                "history",
                "--goal-id",
                "../outside-sibling",
            ]
        )
        == 1
    )
    markdown = capsys.readouterr().out
    assert "- ok: `False`" in markdown
    assert "single path segment" in markdown
