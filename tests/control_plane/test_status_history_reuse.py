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


@pytest.mark.parametrize("scope", [None, REGISTERED_GOAL_ID])
def test_status_keeps_the_instance_read_with_its_title(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str | None,
) -> None:
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    registry, runtime = _write_fixture(tmp_path)
    for goal in (REGISTERED_GOAL_ID, SECOND_REGISTERED_GOAL_ID):
        initialize_canonical_source_fixture(runtime, goal, state_path=registry.parent.parent / f"{goal}.md")
    source = json.loads(registry.read_text(encoding="utf-8"))
    if scope is None:
        registry = runtime / "registry.global.json"
    source["goals"][0].update(goal_instance_id="first-edition", display_name="First")
    registry.write_text(json.dumps(source), encoding="utf-8")
    original_read = Path.read_bytes

    def replace_after_read(path: Path) -> bytes:
        data = original_read(path)
        if path == registry:
            source["goals"][0].update(goal_instance_id="second-edition", display_name="Second")
            registry.write_text(json.dumps(source), encoding="utf-8")
        return data

    monkeypatch.setattr(Path, "read_bytes", replace_after_read)

    def rows(goal_id):
        return collect_status(registry_path=registry, runtime_root_override=str(runtime),
                              goal_id=goal_id, limit=1)["run_history"]["goals"]

    for title, instance in [("First", "first-edition"), ("Second", "second-edition")]:
        row = next(item for item in rows(scope) if item["id"] == REGISTERED_GOAL_ID)
        assert (row["display_name"], row["goal_instance_id"]) == (title, instance)
    if scope is None:
        workspace = {row["id"]: row for row in rows(None)}
        assert workspace[SECOND_REGISTERED_GOAL_ID]["goal_instance_id"] is None
        assert "goal_instance_id" not in workspace[RUNTIME_ONLY_GOAL_ID]
    else:
        assert rows(SECOND_REGISTERED_GOAL_ID)[0]["goal_instance_id"] is None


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


def test_history_batches_digest_without_changing_physical_rows(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from loopx.control_plane.runtime import run_index_source as source

    path = tmp_path / "index.jsonl"
    rows = [json.dumps({"generated_at": str(i), "text": "x" * 4096}).encode() for i in range(600)]
    rows.insert(300, json.dumps({"generated_at": "large", "text": "大" * 400_000}, ensure_ascii=False).encode())
    # Overlay the first row after several batches, with blank and damaged rows
    # in the source and no final newline. All bytes belong to the snapshot.
    raw = b"\r\n".join(rows) + b'\n\n\xff\n{\n{"generated_at":"0","note":"last"}'
    path.write_bytes(raw)
    digest = Mock(wraps=hashlib.sha256())
    monkeypatch.setattr(source, "hashlib", Mock(sha256=Mock(return_value=digest)))
    snapshot = source.read_run_index_snapshot(
        path, tolerate_undecodable=True, skip_invalid_encoding=False, observe_source_revision=True,
    )

    assert snapshot.digest == "sha256:" + hashlib.sha256(raw).hexdigest()
    assert (snapshot.raw_count, snapshot.invalid_count, snapshot.undecodable_count) == (604, 2, 1)
    assert snapshot.source_revision is not None and not snapshot.rows_preserved
    assert snapshot.records == [{**json.loads(rows[0]), "note": "last"}, *map(json.loads, rows[1:])]
    # Bound transitions into the digest provider without a wall-clock threshold.
    assert 1 < digest.update.call_count < len(rows) // 10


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

    from loopx.control_plane.runtime.run_index_source import turn_history_scope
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
        if kwargs.get("method") != "work_item.replan_context":
            return project(request, **kwargs)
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
    with turn_history_scope():
        reads.clear()
        selected = collect_status(
            registry_path=registry, runtime_root_override=str(root), limit=1, goal_id=goal,
            agent_lane_id="agent-a", include_presentation_projections=False,
        )
        assert current == context(deepcopy(selected))
        assert positions[-1] == [3]
        assert context(selected, "agent-b")["evidence_count"] == 2
        assert reads == [path]
        with path.open("a") as stream:
            stream.write(json.dumps({**rows[0], "generated_at": "2026-09-17T00:01:00Z"}) + "\n")
        assert context(selected)["evidence_count"] == 3
        assert reads == [path] * 2
    # Neither an expired Turn nor a detached status can mask a source change.
    assert context(selected)["evidence_count"] == 3
    old_ref = current["evidence"][0]["evidence_ref"]
    assert context(status)["evidence_count"] == 3
    assert reads == [path] * 4
    path.write_text("")
    with pytest.raises(ValueError, match="unavailable"):
        context(status, evidence_ref=old_ref)
    assert reads == [path] * 5


def _initialize_registered_goal(registry: Path, runtime: Path) -> None:
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.authority_source_capture import (
        build_todo_runtime_shadow_projection,
    )

    initialize_canonical_authority(
        runtime, REGISTERED_GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=REGISTERED_GOAL_ID, todos=[]),
        state_path=registry.parent.parent / f"{REGISTERED_GOAL_ID}.md", provider="sqlite",
    )


