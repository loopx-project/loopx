from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

import loopx.history as history_module
from loopx.entrypoint import main
from loopx.contract import check_contract
from loopx.history import collect_history, collect_status_history
from loopx.status import collect_status


REGISTERED_GOAL_ID = "registered-goal"
SECOND_REGISTERED_GOAL_ID = "registered-goal-b"
RUNTIME_ONLY_GOAL_ID = "runtime-only-goal"


def _write_run_index(
    runtime_root: Path,
    goal_id: str,
    runs: list[dict[str, Any]],
) -> None:
    runs_dir = runtime_root / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    artifact = runs_dir / "artifact.json"
    artifact.write_text("{}\n", encoding="utf-8")
    rows = []
    for run in runs:
        rows.append(
            json.dumps(
                {
                    **run,
                    "goal_id": goal_id,
                    "json_path": str(artifact),
                    "markdown_path": str(artifact),
                }
            )
        )
    (runs_dir / "index.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")


def _write_fixture(tmp_path: Path) -> tuple[Path, Path]:
    runtime_root = tmp_path / "runtime"
    project_root = tmp_path / "project"
    project_root.mkdir(parents=True)
    goals = []
    for goal_id in (REGISTERED_GOAL_ID, SECOND_REGISTERED_GOAL_ID):
        state_path = project_root / f"{goal_id}.md"
        state_path.write_text(
            "---\nstatus: active\n---\n\n"
            f"# {goal_id}\n\n"
            "## Agent Todo\n\n"
            "- [ ] Continue work.\n"
            f"  <!-- loopx:todo todo_id=continue-{goal_id} status=open "
            "task_class=advancement_task -->\n",
            encoding="utf-8",
        )
        goals.append(
            {
                "id": goal_id,
                "domain": "status-history-reuse",
                "status": "active",
                "repo": str(project_root),
                "state_file": state_path.name,
                "adapter": {
                    "kind": "test_v0",
                    "status": "connected-read-only",
                },
                "authority_sources": [],
            }
        )
    registry_path = project_root / ".loopx" / "registry.json"
    registry_path.parent.mkdir()
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": goals,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    _write_run_index(
        runtime_root,
        REGISTERED_GOAL_ID,
        [
            {
                "classification": "registered-tied",
                "generated_at": "2026-09-17T00:00:00Z",
                "agent_id": "agent-a",
            },
            {
                "classification": "registered-malformed",
                "generated_at": "not-a-time",
                "agent_id": "agent-a",
            },
        ],
    )
    _write_run_index(
        runtime_root,
        SECOND_REGISTERED_GOAL_ID,
        [
            {
                "classification": "second-registered-tied",
                "generated_at": "2026-09-17T00:00:00+00:00",
            },
            {
                "classification": "second-registered-older",
                "generated_at": "2026-09-16T00:00:00Z",
            },
        ],
    )
    _write_run_index(
        runtime_root,
        RUNTIME_ONLY_GOAL_ID,
        [
            {
                "classification": "runtime-newer",
                "generated_at": "2026-09-18T00:00:00Z",
            }
        ],
    )
    return registry_path, runtime_root


@pytest.mark.parametrize("limit", [0, 1, 2])
def test_status_history_projection_matches_direct_registry_history(
    tmp_path: Path,
    limit: int,
) -> None:
    registry_path, runtime_root = _write_fixture(tmp_path)

    snapshot = collect_status_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=None,
        limit=limit,
        status_include_runtime_goals=False,
        agent_lane_id="agent-a",
    )
    direct = collect_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=None,
        limit=limit,
        include_runtime_goals=False,
        agent_lane_id="agent-a",
    )

    assert snapshot.status_history == direct
    assert snapshot.contract_audit.goal_count == 3
    assert snapshot.contract_audit.run_count == 5
    assert [goal.goal_id for goal in snapshot.contract_audit.goals] == [
        REGISTERED_GOAL_ID,
        SECOND_REGISTERED_GOAL_ID,
        RUNTIME_ONLY_GOAL_ID,
    ]


