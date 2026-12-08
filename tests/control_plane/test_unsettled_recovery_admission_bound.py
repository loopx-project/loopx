"""Recovery admissions are bounded per original debt, never treated as spend."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import shlex
import sys
from threading import Barrier
from typing import Any

import pytest

from loopx.capabilities.manager_context import deliver
from loopx.rollout_event_log import (
    append_rollout_event,
    build_rollout_event,
    load_rollout_events,
    rollout_event_log_path,
)
from scripts import external_scheduler_worker as worker
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _run_cli as _run_cli_subprocess,
    _spend_run_count,
    _write_fixture,
)
from tests.managed_effect_runtime_fixture import (
    capture_disposable_effect_runtimes,
    stop_disposable_effect_runtimes,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    """Share one disposable SQLite/Effect runtime across this module and tear it down cleanly."""
    runtime_tmp = tmp_path_factory.mktemp("unsettled-recovery-runtime")
    mp = pytest.MonkeyPatch()
    isolate_sqlite_runtime(runtime_tmp, mp)
    try:
        yield
    finally:
        captured = capture_disposable_effect_runtimes(runtime_tmp)
        mp.undo()
        stop_disposable_effect_runtimes(runtime_tmp, captured)


def _run_cli(
    registry_path: Path,
    runtime: Path,
    *args: str,
    cwd: Path | None = None,
    raw_guard: bool = True,
) -> tuple[int, dict[str, Any]]:
    from loopx.cli import main as cli_main

    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    argv = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        *args,
    ]
    buffer = io.StringIO()
    target_cwd = _REPO_ROOT if cwd is None else cwd
    previous_cwd = Path.cwd()
    os.chdir(target_cwd)
    try:
        with redirect_stdout(buffer):
            rc = cli_main(argv)
    finally:
        os.chdir(previous_cwd)
    return rc, json.loads(buffer.getvalue())


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("reset", ["writeback", "owner_resume", "blocked_closeout", "controller_resume"])
def test_unchanged_recovery_waits_then_accepts_progress_or_owner_resume(
    tmp_path: Path, provider: str, reset: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    if reset == "controller_resume":
        for operation in ("stop", "resume"):
            rc, result = _run_cli(registry, runtime, "goal-lifecycle", "--goal-id", GOAL_ID,
                                  "--operation", operation, "--actor-kind", "owner", "--execute")
            assert rc == 0, result
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID,
             "--agent-id", AGENT_ID)
    original = ("--turn-instance-id", "owed-original", "--todo-id", TODO_ID)
    rc, first = _run_cli(registry, runtime, *guard, *original)
    assert rc == 0 and first["heartbeat_receipt"]["closeout_required"], first
    effect = first["heartbeat_receipt"]["settlement_identity"]["effect_id"]
    for index in range(3):
        rc, recovery = _run_cli(registry, runtime, *guard,
                                "--turn-instance-id", f"recovery-{index}")
        assert rc == 0 and recovery["should_run"] is True, recovery
        debt = recovery["unsettled_host_turn_recovery"]
        assert debt["prior_turn_instance_id"] == "owed-original"
        assert debt["settlement_effect_id"] == effect
        assert debt["admissions_without_progress"] == index
    # Repeating a committed recovery identity is not a fresh admission.
    rc, replay = _run_cli(registry, runtime, *guard, "--turn-instance-id", "recovery-2")
    assert rc == 0 and replay["should_run"] is True, replay
    for turn, detail in (("wait-1", ()), ("wait-2", ("--include-detail", "scheduler"))):
        rc, wait = _run_cli(registry, runtime, *guard, "--turn-instance-id", turn, *detail)
        assert rc == 0 and wait["should_run"] is False, wait
        assert wait["reason_code"] == "unsettled_recovery_admission_limit"
        assert wait["unsettled_host_turn_recovery"]["state"] == "attention_required"
        assert wait["unsettled_host_turn_recovery"]["admissions_without_progress"] == 3
        hint = wait["scheduler_hint"]
        assert hint["action"] == "backoff_waiting_for_user"
        if detail:
            scheduler = hint["cold_path_detail"]["local_scheduler"]
            assert scheduler["recommended_interval_minutes"] > 0
            assert hint["unchanged_poll"]["limits"]["local_scheduler"] == 3
        else:
            assert "cold_path_detail" not in hint
        channel = wait["interaction_contract"]["agent_channel"]
        assert channel["must_attempt"] is False and channel["delivery_allowed"] is False
        assert wait["interaction_contract"]["cli_channel"]["spend_allowed_now"] is False
    assert _spend_run_count(runtime) == 0

    if reset in ("owner_resume", "controller_resume"):
        for operation in ("stop", "resume"):
            rc, result = _run_cli(registry, runtime, "goal-lifecycle", "--goal-id", GOAL_ID,
                                  "--operation", operation, "--actor-kind",
                                  "owner" if reset == "owner_resume" else "controller", "--execute")
            assert rc == 0, result
    elif reset == "blocked_closeout":
        rc, result = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
                              "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
                              "--status", "blocked", "--reason", "Await independent evidence.")
        assert rc == 0, result
    else:
        # The original identity remains available even after attention. A real
        # writeback is progress; recovery grants themselves never fabricate it.
        rc, reopened = _run_cli(registry, runtime, *guard, *original)
        assert rc == 0 and reopened["should_run"] is True, reopened
        assert reopened["heartbeat_receipt"]["settlement_identity"]["effect_id"] == effect
        rc, result = _run_cli(registry, runtime, "refresh-state", "--goal-id", GOAL_ID,
                              "--agent-id", AGENT_ID, *original,
                              "--classification", "validated_work", "--delivery-batch-scale", "implementation",
                              "--delivery-outcome", "outcome_progress", "--delivery-boundary", "in_flight_continuation",
                              "--no-global-sync", "--suppress-external-sinks", cwd=project)
        assert rc == 0, result
    if reset == "owner_resume":
        rc, upgraded = _run_cli(registry, runtime, *guard, "--turn-instance-id", "wait-2")
        assert rc == 0 and upgraded["should_run"] is True, upgraded
        assert upgraded["heartbeat_receipt"]["status"] == "upgraded"
        assert upgraded["heartbeat_receipt"]["event_id"] != wait["heartbeat_receipt"]["event_id"]
        assert upgraded["unsettled_host_turn_recovery"]["admissions_without_progress"] == 0
        rc, replay = _run_cli(registry, runtime, *guard, "--turn-instance-id", "wait-2")
        assert rc == 0 and replay["should_run"] is True, replay
        assert replay["heartbeat_receipt"]["event_id"] == upgraded["heartbeat_receipt"]["event_id"]
        rows = [event for event in load_rollout_events(rollout_event_log_path(runtime, GOAL_ID))
                if event["run_id"] == "wait-2"]
        assert [event["details"]["should_run"] for event in rows] == [False, True]
        assert rows[-1]["details"]["recovery_effect_id"] == effect

    rc, after = _run_cli(registry, runtime, *guard, "--turn-instance-id", "after-progress")
    assert rc == 0, after
    if reset == "blocked_closeout":
        assert after.get("unsettled_host_turn_recovery") is None, after
    elif reset == "controller_resume":
        assert after["should_run"] is False, after
        assert after["unsettled_host_turn_recovery"]["admissions_without_progress"] == 3
    else:
        debt = after["unsettled_host_turn_recovery"]
        assert after["should_run"] is True, after
        assert debt["admissions_without_progress"] == int(reset == "owner_resume"), after
        assert debt["prior_turn_instance_id"] == "owed-original"
        assert debt["settlement_effect_id"] == effect
        if reset == "writeback":
            assert debt["missing_receipts"] == ["quota_spend_receipt"]
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_recovery_attention_keeps_inbox_read_without_admitting_work(
    tmp_path: Path, provider: str,
) -> None:
    from tests.control_plane.test_context_first_read import read_selection

    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    rc, original = _run_cli(registry, runtime, *guard, "--turn-instance-id", "owed-original",
                            "--todo-id", TODO_ID, cwd=project)
    assert rc == 0 and original["heartbeat_receipt"]["closeout_required"], original
    for attempt in range(3):
        rc, admitted = _run_cli(registry, runtime, *guard,
                                "--turn-instance-id", f"recovery-{attempt}", cwd=project)
        assert rc == 0 and admitted["should_run"] is True, admitted
    received = deliver(
        runtime, registry, session={"session_id": "operator", "channel_id": "manager"},
        turn={"client_turn_id": "new-request", "origin": "web", "message": "Review the current plan."},
        request={"goal_id": GOAL_ID, "agent_id": AGENT_ID},
    )

    recovery_turn = "recovery-wait"
    rc, wait = _run_cli(registry, runtime, *guard, "--turn-instance-id", recovery_turn, cwd=project)
    assert rc == 0 and wait["effective_action"] == "blocked_wait", wait
    assert wait["unsettled_host_turn_recovery"]["state"] == "attention_required"
    assert wait["unsettled_host_turn_recovery"]["admissions_without_progress"] == 3
    interaction = wait["interaction_contract"]
    channel = interaction["agent_channel"]
    assert channel["must_attempt"] is False and channel["delivery_allowed"] is False
    assert interaction["cli_channel"]["spend_allowed_now"] is False
    read, = channel["required_reads"]
    assert read["kind"] == "operator_inbox"
    source, = channel["work_context"]["sources"]
    assert source["command"] == read["command"]
    assert source["content"]["read_complete"] is False
    row, = source["content"]["unfinished_delegations"]["items"]
    assert row["request_id"] == received["request_id"]
    assert row["step"] == "assess_request"

    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    rc, capture = _run_cli(
        registry, runtime, *guard, "--turn-instance-id", recovery_turn,
        "--context-delivery", "on", "--decision-output-root", str(captures), cwd=project,
    )
    assert rc == 0 and capture["ok"], json.dumps(capture)
    _, opening = read_selection(capture["first_read_command"])
    captured_read, = opening["/interaction_contract/agent_channel/required_reads"]
    assert captured_read["kind"] == read["kind"]
    assert captured_read["source"] == "turn_start_capability_hook"
    assert captured_read["capability_id"] == "manager-context"
    assert captured_read["hook_id"] == "manager.context_inbox"
    assert captured_read["ordering"] == "before_work"
    assert shlex.split(captured_read["command"]) == [
        *shlex.split(read["command"]), "--turn-instance-id", recovery_turn,
    ]
    assert opening["/interaction_contract/agent_channel/must_attempt"] is False
    assert opening["/interaction_contract/cli_channel/spend_allowed_now"] is False
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("remote_binding", [False, True])
def test_recovery_wait_keeps_observed_app_schedule_and_acknowledgement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, remote_binding: bool,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    codex_home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "recovery-thread")
    automation = codex_home / "automations" / "recovery-heartbeat" / "automation.toml"
    automation.parent.mkdir(parents=True)

    def set_host_rrule(rrule: str) -> None:
        automation.write_text(
            'version = 1\nid = "recovery-heartbeat"\nkind = "heartbeat"\n'
            'name = "Recovery schedule fixture"\nstatus = "ACTIVE"\n'
            f'prompt = "Advance `{GOAL_ID}` from active state. Agent: `{AGENT_ID}`."\n'
            f'rrule = "{rrule}"\ntarget_thread_id = "recovery-thread"\n',
            encoding="utf-8",
        )

    def guard(turn: str, *extra: str) -> dict:
        rc, result = _run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--turn-instance-id", turn, *extra, cwd=project,
        )
        assert rc == 0, result
        return result

    matching_rrule = "FREQ=MINUTELY;INTERVAL=30"
    short_rrule = "FREQ=MINUTELY;INTERVAL=3"
    set_host_rrule(matching_rrule)
    original = guard("owed-original", "--todo-id", TODO_ID)
    assert original["heartbeat_receipt"]["closeout_required"]
    for index in range(3):
        assert guard(f"recovery-{index}")["should_run"]

    if remote_binding:
        # A local recovery receipt still owns closeout after the Goal opts into
        # the remote route. This fixture has no remote credentials or endpoint.
        document = json.loads(registry.read_text(encoding="utf-8"))
        goal, = (goal for goal in document["goals"] if goal["id"] == GOAL_ID)
        goal["remote_authority"] = {"enabled": True}
        registry.write_text(json.dumps(document), encoding="utf-8")

    wait = guard("matching-wait", "--include-detail", "scheduler")
    assert wait["should_run"] is False
    assert wait["reason_code"] == "unsettled_recovery_admission_limit"
    hint = wait["scheduler_hint"]
    assert hint["cold_path_detail"]["local_scheduler"]["recommended_interval_minutes"] == 30
    app = hint["app_automation"]
    backoff = app["stateful_backoff"]
    assert backoff["host_observation"]["current_rrule"] == matching_rrule
    assert backoff["host_observation"]["status"] == "matches_recommended"
    assert backoff["apply_needed"] is False and backoff["ack_needed"] is True
    assert app["host_action"] == "ack_observed_rrule_without_update"
    ack_hint = app["ack_hint"]
    assert ack_hint["route_binding"]["turn_instance_bound"] is True
    assert ack_hint["args"]["turn_instance_id"] == "matching-wait"
    host_config = automation.read_bytes()
    rc, ack = _run_cli(registry, runtime, *ack_hint["cli_args"], cwd=project)
    assert rc == 0 and ack["scheduler_state_mutated"] is True, ack
    assert automation.read_bytes() == host_config

    replay = guard("matching-wait")
    assert replay["heartbeat_receipt"]["event_id"] == wait["heartbeat_receipt"]["event_id"]
    app = replay["scheduler_hint"]["app_automation"]
    backoff = app["stateful_backoff"]
    assert backoff["apply_needed"] is False and backoff["ack_needed"] is False
    assert app["host_action"] == "none"
    assert "cold_path_detail" not in replay["scheduler_hint"]

    set_host_rrule(short_rrule)
    drifted = guard("drifted-wait")["scheduler_hint"]["app_automation"]
    assert drifted["stateful_backoff"]["host_observation"]["current_rrule"] == short_rrule
    assert drifted["stateful_backoff"]["host_observation"]["status"] == "drift_detected"
    assert drifted["host_action"] == "update_current_heartbeat_rrule"
    assert drifted["recommended_rrule"] == matching_rrule
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("intermediate_guard", [False, True])
def test_owner_resume_survives_controller_lifecycle(
    tmp_path: Path, provider: str, intermediate_guard: bool,
) -> None:
    _, runtime, registry = _write_fixture(tmp_path, provider=provider)
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    lifecycle = ("goal-lifecycle", "--goal-id", GOAL_ID)

    rc, original = _run_cli(registry, runtime, *guard,
                            "--turn-instance-id", "owed-original", "--todo-id", TODO_ID)
    assert rc == 0 and original["heartbeat_receipt"]["closeout_required"], original
    effect_id = original["heartbeat_receipt"]["settlement_identity"]["effect_id"]
    for attempt in range(3):
        rc, admitted = _run_cli(registry, runtime, *guard,
                                "--turn-instance-id", f"recovery-{attempt}")
        assert rc == 0 and admitted["should_run"] is True, admitted
    rc, limited = _run_cli(registry, runtime, *guard, "--turn-instance-id", "limited")
    assert rc == 0 and limited["should_run"] is False, limited

    registry_before_preview = registry.read_bytes()
    rc, preview = _run_cli(registry, runtime, *lifecycle, "--operation", "stop",
                          "--actor-kind", "owner")
    assert rc == 0 and preview["dry_run"] is True and preview["written"] is False, preview
    assert registry.read_bytes() == registry_before_preview

    for actor in ("owner", "controller"):
        for operation in ("stop", "resume"):
            rc, transition = _run_cli(registry, runtime, *lifecycle, "--operation", operation,
                                      "--actor-kind", actor, "--execute")
            assert rc == 0 and transition["written"] is True, transition
        if actor == "owner" and intermediate_guard:
            rc, interim = _run_cli(registry, runtime, *guard, "--turn-instance-id", "interim")
            assert rc == 0 and interim["should_run"] is True, interim
            assert interim["unsettled_host_turn_recovery"]["admissions_without_progress"] == 0

    rc, after = _run_cli(registry, runtime, *guard, "--turn-instance-id", "after-controller")
    assert rc == 0 and after["should_run"] is True, {
        "should_run": after.get("should_run"),
        "debt_state": (after.get("unsettled_host_turn_recovery") or {}).get("state"),
        "admissions_without_progress": (after.get("unsettled_host_turn_recovery") or {}).get(
            "admissions_without_progress"),
    }
    debt = after["unsettled_host_turn_recovery"]
    assert debt["admissions_without_progress"] == int(intermediate_guard)
    assert debt["prior_turn_instance_id"] == "owed-original"
    assert debt["settlement_effect_id"] == effect_id

    rc, replay = _run_cli(registry, runtime, *guard, "--turn-instance-id", "after-controller")
    assert rc == 0 and replay["should_run"] is True, replay
    assert replay["heartbeat_receipt"]["event_id"] == after["heartbeat_receipt"]["event_id"]

    rc, noop = _run_cli(registry, runtime, *lifecycle, "--operation", "resume",
                        "--actor-kind", "owner", "--execute")
    assert rc == 0 and noop["written"] is False, noop
    rc, next_guard = _run_cli(registry, runtime, *guard, "--turn-instance-id", "after-noop")
    assert rc == 0 and next_guard["should_run"] is True, next_guard
    assert next_guard["unsettled_host_turn_recovery"]["admissions_without_progress"] == 1 + int(intermediate_guard)
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_only_one_process_can_take_the_last_recovery_admission(
    tmp_path: Path, provider: str,
) -> None:
    _, runtime, registry = _write_fixture(tmp_path, provider=provider)
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID)

    def read(turn: str, *scoping: str, subprocess_mode: bool = False) -> dict:
        runner = _run_cli_subprocess if subprocess_mode else _run_cli
        rc, payload = runner(registry, runtime, *guard, "--turn-instance-id", turn, *scoping)
        assert rc == 0, payload
        return payload

    original = read("owed-original", "--todo-id", TODO_ID)
    assert original["heartbeat_receipt"]["closeout_required"] is True
    effect = original["heartbeat_receipt"]["settlement_identity"]["effect_id"]
    for index in range(2):
        granted = read(f"prior-recovery-{index}")
        assert granted["should_run"] is True
        assert granted["unsettled_host_turn_recovery"]["admissions_without_progress"] == index

    log = rollout_event_log_path(runtime, GOAL_ID)
    before_preview = log.read_bytes()
    rc, preview = _run_cli(registry, runtime, *guard, "--turn-instance-id", "preview-recovery", "--dry-run")
    assert rc == 1 and preview["reason"] == "turn-scoped `quota should-run` cannot use --dry-run", preview
    assert log.read_bytes() == before_preview

    start = Barrier(3)

    def claim_last(turn: str) -> tuple[str, dict]:
        start.wait(timeout=15)
        return turn, read(turn, subprocess_mode=True)

    with ThreadPoolExecutor(max_workers=3) as workers:
        results = dict(workers.map(claim_last, (f"racing-recovery-{i}" for i in range(3))))
    granted_turns = [turn for turn, payload in results.items() if payload["should_run"] is True]
    assert len(granted_turns) == 1, {
        turn: (payload.get("should_run"), payload.get("reason_code")) for turn, payload in results.items()
    }
    winner, = granted_turns
    for turn, payload in results.items():
        debt = payload["unsettled_host_turn_recovery"]
        assert debt["settlement_effect_id"] == effect
        if turn == winner:
            assert debt["admissions_without_progress"] == 2
        else:
            assert debt["admissions_without_progress"] == 3
            assert payload["reason_code"] == "unsettled_recovery_admission_limit"

    replay = read(winner)
    assert replay["heartbeat_receipt"]["event_id"] == results[winner]["heartbeat_receipt"]["event_id"]
    exhausted = read("after-race")
    assert exhausted["should_run"] is False
    assert exhausted["unsettled_host_turn_recovery"]["admissions_without_progress"] == 3
    grants = [
        event["run_id"] for event in load_rollout_events(log)
        if event.get("details", {}).get("recovery_effect_id") == effect
        and event["details"].get("should_run") is True
    ]
    assert sorted(grants) == sorted(["prior-recovery-0", "prior-recovery-1", winner])
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("pause_mode", ["goal_stopped", "compute_zero"])
def test_paused_goal_blocks_unsettled_recovery_without_fabricating_receipts(
    tmp_path: Path, provider: str, pause_mode: str,
) -> None:
    _, runtime, registry = _write_fixture(tmp_path, provider=provider)
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    rc, first = _run_cli(
        registry, runtime, *guard, "--turn-instance-id", "owed-original", "--todo-id", TODO_ID,
    )
    assert rc == 0 and first["should_run"] is True and first["heartbeat_receipt"]["closeout_required"], first
    effect = first["heartbeat_receipt"]["settlement_identity"]["effect_id"]

    if pause_mode == "goal_stopped":
        rc, stopped = _run_cli(
            registry, runtime, "goal-lifecycle", "--goal-id", GOAL_ID,
            "--operation", "stop", "--actor-kind", "owner", "--execute",
        )
        assert rc == 0 and stopped["written"] is True, stopped
    else:
        raw_registry = json.loads(registry.read_text(encoding="utf-8"))
        raw_registry["goals"][0]["quota"]["compute"] = 0
        raw_registry["goals"][0]["quota"]["allowed_slots"] = 0
        registry.write_text(json.dumps(raw_registry, indent=2) + "\n", encoding="utf-8")

    log = rollout_event_log_path(runtime, GOAL_ID)
    expected_cause = "goal_stopped" if pause_mode == "goal_stopped" else "compute_quota_zero"
    for pause_turn in ("pause-poll-1", "pause-poll-2"):
        rc, paused = _run_cli(registry, runtime, *guard, "--turn-instance-id", pause_turn)
        assert rc == 0, paused
        assert paused["should_run"] is False, paused
        assert (paused.get("quota") or {}).get("state") == "paused", paused
        assert paused.get("pause_cause") == expected_cause, paused
        assert "unsettled_host_turn_recovery" not in paused, paused
        receipt = paused.get("heartbeat_receipt") or {}
        assert not receipt.get("closeout_required"), receipt
        assert "settlement_identity" not in receipt, receipt

    paused_events = [
        event for event in load_rollout_events(log)
        if event.get("run_id") in {"pause-poll-1", "pause-poll-2"}
    ]
    assert len(paused_events) == 2
    for event in paused_events:
        details = event.get("details") or {}
        assert details.get("should_run") is False, event
        assert not details.get("closeout_required"), event
        assert not str(details.get("recovery_effect_id") or "").strip(), event
        assert not str(details.get("settlement_effect_id") or "").strip(), event

    if pause_mode == "goal_stopped":
        rc, resumed = _run_cli(
            registry, runtime, "goal-lifecycle", "--goal-id", GOAL_ID,
            "--operation", "resume", "--actor-kind", "owner", "--execute",
        )
        assert rc == 0 and resumed["written"] is True, resumed
    else:
        raw_registry = json.loads(registry.read_text(encoding="utf-8"))
        raw_registry["goals"][0]["quota"]["compute"] = 1
        raw_registry["goals"][0]["quota"]["allowed_slots"] = 4
        registry.write_text(json.dumps(raw_registry, indent=2) + "\n", encoding="utf-8")

    rc, recovered = _run_cli(registry, runtime, *guard, "--turn-instance-id", "after-resume")
    assert rc == 0 and recovered["should_run"] is True, recovered
    debt = recovered["unsettled_host_turn_recovery"]
    assert debt["prior_turn_instance_id"] == "owed-original"
    assert debt["settlement_effect_id"] == effect
    assert debt["admissions_without_progress"] == 0, debt
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_scheduler_observation_and_external_worker_enforce_recovery_admission_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    provider: str,
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[2]))
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    cli = tmp_path / "loopx-cli"
    cli.write_text(
        f"#!{sys.executable}\nfrom loopx.entrypoint import main\nraise SystemExit(main())\n",
        encoding="utf-8",
    )
    cli.chmod(0o700)

    def observe() -> dict:
        rc, payload = _run_cli(
            registry, runtime, "quota", "should-run",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--runtime-profile", "generic_cli", "--scheduler-observation",
            cwd=project, raw_guard=False,
        )
        assert rc == 0, payload
        return payload

    rc, original = _run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", "owed-original", "--todo-id", TODO_ID,
        cwd=project,
    )
    assert rc == 0 and original["heartbeat_receipt"]["closeout_required"] is True, original
    effect = original["heartbeat_receipt"]["settlement_identity"]["effect_id"]
    log = rollout_event_log_path(runtime, GOAL_ID)

    def _admission_receipts() -> list[dict]:
        return [
            event for event in load_rollout_events(log)
            if event.get("run_id")
            or (event.get("details") or {}).get("closeout_required")
            or (event.get("details") or {}).get("recovery_checkpoint_schema")
            or (event.get("details") or {}).get("turn_instance_id")
        ]

    for index in range(3):
        receipts_before = _admission_receipts()
        obs = observe()
        assert _admission_receipts() == receipts_before
        assert obs["should_run"] is True, obs
        assert obs["decision"] == "unsettled_host_turn_recovery", obs
        assert obs["effective_action"] == "unsettled_host_turn_recovery", obs
        assert obs["interaction_contract"]["agent_channel"]["must_attempt"] is True
        assert obs["scheduler_hint"]["action"] == "run_now"
        recovery = obs["unsettled_host_turn_recovery"]
        assert recovery["state"] == "recovery_required", recovery
        assert recovery["prior_turn_instance_id"] == "owed-original"
        assert recovery["settlement_effect_id"] == effect
        assert recovery["binding_id"] == TODO_ID
        assert recovery["admissions_without_progress"] == index
        assert recovery["admission_limit"] == 3

        if index == 0:
            allowed_marker = tmp_path / "allowed-wake-ran"
            allowed_args = argparse.Namespace(
                cli_bin=str(cli), registry=str(registry), runtime_root=str(runtime),
                runtime_profile="generic_cli", goal_id=GOAL_ID, agent_id=AGENT_ID,
                state_file=str(tmp_path / "worker-allowed.json"),
                wake_cmd=shlex.join([
                    sys.executable, "-c",
                    f"from pathlib import Path; Path({str(allowed_marker)!r}).touch()",
                ]),
                once=True, error_backoff_seconds=5.0,
                quota_timeout_seconds=30.0, wake_timeout_seconds=10.0,
            )
            assert worker.run_worker(allowed_args) == 0
            assert allowed_marker.exists()

        rc, admitted = _run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
            "--turn-instance-id", f"recovery-{index}", cwd=project,
        )
        assert rc == 0 and admitted["should_run"] is True, admitted

    receipts_before = _admission_receipts()
    exhausted = observe()
    assert _admission_receipts() == receipts_before
    assert exhausted["should_run"] is False, exhausted
    assert exhausted["decision"] == "blocked_wait", exhausted
    assert exhausted["effective_action"] == "blocked_wait", exhausted
    assert exhausted["reason_code"] == "unsettled_recovery_admission_limit", exhausted
    assert exhausted["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert exhausted["scheduler_hint"]["action"] == "backoff_waiting_for_user", exhausted
    debt = exhausted["unsettled_host_turn_recovery"]
    assert debt["state"] == "attention_required", debt
    assert debt["reason_code"] == "unsettled_recovery_admission_limit", debt
    assert debt["prior_turn_instance_id"] == "owed-original"
    assert debt["settlement_effect_id"] == effect
    assert debt["admissions_without_progress"] == 3
    assert debt["admission_limit"] == 3

    capsys.readouterr()
    forbidden_marker = tmp_path / "forbidden-wake-ran"
    sleeps: list[float] = []
    held_args = argparse.Namespace(
        cli_bin=str(cli), registry=str(registry), runtime_root=str(runtime),
        runtime_profile="generic_cli", goal_id=GOAL_ID, agent_id=AGENT_ID,
        state_file=str(tmp_path / "worker-held.json"),
        wake_cmd=shlex.join([
            sys.executable, "-c",
            f"from pathlib import Path; Path({str(forbidden_marker)!r}).touch()",
        ]),
        once=False, error_backoff_seconds=5.0,
        quota_timeout_seconds=30.0, wake_timeout_seconds=10.0,
    )
    assert worker.run_worker(held_args, sleep=sleeps.append) == 0
    assert not forbidden_marker.exists()
    assert len(sleeps) >= 1 and all(delay > 0 for delay in sleeps)
    worker_log = capsys.readouterr().out
    assert "status=waiting" in worker_log
    assert "effective_action=blocked_wait" in worker_log
    assert "status=stop_after_unchanged_limit" in worker_log
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_scheduler_observation_recovery_overrides_blocked_todo_wait_hint(
    tmp_path: Path,
    provider: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    rc, blocked = _run_cli(
        registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
        "--status", "blocked", "--reason", "Await independent evidence.", cwd=project,
    )
    assert rc == 0, blocked
    replan_id = "replan-1111111111111111"
    prior_turn = "prior-replan-turn"
    append_rollout_event(
        rollout_event_log_path(runtime, GOAL_ID),
        build_rollout_event(
            goal_id=GOAL_ID,
            event_kind="quota_should_run",
            agent_id=AGENT_ID,
            run_id=prior_turn,
            status="autonomous_replan_required",
            summary="A previous autonomous replan Turn still requires closeout.",
            details={
                "replan_obligation_id": replan_id,
                "settlement_effect_id": f"{GOAL_ID}:{AGENT_ID}:{replan_id}:{prior_turn}",
                "closeout_required": True,
            },
        ),
    )

    rc, obs = _run_cli(
        registry, runtime, "quota", "should-run",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--runtime-profile", "generic_cli", "--scheduler-observation",
        cwd=project, raw_guard=False,
    )
    assert rc == 0, obs
    assert obs["should_run"] is True, obs
    assert obs["decision"] == "unsettled_host_turn_recovery", obs
    assert obs["effective_action"] == "unsettled_host_turn_recovery", obs
    assert obs["interaction_contract"]["agent_channel"]["must_attempt"] is True
    assert obs["scheduler_hint"]["action"] == "run_now", obs
    assert obs["scheduler_hint"]["cadence_class"] == "active_work", obs
    assert obs["scheduler_hint"]["unchanged_poll"].get("local_scheduler") != "stop", obs
    assert obs["scheduler_hint"]["cold_path_detail"]["local_scheduler"]["after_limit"] == "continue", obs
    recovery = obs["unsettled_host_turn_recovery"]
    assert recovery["state"] == "recovery_required", recovery
    assert recovery["prior_turn_instance_id"] == prior_turn
    assert recovery["binding_kind"] == "autonomous_replan"
    assert recovery["binding_id"] == replan_id
