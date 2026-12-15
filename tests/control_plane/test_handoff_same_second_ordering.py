"""Same-second handoff ordering preserves durable post-handoff deliveries."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from loopx import state_refresh, status
from loopx.cli import main as cli_main
from loopx.control_plane.coordination.authority_source_capture import build_todo_runtime_shadow_projection
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
    read_fixture_todos,
)

SAME_SECOND = "2026-10-15T12:00:00+08:00"
EARLIER_SECOND = "2026-10-15T11:59:59+08:00"
LATER_SECOND_1 = "2026-10-15T12:00:01+08:00"
LATER_SECOND_2 = "2026-10-15T12:00:02+08:00"
GOAL_ID = "handoff-same-second-fixture"
OUTCOME_FLOOR_ASSET: dict[str, Any] = {
    "execution_profile": {
        "outcome_floor": {
            "outcome_markers": ["outcome"],
            "surface_only_hints": ["surface"],
        }
    }
}


def _handoff_run(
    generated_at: str = SAME_SECOND,
    *,
    classification: str = "operator_gate_approved",
    run_id: str = "handoff",
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "generated_at": generated_at,
        "classification": classification,
    }


def _work_run(
    generated_at: str = SAME_SECOND,
    *,
    delivery_outcome: str,
    classification: str = "state_refreshed",
    delivery_batch_scale: str = "implementation",
    health_check: str = "",
) -> dict[str, Any]:
    run: dict[str, Any] = {
        "generated_at": generated_at,
        "classification": classification,
        "delivery_outcome": delivery_outcome,
        "delivery_batch_scale": delivery_batch_scale,
    }
    if health_check:
        run["health_check"] = health_check
    return run


def test_same_second_pre_handoff_run_remains_excluded() -> None:
    latest_runs = [
        _handoff_run(SAME_SECOND),
        _work_run(SAME_SECOND, delivery_outcome="outcome_gap", health_check="pre-handoff"),
    ]
    projected = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=latest_runs,
    )
    assert projected["handoff_status"] == "ready_waiting_for_run"
    assert projected["post_handoff_run_seen"] is False
    assert projected["handoff_ready_at"] == SAME_SECOND
    assert "post_handoff_latest_run" not in projected
    assert "post_handoff_recent_runs" not in projected


def test_same_second_post_handoff_runs_are_included_and_pre_handoff_excluded() -> None:
    # Newest-first durable commit order from history:
    # pre_handoff -> handoff -> post_surface_only -> post_outcome_gap (all SAME_SECOND).
    latest_runs = [
        _work_run(SAME_SECOND, delivery_outcome="outcome_gap", health_check="post-gap"),
        _work_run(SAME_SECOND, delivery_outcome="surface_only", health_check="post-surface"),
        _handoff_run(SAME_SECOND),
        _work_run(SAME_SECOND, delivery_outcome="outcome_gap", health_check="pre-handoff"),
    ]
    projected = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=latest_runs,
    )
    assert projected["handoff_status"] == "post_handoff_run_seen"
    assert projected["post_handoff_run_seen"] is True
    assert projected["handoff_ready_at"] == SAME_SECOND
    latest = cast(dict[str, Any], projected["post_handoff_latest_run"])
    assert latest["delivery_outcome"] == "outcome_gap"
    assert latest["health_check"] == "post-gap"
    recent = cast(list[dict[str, Any]], projected["post_handoff_recent_runs"])
    assert [(run["health_check"], run["delivery_outcome"]) for run in recent] == [
        ("post-gap", "outcome_gap"),
        ("post-surface", "surface_only"),
    ]
    assert projected["post_handoff_outcome_gap_streak"] == 2


def test_same_second_status_neutral_runs_after_handoff_are_skipped() -> None:
    neutral: dict[str, Any] = {"generated_at": SAME_SECOND, "classification": "quota_slot_spent"}
    only_neutral = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=[neutral, _handoff_run(SAME_SECOND)],
    )
    assert only_neutral["handoff_status"] == "ready_waiting_for_run"
    assert only_neutral["post_handoff_run_seen"] is False

    with_work = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=[
            _work_run(SAME_SECOND, delivery_outcome="surface_only", health_check="post-work"),
            neutral,
            _handoff_run(SAME_SECOND),
        ],
    )
    assert with_work["handoff_status"] == "post_handoff_run_seen"
    assert with_work["post_handoff_run_seen"] is True
    recent = cast(list[dict[str, Any]], with_work["post_handoff_recent_runs"])
    assert [run["health_check"] for run in recent] == ["post-work"]


def test_multiple_same_second_handoffs_only_count_runs_after_latest_handoff() -> None:
    waiting = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=[
            _handoff_run(SAME_SECOND, run_id="handoff-2"),
            _work_run(SAME_SECOND, delivery_outcome="surface_only", health_check="between-handoffs"),
            _handoff_run(SAME_SECOND, run_id="handoff-1"),
        ],
    )
    assert waiting["handoff_status"] == "ready_waiting_for_run"
    assert waiting["post_handoff_run_seen"] is False

    progressed = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=[
            _work_run(SAME_SECOND, delivery_outcome="outcome_gap", health_check="after-handoff-2"),
            _handoff_run(SAME_SECOND, run_id="handoff-2"),
            _work_run(SAME_SECOND, delivery_outcome="surface_only", health_check="between-handoffs"),
            _handoff_run(SAME_SECOND, run_id="handoff-1"),
        ],
    )
    assert progressed["handoff_status"] == "post_handoff_run_seen"
    recent = cast(list[dict[str, Any]], progressed["post_handoff_recent_runs"])
    assert [run["health_check"] for run in recent] == [
        "after-handoff-2",
    ]


def test_cross_second_parity_and_latest_validation_fallback() -> None:
    cross_second = status.project_asset_handoff_state(
        ready=True,
        project_asset=OUTCOME_FLOOR_ASSET,
        latest_runs=[
            _work_run(EARLIER_SECOND, delivery_outcome="outcome_gap", health_check="earlier"),
            _work_run(LATER_SECOND_1, delivery_outcome="surface_only", health_check="later-1"),
            _handoff_run(SAME_SECOND),
            _work_run(LATER_SECOND_2, delivery_outcome="outcome_gap", health_check="later-2"),
        ],
    )
    assert cross_second["handoff_status"] == "post_handoff_run_seen"
    recent = cast(list[dict[str, Any]], cross_second["post_handoff_recent_runs"])
    assert [run["health_check"] for run in recent] == [
        "later-2",
        "later-1",
    ]

    # When the handoff entry is absent from latest_runs and handoff_at comes
    # from latest_validation, strict timestamp comparison stays authoritative.
    asset_with_validation: dict[str, Any] = {
        **OUTCOME_FLOOR_ASSET,
        "latest_validation": {
            "generated_at": SAME_SECOND,
            "classification": "read_only_project_map",
        },
    }
    tied_validation = status.project_asset_handoff_state(
        ready=True,
        project_asset=asset_with_validation,
        latest_runs=[
            _work_run(SAME_SECOND, delivery_outcome="surface_only", health_check="same-second"),
        ],
    )
    assert tied_validation["handoff_status"] == "ready_waiting_for_run"
    assert tied_validation["post_handoff_run_seen"] is False

    later_validation = status.project_asset_handoff_state(
        ready=True,
        project_asset=asset_with_validation,
        latest_runs=[
            _work_run(LATER_SECOND_1, delivery_outcome="surface_only", health_check="later-than-validation"),
            _work_run(SAME_SECOND, delivery_outcome="outcome_gap", health_check="same-second"),
        ],
    )
    assert later_validation["handoff_status"] == "post_handoff_run_seen"
    later_recent = cast(list[dict[str, Any]], later_validation["post_handoff_recent_runs"])
    assert [run["health_check"] for run in later_recent] == [
        "later-than-validation",
    ]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_same_second_refresh_state_advances_handoff_and_followthrough_across_backends(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)  # type: ignore[no-untyped-call]

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    state = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    registry = project / ".loopx" / "registry.json"
    runs_dir = runtime / "goals" / GOAL_ID / "runs"
    state.parent.mkdir(parents=True)
    registry.parent.mkdir(parents=True)
    runs_dir.mkdir(parents=True)

    state.write_text(
        "---\n"
        "status: active\n"
        "owner_mode: goal\n"
        "objective: Advance same-second handoff fixture.\n"
        f"updated_at: {EARLIER_SECOND}\n"
        "---\n\n"
        "# Fixture\n\n"
        "## Objective\n"
        "Advance same-second handoff fixture.\n\n"
        "## Next Action\n"
        "Advance one bounded segment.\n\n"
        "## Agent Todo\n"
        "- [ ] [P1] Advance one bounded segment.\n"
        "  <!-- loopx:todo todo_id=todo_handoff_fixture status=open "
        "task_class=advancement_task priority=P1 -->\n",
        encoding="utf-8",
    )
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": GOAL_ID,
                        "domain": "public-fixture",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state.relative_to(project)),
                        "adapter": {
                            "kind": "read_only_project_map_v0",
                            "status": "connected-read-only",
                        },
                        "authority_sources": [],
                        "execution_profile": OUTCOME_FLOOR_ASSET["execution_profile"],
                        "quota": {"compute": 1.0, "window_hours": 24, "allowed_slots": 10},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # Seed pre-handoff delivery + handoff approval in the exact same second.
    seed_rows = [
        {
            "generated_at": SAME_SECOND,
            "goal_id": GOAL_ID,
            "classification": "state_refreshed",
            "delivery_outcome": "outcome_gap",
            "delivery_batch_scale": "implementation",
            "recommended_action": "Advance one bounded segment.",
            "health_check": "pre-handoff delivery",
        },
        {
            "generated_at": SAME_SECOND,
            "goal_id": GOAL_ID,
            "classification": "operator_gate_approved",
            "recommended_action": "Advance one bounded segment.",
            "health_check": "handoff approved",
        },
    ]
    index_lines: list[str] = []
    for idx, row in enumerate(seed_rows, start=1):
        json_path = runs_dir / f"seed-{idx}.json"
        md_path = runs_dir / f"seed-{idx}.md"
        json_path.write_text(json.dumps(row) + "\n", encoding="utf-8")
        md_path.write_text(f"# {row['classification']}\n", encoding="utf-8")
        index_lines.append(
            json.dumps({**row, "json_path": str(json_path), "markdown_path": str(md_path)})
        )
    (runs_dir / "index.jsonl").write_text("\n".join(index_lines) + "\n", encoding="utf-8")

    authored_todos = read_fixture_todos(state)
    initialize_canonical_authority(
        runtime,
        GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=GOAL_ID,
            todos=authored_todos,
            handoff_mode="soft_claim",
            leases=[],
        ),
        state_path=state,
        provider=provider,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.setattr(state_refresh, "now_local", lambda: SAME_SECOND)

    def run_cli(*args: str) -> dict[str, Any]:
        with monkeypatch.context() as context:
            context.chdir(project)
            rc = cli_main(
                [
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    *args,
                ]
            )
            captured = capsys.readouterr()
            assert rc == 0, captured.out + captured.err
            return cast(dict[str, Any], json.loads(captured.out))

    # 1) Before any post-handoff refresh-state, the same-second pre-handoff run is excluded.
    status_before = run_cli("status", "--goal-id", GOAL_ID)
    readiness_before = status_before["attention_queue"]["items"][0]["handoff_readiness"]
    assert readiness_before["handoff_status"] == "ready_waiting_for_run"
    assert readiness_before["post_handoff_run_seen"] is False
    assert "post_handoff_latest_run" not in readiness_before

    guard_before = run_cli(
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--runtime-profile",
        "generic_cli",
        "--context-delivery",
        "off",
    )
    assert "outcome_followthrough" not in guard_before["work_lane_contract"]

    # 2) First same-second post-handoff refresh-state (surface_only) advances handoff & followthrough.
    refresh_1 = run_cli(
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--delivery-outcome",
        "surface_only",
        "--delivery-batch-scale",
        "implementation",
        "--no-global-sync",
    )
    assert refresh_1["appended"] is True
    assert refresh_1["generated_at"] == SAME_SECOND
    assert refresh_1["classification"] == "state_refreshed"

    status_after_1 = run_cli("status", "--goal-id", GOAL_ID)
    readiness_1 = status_after_1["attention_queue"]["items"][0]["handoff_readiness"]
    assert readiness_1["handoff_status"] == "post_handoff_run_seen"
    assert readiness_1["post_handoff_run_seen"] is True
    assert readiness_1["post_handoff_latest_run"]["delivery_outcome"] == "surface_only"
    assert readiness_1["post_handoff_outcome_gap_streak"] == 1
    assert len(readiness_1["post_handoff_recent_runs"]) == 1

    guard_1 = run_cli(
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--runtime-profile",
        "generic_cli",
        "--context-delivery",
        "off",
    )
    assert guard_1["work_lane_contract"]["outcome_followthrough"]["required"] is True
    assert guard_1["work_lane_contract"]["outcome_followthrough"]["latest_delivery_outcome"] == "surface_only"

    # 3) Second same-second post-handoff refresh-state (outcome_gap) extends streak without pulling pre-handoff.
    refresh_2 = run_cli(
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--delivery-outcome",
        "outcome_gap",
        "--delivery-batch-scale",
        "implementation",
        "--no-global-sync",
    )
    assert refresh_2["appended"] is True
    assert refresh_2["generated_at"] == SAME_SECOND
    assert refresh_2["classification"] == "state_refreshed"

    status_after_2 = run_cli("status", "--goal-id", GOAL_ID)
    readiness_2 = status_after_2["attention_queue"]["items"][0]["handoff_readiness"]
    assert readiness_2["handoff_status"] == "post_handoff_run_seen"
    assert readiness_2["post_handoff_run_seen"] is True
    assert readiness_2["post_handoff_latest_run"]["delivery_outcome"] == "outcome_gap"
    assert [run["delivery_outcome"] for run in readiness_2["post_handoff_recent_runs"]] == [
        "outcome_gap",
        "surface_only",
    ]
    assert all(
        run.get("health_check") != "pre-handoff delivery"
        for run in readiness_2["post_handoff_recent_runs"]
    )
    assert readiness_2["post_handoff_outcome_gap_streak"] == 2

    guard_2 = run_cli(
        "quota",
        "should-run",
        "--goal-id",
        GOAL_ID,
        "--runtime-profile",
        "generic_cli",
        "--context-delivery",
        "off",
    )
    assert guard_2["work_lane_contract"]["outcome_followthrough"]["required"] is True
    assert guard_2["work_lane_contract"]["outcome_followthrough"]["latest_delivery_outcome"] == "outcome_gap"