@pytest.mark.parametrize(
    ("status_include_runtime_goals", "goal_id", "activation_state_filter"),
    [
        (True, None, None),
        (False, REGISTERED_GOAL_ID, None),
        (False, None, "active"),
    ],
)
def test_status_history_keeps_existing_nonproject_scopes(
    tmp_path: Path,
    status_include_runtime_goals: bool,
    goal_id: str | None,
    activation_state_filter: str | None,
) -> None:
    registry_path, runtime_root = _write_fixture(tmp_path)

    snapshot = collect_status_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        limit=1,
        status_include_runtime_goals=status_include_runtime_goals,
        activation_state_filter=activation_state_filter,
    )
    direct = collect_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        limit=1,
        include_runtime_goals=status_include_runtime_goals,
        activation_state_filter=activation_state_filter,
    )

    assert snapshot.status_history == direct


def test_status_reuses_one_history_scan_without_hiding_runtime_only_audit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, runtime_root = _write_fixture(tmp_path)
    loaded_goal_ids: list[str] = []
    original_load_index_snapshot = history_module.load_index_snapshot

    def record_load_index_snapshot(path: Path, **kwargs: Any):
        loaded_goal_ids.append(path.parts[-3])
        return original_load_index_snapshot(path, **kwargs)

    monkeypatch.setattr(
        history_module,
        "load_index_snapshot",
        record_load_index_snapshot,
    )

    payload = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        limit=2,
        agent_lane_id="agent-a",
    )

    assert payload["goal_count"] == 2
    assert [goal["id"] for goal in payload["run_history"]["goals"]] == [
        REGISTERED_GOAL_ID,
        SECOND_REGISTERED_GOAL_ID,
    ]
    assert "run-history goals=3 runs=5" in payload["contract"]["checks"]
    assert loaded_goal_ids == [
        REGISTERED_GOAL_ID,
        SECOND_REGISTERED_GOAL_ID,
        RUNTIME_ONLY_GOAL_ID,
    ]


def test_status_inspects_members_and_boundary_at_the_same_revision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    registry, runtime = _write_fixture(tmp_path)
    original_read = Path.read_bytes

    def replace_after_read(path: Path) -> bytes:
        data = original_read(path)
        if path == registry:
            registry.write_text(json.dumps({"registry_role": "global-local", "goals": []}), encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)

    def status():
        return collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0)

    first = status()
    assert first["goal_count"] == 2
    assert "registry goals checked: 2" in first["contract"]["checks"]
    assert any("registry boundary: project_local_private_registry" in c for c in first["contract"]["checks"])
    second = status()
    assert second["goal_count"] == 0
    assert "registry goals checked: 0" in second["contract"]["checks"]
    assert any("registry boundary: shared_local_registry" in c for c in second["contract"]["checks"])


def test_status_projects_the_exact_run_index_digest(tmp_path: Path) -> None:
    registry_path, runtime_root = _write_fixture(tmp_path)
    index_path = (
        runtime_root / "goals" / REGISTERED_GOAL_ID / "runs" / "index.jsonl"
    )
    index_path.write_bytes(index_path.read_bytes() + b"\n")
    expected_digest = f"sha256:{hashlib.sha256(index_path.read_bytes()).hexdigest()}"

    payload = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        limit=2,
    )

    goal = next(
        item
        for item in payload["run_history"]["goals"]
        if item["id"] == REGISTERED_GOAL_ID
    )
    assert goal["index_digest"] == expected_digest


def test_contract_rejects_a_history_audit_from_another_runtime(
    tmp_path: Path,
) -> None:
    registry_path, runtime_root = _write_fixture(tmp_path)
    snapshot = collect_status_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=None,
        limit=2,
        status_include_runtime_goals=False,
    )

    mismatched = replace(
        snapshot.contract_audit,
        runtime_root=tmp_path / "other-runtime",
    )
    with pytest.raises(ValueError, match="history audit scope"):
        check_contract(
            registry_path=registry_path,
            runtime_root_override=str(runtime_root),
            scan_roots=[tmp_path],
            limit=2,
            include_public_boundary_scan=False,
            history_audit=mismatched,
        )


