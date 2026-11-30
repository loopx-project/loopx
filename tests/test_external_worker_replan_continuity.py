"""A process exit is not new authority to retry an unresolved research decision."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_external_scheduler_worker import _args, _hint_payload, worker
from loopx.extensions.process_runtime import CappedProcessResult
from loopx.file_lock import try_exclusive_file_lock
from loopx.control_plane.quota.effect_program import SettlementIdentity, SettlementResult


GOAL_REF = {"goal_id": "goal", "goal_instance_id": "ginst_" + "a" * 32}
OBLIGATION = "replan-" + "1" * 16


def replan_packet(obligation_id=OBLIGATION):
    packet = _hint_payload(should_run=True)
    packet.update(
        goal_ref=deepcopy(GOAL_REF),
        agent_identity={"agent_id": "agent"},
        effective_action="autonomous_replan_required",
        autonomous_replan_obligation={
            "schema_version": "autonomous_replan_obligation_v0",
            "required": True, "agent_id": "agent", "obligation_id": obligation_id,
        },
    )
    return packet


def result(code=0, failure=None):
    return CappedProcessResult(returncode=code, stdout=b"", failure_kind=failure)


def setup_worker(tmp_path, monkeypatch, packet, wake_result=None):
    calls = []
    packet.setdefault("runtime_root", str(tmp_path / "runtime"))
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *a, **kw: deepcopy(packet))
    monkeypatch.setattr(worker, "_run_wake", lambda *a, **kw: calls.append(1) or (wake_result or result()))
    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "state.json", wake_cmd="unused")
    return args, calls


def test_successful_exit_and_restart_cannot_retry_same_unresolved_replan(tmp_path, monkeypatch, capsys):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    assert worker.run_worker(args) == 0
    # New process invocation, new log/context ids and scheduler cadence token
    # carry no new work or evidence. The original obligation remains unresolved.
    packet["scheduler_hint"]["reset_policy"]["reset_token"] = "changed-host-cadence"
    packet["replan_action_packet"] = {"context_id": "fresh-observation-time"}
    packet["autonomous_replan_obligation"]["recommended_action"] = "Consider again."
    for _ in range(100):
        assert worker.run_worker(args) == 0
    assert len(calls) == 1
    assert "status=replan_paused" in capsys.readouterr().out


def test_agent_case_alias_preserves_state_route_and_unknown_attempt(tmp_path, monkeypatch):
    args, calls = setup_worker(tmp_path, monkeypatch, replan_packet(), result(1))
    lower_route = worker._default_state_path(args)
    args.agent_id = "AGENT"
    assert worker._default_state_path(args) == lower_route
    assert worker.run_worker(args) != 0
    saved = json.loads(Path(args.state_file).read_text())
    assert saved["replan_attempts"][0]["agent_id"] == "agent"
    args.agent_id = "agent"
    assert worker.run_worker(args) != 0
    assert calls == [1]


def test_independent_work_and_temporary_wait_do_not_erase_original_attempt(tmp_path, monkeypatch):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    assert worker.run_worker(args) == 0
    original = deepcopy(packet)
    packet.update(effective_action="normal_run", selected_todo={"todo_id": "todo_independent"})
    packet.pop("autonomous_replan_obligation")
    # Real admitted long work may use more than one wake without changing Todo id.
    for _ in range(3):
        assert worker.run_worker(args) == 0
    packet.update(_hint_payload(should_run=False))
    assert worker.run_worker(args) == 0
    packet.clear()
    packet.update(original)
    assert worker.run_worker(args) == 0
    assert len(calls) == 4


def test_new_owner_obligation_and_new_goal_lifetime_have_separate_attempts(tmp_path, monkeypatch):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    assert worker.run_worker(args) == 0
    packet["autonomous_replan_obligation"]["obligation_id"] = "replan-" + "2" * 16
    assert worker.run_worker(args) == 0
    packet["autonomous_replan_obligation"]["obligation_id"] = OBLIGATION
    assert worker.run_worker(args) == 0
    packet["goal_ref"]["goal_instance_id"] = "ginst_" + "b" * 32
    assert worker.run_worker(args) == 0
    assert len(calls) == 3


@pytest.mark.parametrize("exit_code,failure", [(1, None), (-9, "timeout"), (-9, "output_limit")])
def test_failed_replan_is_unknown_even_when_next_obligation_id_changes(tmp_path, monkeypatch, exit_code, failure):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet, result(exit_code, failure))
    assert worker.run_worker(args) != 0
    packet["autonomous_replan_obligation"]["obligation_id"] = "replan-" + "2" * 16
    assert worker.run_worker(args) != 0
    packet.update(effective_action="normal_run", selected_todo={"todo_id": "todo_new"})
    assert worker.run_worker(args) != 0
    assert len(calls) == 1


def test_dispatch_intent_survives_crash_without_claiming_a_result(tmp_path, monkeypatch):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet)

    def interrupted(*a, **kw):
        assert Path(args.state_file).exists(), "intent must be durable before invoking the Host"
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_run_wake", interrupted)
    with pytest.raises(KeyboardInterrupt):
        worker.run_worker(args)
    monkeypatch.setattr(worker, "_run_wake", lambda *a, **kw: calls.append(1) or result())
    assert worker.run_worker(args) != 0
    assert calls == []


@pytest.mark.parametrize("contents", ["{broken", "[]", '{"unchanged_count": -1}',
    '{"replan_attempts": "invalid"}', '{"replan_attempts": [{"status": []}]}'])
def test_damaged_persistent_state_never_becomes_a_fresh_attempt(tmp_path, monkeypatch, contents):
    args, calls = setup_worker(tmp_path, monkeypatch, replan_packet())
    state = Path(args.state_file)
    state.write_text(contents)
    assert worker.run_worker(args) != 0
    assert calls == []
    assert state.read_text() == contents


@pytest.mark.parametrize("patch", [
    {"goal_ref": {"goal_id": "goal", "goal_instance_id": "invalid"}},
    {"goal_ref": {"goal_id": "other-goal", "goal_instance_id": "ginst_" + "a" * 32}},
    {"agent_identity": {"agent_id": "other-agent"}},
    {"autonomous_replan_obligation": {"required": True}},
])
def test_automatic_replan_requires_original_identity(tmp_path, monkeypatch, patch):
    packet = replan_packet()
    packet.update(patch)
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    assert worker.run_worker(args) != 0
    assert not calls


def test_observe_only_does_not_consume_a_replan_attempt(tmp_path, monkeypatch):
    args, calls = setup_worker(tmp_path, monkeypatch, replan_packet())
    args.wake_cmd = None
    assert worker.run_worker(args) == 0
    args.wake_cmd = "unused"
    assert worker.run_worker(args) == 0
    assert len(calls) == 1


def test_same_state_route_has_one_live_consumer(tmp_path, monkeypatch):
    args, calls = setup_worker(tmp_path, monkeypatch, replan_packet())
    with try_exclusive_file_lock(Path(args.state_file)) as lock:
        assert lock is not None
        assert worker.run_worker(args) == 0
    assert not calls
    assert worker.run_worker(args) == 0
    assert len(calls) == 1


def test_explicit_stop_still_wins_over_a_previous_unknown_attempt(tmp_path, monkeypatch):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet, result(1))
    assert worker.run_worker(args) != 0
    packet.update(_hint_payload(should_run=False, local_scheduler_directive="stop"))
    assert worker.run_worker(args) == 0
    assert len(calls) == 1
    state = json.loads(Path(args.state_file).read_text())
    assert state["replan_attempts"], "a stop must not erase unresolved original work"


def test_legacy_executable_goal_keeps_its_real_scope_without_inventing_lifetime(tmp_path, monkeypatch):
    packet = replan_packet()
    packet.pop("goal_ref")
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    for _ in range(3):
        assert worker.run_worker(args) == 0
    state = json.loads(Path(args.state_file).read_text())
    assert len(calls) == 1
    assert state["replan_attempts"][0]["goal_ref"] is None
    assert state["replan_attempts"][0]["registry"] == str(Path(args.registry).resolve())


@pytest.mark.parametrize("initial_exact", [True, False])
@pytest.mark.parametrize("exit_code", [0, 1])
def test_missing_or_new_exact_identity_cannot_reset_original_attempt(tmp_path, monkeypatch, initial_exact, exit_code):
    packet = replan_packet()
    if not initial_exact:
        packet.pop("goal_ref")
    args, calls = setup_worker(tmp_path, monkeypatch, packet, result(exit_code))
    worker.run_worker(args)
    packet["goal_ref"] = None if initial_exact else deepcopy(GOAL_REF)
    worker.run_worker(args)
    assert len(calls) == 1


@pytest.mark.parametrize("mode", ["todo_lifecycle_settlement", "receipt_bound_replan_settlement"])
def test_original_settlement_is_not_a_second_semantic_replan_attempt(tmp_path, monkeypatch, mode):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    assert worker.run_worker(args) == 0
    packet["autonomous_replan_obligation"].update(resolution_mode=mode, selection_binding="heartbeat_receipt")
    assert worker.run_worker(args) == 0
    assert len(calls) == 2
    assert len(json.loads(Path(args.state_file).read_text())["replan_attempts"]) == 1


@pytest.mark.parametrize("phase", ["open", "settlement_pending", "settled"])
def test_lost_response_resolves_only_after_exact_original_settlement_readback(tmp_path, monkeypatch, phase):
    packet = replan_packet()
    packet.pop("goal_ref")
    original = SettlementIdentity(goal_id="goal", agent_id="agent", todo_id=None,
                                  turn_instance_id="original-turn", replan_obligation_id=OBLIGATION)
    packet["heartbeat_receipt"] = {"settlement_identity": original.as_dict()}
    args, calls = setup_worker(tmp_path, monkeypatch, packet, result(1))
    assert worker.run_worker(args) != 0
    persisted = json.loads(Path(args.state_file).read_text())
    persisted["replan_attempts"][0].pop("goal_ref")
    Path(args.state_file).write_text(json.dumps(persisted))
    observed = []

    def read_original(runtime_root, **kwargs):
        observed.append(kwargs)
        return SimpleNamespace(identity=SettlementResult.pure(original), replay_phase=phase,
                               settlement=SettlementResult.pure({"verified": True}))

    monkeypatch.setattr(worker, "read_heartbeat_settlement", read_original)
    packet.pop("heartbeat_receipt")
    packet.pop("autonomous_replan_obligation")
    packet.update(effective_action="normal_run", selected_todo={"todo_id": "todo_next"})
    monkeypatch.setattr(worker, "_run_wake", lambda *a, **kw: calls.append(1) or result())
    code = worker.run_worker(args)
    assert observed[0]["turn_instance_id"] == "original-turn"
    assert observed[0]["replan_obligation_id"] == OBLIGATION
    assert observed[0]["resolve_original_binding"] is True
    assert len(calls) == (2 if phase == "settled" else 1)
    assert (code == 0) == (phase == "settled")


def test_settled_other_turn_cannot_clear_original_unknown(tmp_path, monkeypatch):
    packet = replan_packet()
    packet.pop("goal_ref")
    original = SettlementIdentity(goal_id="goal", agent_id="agent", todo_id=None,
                                  turn_instance_id="original-turn", replan_obligation_id=OBLIGATION)
    packet["heartbeat_receipt"] = {"settlement_identity": original.as_dict()}
    args, calls = setup_worker(tmp_path, monkeypatch, packet, result(1))
    assert worker.run_worker(args) != 0
    other = SettlementIdentity(goal_id="goal", agent_id="agent", todo_id=None,
                               turn_instance_id="later-turn", replan_obligation_id=OBLIGATION)
    monkeypatch.setattr(worker, "read_heartbeat_settlement", lambda *a, **kw: SimpleNamespace(
        identity=SettlementResult.pure(other), replay_phase="settled",
        settlement=SettlementResult.pure({"verified": True})))
    assert worker.run_worker(args) != 0
    assert len(calls) == 1


@pytest.mark.parametrize("mismatch", ["agent", "goal", "runtime"])
def test_canonical_agent_spelling_does_not_waive_admission_scope(tmp_path, monkeypatch, mismatch):
    packet = replan_packet()
    args, calls = setup_worker(tmp_path, monkeypatch, packet)
    args.agent_id = "AGENT"
    if mismatch == "agent":
        packet["agent_identity"]["agent_id"] = "other-agent"
    elif mismatch == "goal":
        packet["goal_id"] = "other-goal"
    else:
        args.runtime_root = str(tmp_path / "different-runtime")
    assert worker.run_worker(args) == 2
    assert not calls


@pytest.mark.parametrize("source_changed", [False, True])
def test_legacy_observation_upgrades_only_against_its_original_registry_view(tmp_path, source_changed):
    from loopx.control_plane.quota.host_poll_receipts import read_host_worker_observations, receipt_path_for_goal, record_host_poll_receipt
    from loopx.global_registry import sanitize_goal_for_global
    from loopx.history import goal_registry_digest, host_worker_goal_observation_digest

    args = _args(fake_cli=tmp_path / "unused", state_file=tmp_path / "worker.json")
    runtime, state = tmp_path / "runtime", tmp_path / "state.md"
    goal = {"id": args.goal_id, "repo": str(tmp_path), "state_file": state.name, "quota": {"compute": 1}}
    source = Path(args.registry)
    source.write_text(json.dumps({"goals": [goal]}))
    old_digest = goal_registry_digest(goal)
    original = {"obligation_id": OBLIGATION, "runtime_root": str(runtime), "registry_goal_digest": old_digest}
    record_host_poll_receipt(goal, state, agent_id=args.agent_id, decision={"should_run": True},
        worker_observation={**original, "status": "replan_outcome_unknown", "turn_instance_id": None})
    initial = read_host_worker_observations(goal, state, registry_goal_digest=old_digest, runtime_root=runtime)
    assert initial["read_status"] == "read"
    if source_changed:
        goal["quota"]["compute"] = 0
        source.write_text(json.dumps({"goals": [goal]}))
    before = deepcopy(original)
    worker._observe_worker_replan({"should_run": True}, args, original, "replan_outcome_unknown")
    assert original == before  # Compatibility never rewrites the durable attempt.
    row = json.loads(receipt_path_for_goal(goal, state).read_text())["worker_observations"][args.agent_id]
    assert ("source_goal_observation_digest" in row) is (not source_changed)
    mirror_goal = sanitize_goal_for_global(goal, source_registry=source, synced_at="current")
    observed = read_host_worker_observations(mirror_goal, state, registry_goal_digest=goal_registry_digest(mirror_goal),
        source_goal_observation_digest=host_worker_goal_observation_digest(mirror_goal, registry_path=tmp_path / "global.json"),
        runtime_root=runtime)
    assert observed["read_status"] == ("stale" if source_changed else "read")


@pytest.mark.parametrize("kind", ["quota_exhausted", "provider_capacity"])
def test_host_hold_or_backoff_does_not_consume_a_new_replan(tmp_path, monkeypatch, kind):
    from test_external_scheduler_worker import _guarded_host

    args, invocations = _guarded_host(tmp_path, kind=kind)
    args.once = True
    payload = _hint_payload(should_run=True)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *a, **kw: deepcopy(payload))
    assert worker.run_worker(args, clock=lambda: 0) == 1
    assert "replan_attempts" not in json.loads(Path(args.state_file).read_text())
    payload.clear()
    payload.update(replan_packet(), runtime_root=str(tmp_path / "runtime"))
    assert worker.run_worker(args, clock=lambda: 0) == 2
    assert invocations.read_text() == "1"
    # No Host dispatch was admitted: the independent semantic replan owner must
    # not acquire a phantom started attempt while provider work is held.
    assert "replan_attempts" not in json.loads(Path(args.state_file).read_text())


def _create_real_failed_replan_turn(tmp_path: Path, *, obligation_id: str = OBLIGATION) -> tuple[dict[str, object], dict[str, object]]:
    from loopx.control_plane.quota.settlement import build_turn_scoped_cli_settlement_plan
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from loopx.control_plane.turn_driver import LOOPX_TURN_RESULT_SCHEMA_VERSION, run_loopx_turn_once
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
    from loopx.control_plane.turn_driver.transaction import TRANSACTION_PHASES

    turn_id = "turn-periodic-replan-1"
    settlement = build_turn_scoped_cli_settlement_plan(
        goal_id="goal", agent_id="agent", replan_obligation_id=obligation_id,
        turn_instance_id=turn_id, command_prefix="loopx", scoped_cli_args="", lifecycle_actor_args="",
    ).as_dict()
    envelope = build_turn_envelope({
        "ok": True, "goal_id": "goal", "agent_id": "agent", "decision": "run", "should_run": True,
        "effective_action": "autonomous_replan_required",
        "replan_action_packet": {"schema_version": "replan_action_packet_v0", "decision": "replan_required", "obligation_id": obligation_id},
        "interaction_contract": {
            "schema_version": "loopx_interaction_contract_v0", "mode": "autonomous_replan",
            "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
            "agent_channel": {"must_attempt": True, "delivery_allowed": False, "quiet_noop_allowed": False},
            "cli_channel": {"spend_after_validation": True, "settlement_plan": settlement},
        },
    })
    plan = build_loopx_turn_plan(
        envelope, host="codex-cli", execution_mode="isolated-headless",
        session_scope="agent", turn_instance_id=turn_id,
    )
    bad = {
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": plan["transaction"]["turn_key"],
        "result_kind": "replan_required",
        "completed_phases": list(TRANSACTION_PHASES[:2]),
        "classification": "bad_vision",
        "recommended_action": "Retry",
        "next_action": "Retry",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "agent_vision_json": "{bad",
        "vision_unchanged_reason": "",
        "summary": "Invalid vision packet.",
    }
    failed = run_loopx_turn_once(
        plan,
        host_runner=lambda _r: bad,
        project=tmp_path,
        runtime_root=tmp_path / "runtime",
        goal_id="goal",
        timeout_seconds=5,
        execute=True,
        task_validator=lambda _p, _r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
        writeback=lambda _r, *, effect_ref: {"ok": True, "appended": True, "effect_ref": effect_ref, "classification": "ok"},
        spend=lambda *, effect_ref: {"ok": True, "appended": True, "effect_ref": effect_ref},
        scheduler=lambda _p: {"disposition": "ok", "completed": True, "acknowledged": True},
    )
    assert failed["status"] == "failed"
    return plan, failed


@pytest.mark.parametrize("wrapped", [False, True])
def test_turn_validation_failure_retries_cleanly_via_canonical_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], wrapped: bool,
) -> None:
    import shlex
    import sys
    from loopx.control_plane.turn_driver import LOOPX_TURN_RESULT_SCHEMA_VERSION, run_loopx_turn_once
    from loopx.control_plane.turn_driver.transaction import TRANSACTION_PHASES

    plan, failed = _create_real_failed_replan_turn(tmp_path)
    packet = replan_packet()
    packet.pop("goal_ref")
    stdout_payload = {"turn_execution": failed} if wrapped else failed
    wake1 = CappedProcessResult(
        returncode=1, stdout=json.dumps(stdout_payload).encode("utf-8"), failure_kind=None,
    )
    args, calls = setup_worker(tmp_path, monkeypatch, packet, wake1)
    args.wake_cmd = shlex.join([
        sys.executable, "-m", "loopx.cli", "--registry", str(tmp_path / "registry.json"),
        "--runtime-root", str(tmp_path / "runtime"), "--format", "json",
        "turn", "run-once", "--host", "codex-cli", "--goal-id", "goal",
        "--agent-id", "agent", "--project", str(tmp_path), "--execute",
    ])
    assert worker.run_worker(args) == 1
    out1 = capsys.readouterr().out
    assert "replan_outcome_unknown" not in out1
    state = json.loads(Path(args.state_file).read_text())
    assert state["replan_attempts"][0]["status"] == "turn_retryable"
    assert state["replan_attempts"][0]["resume_turn_key"] == failed["resume_turn_key"]

    seen_cmds: list[str] = []

    def committed_wake(cmd: str, **_kwargs):
        calls.append(1)
        seen_cmds.append(cmd)
        committed = run_loopx_turn_once(
            plan,
            retry_failed=True,
            host_runner=lambda _r: {
                "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
                "turn_key": plan["transaction"]["turn_key"],
                "result_kind": "replan_required",
                "completed_phases": list(TRANSACTION_PHASES[:2]),
                "classification": "replan_ok",
                "recommended_action": "Next",
                "next_action": "Next",
                "delivery_batch_scale": "single_surface",
                "delivery_outcome": "outcome_progress",
                "path_delta_mode": "unchanged",
                "vision_unchanged_reason": "Valid.",
                "summary": "Committed.",
            },
            project=tmp_path,
            runtime_root=tmp_path / "runtime",
            goal_id="goal",
            timeout_seconds=5,
            execute=True,
            task_validator=lambda _p, _r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
            writeback=lambda _r, *, effect_ref: {"ok": True, "appended": True, "effect_ref": effect_ref, "classification": "ok"},
            spend=lambda *, effect_ref: {"ok": True, "appended": True, "effect_ref": effect_ref},
            scheduler=lambda _p: {"disposition": "ok", "completed": True, "acknowledged": True},
        )
        assert committed["status"] == "committed"
        body = {"turn_execution": committed} if wrapped else committed
        return CappedProcessResult(returncode=0, stdout=json.dumps(body).encode("utf-8"), failure_kind=None)

    monkeypatch.setattr(worker, "_run_wake", committed_wake)
    assert worker.run_worker(args) == 0
    assert calls == [1, 1]
    assert f"--resume-turn-key {failed['resume_turn_key']}" in seen_cmds[0]
    assert "--retry-failed-turn" in seen_cmds[0]
    after = json.loads(Path(args.state_file).read_text())
    assert after["replan_attempts"][0]["status"] == "returned"
    assert after["replan_attempts"][0]["recovery"] == "turn_journal_committed"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("retry_mode", ["commit_original", "plain_exit0_no_commit", "missing_receipt", "mismatched_key"])
def test_real_worker_child_process_turn_retry_and_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    provider: str, retry_mode: str,
) -> None:
    import shlex
    import sys
    from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_source_fixture
    from tests.control_plane.host_process_fixture import write_python_host_fixture

    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    project.mkdir()
    runtime.mkdir()
    state_md = project / ".codex" / "goals" / "goal" / "ACTIVE_GOAL_STATE.md"
    state_md.parent.mkdir(parents=True)
    state_md.write_text("---\nstatus: active\nupdated_at: 2026-01-01T00:00:00+00:00\n---\n\n# Goal\n\n## Agent Todo\n", encoding="utf-8")
    registry = project / "registry.json"
    registry.write_text("{}", encoding="utf-8")
    initialize_canonical_source_fixture(
        runtime, "goal", state_path=state_md, provider=provider,
    )
    plan, failed = _create_real_failed_replan_turn(tmp_path)
    turn_key = str(failed["resume_turn_key"])
    seen_args = tmp_path / "seen-args.jsonl"
    runner = write_python_host_fixture(
        tmp_path / "fake-cli",
        f"""#!{sys.executable}