def test_status_reuses_stable_legacy_promotion_sources(tmp_path, monkeypatch):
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
    assert calls == []

    # No revision proof means no reuse, even for a previously clean index.
    with monkeypatch.context() as unavailable:
        unavailable.setattr(readiness, "run_index_source_revision", lambda _path: None)
        assert not read()["promotion_gate"]["readiness"]["available"]
        assert len(calls) == len(set(calls)) == 3

    # No cross-request reuse. An unsampled legacy event is visible to both consumers.
    _write_run_index(runtime, SECOND_REGISTERED_GOAL_ID, [{
        "classification": readiness.PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-10-01T00:00:00Z",
    }])
    after = read()
    assert calls == []
    assert after["promotion_readiness_summary"]["goal_id"] == SECOND_REGISTERED_GOAL_ID
    assert after["promotion_gate"]["readiness"]["goal_id"] == SECOND_REGISTERED_GOAL_ID

    # A scoped summary must not inherit another Goal's runtime-wide result.
    _initialize_registered_goal(registry, runtime)
    index = runtime / "goals" / REGISTERED_GOAL_ID / "runs" / "index.jsonl"
    scoped = read(goal_id=REGISTERED_GOAL_ID)
    assert not scoped["promotion_readiness_summary"]["available"]
    assert scoped["promotion_gate"]["readiness"]["goal_id"] == SECOND_REGISTERED_GOAL_ID
    assert index not in calls
    assert {p.parent.parent.name for p in calls} == {SECOND_REGISTERED_GOAL_ID, RUNTIME_ONLY_GOAL_ID}

    # A matching source revision can serve both lookups without sharing
    # their winners. The global gate still sees a newer event elsewhere.
    event = {
        "classification": readiness.PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-09-19T00:00:00Z",
    }
    _write_run_index(runtime, REGISTERED_GOAL_ID, [event])
    scoped = read(goal_id=REGISTERED_GOAL_ID)
    assert scoped["promotion_readiness_summary"]["generated_at"] == event["generated_at"]
    assert scoped["promotion_gate"]["readiness"]["goal_id"] == SECOND_REGISTERED_GOAL_ID
    assert index not in calls

    with monkeypatch.context() as unavailable:
        unavailable.setattr(readiness, "run_index_source_revision", lambda _path: None)
        scoped = read(goal_id=REGISTERED_GOAL_ID)
        assert scoped["promotion_readiness_summary"]["generated_at"] == event["generated_at"]
        assert calls.count(index) == 2

    private = read(include_presentation_projections=False)
    assert "promotion_gate" not in private
    assert private["promotion_readiness_summary"]["available"]
    assert len(calls) == len(set(calls)) == 3


