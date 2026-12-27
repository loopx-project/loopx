"""Real file publication, concurrency and preview guarantees of the experimental log."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import json

import pytest

from loopx.control_plane.agents import supervisor_event_log as log
from loopx.control_plane.agents.supervisor_events import record_supervisor_proposal, record_supervisor_receipt

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")

GOAL = "supervisor-log-fixture"
SUPERVISOR = {"enabled": True, "agent_id": "agent-a", "supervised_agents": ["agent-b"]}
DECISION = {"decision_id": "inject-1", "kind": "inject", "target_agent_id": "agent-b",
    "message": "Check the validation evidence.", "reason_codes": ["evidence-gap"], "evidence_refs": ["effect:1"]}

def _receipt(path: Path, receipt_id: str):
    try:
        result = record_supervisor_receipt(log_path=path, goal_id=GOAL, execute=True,
            host_capabilities=["session_message_injection"], receipt={"receipt_id": receipt_id, "decision_id": "inject-1",
                "adapter_id": "fixture-host", "outcome": "executed", "authority_ref": "owner:1",
                "rollback_boundary": {"mode": "compensating_action", "ref": "policy:1", "automatic": False},
                "evidence_refs": ["effect:1"], "reason_codes": ["adapter-success"]})
        return result["appended"]
    except ValueError as exc:
        return str(exc)

def _proposal(path: Path, *, execute=True, goal_id=GOAL):
    return record_supervisor_proposal(log_path=path, goal_id=goal_id,
        supervisor=SUPERVISOR, decision=DECISION, execute=execute)

def test_earlier_refusal_replays_without_reopening_executed_decision(tmp_path):
    path = tmp_path / "supervisor-events.jsonl"
    _proposal(path)
    refusal = {"receipt_id": "refusal", "decision_id": "inject-1", "adapter_id": "fixture-host",
               "outcome": "rejected", "evidence_refs": ["host:1"], "reason_codes": ["missing-capability"]}
    args = dict(log_path=path, goal_id=GOAL, receipt=refusal)
    first = record_supervisor_receipt(**args, execute=True)
    assert first["event"]["append_sequence"] == 2
    assert _receipt(path, "success") is True
    before = path.read_bytes()
    for execute in (False, True):
        replay = record_supervisor_receipt(**args, execute=execute)
        assert not replay["appended"] and not replay["would_append"]
        assert replay["event"] == first["event"]
        row = replay["projection"]["items"][0]
        assert row["execution_status"] == "executed" and row["receipt_count"] == 2
    with pytest.raises(log.SupervisorEventConflictError, match="event_id_conflict"):
        record_supervisor_receipt(**{**args, "receipt": {**refusal, "adapter_id": "changed"}}, execute=True)
    with pytest.raises(ValueError, match="already has an executed receipt"):
        record_supervisor_receipt(**{**args, "receipt": {**refusal, "receipt_id": "new"}}, execute=True)
    assert path.read_bytes() == before


def test_competing_executed_receipts_are_serialized(tmp_path):
    path = tmp_path / "supervisor-events.jsonl"
    _proposal(path)
    with ProcessPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_receipt, [path, path], ["receipt-a", "receipt-b"]))
    assert results.count(True) == 1, results
    assert sum(isinstance(row, str) and "already has an executed receipt" in row for row in results) == 1
    assert len(log.SupervisorEventStore(path).load()) == 2

def test_preview_does_not_publish_or_sync_and_checks_full_identity(tmp_path, monkeypatch):
    path = tmp_path / "supervisor-events.jsonl"
    _proposal(path)
    before = path.read_bytes()
    def forbidden(*args, **kwargs):
        raise AssertionError("preview attempted durable IO")
    monkeypatch.setattr(log, "atomic_write_state_text", forbidden)
    monkeypatch.setattr(log, "verify_state_text_durable", forbidden)
    assert _proposal(path, execute=False)["appended"] is False
    with pytest.raises(log.SupervisorEventConflictError, match="another Goal"):
        _proposal(path, execute=False, goal_id="other-goal")
    assert path.read_bytes() == before

def test_commit_unknown_retry_recovers_same_record(tmp_path, monkeypatch):
    path = tmp_path / "supervisor-events.jsonl"
    write = log.atomic_write_state_text
    def uncertain(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError("simulated acknowledgement loss")
    with monkeypatch.context() as patch:
        patch.setattr(log, "atomic_write_state_text", uncertain)
        with pytest.raises(log.SupervisorEventCommitUnknownError):
            _proposal(path)
    assert _proposal(path)["appended"] is False
    assert len(log.SupervisorEventStore(path).load()) == 1

@pytest.mark.parametrize("row", ["{broken", json.dumps({"schema_version": "loopx_state_event_v0"})])
def test_invalid_or_retired_schema_is_not_empty_history(tmp_path, row):
    path = tmp_path / "supervisor-events.jsonl"
    path.write_text(row + "\n")
    before = path.read_bytes()
    with pytest.raises(log.SupervisorEventError):
        _proposal(path)
    assert path.read_bytes() == before


@pytest.mark.parametrize("separator", ["\u0085", "\u2028", "\u2029"])
def test_unicode_separators_inside_json_are_not_record_boundaries(tmp_path, separator):
    path = tmp_path / "supervisor-events.jsonl"
    event = _proposal(path, execute=False)["event"]
    event["payload"]["decision"]["message"] = "before" + separator + "after"
    path.write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
    before = path.read_bytes()
    assert log.SupervisorEventStore(path).load() == [event]
    assert path.read_bytes() == before


def test_supervisor_observe_50_peers_hydrates_paginated_sqlite_projection_and_retrieves_omitted(tmp_path, monkeypatch):
    from loopx.cli_runtime import main as loopx_main
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    peers = [f"agent-{index:02d}" for index in range(1, 51)]
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider="sqlite",
        goal_id="goal-fifty",
        registered_agents=["agent-00", *peers],
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "agent-00",
        "mode": "proposal_only",
        "supervised_agents": peers,
    }
    registry_path.write_text(json.dumps(registry_doc, indent=2), encoding="utf-8")

    def _run_json(argv: list[str]) -> dict:
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            code = loopx_main(argv)
        assert code == 0, buf.getvalue()
        return json.loads(buf.getvalue())

    added = _run_json(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "todo",
            "add",
            "--goal-id",
            "goal-fifty",
            "--role",
            "agent",
            "--priority",
            "P0",
            "--claimed-by",
            "agent-42",
            "--operation-id",
            "op-agent-42-work",
            "--text",
            "Advance page-2 peer work",
        ]
    )
    assert added["ok"] is True

    observed = _run_json(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "supervisor-observe",
            "--goal-id",
            "goal-fifty",
            "--agent-id",
            "agent-00",
        ]
    )
    assert observed["ok"] is True
    fleet = observed["peer_fleet_summary"]
    assert fleet["total_supervised_count"] == 50
    assert fleet["visible_peer_count"] == 8
    assert fleet["omitted_peer_count"] == 42
    assert fleet["unloaded_peer_count"] == 0
    assert fleet["distressed_peer_count"] == 0
    visible = observed["peers"]
    assert len(visible) == 8
    assert all(row["state"] not in {"unknown", "not_loaded"} for row in visible), visible
    assert visible[0]["agent_id"] == "agent-42"
    assert visible[0]["current_todo"] is not None
    cold_path = observed["payload_compaction"]["full_detail_cold_path"]
    digest = observed["payload_compaction"]["peer_order_digest"]
    assert isinstance(digest, str) and len(digest) == 16
    assert cold_path == f"supervisor-observe --goal-id goal-fifty --agent-id agent-00 --peer-offset 8 --peer-order-digest {digest}"

    # Verify omitted peers beyond page 1 are genuinely retrievable via agent-directory pagination.
    page1 = _run_json(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "agent-directory",
            "--goal-id",
            "goal-fifty",
            "--agent-id",
            "agent-00",
        ]
    )
    assert page1["ok"] is True
    next_cursor = page1.get("pagination", {}).get("next_cursor") or page1.get("next_cursor")
    assert isinstance(next_cursor, str) and next_cursor
    page2 = _run_json(
        [
            "--format",
            "json",
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "agent-directory",
            "--goal-id",
            "goal-fifty",
            "--agent-id",
            "agent-00",
            "--cursor",
            next_cursor,
        ]
    )
    assert page2["ok"] is True
    page2_rows = page2.get("rows") or []
    page2_ids = {row["agent_id"] for row in page2_rows if isinstance(row, dict) and "agent_id" in row}
    assert "agent-42" in page2_ids

    # Real agent_lane_lock on a peer without a task lease must count as active (0 -> 1 -> 0)
    # and forbid host restart while held.
    from loopx.control_plane.turn_driver.lane_fence import agent_lane_lock

    observe_argv = [
        "--format", "json",
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "supervisor-observe",
        "--goal-id", "goal-fifty",
        "--agent-id", "agent-00",
    ]
    before_lock = _run_json(observe_argv)
    assert before_lock["peer_fleet_summary"]["active_execution_peer_count"] == 0
    assert before_lock["peer_fleet_summary"]["no_active_execution_observed"] is True
    assert before_lock["peer_fleet_summary"]["observation_consistency"] == "best_effort_per_peer_scan"
    assert "safe_for_host_restart" not in before_lock["peer_fleet_summary"]

    with agent_lane_lock(runtime_root=runtime_root, goal_id="goal-fifty", agent_id="agent-49") as (_target, lock_path):
        assert lock_path is not None
        during_lock = _run_json(observe_argv)
        fleet_during = during_lock["peer_fleet_summary"]
        assert fleet_during["active_execution_peer_count"] == 1, fleet_during
        assert fleet_during["unknown_liveness_peer_count"] == 0, fleet_during
        assert fleet_during["no_active_execution_observed"] is False, fleet_during
        assert "safe_for_host_restart" not in fleet_during
        locked_rows = [row for row in during_lock["peers"] if row["agent_id"] == "agent-49"]
        assert len(locked_rows) == 1
        assert locked_rows[0]["execution"]["lane"] == "live"
        assert locked_rows[0]["execution"]["active"] is True

        # Corrupt holder metadata while the same exclusive lock remains held:
        # active count stays factual (0), unknown liveness rises to 1, and restart stays forbidden.
        original_holder_bytes = lock_path.read_bytes()
        try:
            lock_path.write_text("{", encoding="utf-8")
            corrupted = _run_json(observe_argv)
            fleet_corrupted = corrupted["peer_fleet_summary"]
            assert fleet_corrupted["active_execution_peer_count"] == 0, fleet_corrupted
            assert fleet_corrupted["unknown_liveness_peer_count"] == 1, fleet_corrupted
            assert fleet_corrupted["no_active_execution_observed"] is False, fleet_corrupted
            assert "safe_for_host_restart" not in fleet_corrupted
            corrupted_rows = [row for row in corrupted["peers"] if row["agent_id"] == "agent-49"]
            assert len(corrupted_rows) == 1
            assert corrupted_rows[0]["execution"]["lane"] == "unreadable"
        finally:
            lock_path.write_bytes(original_holder_bytes)

        # Restoring holder metadata while still locked returns to active=1, no_active_execution_observed=False.
        repaired = _run_json(observe_argv)
        fleet_repaired = repaired["peer_fleet_summary"]
        assert fleet_repaired["active_execution_peer_count"] == 1, fleet_repaired
        assert fleet_repaired["unknown_liveness_peer_count"] == 0, fleet_repaired
        assert fleet_repaired["no_active_execution_observed"] is False, fleet_repaired
        assert "safe_for_host_restart" not in fleet_repaired

        # Transient missing supplemental execution facts while the later-page lane remains held:
        # active stays factual (0), unknown liveness rises (>0), and restart stays forbidden.
        from loopx.cli_commands import support_control_supervisor

        with monkeypatch.context() as patch:
            patch.setattr(support_control_supervisor, "collect_agent_execution_facts", lambda **_kw: None)
            unobserved = _run_json(observe_argv)
            fleet_unobserved = unobserved["peer_fleet_summary"]
            assert fleet_unobserved["active_execution_peer_count"] == 0, fleet_unobserved
            assert fleet_unobserved["unknown_liveness_peer_count"] >= 1, fleet_unobserved
            assert fleet_unobserved["no_active_execution_observed"] is False, fleet_unobserved
            assert "safe_for_host_restart" not in fleet_unobserved

        recovered = _run_json(observe_argv)
        fleet_recovered = recovered["peer_fleet_summary"]
        assert fleet_recovered["active_execution_peer_count"] == 1, fleet_recovered
        assert fleet_recovered["unknown_liveness_peer_count"] == 0, fleet_recovered
        assert fleet_recovered["no_active_execution_observed"] is False, fleet_recovered
        assert "safe_for_host_restart" not in fleet_recovered

    after_lock = _run_json(observe_argv)
    assert after_lock["peer_fleet_summary"]["active_execution_peer_count"] == 0
    assert after_lock["peer_fleet_summary"]["unknown_liveness_peer_count"] == 0
    assert after_lock["peer_fleet_summary"]["no_active_execution_observed"] is True
    assert after_lock["peer_fleet_summary"]["observation_consistency"] == "best_effort_per_peer_scan"
    assert "safe_for_host_restart" not in after_lock["peer_fleet_summary"]



@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_supervisor_observe_withholds_host_restart_advice_under_overlapping_handoffs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """Per-peer scans cannot certify point-in-time quiescence; withhold safe_for_host_restart even when handoffs hide a live lock."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.control_plane.agents import execution_facts as exec_facts_mod
    from loopx.control_plane.turn_driver.lane_fence import agent_lane_lock
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    peers = [f"agent-{index:02d}" for index in range(1, 9)]
    goal_id = f"goal-handoff-honest-{provider}"
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider=provider,
        goal_id=goal_id,
        registered_agents=["agent-00", *peers],
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "agent-00",
        "supervised_agents": peers,
    }
    registry_path.write_text(json.dumps(registry_doc, indent=2) + "\n", encoding="utf-8")

    def _run_json(argv: list[str]) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main(argv)
        assert rc == 0, buf.getvalue()
        return json.loads(buf.getvalue())

    observe_argv = [
        "--format", "json",
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "supervisor-observe",
        "--goal-id", goal_id,
        "--agent-id", "agent-00",
    ]

    real_lane_fact = exec_facts_mod._lane_fact
    cm08 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-08")
    cm04 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-04")
    cm01 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-01")
    held = {"08": False, "04": False, "01": False}

    def _overlapping_handoff_lane_fact(root: Path, *, goal_id: str, agent_id: str) -> dict:
        result = real_lane_fact(root, goal_id=goal_id, agent_id=agent_id)
        if agent_id == "agent-04" and held["08"] and not held["04"]:
            cm04.__enter__()
            held["04"] = True
            cm08.__exit__(None, None, None)
            held["08"] = False
        elif agent_id == "agent-01" and held["04"] and not held["01"]:
            cm01.__enter__()
            held["01"] = True
            cm04.__exit__(None, None, None)
            held["04"] = False
        return result

    try:
        cm08.__enter__()
        held["08"] = True
        with monkeypatch.context() as patch:
            patch.setattr(exec_facts_mod, "_lane_fact", _overlapping_handoff_lane_fact)
            during_handoff = _run_json(observe_argv)
        fleet_handoff = during_handoff["peer_fleet_summary"]
        assert "safe_for_host_restart" not in fleet_handoff
        assert fleet_handoff["observation_consistency"] == "best_effort_per_peer_scan"

        # Independent readback shows agent-04 or agent-01 still live; steady-state scan reports active=1.
        live_holder = "agent-01" if held["01"] else "agent-04"
        assert real_lane_fact(runtime_root, goal_id=goal_id, agent_id=live_holder)["lane"] == "live"
        steady_held = _run_json(observe_argv)["peer_fleet_summary"]
        assert steady_held["active_execution_peer_count"] == 1
        assert steady_held["no_active_execution_observed"] is False
        assert "safe_for_host_restart" not in steady_held
    finally:
        if held["01"]:
            cm01.__exit__(None, None, None)
        if held["04"]:
            cm04.__exit__(None, None, None)
        if held["08"]:
            cm08.__exit__(None, None, None)

    after_release = _run_json(observe_argv)["peer_fleet_summary"]
    assert after_release["active_execution_peer_count"] == 0
    assert after_release["unknown_liveness_peer_count"] == 0
    assert after_release["no_active_execution_observed"] is True
    assert after_release["observation_consistency"] == "best_effort_per_peer_scan"
    assert "safe_for_host_restart" not in after_release


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fleet_size,target_peer", [(9, "agent-09"), (50, "agent-49")])
def test_supervisor_observe_cold_path_pagination_preserves_omitted_peer_validation_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    fleet_size: int,
    target_peer: str,
) -> None:
    """Walking full_detail_cold_path via supervisor-observe --peer-offset must recover omitted peer evidence on File and SQLite."""
    import io
    import shlex
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    peers = [f"agent-{index:02d}" for index in range(1, fleet_size + 1)]
    goal_id = f"goal-ev-{provider}-{fleet_size}"
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider=provider,
        goal_id=goal_id,
        registered_agents=["agent-00", *peers],
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "agent-00",
        "supervised_agents": peers,
    }
    registry_path.write_text(json.dumps(registry_doc, indent=2) + "\n", encoding="utf-8")

    unique_summary = f"verified-suite-{provider}-{fleet_size}-{target_peer}"
    unique_run_id = f"run-val-{provider}-{fleet_size}-{target_peer}"
    ev = build_rollout_event(
        goal_id=goal_id,
        agent_id=target_peer,
        run_id=unique_run_id,
        event_kind="validation",
        status="passed",
        summary=unique_summary,
    )
    append_rollout_event(rollout_event_log_path(runtime_root, goal_id), ev)
    expected_event_id = ev["event_id"]

    def _run_json(sub_argv: list[str]) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main([
                "--format", "json",
                "--registry", str(registry_path),
                "--runtime-root", str(runtime_root),
                *sub_argv,
            ])
        assert rc == 0, buf.getvalue()
        return json.loads(buf.getvalue())

    seen_rows: dict[str, dict] = {}
    next_argv = ["supervisor-observe", "--goal-id", goal_id, "--agent-id", "agent-00"]
    pages = 0
    while True:
        pages += 1
        assert pages <= (fleet_size // 8) + 2
        page = _run_json(next_argv)
        assert len(page["peers"]) <= 8
        assert len(json.dumps(page)) < 16_000
        for row in page["peers"]:
            seen_rows[row["agent_id"]] = row
        compaction = page.get("payload_compaction") or {}
        if not compaction.get("has_more_peers"):
            break
        next_argv = shlex.split(str(compaction["full_detail_cold_path"]))
        assert next_argv[0] == "supervisor-observe"

    assert len(seen_rows) == fleet_size
    assert target_peer in seen_rows
    target_evidence = seen_rows[target_peer]["evidence"]
    latest_rows = target_evidence["latest_rows"]
    assert any(
        row.get("event_id") == expected_event_id and row.get("summary") == unique_summary
        for row in latest_rows
    ), target_evidence
    assert f"rollout_event:{expected_event_id}" in target_evidence["effect_refs"], target_evidence

    # Negative peer_offset fails closed; non-supervisor scope remains enforced.
    err_buf = io.StringIO()
    with redirect_stdout(err_buf):
        bad_rc = loopx_main([
            "--format", "json",
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "supervisor-observe", "--goal-id", goal_id, "--agent-id", "agent-00", "--peer-offset", "-1",
        ])
    assert bad_rc == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_supervisor_observe_pagination_detects_mid_traversal_ranking_shift_and_restarts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """If peer 09 moves ahead between page 0 and page 1, page 1 must reject with peer_order_changed instead of repeating peer 08."""
    import io
    import shlex
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.rollout_event_log import append_rollout_event, build_rollout_event, rollout_event_log_path
    from tests.control_plane.canonical_authority_fixture import (
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    peers = [f"agent-{index:02d}" for index in range(1, 10)]
    goal_id = f"goal-shift-{provider}"
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider=provider,
        goal_id=goal_id,
        registered_agents=["agent-00", *peers],
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "agent-00",
        "supervised_agents": peers,
    }
    registry_path.write_text(json.dumps(registry_doc, indent=2) + "\n", encoding="utf-8")

    def _run(sub_argv: list[str], *, expect_rc: int = 0) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main([
                "--format", "json",
                "--registry", str(registry_path),
                "--runtime-root", str(runtime_root),
                *sub_argv,
            ])
        assert rc == expect_rc, buf.getvalue()
        return json.loads(buf.getvalue())

    # Give agent-01 a P0 todo and record a validation event for idle agent-09.
    _run([
        "todo", "add",
        "--goal-id", goal_id,
        "--role", "agent",
        "--claimed-by", "agent-01",
        "--priority", "P0",
        "--text", "Active P0 task for agent-01",
        "--execute",
    ])
    ev09 = build_rollout_event(
        goal_id=goal_id,
        agent_id="agent-09",
        run_id=f"run-shift-{provider}-09",
        event_kind="validation",
        status="passed",
        summary=f"peer09-validation-{provider}",
    )
    append_rollout_event(rollout_event_log_path(runtime_root, goal_id), ev09)

    page0 = _run(["supervisor-observe", "--goal-id", goal_id, "--agent-id", "agent-00"])
    page0_ids = [row["agent_id"] for row in page0["peers"]]
    assert len(page0_ids) == 8 and "agent-09" not in page0_ids
    cold_argv = shlex.split(str(page0["payload_compaction"]["full_detail_cold_path"]))
    assert "--peer-order-digest" in cold_argv

    # Promote agent-09 between page 0 and page 1 by assigning it a P0 todo.
    _run([
        "todo", "add",
        "--goal-id", goal_id,
        "--role", "agent",
        "--claimed-by", "agent-09",
        "--priority", "P0",
        "--text", "Urgent P0 task for agent-09",
        "--execute",
    ])

    # Following the stale page-1 command must fail closed rather than repeating agent-08 and silently skipping agent-09.
    stale_resp = _run(cold_argv, expect_rc=1)
    assert stale_resp["ok"] is False
    assert "peer_order_changed" in str(stale_resp.get("error") or "")
    assert "--peer-offset 0" in str(stale_resp.get("error") or "")

    # Restarting pagination from offset 0 immediately surfaces agent-09 and its validation evidence.
    restarted = _run(["supervisor-observe", "--goal-id", goal_id, "--agent-id", "agent-00"])
    restarted_by_id = {row["agent_id"]: row for row in restarted["peers"]}
    assert "agent-09" in restarted_by_id
    ev_rows = restarted_by_id["agent-09"]["evidence"]["latest_rows"]
    assert any(
        row.get("event_id") == ev09["event_id"] and row.get("summary") == ev09["summary"]
        for row in ev_rows
    ), restarted_by_id["agent-09"]["evidence"]