import json, pathlib, sys
from loopx.control_plane.turn_driver import LOOPX_TURN_RESULT_SCHEMA_VERSION, run_loopx_turn_once
from loopx.control_plane.turn_driver.transaction import TRANSACTION_PHASES

argv = sys.argv[1:]
with pathlib.Path({str(seen_args)!r}).open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")

if "--resume-turn-key" not in argv:
    print(json.dumps({failed!r}))
    raise SystemExit(1)

mode = {retry_mode!r}
if mode == "plain_exit0_no_commit":
    print(json.dumps({{"ok": True, "schema_version": "loopx_turn_execution_v0", "resume_turn_key": {turn_key!r}, "status": "committed"}}))
    raise SystemExit(0)
if mode == "missing_receipt":
    print("opaque exit 0 without json receipt")
    raise SystemExit(0)
if mode == "mismatched_key":
    other_key = "sha256:" + "9" * 64
    print(json.dumps({{"ok": True, "schema_version": "loopx_turn_execution_v0", "resume_turn_key": other_key, "status": "committed"}}))
    raise SystemExit(0)

plan = json.loads({json.dumps(plan)!r})
committed = run_loopx_turn_once(
    plan,
    retry_failed=True,
    host_runner=lambda _r: {{
        "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
        "turn_key": plan["transaction"]["turn_key"],
        "result_kind": "replan_required",
        "completed_phases": list(TRANSACTION_PHASES[:2]),
        "classification": "replan_ok",
        "recommended_action": "Next",
        "next_action": "Next",
        "delivery_batch_scale": "single_surface",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Valid.",
        "summary": "Committed.",
    }},
    project=pathlib.Path({str(tmp_path)!r}),
    runtime_root=pathlib.Path({str(runtime)!r}),
    goal_id="goal",
    timeout_seconds=5,
    execute=True,
    task_validator=lambda _p, _r: {{"status": "passed", "validator_kind": "callback", "summary": "ok"}},
    writeback=lambda _r, *, effect_ref: {{"ok": True, "appended": True, "effect_ref": effect_ref, "classification": "ok"}},
    spend=lambda *, effect_ref: {{"ok": True, "appended": True, "effect_ref": effect_ref}},
    scheduler=lambda _p: {{"disposition": "ok", "completed": True, "acknowledged": True}},
)
assert committed["status"] == "committed"
print(json.dumps(committed))
raise SystemExit(0)
""",
    )
    packet = replan_packet()
    packet.pop("goal_ref")
    packet["runtime_root"] = str(runtime)
    monkeypatch.setattr(worker, "run_quota_should_run", lambda *a, **kw: deepcopy(packet))
    args = _args(
        fake_cli=tmp_path / "unused",
        state_file=tmp_path / "state.json",
        wake_cmd=shlex.join([
            str(runner), "--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", "turn", "run-once", "--host", "codex-cli",
            "--goal-id", "goal", "--agent-id", "agent", "--project", str(project), "--execute",
        ]),
    )
    args.registry = str(registry)
    args.runtime_root = str(runtime)
    args.wake_timeout_seconds = 15.0

    assert worker.run_worker(args) == 1
    capsys.readouterr()
    assert json.loads(Path(args.state_file).read_text())["replan_attempts"][0]["status"] == "turn_retryable"

    rc2 = worker.run_worker(args)
    out2 = capsys.readouterr().out
    invocations = [json.loads(line) for line in seen_args.read_text(encoding="utf-8").splitlines()]
    assert len(invocations) == 2
    assert "--resume-turn-key" in invocations[1] and turn_key in invocations[1]
    assert "--retry-failed-turn" in invocations[1]

    state_after2 = json.loads(Path(args.state_file).read_text())
    journal_path = turn_journal_path(runtime, goal_id="goal", turn_key=turn_key)
    if retry_mode == "commit_original":
        assert rc2 == 0, out2
        assert state_after2["replan_attempts"][0]["status"] == "returned"
        assert state_after2["replan_attempts"][0]["recovery"] == "turn_journal_committed"
        assert load_turn_journal(journal_path)["status"] == "committed"
        assert worker.run_worker(args) == 0
        assert "status=replan_paused" in capsys.readouterr().out
    else:
        assert rc2 == 2, out2
        assert "status=replan_outcome_unknown" in out2
        assert state_after2["replan_attempts"][0]["status"] == "unknown"
        assert load_turn_journal(journal_path)["status"] == "failed"
        assert worker.run_worker(args) == 2
        assert "status=replan_outcome_unknown" in capsys.readouterr().out
    assert len(seen_args.read_text(encoding="utf-8").splitlines()) == 2


def test_unbound_shell_wake_cmd_never_marks_turn_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _plan, failed = _create_real_failed_replan_turn(tmp_path)
    packet = replan_packet()
    packet.pop("goal_ref")
    wake1 = CappedProcessResult(returncode=1, stdout=json.dumps(failed).encode("utf-8"), failure_kind=None)
    args, calls = setup_worker(tmp_path, monkeypatch, packet, wake1)
    args.wake_cmd = "echo ordinary-shell"
    assert worker.run_worker(args) == 1
    capsys.readouterr()
    assert json.loads(Path(args.state_file).read_text())["replan_attempts"][0]["status"] == "unknown"
    assert worker.run_worker(args) == 2
    assert "status=replan_outcome_unknown" in capsys.readouterr().out
    assert calls == [1]


@pytest.mark.parametrize("case", ["missing_journal", "other_obligation", "not_validation_phase", "committed_externally"])
def test_turn_retryable_fail_closed_and_committed_readback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str,
) -> None:
    from loopx.control_plane.turn_driver import LOOPX_TURN_RESULT_SCHEMA_VERSION, run_loopx_turn_once
    from loopx.control_plane.turn_driver.journal_store import turn_journal_path
    from loopx.control_plane.turn_driver.transaction import TRANSACTION_PHASES

    plan, failed = _create_real_failed_replan_turn(tmp_path)
    packet = replan_packet()
    packet.pop("goal_ref")
    wake1 = CappedProcessResult(
        returncode=1, stdout=json.dumps(failed).encode("utf-8"), failure_kind=None,
    )
    args, calls = setup_worker(tmp_path, monkeypatch, packet, wake1)
    assert worker.run_worker(args) == 1
    capsys.readouterr()

    journal_file = turn_journal_path(
        tmp_path / "runtime", goal_id="goal", turn_key=str(failed["resume_turn_key"]),
    )
    if case == "missing_journal":
        journal_file.unlink()
    elif case == "other_obligation":
        packet["autonomous_replan_obligation"]["obligation_id"] = "replan-" + "2" * 16
    elif case == "not_validation_phase":
        j = json.loads(journal_file.read_text())
        j["status"] = "in_progress"
        j["host_attempt_count"] = 1
        j["completed_phases"] = []
        j.pop("receipt", None)
        journal_file.write_text(json.dumps(j))
    elif case == "committed_externally":
        ok_res = {
            "schema_version": LOOPX_TURN_RESULT_SCHEMA_VERSION,
            "turn_key": plan["transaction"]["turn_key"],
            "result_kind": "replan_required",
            "completed_phases": list(TRANSACTION_PHASES[:2]),
            "classification": "replan_ok",
            "recommended_action": "Next",
            "next_action": "Next",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "unchanged",
            "vision_unchanged_reason": "Valid.",
            "summary": "Committed.",
        }
        committed = run_loopx_turn_once(
            plan,
            retry_failed=True,
            host_runner=lambda _r: ok_res,
            project=tmp_path,
            runtime_root=tmp_path / "runtime",
            goal_id="goal",
            timeout_seconds=5,
            execute=True,
            task_validator=lambda _p, _r: {"status": "passed", "validator_kind": "callback", "summary": "ok"},
            writeback=lambda _r, *, effect_ref: {"ok": True, "appended": True, "effect_ref": effect_ref, "classification": "ok"},
            spend=lambda *, effect_ref: {"ok": True, "appended": True, "effect_ref": effect_ref},
            scheduler=lambda _p: {"disposition": "ok", "completed": True, "acknowledged": True},
        )
        assert committed["status"] == "committed"

    rc = worker.run_worker(args)
    out2 = capsys.readouterr().out
    assert calls == [1]
    if case == "committed_externally":
        assert rc == 0 and "status=replan_paused" in out2
        saved = json.loads(Path(args.state_file).read_text())
        assert saved["replan_attempts"][0]["status"] == "returned"
        assert saved["replan_attempts"][0]["recovery"] == "turn_journal_committed"
    else:
        assert rc == 2 and "status=replan_outcome_unknown" in out2