@pytest.mark.parametrize("change", ["append", "replace", "create"])
def test_global_status_rechecks_legacy_indexes_at_gate_time(tmp_path, monkeypatch, change):
    from loopx import status
    from loopx.control_plane.runtime.promotion_readiness import PROMOTION_READINESS_CLASSIFICATION

    registry, runtime = _write_fixture(tmp_path)
    goal = "late-goal" if change == "create" else REGISTERED_GOAL_ID
    path = runtime / "goals" / goal / "runs" / "index.jsonl"
    original = status.build_promotion_gate

    def change_before_gate(**kwargs):
        path.parent.mkdir(parents=True, exist_ok=True)
        event = json.dumps({
            "classification": PROMOTION_READINESS_CLASSIFICATION,
            "generated_at": "2026-10-01T00:00:00Z",
        }) + "\n"
        if change == "replace":
            replacement = path.with_suffix(".new")
            replacement.write_text(event.ljust(path.stat().st_size), encoding="utf-8")
            replacement.replace(path)
        else:
            with path.open("a", encoding="utf-8") as stream:
                stream.write(event)
        return original(**kwargs)

    monkeypatch.setattr(status, "build_promotion_gate", change_before_gate)
    payload = collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0)
    assert payload["promotion_gate"]["readiness"]["goal_id"] == goal
    assert payload["promotion_readiness_summary"]["goal_id"] == goal


@pytest.mark.parametrize("shape", ["overlay", "bare-cr", "embedded-cr", "escaped"])
def test_global_status_preserves_raw_legacy_promotion_events(tmp_path, shape):
    from loopx.control_plane.runtime.promotion_readiness import PROMOTION_READINESS_CLASSIFICATION

    registry, runtime = _write_fixture(tmp_path)
    path = runtime / "goals" / RUNTIME_ONLY_GOAL_ID / "runs" / "index.jsonl"
    stamp = "2026-10-01T00:00:00Z"
    event = json.dumps({"classification": PROMOTION_READINESS_CLASSIFICATION, "generated_at": stamp})
    other = json.dumps({"classification": "ordinary", "generated_at": stamp})
    rows = {
        "overlay": event + "\n" + other,
        "bare-cr": other + "\r" + event,
        "embedded-cr": '{"nested":\r' + event + '\r}',
        "escaped": event.replace("canary", r"\u0063anary"),
    }
    path.write_bytes(rows[shape].encode())
    payload = collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0)
    assert payload["promotion_gate"]["readiness"]["goal_id"] == RUNTIME_ONLY_GOAL_ID
    assert payload["promotion_readiness_summary"]["generated_at"] == stamp


@pytest.mark.parametrize("overlay", [False, True])
def test_global_readiness_keeps_first_raw_tie_and_checks_artifacts_at_gate(tmp_path, monkeypatch, overlay):
    from loopx import status
    from loopx.control_plane.runtime import promotion_readiness as readiness

    registry, runtime = _write_fixture(tmp_path)
    runs = runtime / "goals" / REGISTERED_GOAL_ID / "runs"
    artifact = runs / "first.json"
    event = {
        "classification": readiness.PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-10-01T00:00:00Z",
        "json_path": str(artifact),
        "recommended_action": "first",
    }
    rows = [
        event,
        dict(event, json_path=str(artifact if overlay else runs / "second.json"), recommended_action="tie"),
        dict(event, generated_at="2026-09-01T00:00:00Z", recommended_action="older"),
    ]
    index = runs / "index.jsonl"
    index.write_bytes(b"\r\n".join(json.dumps(row).encode() for row in rows))
    original = status.build_promotion_gate

    def publish_artifact(**kwargs):
        artifact.write_text("{}", encoding="utf-8")
        return original(**kwargs)

    monkeypatch.setattr(status, "build_promotion_gate", publish_artifact)
    payload = collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0)
    result = payload["promotion_gate"]["readiness"]
    assert result["recommended_action"] == "first"
    assert result["json_exists"] is True
    assert payload["promotion_readiness_summary"]["goal_id"] == REGISTERED_GOAL_ID