@pytest.mark.parametrize(("run", "category"), [
    ({"classification": "quota_monitor_poll"}, "evidence"),
    ({
        "classification": "quota_monitor_poll",
        "monitor_event": {
            "event_type": "quota_monitor_poll",
            "monitor_mode": "due_monitor_observed_without_material_transition",
        },
    }, "evidence"),
    ({"classification": "monitor_observation_unavailable"}, "evidence"),
    ({
        "classification": "scheduled_observation",
        "monitor_event": {"event_type": "quota_monitor_poll"},
    }, "evidence"),
    ({"classification": "monitor_dashboard_implementation"}, "work"),
    ({
        "classification": "monitor_dashboard_implementation",
        "monitor_event": {"event_type": ["quota_monitor_poll"]},
    }, "work"),
    ({"classification": "delivery_ranker_implementation"}, "work"),
    ({"classification": "artifact_panel_implementation"}, "work"),
    ({
        "classification": "artifact_panel_implementation",
        "artifact": {"kind": "result"},
    }, "evidence"),
    ({"classification": "inspect_result"}, "evidence"),
    ({"classification": "scheduled_observation", "waiting_on": "external_evidence"}, "evidence"),
    ({"classification": "quota_slot_spent"}, "accounting"),
    ({"classification": "operator_gate_approved"}, "decision"),
    ({"classification": "state_refreshed"}, "state"),
    ({
        "classification": "state_refreshed",
        "monitor_event": {"event_type": "quota_monitor_poll"},
    }, "state"),
    ({
        "classification": "public_harness_healthy",
        "monitor_event": {"event_type": "quota_monitor_poll"},
    }, "state"),
    ({
        "classification": "state_refreshed",
        "monitor_event": {"event_type": "quota_monitor_poll"},
        "waiting_on": "external_evidence",
    }, "evidence"),
])
def test_status_ledger_uses_monitor_observation_facts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], run: dict[str, Any], category: str,
) -> None:
    registry_path, runtime_root = _write_fixture(tmp_path)
    _write_run_index(runtime_root, REGISTERED_GOAL_ID, [
        {"generated_at": datetime.now(UTC).isoformat(), **run},
    ])

    for other_goal in (SECOND_REGISTERED_GOAL_ID, RUNTIME_ONLY_GOAL_ID):
        _write_run_index(runtime_root, other_goal, [])

    code = main([
        "--registry", str(registry_path), "--runtime-root", str(runtime_root),
        "--format", "json", "status",
    ])
    output = capsys.readouterr()
    assert code == 1, output.err
    ledger = json.loads(output.out)["event_ledger_summary"]
    expected = {key: int(key == category) for key in ("accounting", "decision", "evidence", "state", "work")}
    goal = next(item for item in ledger["goals"] if item["goal_id"] == REGISTERED_GOAL_ID)
    for window in ("24h", "7d"):
        assert goal[f"by_class_{window}"] == expected
        assert ledger["totals"][f"by_class_{window}"] == expected


