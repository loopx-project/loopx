"""Real file publication, concurrency and preview guarantees of the experimental log."""
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import json

import pytest

from loopx.control_plane.agents import supervisor_event_log as log
from loopx.control_plane.agents.supervisor_events import record_supervisor_proposal, record_supervisor_receipt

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
    event = log.make_supervisor_event(event_id="proposal-fixture", goal_id=GOAL,
        event_type=log.SUPERVISOR_PROPOSED, refs={}, payload={"message": "before" + separator + "after"})
    event["append_sequence"] = 1
    path.write_text(json.dumps(event, ensure_ascii=False) + "\n", encoding="utf-8")
    before = path.read_bytes()
    assert log.SupervisorEventStore(path).load() == [event]
    assert path.read_bytes() == before


def test_supervisor_observe_50_peers_hydrates_paginated_sqlite_projection_and_retrieves_omitted(tmp_path, monkeypatch):
    from loopx.cli_runtime import main as loopx_main
    from tests.control_plane.canonical_authority_fixture import (
        isolate_sqlite_runtime,
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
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
    assert cold_path == "agent-directory --goal-id goal-fifty"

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
    assert before_lock["peer_fleet_summary"]["safe_for_host_restart"] is True

    with agent_lane_lock(runtime_root=runtime_root, goal_id="goal-fifty", agent_id="agent-49") as (_target, lock_path):
        assert lock_path is not None
        during_lock = _run_json(observe_argv)
        fleet_during = during_lock["peer_fleet_summary"]
        assert fleet_during["active_execution_peer_count"] == 1, fleet_during
        assert fleet_during["unknown_liveness_peer_count"] == 0, fleet_during
        assert fleet_during["safe_for_host_restart"] is False, fleet_during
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
            assert fleet_corrupted["safe_for_host_restart"] is False, fleet_corrupted
            corrupted_rows = [row for row in corrupted["peers"] if row["agent_id"] == "agent-49"]
            assert len(corrupted_rows) == 1
            assert corrupted_rows[0]["execution"]["lane"] == "unreadable"
        finally:
            lock_path.write_bytes(original_holder_bytes)

        # Restoring holder metadata while still locked returns to active=1, safe_for_host_restart=False.
        repaired = _run_json(observe_argv)
        fleet_repaired = repaired["peer_fleet_summary"]
        assert fleet_repaired["active_execution_peer_count"] == 1, fleet_repaired
        assert fleet_repaired["unknown_liveness_peer_count"] == 0, fleet_repaired
        assert fleet_repaired["safe_for_host_restart"] is False, fleet_repaired

        # Transient missing supplemental execution facts while the later-page lane remains held:
        # active stays factual (0), unknown liveness rises (>0), and restart stays forbidden.
        from loopx.cli_commands import support_control_supervisor

        with monkeypatch.context() as patch:
            patch.setattr(support_control_supervisor, "collect_agent_execution_facts", lambda **_kw: None)
            unobserved = _run_json(observe_argv)
            fleet_unobserved = unobserved["peer_fleet_summary"]
            assert fleet_unobserved["active_execution_peer_count"] == 0, fleet_unobserved
            assert fleet_unobserved["unknown_liveness_peer_count"] >= 1, fleet_unobserved
            assert fleet_unobserved["safe_for_host_restart"] is False, fleet_unobserved

        recovered = _run_json(observe_argv)
        fleet_recovered = recovered["peer_fleet_summary"]
        assert fleet_recovered["active_execution_peer_count"] == 1, fleet_recovered
        assert fleet_recovered["unknown_liveness_peer_count"] == 0, fleet_recovered
        assert fleet_recovered["safe_for_host_restart"] is False, fleet_recovered

    after_lock = _run_json(observe_argv)
    assert after_lock["peer_fleet_summary"]["active_execution_peer_count"] == 0
    assert after_lock["peer_fleet_summary"]["unknown_liveness_peer_count"] == 0
    assert after_lock["peer_fleet_summary"]["safe_for_host_restart"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_supervisor_observe_cross_page_handoff_preserves_live_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """An overlapping lock handoff across pagination boundaries must never drop the live owner."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli_commands import support_control_supervisor
    from loopx.cli_runtime import main as loopx_main
    from loopx.control_plane.turn_driver.lane_fence import agent_lane_lock
    from tests.control_plane.canonical_authority_fixture import (
        isolate_sqlite_runtime,
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    peers = [f"agent-{index:02d}" for index in range(1, 51)]
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider=provider,
        goal_id=f"goal-handoff-{provider}",
        registered_agents=["agent-00", *peers],
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "agent-00",
        "mode": "proposal_only",
        "supervised_agents": peers,
    }
    registry_path.write_text(json.dumps(registry_doc, indent=2), encoding="utf-8")

    goal_id = f"goal-handoff-{provider}"
    observe_argv = [
        "--format", "json",
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "supervisor-observe",
        "--goal-id", goal_id,
        "--agent-id", "agent-00",
    ]

    def _run_json(argv: list[str]) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = loopx_main(argv)
        assert code == 0, buf.getvalue()
        return json.loads(buf.getvalue())

    # Control 1: all released -> active=0, safe_for_host_restart=True.
    idle = _run_json(observe_argv)
    assert idle["peer_fleet_summary"]["active_execution_peer_count"] == 0
    assert idle["peer_fleet_summary"]["safe_for_host_restart"] is True

    # Control 2: single lock held on page 1 (agent-01) and page 3 (agent-49).
    for holder in ("agent-01", "agent-49"):
        with agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id=holder):
            single = _run_json(observe_argv)
            assert single["peer_fleet_summary"]["active_execution_peer_count"] == 1
            assert single["peer_fleet_summary"]["safe_for_host_restart"] is False

    # Overlapping cross-page handoff in BOTH directions:
    # first_holder holds during collect_status (page 1), then second_holder acquires
    # before first_holder releases prior to _hydrate_supervised_agent_projection.
    real_collect_status = support_control_supervisor.collect_status
    for first_holder, second_holder in (("agent-49", "agent-01"), ("agent-01", "agent-49")):
        first_cm = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id=first_holder)
        second_cm = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id=second_holder)
        first_entered = False
        second_entered = False

        def _handoff_collect_status(*args: object, **kwargs: object) -> dict:
            nonlocal first_entered, second_entered
            payload = real_collect_status(*args, **kwargs)
            # Acquire second_holder while first_holder is still held, then release first_holder.
            second_cm.__enter__()
            second_entered = True
            first_cm.__exit__(None, None, None)
            first_entered = False
            return payload

        try:
            first_cm.__enter__()
            first_entered = True
            with monkeypatch.context() as patch:
                patch.setattr(support_control_supervisor, "collect_status", _handoff_collect_status)
                observed = _run_json(observe_argv)
            fleet = observed["peer_fleet_summary"]
            assert fleet["active_execution_peer_count"] >= 1, (provider, first_holder, second_holder, fleet)
            assert fleet["unknown_liveness_peer_count"] == 0, (provider, first_holder, second_holder, fleet)
            assert fleet["safe_for_host_restart"] is False, (provider, first_holder, second_holder, fleet)
        finally:
            if second_entered:
                second_cm.__exit__(None, None, None)
            if first_entered:
                first_cm.__exit__(None, None, None)

    # Overlapping same-page handoff mid-rescan (agent-08 -> agent-01):
    # Overlapping mid-rescan handoff from BOTH page-1 (agent-08) and off-page (agent-49)
    # holders to agent-01: pass 1 sees initial_owner live; during the rescan, right after
    # agent-01 is read idle, agent-01 acquires its lock and initial_owner releases before
    # initial_owner is read.
    from loopx.control_plane.agents import execution_facts as exec_facts_mod

    real_lane_fact = exec_facts_mod._lane_fact
    for initial_owner in ("agent-08", "agent-49"):
        cm_initial = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id=initial_owner)
        cm01 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-01")
        initial_held = False
        cm01_held = False
        seen_01_count = {"n": 0}

        def _handoff_lane_fact(root: Path, *, goal_id: str, agent_id: str) -> dict:
            nonlocal initial_held, cm01_held
            result = real_lane_fact(root, goal_id=goal_id, agent_id=agent_id)
            if agent_id == "agent-01":
                seen_01_count["n"] += 1
                # Trigger handoff on the SECOND scan (inside _hydrate_supervised_agent_projection)
                # right after agent-01 was observed idle.
                if seen_01_count["n"] == 2 and initial_held and not cm01_held:
                    cm01.__enter__()
                    cm01_held = True
                    cm_initial.__exit__(None, None, None)
                    initial_held = False
            return result

        try:
            cm_initial.__enter__()
            initial_held = True
            with monkeypatch.context() as patch:
                patch.setattr(exec_facts_mod, "_lane_fact", _handoff_lane_fact)
                mid_rescan = _run_json(observe_argv)
            fleet_mid = mid_rescan["peer_fleet_summary"]
            assert fleet_mid["safe_for_host_restart"] is False, (provider, initial_owner, fleet_mid)
            assert (
                fleet_mid["active_execution_peer_count"] >= 1
                or fleet_mid["unknown_liveness_peer_count"] >= 1
            ), (provider, initial_owner, fleet_mid)
            assert real_lane_fact(runtime_root, goal_id=goal_id, agent_id="agent-01")["lane"] == "live"
            steady_held = _run_json(observe_argv)
            assert steady_held["peer_fleet_summary"]["active_execution_peer_count"] == 1
            assert steady_held["peer_fleet_summary"]["safe_for_host_restart"] is False
        finally:
            if cm01_held:
                cm01.__exit__(None, None, None)
            if initial_held:
                cm_initial.__exit__(None, None, None)

    # Control 3: all released after handoffs -> active=0, safe_for_host_restart=True.
    after = _run_json(observe_argv)
    assert after["peer_fleet_summary"]["active_execution_peer_count"] == 0
    assert after["peer_fleet_summary"]["unknown_liveness_peer_count"] == 0
    assert after["peer_fleet_summary"]["safe_for_host_restart"] is True

    # Unreadable first-pass holder (agent-08 and agent-49) handing off to agent-01 mid-rescan must still fail closed.
    for initial_owner in ("agent-08", "agent-49"):
        cm_initial = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id=initial_owner)
        cm01 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-01")
        initial_held = False
        cm01_held = False
        seen_counts = {"01": 0, "owner": 0}

        def _unreadable_handoff_lane_fact(root: Path, *, goal_id: str, agent_id: str) -> dict:
            nonlocal initial_held, cm01_held
            result = real_lane_fact(root, goal_id=goal_id, agent_id=agent_id)
            if agent_id == initial_owner:
                seen_counts["owner"] += 1
                if seen_counts["owner"] == 1:
                    return {"lane": "unreadable"}
            if agent_id == "agent-01":
                seen_counts["01"] += 1
                if seen_counts["01"] == 2 and initial_held and not cm01_held:
                    cm01.__enter__()
                    cm01_held = True
                    cm_initial.__exit__(None, None, None)
                    initial_held = False
            return result

        try:
            cm_initial.__enter__()
            initial_held = True
            with monkeypatch.context() as patch:
                patch.setattr(exec_facts_mod, "_lane_fact", _unreadable_handoff_lane_fact)
                unreadable_mid = _run_json(observe_argv)
            fleet_u = unreadable_mid["peer_fleet_summary"]
            assert fleet_u["safe_for_host_restart"] is False, (provider, initial_owner, fleet_u)
            assert (
                fleet_u["active_execution_peer_count"] >= 1
                or fleet_u["unknown_liveness_peer_count"] >= 1
            ), (provider, initial_owner, fleet_u)
            assert real_lane_fact(runtime_root, goal_id=goal_id, agent_id="agent-01")["lane"] == "live"
        finally:
            if cm01_held:
                cm01.__exit__(None, None, None)
            if initial_held:
                cm_initial.__exit__(None, None, None)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_supervisor_observe_single_page_handoff_withholds_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    """An overlapping lock handoff within an 8-peer single-page fleet must never report safe_for_host_restart=True."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from loopx.control_plane.agents import execution_facts as exec_facts_mod
    from loopx.control_plane.turn_driver.lane_fence import agent_lane_lock
    from tests.control_plane.canonical_authority_fixture import (
        isolate_sqlite_runtime,
        promoted_create_fixture,
    )

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    peers = [f"agent-{index:02d}" for index in range(1, 9)]
    goal_id = f"goal-single-page-handoff-{provider}"
    registry_path, runtime_root, _ = promoted_create_fixture(
        tmp_path,
        provider=provider,
        goal_id=goal_id,
        registered_agents=["agent-00", *peers],
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"][0]["coordination"]["supervisor"] = {
        "agent_id": "agent-00",
        "mode": "proposal_only",
        "supervised_agents": peers,
    }
    registry_path.write_text(json.dumps(registry_doc, indent=2), encoding="utf-8")

    observe_argv = [
        "--format", "json",
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "supervisor-observe",
        "--goal-id", goal_id,
        "--agent-id", "agent-00",
    ]

    def _run_json(argv: list[str]) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = loopx_main(argv)
        assert code == 0, buf.getvalue()
        return json.loads(buf.getvalue())

    real_lane_fact = exec_facts_mod._lane_fact
    cm08 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-08")
    cm01 = agent_lane_lock(runtime_root=runtime_root, goal_id=goal_id, agent_id="agent-01")
    cm08_held = False
    cm01_held = False
    seen_01 = {"n": 0}

    def _handoff_first_pass(root: Path, *, goal_id: str, agent_id: str) -> dict:
        nonlocal cm08_held, cm01_held
        result = real_lane_fact(root, goal_id=goal_id, agent_id=agent_id)
        if agent_id == "agent-01":
            seen_01["n"] += 1
            if seen_01["n"] == 1 and cm08_held and not cm01_held:
                cm01.__enter__()
                cm01_held = True
                cm08.__exit__(None, None, None)
                cm08_held = False
        return result

    try:
        cm08.__enter__()
        cm08_held = True
        with monkeypatch.context() as patch:
            patch.setattr(exec_facts_mod, "_lane_fact", _handoff_first_pass)
            observed = _run_json(observe_argv)
        fleet = observed["peer_fleet_summary"]
        assert fleet["safe_for_host_restart"] is False, (provider, fleet)
        assert fleet["active_execution_peer_count"] >= 1, (provider, fleet)
        assert real_lane_fact(runtime_root, goal_id=goal_id, agent_id="agent-01")["lane"] == "live"
    finally:
        if cm01_held:
            cm01.__exit__(None, None, None)
        if cm08_held:
            cm08.__exit__(None, None, None)

    steady = _run_json(observe_argv)
    assert steady["peer_fleet_summary"]["active_execution_peer_count"] == 0
    assert steady["peer_fleet_summary"]["unknown_liveness_peer_count"] == 0
    assert steady["peer_fleet_summary"]["safe_for_host_restart"] is True