@pytest.mark.parametrize("change", ["remove", "rewrite", "runtime"])
def test_global_status_rechecks_positive_readiness_before_projection(tmp_path, monkeypatch, change):
    from loopx import status
    from loopx.control_plane.runtime import promotion_readiness as readiness

    registry, runtime = _write_fixture(tmp_path)
    event = {
        "classification": readiness.PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-10-01T00:00:00Z",
    }
    _write_run_index(runtime, REGISTERED_GOAL_ID, [event])
    index = runtime / "goals" / REGISTERED_GOAL_ID / "runs" / "index.jsonl"
    original = status.build_promotion_gate

    def change_before_gate(**kwargs):
        if change == "runtime":
            ledger = runtime / readiness.PROMOTION_READINESS_RUNTIME_INDEX
            ledger.parent.mkdir(parents=True)
            # Runtime evidence has priority even when a legacy event is newer.
            ledger.write_text(json.dumps(dict(event, generated_at="2026-09-01T00:00:00Z")))
        elif change == "remove":
            index.unlink()
        else:
            index.write_text('{"classification":"ordinary"}\\n')
        return original(**kwargs)

    monkeypatch.setattr(status, "build_promotion_gate", change_before_gate)
    payload = collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0)
    gate = payload["promotion_gate"]["readiness"]
    summary = payload["promotion_readiness_summary"]
    if change == "runtime":
        for result in (gate, summary):
            assert result["available"]
            assert result["source"] == "runtime_release_ledger"
            assert result["generated_at"] == "2026-09-01T00:00:00Z"
    else:
        # The history sample predates the change. It cannot grant readiness.
        assert not gate["available"]
        assert not payload["promotion_gate"]["can_promote"]
        assert summary["available"] and summary["source"] == "run_history"
        assert summary["generated_at"] == event["generated_at"]


def test_scoped_readiness_does_not_attach_private_replan_evidence(tmp_path):
    from loopx.control_plane.work_items.replan_context_codec import ReplanRunHistory

    registry, runtime = _write_fixture(tmp_path)
    _initialize_registered_goal(registry, runtime)
    for presentation in (True, False):
        payload = collect_status(
            registry_path=registry, runtime_root_override=str(runtime), limit=0,
            goal_id=REGISTERED_GOAL_ID, agent_lane_id="agent-a",
            include_presentation_projections=presentation,
        )
        assert isinstance(payload["run_history"], ReplanRunHistory) is (not presentation)


@pytest.mark.parametrize("change", ["replace", "runtime", "artifact"])
def test_scoped_readiness_rechecks_sources_after_global_gate(tmp_path, monkeypatch, change):
    from loopx import status
    from loopx.control_plane.runtime import promotion_readiness as readiness

    registry, runtime = _write_fixture(tmp_path)
    _initialize_registered_goal(registry, runtime)
    goal = REGISTERED_GOAL_ID
    event = {
        "classification": readiness.PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-10-01T00:00:00Z",
    }
    # Leave the event outside sampled history so only the full lookup can
    # supply its artifact flags. A sampled tie retains the earlier snapshot.
    later = [
        {"classification": "ordinary", "generated_at": f"2026-12-01T00:00:{i:02d}Z"}
        for i in range(status.STATUS_CONTROL_PLANE_CONTEXT_LIMIT)
    ]
    _write_run_index(runtime, goal, [event, *later])
    index = runtime / "goals" / goal / "runs" / "index.jsonl"
    original = status.build_promotion_gate

    def change_after_gate(**kwargs):
        gate = original(**kwargs)
        if change == "replace":
            new = index.with_suffix(".new")
            new.write_bytes(index.read_bytes().replace(b"2026-10", b"2026-11"))
            new.replace(index)
        elif change == "runtime":
            ledger = runtime / readiness.PROMOTION_READINESS_RUNTIME_INDEX
            ledger.parent.mkdir(parents=True)
            ledger.write_text(json.dumps(dict(event, generated_at="2026-09-01T00:00:00Z")))
        else:
            index.with_name("artifact.json").unlink()
        return gate

    monkeypatch.setattr(status, "build_promotion_gate", change_after_gate)
    payload = collect_status(registry_path=registry, runtime_root_override=str(runtime), limit=0, goal_id=goal)
    gate = payload["promotion_gate"]["readiness"]
    summary = payload["promotion_readiness_summary"]
    assert summary["sample_run_count"] == 0
    assert gate["generated_at"] == event["generated_at"]
    assert gate["json_exists"]
    if change == "runtime":
        assert summary["source"] == "runtime_release_ledger"
        assert summary["generated_at"] == "2026-09-01T00:00:00Z"
    elif change == "replace":
        assert summary["generated_at"] == "2026-11-01T00:00:00Z"
    else:
        assert summary["generated_at"] == event["generated_at"]
        assert not summary["json_exists"]