def test_replan_reads_one_live_index_and_keeps_original_evidence_positions(tmp_path, monkeypatch):
    from copy import deepcopy

    from loopx.control_plane.work_items import replan_history_codec
    from loopx.control_plane.work_items.replan_context_codec import project_replan_context

    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    registry, root = _write_fixture(tmp_path)
    goal = REGISTERED_GOAL_ID
    initialize_canonical_source_fixture(root, goal, state_path=registry.parent.parent / f"{goal}.md")
    path = root / "goals" / goal / "runs" / "index.jsonl"
    rows = [
        {"generated_at": f"2026-09-17T00:00:0{i}Z", "agent_id": agent,
         "classification": "bounded_probe", "health_check": f"probe {i}"}
        for i, agent in enumerate(("agent-a", "agent-b", "agent-b", "agent-a"))
    ]
    # A duplicate overlay updates position 3 in place, not at the end.
    _write_run_index(root, goal, [*rows, {**rows[-1], "health_check": "updated", "agent_vision": None}])
    load = history_module.load_index_snapshot
    reads, positions = [], []
    project = replan_history_codec.project_replan_request

    def count_reads(index, **kwargs):
        reads.append(index)
        return load(index, **kwargs)

    def observe(request, **kwargs):
        positions.append([row["_source_facts"]["history_position"] for row in request["rows"]
                          if "_source_facts" in row])
        return project(request, **kwargs)

    def context(payload, agent="agent-a", **kwargs):
        return project_replan_context(
            goal_id=goal, agent_id=agent, runs=(), source_status=payload, **kwargs,
        )

    monkeypatch.setattr(history_module, "load_index_snapshot", count_reads)
    status = collect_status(
        registry_path=registry, runtime_root_override=str(root), limit=1, goal_id=goal,
        agent_lane_id="agent-a", include_presentation_projections=False,
    )
    assert reads == [path]
    monkeypatch.setattr(replan_history_codec, "project_replan_request", observe)
    current = context(status)
    assert current == context(deepcopy(status))
    bad = deepcopy(status)
    bad["run_history"]["ok"] = False
    with pytest.raises(ValueError, match="history source failed"):
        context(bad)
    assert current["evidence_count"] == 2 and positions == [[3], [3]]
    assert "probe 1" not in json.dumps(current)
    assert reads == [path]

    # JSON callers can't inherit the in-process read. Both paths must agree.
    plain = json.loads(json.dumps(status))
    assert current == context(plain)
    assert context(status, "agent-b")["evidence_count"] == 2
    assert reads == [path] * 3
    old_ref = current["evidence"][0]["evidence_ref"]
    with path.open("a") as stream:
        stream.write(json.dumps({**rows[0], "generated_at": "2026-09-17T00:01:00Z"}) + "\n")
    assert context(status)["evidence_count"] == 3
    assert reads == [path] * 4
    path.write_text("")
    with pytest.raises(ValueError, match="unavailable"):
        context(status, evidence_ref=old_ref)
    assert reads == [path] * 5


def test_global_status_reads_promotion_ledgers_once_per_request(tmp_path, monkeypatch):
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.authority_source_capture import (
        build_todo_runtime_shadow_projection,
    )
    from loopx.control_plane.runtime import promotion_readiness as readiness

    registry, runtime = _write_fixture(tmp_path)
    calls = []
    original = readiness._promotion_readiness_rows

    def observe(path, classifications):
        calls.append(path)
        return original(path, classifications)

    monkeypatch.setattr(readiness, "_promotion_readiness_rows", observe)

    def read(**kwargs):
        calls.clear()
        return collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0, **kwargs)

    before = read()
    assert not before["promotion_readiness_summary"]["available"]
    assert len(calls) == len(set(calls)) == 3

    # No cross-request reuse. An unsampled legacy event is visible to both consumers.
    _write_run_index(runtime, SECOND_REGISTERED_GOAL_ID, [{
        "classification": readiness.PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-10-01T00:00:00Z",
    }])
    after = read()
    assert len(calls) == len(set(calls)) == 3
    assert after["promotion_readiness_summary"]["goal_id"] == SECOND_REGISTERED_GOAL_ID
    assert after["promotion_gate"]["readiness"]["goal_id"] == SECOND_REGISTERED_GOAL_ID

    # A scoped summary must not inherit another Goal's runtime-wide result.
    initialize_canonical_authority(
        runtime, REGISTERED_GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=REGISTERED_GOAL_ID, todos=[]),
        state_path=registry.parent.parent / f"{REGISTERED_GOAL_ID}.md", provider="sqlite",
    )
    scoped = read(goal_id=REGISTERED_GOAL_ID)
    assert not scoped["promotion_readiness_summary"]["available"]
    assert scoped["promotion_gate"]["readiness"]["available"]
    private = read(include_presentation_projections=False)
    assert "promotion_gate" not in private
    assert private["promotion_readiness_summary"]["available"]
    assert len(calls) == len(set(calls)) == 3
