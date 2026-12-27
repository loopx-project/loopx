"""The real heartbeat and managed Turn must expose the same due observation."""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import sys

import pytest

from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID, DUE_MONITOR_TODO_ID, GOAL_ID, TODO_ID, _append_newly_due_monitor,
    _classification_count, _initialize_fixture_authority, _projected_cli_args,
    _run_cli, _spend_run_count, _write_fixture,
)
from tests.test_loopx_turn_driver import _write_live_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("legacy", [False, True], ids=["recurring", "next-due-only"])
def test_overdue_monitor_can_be_observed_without_displacing_advancement(
    tmp_path: Path, provider: str, legacy: bool,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path)
    _append_newly_due_monitor(project, priority="P2")
    if legacy:
        state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
        state.write_text(state.read_text(encoding="utf-8").replace("cadence=1m ", ""), encoding="utf-8")
    _initialize_fixture_authority(project, runtime, provider=provider)
    turn = "turn-overdue-auxiliary"
    guard = (
        "quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", turn, "--available-capability", "network",
        "--available-capability", "external_evidence_poll",
    )
    rc, before = _run_cli(registry, runtime, *guard)
    assert rc == 0, before
    identity = before["heartbeat_receipt"]["settlement_identity"]
    assert identity["todo_id"] == TODO_ID
    assert "due_monitor_context" in before["work_lane_contract"]["reason_codes"]
    auxiliary = before["interaction_contract"]["cli_channel"]["auxiliary_monitor_poll"]
    assert auxiliary["availability"] == "ready"
    assert auxiliary["selected_todo_id"] == DUE_MONITOR_TODO_ID
    assert not auxiliary["preempts_advancement"] and not auxiliary["required"]
    args = list(_projected_cli_args(auxiliary["command"], turn_instance_id=turn))
    args[args.index("--result-hash") + 1] = "stable-observation"
    assert ("--next-due-at" in auxiliary["next_step"]) is legacy
    if legacy:
        args.extend(["--next-due-at", "2099-01-01T00:00:00Z"])
    for replay in (False, True):
        rc, poll = _run_cli(registry, runtime, *args)
        assert rc == 0, poll
        assert poll["replayed"] is replay
        assert poll["settlement_todo_id"] == TODO_ID
        assert poll["todo_id"] == DUE_MONITOR_TODO_ID
        assert not poll["material_change"]
    rc, records = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID, "--role", "agent")
    assert rc == 0, records
    saved = next(item for item in records["todos"] if item["todo_id"] == DUE_MONITOR_TODO_ID)
    assert saved["status"] == "open" and saved["result_hash"] == "stable-observation"
    if legacy:
        assert not saved.get("cadence")
        assert saved["next_due_at"] == "2099-01-01T00:00:00Z"
    else:
        assert saved["cadence"] == "1m"
        due = datetime.fromisoformat(saved["next_due_at"])
        assert due - datetime.fromisoformat(saved["last_checked_at"]) == timedelta(minutes=1)
    assert _classification_count(runtime, "quota_monitor_poll") == 1
    assert _spend_run_count(runtime) == 0
    rc, after = _run_cli(registry, runtime, *guard)
    assert rc == 0, after
    assert after["heartbeat_receipt"]["settlement_identity"] == identity
    assert "auxiliary_monitor_poll" not in after["work_lane_contract"]
    assert after["selected_todo"]["todo_id"] == TODO_ID


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_host_sees_due_context_without_an_executable_poll(tmp_path: Path, provider: str) -> None:
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider, extra_agent_todo_lines=(
        "- [ ] [P2] Observe the ordinary source.",
        "  <!-- loopx:todo todo_id=todo_slow status=open claimed_by=codex-fixture "
        "task_class=continuous_monitor action_kind=observe target_key=source "
        "next_due_at=2001-01-01T00%3A00%3A00Z priority=P2 -->",
    ))
    host = project / "isolated-host-workspace"
    host.mkdir()
    # The generic host has no heartbeat poll binding. Visibility alone cannot
    # authorize the observation, create a second Turn or debit the P0 task.
    script = """
import json, pathlib, sys
request = json.load(sys.stdin)
contract = request["work_contract"]
channel = contract["interaction_contract"]
agent = channel["agent_channel"]["auxiliary_monitor_poll"]
cli = channel["cli_channel"]["auxiliary_monitor_poll"]
assert contract["selected_todo"]["todo_id"] == "todo_fixture0001"
assert agent["selected_todo_id"] == cli["selected_todo_id"] == "todo_slow"
assert agent["spend_policy"] == "no_spend" and not agent["preempts_advancement"]
assert cli["availability"] == "turn_binding_required" and "command" not in cli
pathlib.Path("observed").touch()
json.dump(dict(schema_version="loopx_turn_result_v0", turn_key=request["turn_key"],
    completed_phases=["host_execute", "typed_result"], result_kind="wait",
    classification="fixture_wait", summary="Awaiting input.",
    recommended_action="Wait for input.", next_action="Check the fixture."), sys.stdout)
"""
    rc, result = _run_cli(
        registry, runtime, "turn", "run-once", "--host", "generic-cli",
        "--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
        "--turn-instance-id", "turn-overdue-managed", "--project", str(host),
        "--host-adapter-request-schema", "loopx_turn_host_request_v1",
        "--host-adapter-command-json", json.dumps([sys.executable, "-c", script]),
        "--validation-command-json", json.dumps([sys.executable, "-c", "import json,sys; json.load(sys.stdin)"]),
        "--no-global-sync", "--execute",
    )
    assert rc == 0 and result["result_kind"] == "wait", result
    assert (host / "observed").exists()
    assert _spend_run_count(runtime, goal_id="loopx-turn-fixture") == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("due", "checked"), [
    pytest.param("2001", "", id="overdue"),
    pytest.param("2001", "last_checked_at=2000-12-31T23%3A59%3A59Z ", id="previous-cycle"),
    pytest.param("2099", "", id="future"),
])
def test_peer_watch_survives_managed_summary_offload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, due: str, checked: str,
) -> None:
    import shlex

    from loopx.control_plane.turn_driver.decision_capture import (
        prepare_turn_decision_capture, private_capture_supported,
    )
    from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
    from tests.control_plane.test_unified_thin_delta_turn_driver import _read_pinned_selection

    if not private_capture_supported():
        pytest.skip("private capture reader unavailable")
    # This disposable Goal has no repository, even when pytest nests its
    # temporary directory under a checkout.
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.resolve()))
    _, runtime, registry = _write_live_fixture(tmp_path, provider=provider, extra_agent_todo_lines=(
        "- [ ] [P2] Check input.",
        "  <!-- loopx:todo todo_id=todo_peer_watch status=open claimed_by=observer "
        "task_class=continuous_monitor action_kind=monitor target_key=source watch_only=true "
        f"{checked}next_due_at={due}-01-01T00%3A00%3A00Z priority=P2 -->",
    ))
    config = json.loads(registry.read_text(encoding="utf-8"))
    config["goals"][0]["coordination"]["registered_agents"].append("observer")
    registry.write_text(json.dumps(config), encoding="utf-8")
    scope = ("--goal-id", "loopx-turn-fixture", "--agent-id", "codex-fixture",
             "--turn-instance-id", "turn-peer-watch")
    # Plan before opening a native receipt so the two readers see the same work.
    rc, plan = _run_cli(registry, runtime, "turn", "plan", *scope, "--host", "generic-cli",
                        "--execution-mode", "isolated-headless", "--include-transaction-detail")
    assert rc == 0 and plan["route"]["would_invoke_host"], plan["work_contract"].get("reason")
    captured = prepare_turn_decision_capture(
        plan, journal_path=tmp_path / "journal.json", decision=plan["work_contract"], existing_journal=False,
    )
    model = extract_turn_authority(build_loopx_turn_host_request(captured))["_model_input"]
    context = model["task_context"]
    rc, native = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *scope)
    assert rc == 0, native
    for view in (native, context):
        assert view["selected_todo"]["todo_id"] == "todo_fixture0001"
        assert "auxiliary_monitor_poll" not in view["work_lane_contract"]
    assert _spend_run_count(runtime, goal_id="loopx-turn-fixture") == 0
    summary = context["agent_todo_summary"]
    assert summary["offloaded"]
    key = "stale_peer_watches"
    if due == "2099":
        assert key not in native["agent_todo_summary"] and key not in summary
        return
    signal = native["agent_todo_summary"][key]
    assert signal["count"] == 1 and signal["items"] == [{
        "claimed_by": "observer", "todo_id": "todo_peer_watch", "next_due_at": "2001-01-01T00:00:00Z",
    }]
    pointer = "/agent_todo_summary/stale_peer_watches"
    assert summary[key] == {"count": 1, "diagnostic_only": True, "pointer": pointer}

    # Only the peer executes its own check. The latest guard clears the
    # signal, while the earlier Turn must still recover its original sample.
    peer = ("--goal-id", "loopx-turn-fixture", "--agent-id", "observer",
            "--turn-instance-id", "turn-peer-check")
    rc, check = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *peer)
    assert rc == 0 and check["selected_todo"]["todo_id"] == "todo_peer_watch"
    for replay in (False, True):
        rc, result = _run_cli(
            registry, runtime, "quota", "monitor-poll", *peer, "--todo-id", "todo_peer_watch",
            "--target-key", "source", "--result-hash", "unchanged",
            "--next-due-at", "2099-01-01T00:00:00Z", "--execute",
        )
        assert rc == 0 and result["replayed"] is replay and not result["material_change"], result
    rc, latest = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *scope)
    assert rc == 0 and key not in latest["agent_todo_summary"]
    assert latest["heartbeat_receipt"]["settlement_identity"] == native["heartbeat_receipt"]["settlement_identity"]
    assert _spend_run_count(runtime, goal_id="loopx-turn-fixture") == 0
    reader = shlex.split(model["detail_ref"]["context_read"])
    assert _read_pinned_selection([*reader, "--select", pointer], pointer, paginated=False) == signal