def test_turn_history_reuses_only_verified_source_bytes(tmp_path, monkeypatch):
    from copy import deepcopy

    from loopx.control_plane.runtime import run_index_source as source
    from loopx.control_plane.work_items import replan_context_codec as codec
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture

    registry, root = _write_fixture(tmp_path)
    goal = REGISTERED_GOAL_ID
    initialize_canonical_source_fixture(root, goal, state_path=registry.parent.parent / f"{goal}.md")
    path = root / "goals" / goal / "runs" / "index.jsonl"
    row = {"generated_at": "2026-09-17T00:00:00Z", "agent_id": "agent-a",
           "classification": "bounded_probe", "progress_observation": {"evidence_ids": ["first"]}}
    _write_run_index(root, goal, [row, {**row, "health_check": "updated"}])
    reads = []
    load = history_module.load_index_snapshot
    collect = history_module.collect_history
    projected = []

    def capture_history(**kwargs):
        result = collect(**kwargs)
        projected.append(result["runs"])
        return result

    def count_reads(index, **kwargs):
        reads.append(index)
        return load(index, **kwargs)

    captures = []
    project = codec.ScopedReplanIndex.from_index

    def observe(*args, **kwargs):
        captures.append(args[1])
        return project(*args, **kwargs)

    monkeypatch.setattr(codec.ScopedReplanIndex, "from_index", staticmethod(observe))

    def read():
        captures.clear()
        status = collect_status(
            registry_path=registry, runtime_root_override=str(root), limit=1, goal_id=goal,
            agent_lane_id="agent-a", include_presentation_projections=False,
        )
        history = status["run_history"]
        if not path.exists():
            assert not hasattr(history, "scoped_index")
            assert not history["goals"][0]["latest_runs"]
            return ()
        if source.turn_history_source.get() is not None:
            # Selecting work and copying a status must never build a lane archive.
            assert type(deepcopy(history)) is dict
            assert not captures
            invalid = dict(status, run_history=dict(history, ok=False))
            with pytest.raises(ValueError, match="history source failed"):
                codec._current_index(invalid, goal, "agent-a")
        view = codec._current_index(status, goal, "agent-a")
        assert captures == ["agent-a"]
        return view.entries

    monkeypatch.setattr(history_module, "load_index_snapshot", count_reads)
    monkeypatch.setattr(history_module, "collect_history", capture_history)
    with source.turn_history_scope():
        first = read()
        assert first[0][1]["health_check"] == "updated"
        first[0][1]["progress_observation"]["evidence_ids"].append("caller")
        projected[-1][0]["progress_observation"]["evidence_ids"].append("projection")
        assert read()[0][1]["progress_observation"]["evidence_ids"] == ["first"]
        assert reads == [path]
        # Matching metadata cannot excuse a different digest.
        revision = source.run_index_source_revision(path)
        with monkeypatch.context() as same_stat:
            same_stat.setattr(source, "_run_index_revision", lambda _: revision)
            # A change between selection and the deferred read must also
            # invalidate the snapshot, even before another status collection.
            selected = collect_status(
                registry_path=registry, runtime_root_override=str(root), limit=1, goal_id=goal,
                agent_lane_id="agent-a", include_presentation_projections=False,
            )
            path.write_bytes(path.read_bytes().replace(b"first", b"other"))
            assert codec._current_index(selected, goal, "agent-a") is None
            assert read()[0][1]["progress_observation"]["evidence_ids"] == ["other"]
        assert read()[0][1]["progress_observation"]["evidence_ids"] == ["other"]
        with path.open("ab") as stream:
            stream.write(b"\xff")
        with pytest.raises(UnicodeDecodeError):
            read()
        path.unlink()
        assert read() == ()
        _write_run_index(root, goal, [row])
        assert len(read()) == 1
    reads.clear()
    assert len(read()) == 1
    assert reads == [path]


def test_turn_history_rechecks_retry_clock_and_isolates_filtered_reads(tmp_path, monkeypatch):
    from loopx.control_plane.runtime import run_context_retention as policy
    from loopx.control_plane.runtime.run_index_source import TurnHistorySource

    registry, root = _write_fixture(tmp_path)
    goal = REGISTERED_GOAL_ID
    start, due = "2026-12-20T12:00:00Z", "2026-12-20T12:10:00Z"
    waiting = {
        "generated_at": start, "agent_id": "agent-a", "todo_id": "todo_retry1",
        "turn_instance_id": "turn-1", "delivery_outcome": "outcome_gap",
        "progress_observation": {"result_class": "blocked"},
        "blocked_retry": {
            "schema_version": "quota_blocked_retry_v0", "source": "turn_settlement",
            "todo_id": "todo_retry1", "observed_at": start, "due_at": due, "resume_when": f"resume_at:{due}",
        },
    }
    peer = {"generated_at": due, "agent_id": "agent-b", "human_reward": {"score": 1}}
    _write_run_index(root, goal, [waiting, peer])
    source = TurnHistorySource()
    batches = []
    evaluate = policy._evaluate

    def observe(operation, payload):
        if operation == "select_semantic_history":
            batches.append(len(payload["runs"]))
        return evaluate(operation, payload)

    monkeypatch.setattr(policy, "_evaluate", observe)

    def read(at, **filters):
        monkeypatch.setattr(policy, "now_utc_iso", lambda: at)
        return collect_history(
            registry_path=registry, runtime_root=root, goal_id=goal, limit=1,
            _turn_source=source, index_observer=lambda *_: None, **filters,
        )["goals"][0]["semantic_history"]

    expired = read(due)
    assert expired["active_blocked_retry_runs"] == []
    expired["latest_owner_correction_run"]["human_reward"]["score"] = 0
    live = read(start, agent_lane_id="agent-b")
    assert live["latest_owner_correction_run"]["human_reward"]["score"] == 1
    assert [row["turn_instance_id"] for row in live["active_blocked_retry_runs"]] == ["turn-1"]
    assert read(due)["active_blocked_retry_runs"] == []
    assert batches == [2]
    assert read(start, scoped_agent_id="agent-b")["active_blocked_retry_runs"] == []
    assert read(start, since=due)["active_blocked_retry_runs"] == []
    assert read(start) == live
    assert batches == [2, 1, 1, 2]
    progress = {"generated_at": "2026-12-20T12:11:00Z", "agent_id": "agent-a", "todo_id": waiting["todo_id"]}
    _write_run_index(root, goal, [waiting, peer, progress])
    assert read(start)["active_blocked_retry_runs"] == []
    assert batches[-1] == 3


def test_overlapping_status_reads_share_only_verified_input(tmp_path, monkeypatch):
    import threading
    import weakref
    from concurrent.futures import ThreadPoolExecutor
    from loopx.control_plane.runtime import run_index_source as source

    registry, root = _write_fixture(tmp_path)
    goal = REGISTERED_GOAL_ID
    path = root / "goals" / goal / "runs" / "index.jsonl"
    _write_run_index(root, goal, [{"generated_at": "2026-09-17T00:00:00Z",
                                  "agent_id": "alpha", "detail": {"items": ["first"]}}])
    first_seen, release = threading.Event(), threading.Event()
    loads = []
    original = history_module.load_index_snapshot

    def observe(index, **kwargs):
        snapshot = original(index, **kwargs)
        loads.append(weakref.ref(snapshot))
        return snapshot

    def read(hold=False):
        def observer(*_):
            if hold:
                first_seen.set()
                assert release.wait(30)

        result = collect_status_history(
            registry_path=registry, runtime_root=root, goal_id=goal, limit=1, agent_lane_id="alpha",
            status_include_runtime_goals=False, index_observer=observer, _turn_source=source.TurnHistorySource(),
        )
        return result.status_history["goals"][0]["latest_runs"][0]["detail"]["items"]

    monkeypatch.setattr(history_module, "load_index_snapshot", observe)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(read, True)
        try:
            assert first_seen.wait(10)
            read().append("local edit")
            assert read() == ["first"]
            assert len(loads) == 1
            # A matching stat alone never grants access to the previous bytes.
            revision = source.run_index_source_revision(path)
            with monkeypatch.context() as changed:
                changed.setattr(source, "_run_index_revision", lambda _: revision)
                path.write_bytes(path.read_bytes().replace(b"first", b"other"))
                assert read() == ["other"]
                path.write_bytes(b"\xff")
                with pytest.raises(UnicodeDecodeError):
                    read()
            with monkeypatch.context() as denied:
                def refuse(self, *args, **kwargs):
                    if self == path:
                        raise PermissionError()
                    return original_open(self, *args, **kwargs)

                original_open = Path.open
                denied.setattr(Path, "open", refuse)
                with pytest.raises(PermissionError):
                    read()
        finally:
            release.set()
        assert first.result() == ["first"]
    assert loads[0]() is None


def test_turn_history_redecodes_only_appends_after_complete_verified_rows(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from loopx.control_plane.runtime import run_index_source as source

    registry, root = _write_fixture(tmp_path)
    goal = REGISTERED_GOAL_ID
    path = root / "goals" / goal / "runs" / "index.jsonl"
    first = b'{"generated_at":"2026-01-01","agent_id":"a","note":"first"}\r\n'
    overlay = b'{"generated_at":"2026-01-01","note":null}\n'
    peer = b'{"generated_at":"2026-01-02","agent_id":"b"}\n'
    turn = source.TurnHistorySource()
    decoded = []

    def observe(line):
        decoded.append(line.encode())
        return json.loads(line)

    def read():
        with monkeypatch.context() as patch:
            patch.setattr(source, "json", SimpleNamespace(loads=observe, JSONDecodeError=json.JSONDecodeError))
            decoded.clear()
            collect_history(registry_path=registry, runtime_root=root, goal_id=goal, limit=1,
                            index_observer=lambda *_: None, _turn_source=turn)
        snapshot = turn.entry.snapshot
        assert snapshot == history_module.load_index_snapshot(
            path, include_artifact_status=False, observe_source_revision=True,
        )
        return snapshot

    path.write_bytes(first)
    original = read()
    path.write_bytes(first + overlay + peer)
    updated = read()
    assert decoded == [overlay, peer]
    assert original.records[0]["note"] == "first"
    assert updated.records[0]["note"] is None
    assert updated.raw_count == 3 and not updated.rows_preserved
    # Growth can also replace old bytes or extend an unterminated record.
    replaced = first.replace(b"first", b"other")
    path.write_bytes(replaced + overlay + peer + b"\n")
    read()
    assert decoded == [replaced, overlay, peer]
    path.write_bytes(first.rstrip())
    read()
    path.write_bytes(first.rstrip() + peer)
    assert read().invalid_count == 1
    path.write_bytes(first)
    read()
    path.write_bytes(first + b"\xff")
    with pytest.raises(UnicodeDecodeError):
        read()
