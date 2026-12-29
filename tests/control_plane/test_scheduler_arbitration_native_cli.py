"""Real quota entrypoints preserve scheduler authority and read-only boundaries."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tests.control_plane.canonical_authority_fixture import (
    advance_canonical_fixture_authority,
    initialize_canonical_authority,
)
from loopx.control_plane.coordination.canonical_snapshot import read_canonical_snapshot
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.effect_runtime import effect_runtime_result, restart_effect_runtime
from loopx.control_plane.goals.activation import build_goal_activation
from loopx.control_plane.scheduler.state import (
    APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
    build_scheduler_state,
    load_scheduler_state,
    write_scheduler_state,
)
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")

GOAL = "scheduler-arbitration-cli-fixture"
AGENT = "scheduler-arbitration-agent"
TODO = "todo_scheduler_work"
TURN = "turn-scheduler-arbitration"


def make_scheduler_fixture(
    root: Path, provider: str, scenario: str, *, monitor_clock: datetime | None = None,
) -> dict:
    """Keep this synthetic source usable by source and installed-package replay."""
    project, runtime = root / "project", root / "runtime"
    project.mkdir()
    state = project / "ACTIVE_GOAL_STATE.md"
    status = "active"
    row = (
        "- [ ] [P1] Validate the bounded source artifact.\n"
        f"  <!-- loopx:todo todo_id={TODO} status=open claimed_by={AGENT} "
        "task_class=advancement_task action_kind=validate -->\n"
    )
    if scenario == "monitor" or monitor_clock is not None:
        row = (
            "- [ ] [P2-monitor] Observe the bounded source after its deadline.\n"
            f"  <!-- loopx:todo todo_id={TODO} status=open claimed_by={AGENT} "
            "task_class=continuous_monitor action_kind=observe watch_only=true "
            "target_key=synthetic-source cadence=60m next_due_at=2099-01-01T00%3A00%3A00Z -->\n"
        )
    if monitor_clock is not None:
        from urllib.parse import quote

        due = quote((monitor_clock + timedelta(minutes=25)).isoformat(), safe="")
        checked = quote((monitor_clock - timedelta(minutes=30)).isoformat(), safe="")
        expires = quote((monitor_clock + timedelta(minutes=85)).isoformat(), safe="")
        row = row.replace("2099-01-01T00%3A00%3A00Z", due).replace(
            " -->", f" last_checked_at={checked} expires_at={expires} -->",
        )
    gate = (
        "## User Todo\n\n- [ ] [P0-user] Approve the bounded delivery.\n"
        "  <!-- loopx:todo todo_id=todo_scheduler_gate status=open task_class=user_gate "
        f"blocks_agent={AGENT} decision_scope=delivery:action:fixture priority=P0-USER -->\n\n"
        if scenario == "human_gate" else ""
    )
    state.write_text(f"---\nstatus: {status}\n---\n\n# Synthetic scheduler Goal\n\n" +
        gate + "## Agent Todo\n\n" + row)
    registry = root / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": GOAL, "status": status, "repo": str(project), "state_file": state.name,
        **({"activation": build_goal_activation(
            state="stopped", updated_at="2026-01-01T00:00:00Z", reason="Fixture stop",
        )} if scenario == "stopped" else {}),
        "domain": "synthetic-scheduler",
        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
        "quota": {"compute": 0.0 if scenario == "paused" else 1.0, "window_hours": 24},
        "coordination": {"agent_model": "peer_v1", "registered_agents": [AGENT]},
    }]}))
    fields = parse_active_state_todos(state.read_text(), item_limit=None)
    initialize_canonical_authority(runtime, GOAL, build_todo_runtime_shadow_projection(
        goal_id=GOAL, todos=fields["agent_todos"]["items"] + fields.get("user_todos", {}).get("items", []),
        handoff_mode="soft_claim", leases=[],
    ), state_path=state, provider=provider)
    context = ["--host-surface", "codex_app"] if scenario == "invalid_context" else ["--codex-app"]
    guard = ["quota", "should-run", "--context-delivery", "off", *context, "--goal-id", GOAL, "--agent-id", AGENT,
             "--turn-instance-id", TURN, ]
    return {"project": project, "runtime": runtime, "registry": registry,
            "state": state, "guard": guard}


def call_scheduler_cli(fixture: dict, *args: str, expected_code: int = 0) -> dict:
    result = subprocess.run([
        sys.executable, "-m", "loopx.cli", "--registry", str(fixture["registry"]),
        "--runtime-root", str(fixture["runtime"]), "--format", "json", *args,
    ], cwd=fixture["project"], env={**os.environ, "LOOPX_USAGE_PING": "0"},
        capture_output=True, text=True, timeout=60)
    assert result.returncode == expected_code, (result.stdout, result.stderr)
    return json.loads(result.stdout)


def scheduler_authority_snapshot(fixture: dict) -> dict:
    result = read_canonical_snapshot(rpc=effect_runtime_result, runtime_root=str(fixture["runtime"]),
        goal_id=GOAL, include_leases=True, projection_readback=None, timeout=20)
    assert result["status"] == "loaded", result
    return result


def _write_host_rrule(automation: Path, minutes: int) -> None:
    automation.parent.mkdir(parents=True, exist_ok=True)
    automation.write_text(
        'version = 1\nid = "fixture"\nkind = "heartbeat"\nstatus = "ACTIVE"\n'
        f'name = "Synthetic scheduler"\nprompt = "Advance `{GOAL}` from active state. Agent: `{AGENT}`."\n'
        f'rrule = "FREQ=MINUTELY;INTERVAL={minutes}"\n'
        'target_thread_id = "synthetic-thread"\n',
    )


def _assert_no_private_arbitration(value: object) -> None:
    if isinstance(value, dict):
        assert not {"arbitration", "scheduler_arbitration", "_scheduler_arbitration"}.intersection(value)
        for item in value.values():
            _assert_no_private_arbitration(item)
    elif isinstance(value, list):
        for item in value:
            _assert_no_private_arbitration(item)


@pytest.mark.parametrize(
    "provider,scenario,mode,action,cadence,reason",
    [
        ("file", "active", "bounded_delivery", "run_now", "active_work", "interaction_agent_attempt_required"),
        ("sqlite", "active", "bounded_delivery", "run_now", "active_work", "interaction_agent_attempt_required"),
        ("file", "human_gate", "user_gate", "backoff_waiting_for_user", "human_gate", "interaction_blocking_user_gate"),
        ("sqlite", "monitor", "monitor_quiet_skip", "backoff_until_material_transition", "monitor_wait", "interaction_monitor_quiet_wait"),
        ("file", "paused", "skip", "stop_until_explicit_resume", "quota_paused", "quota_paused"),
        ("sqlite", "stopped", "skip", "stop_until_explicit_resume", "goal_stopped", "goal_stopped"),
        ("file", "invalid_context", "bounded_delivery", "repair_scheduler_execution_context", "control_plane_repair", "invalid_scheduler_execution_context"),
    ],
)
def test_quota_cli_keeps_scheduler_authority_without_premature_effects(
    tmp_path: Path, provider: str,
    scenario: str, mode: str, action: str, cadence: str, reason: str,
) -> None:
    fixture = make_scheduler_fixture(tmp_path, provider, scenario)
    try:
        before = {key: fixture[key].read_bytes() for key in ("registry", "state")}
        authority = scheduler_authority_snapshot(fixture)
        packet = call_scheduler_cli(fixture, *fixture["guard"])
        hint = packet["scheduler_hint"]
        assert "codex_app" not in hint
        assert packet["interaction_contract"]["mode"] == mode, packet
        assert (hint["schema_version"], hint["action"], hint["cadence_class"], hint["reason_code"]) == (
            "scheduler_hint_v0", action, cadence, reason,
        )
        _assert_no_private_arbitration(packet)
        assert {key: fixture[key].read_bytes() for key in before} == before
        assert scheduler_authority_snapshot(fixture) == authority
        assert load_scheduler_state(fixture["runtime"], goal_id=GOAL, agent_id=AGENT,
            state_key=APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY) is None
        events = load_rollout_events(rollout_event_log_path(fixture["runtime"], GOAL))
        assert not {"refresh_state", "quota_spend", "scheduler_ack"}.intersection(
            event["event_kind"] for event in events)
        index = fixture["runtime"] / "goals" / GOAL / "runs" / "index.jsonl"
        if scenario == "monitor":
            rows = [json.loads(line) for line in index.read_text().splitlines()]
            assert [(row["classification"], row["turn_instance_id"]) for row in rows] == [
                ("quota_monitor_poll", TURN)]
        else:
            assert not index.exists()
        if scenario == "invalid_context":
            assert hint["execution_phase"]["disposition"] == "contract_error"
            assert hint["app_automation"]["apply"] == "none"
            assert hint["consistency_error"]["source"] == "scheduler_execution_context"
        elif scenario in {"paused", "stopped"}:
            assert packet["should_run"] is False
            assert hint["app_automation"]["ack_required"] is False
            assert "recommended_rrule" not in hint["app_automation"]
        if scenario == "active":
            assert packet["heartbeat_receipt"]["settlement_identity"]["todo_id"] == TODO
            refresh = call_scheduler_cli(fixture, "refresh-state", "--goal-id", GOAL,
                "--agent-id", AGENT, "--todo-id", TODO, "--turn-instance-id", TURN,
                "--classification", "validated_intermediate_progress", "--delivery-batch-scale", "implementation",
                "--delivery-outcome", "outcome_progress", "--delivery-boundary", "in_flight_continuation",
                "--delivery-workspace-path", str(fixture["project"]), "--no-global-sync", "--suppress-external-sinks")
            assert refresh["settlement_result"]["ok"] is True
            spent = call_scheduler_cli(fixture, "quota", "spend-slot", "--goal-id", GOAL,
                "--agent-id", AGENT, "--todo-id", TODO, "--turn-instance-id", TURN,
                "--slots", "1", "--source", "heartbeat", "--execute")
            assert spent["settlement_progress"]["state"] == "settled"
            restart_effect_runtime(wait_for_exit=True)
            replay = call_scheduler_cli(fixture, *fixture["guard"])
            assert replay["interaction_contract"]["mode"] == "heartbeat_settled_skip"
            assert replay["should_run"] is False
            assert replay["scheduler_hint"]["reason_code"] == "interaction_heartbeat_settled_replay"
            assert scheduler_authority_snapshot(fixture) == authority
            assert fixture["registry"].read_bytes() == before["registry"]
    finally:
        restart_effect_runtime(wait_for_exit=True)


@pytest.mark.parametrize("provider,human_gate", [("file", False), ("sqlite", True)])
def test_deadline_clamp_generated_ack_commits_and_replays(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    human_gate: bool,
) -> None:
    from loopx.control_plane.quota.scheduler_ack import (
        record_quota_scheduler_ack_for_decision,
    )
    from loopx.control_plane.scheduler import scheduler_hint as hint_module
    from loopx.control_plane.scheduler.execution_context import (
        scheduler_execution_context_for_runtime_profile,
    )
    from tests.control_plane.scheduler_arbitration_fixture import (
        build_native_scheduler_hint,
    )

    now = datetime.now(timezone.utc).replace(microsecond=0)
    fixture = make_scheduler_fixture(
        tmp_path,
        provider,
        "human_gate" if human_gate else "monitor",
        monitor_clock=now,
    )
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic-thread")
    automation = codex_home / "automations" / "fixture" / "automation.toml"

    def host_rrule(minutes: int) -> None:
        _write_host_rrule(automation, minutes)

    try:
        host_rrule(30)
        packet = call_scheduler_cli(
            fixture, *fixture["guard"], "--include-detail", "agent-todos",
            "--include-detail", "user-todos", "--include-detail", "scheduler",
        )
        authority = scheduler_authority_snapshot(fixture)
        # Establish valid earlier ACKs through the native commit owner. Only
        # the synthetic projection clock moves; the monitor facts stay fixed.
        state = None
        with monkeypatch.context() as clock:
            for offset, minutes in [(-30, 15), (-15, 30)]:
                at = now + timedelta(minutes=offset)
                clock.setattr(hint_module, "now_utc", lambda: at)
                hint = build_native_scheduler_hint(
                    packet,
                    codex_app_scheduler_state=state,
                    codex_app_current_rrule=f"FREQ=MINUTELY;INTERVAL={minutes}",
                    scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
                        "codex_app_heartbeat"
                    ),
                )
                committed = record_quota_scheduler_ack_for_decision(
                    {"goal_id": GOAL, "scheduler_hint": hint},
                    runtime_root=fixture["runtime"],
                    goal_id=GOAL,
                    agent_id=AGENT,
                    execute=True,
                    applied_rrule=f"FREQ=MINUTELY;INTERVAL={minutes}",
                    generated_at=at.isoformat(),
                )
                assert committed["ok"] is True, committed
                state = committed["scheduler_commit"]["state"]
        assert state["progression_index"] == 1
        assert state["progression_minutes"] == [15, 30]

        guard = [*fixture["guard"], "--turn-instance-id", TURN + "-clamp"]
        clamped = call_scheduler_cli(fixture, *guard)
        app = clamped["scheduler_hint"]["app_automation"]
        assert app["example_progression_minutes"] == [15]
        assert app["stateful_backoff"]["reset_token"] != state["reset_token"]
        assert app["stateful_backoff"]["progression_index"] == 0
        host_rrule(15)
        args = app["ack_hint"]["cli_args"]
        ack = call_scheduler_cli(fixture, *args)
        assert ack["ok"] is True, ack
        assert ack["scheduler_commit"]["written"] is True
        persisted = load_scheduler_state(
            fixture["runtime"],
            goal_id=GOAL,
            agent_id=AGENT,
            state_key=APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
        )
        assert persisted["progression_index"] == 0
        assert persisted["progression_minutes"] == [15]
        assert persisted["last_applied_rrule"] == "FREQ=MINUTELY;INTERVAL=15"
        replay = call_scheduler_cli(fixture, *args)
        assert replay["ok"] is True, replay
        assert replay["scheduler_commit"]["replayed"] is True
        assert replay["scheduler_commit"]["written"] is False
        assert (
            load_scheduler_state(
                fixture["runtime"],
                goal_id=GOAL,
                agent_id=AGENT,
                state_key=APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
            )
            == persisted
        )
        assert scheduler_authority_snapshot(fixture) == authority
        events = load_rollout_events(rollout_event_log_path(fixture["runtime"], GOAL))
        assert not {"refresh_state", "quota_spend"}.intersection(
            event["event_kind"] for event in events
        )
    finally:
        restart_effect_runtime(wait_for_exit=True)


def test_replacement_gate_uses_committed_heartbeat_not_preview(tmp_path, monkeypatch):
    fixture = make_scheduler_fixture(tmp_path, "file", "human_gate")
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic-thread")
    _write_host_rrule(codex_home / "automations" / "fixture" / "automation.toml", 3)
    failed_at = (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat()
    scope = {"goal_id": GOAL, "agent_id": AGENT, "state_key": APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY}
    host = "FREQ=MINUTELY;INTERVAL=3"
    try:
        state = build_scheduler_state(
            **scope, reset_token="prior", identity_signature="prior", progression_index=0,
            progression_minutes=[30, 60], last_applied_rrule=host, updated_at=failed_at,
            host_update_failure={
                "schema_version": "scheduler_host_update_failure_v0",
                "target_rrule": "FREQ=MINUTELY;INTERVAL=30", "observed_host_rrule": host,
                "failure_kind": "timeout", "failure_count": 1, "failed_at": failed_at,
                "notification_gate_signature": "a" * 16,
            },
        )
        write_scheduler_state(fixture["runtime"], state, **scope)
        before = load_scheduler_state(fixture["runtime"], **scope)
        guard = fixture["guard"][:-2]
        first_turn = ["--turn-instance-id", TURN]
        for flags, expected in [
            (["--dry-run"], "NOTIFY"),
            (first_turn, "NOTIFY"),
            (first_turn, "NOTIFY"),
            (["--turn-instance-id", TURN + "-later"], "DONT_NOTIFY"),
        ]:
            packet = call_scheduler_cli(fixture, *guard, *flags)
            assert packet["interaction_contract"]["user_channel"]["notify"] == expected
            assert packet["scheduler_hint"]["app_automation"]["host_action"] == "none_recorded_host_failure"
            assert not packet["should_run"]
            assert not packet["interaction_contract"]["cli_channel"]["spend_allowed_now"]
        assert load_scheduler_state(fixture["runtime"], **scope) == before
    finally:
        restart_effect_runtime(wait_for_exit=True)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_truncated_open_gate_sets_preserve_complete_cooldown_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    fixture = make_scheduler_fixture(tmp_path, provider, "human_gate")
    registry_payload = json.loads(fixture["registry"].read_text())
    registry_payload["goals"][0]["coordination"]["registered_agents"] = [AGENT, "other-agent"]
    fixture["registry"].write_text(json.dumps(registry_payload))
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic-thread")
    _write_host_rrule(codex_home / "automations" / "fixture" / "automation.toml", 3)

    def _gate_projection(
        gate_ids: list[str], *, other_gate_id: str = "todo_gate_other_agent",
    ) -> dict:
        todos = [
            {
                "todo_id": gate_id,
                "schema_version": "todo_item_v0",
                "role": "user",
                "text": f"Approve bounded delivery {gate_id}.",
                "status": "open",
                "done": False,
                "archive_state": "active",
                "source_section": "User Todo",
                "index": index + 1,
                "task_class": "user_gate",
                "blocks_agent": AGENT,
                "decision_scope": f"delivery:action:{gate_id}",
                "priority": "P0-USER",
            }
            for index, gate_id in enumerate(gate_ids)
        ]
        todos.append({
            "todo_id": other_gate_id,
            "schema_version": "todo_item_v0",
            "role": "user",
            "text": "Other agent gate should remain excluded from this agent's digest.",
            "status": "open",
            "done": False,
            "archive_state": "active",
            "source_section": "User Todo",
            "index": len(gate_ids) + 1,
            "task_class": "user_gate",
            "blocks_agent": "other-agent",
            "decision_scope": "delivery:action:other",
            "priority": "P0-USER",
        })
        todos.append({
            "todo_id": TODO,
            "schema_version": "todo_item_v0",
            "role": "agent",
            "text": "Validate the bounded source artifact.",
            "status": "open",
            "done": False,
            "archive_state": "active",
            "source_section": "Agent Todo",
            "index": 1,
            "task_class": "advancement_task",
            "claimed_by": AGENT,
            "action_kind": "validate",
            "priority": "P1",
        })
        return build_todo_runtime_shadow_projection(
            goal_id=GOAL, todos=todos, handoff_mode="soft_claim", leases=[],
        )

    initial_gates = [
        "todo_gate_a", "todo_gate_b", "todo_gate_c",
        "todo_gate_d", "todo_gate_e", "todo_gate_f",
    ]
    scope = {
        "goal_id": GOAL,
        "agent_id": AGENT,
        "state_key": APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
    }
    host = "FREQ=MINUTELY;INTERVAL=3"
    failed_at = (datetime.now(timezone.utc) - timedelta(minutes=6)).isoformat()
    guard = fixture["guard"][:-2]
    try:
        advance_canonical_fixture_authority(
            fixture["runtime"], GOAL, _gate_projection(initial_gates),
            operation_id="seed-six-open-gates",
        )
        initial = call_scheduler_cli(fixture, *guard, "--dry-run")
        user_summary = initial["user_todo_summary"]
        assert user_summary["open_count"] == 6
        assert [row["todo_id"] for row in user_summary["gate_open_items"]] == [
            "todo_gate_a", "todo_gate_b",
        ]
        assert [row["todo_id"] for row in user_summary["first_open_items"]] == [
            "todo_gate_a", "todo_gate_b", "todo_gate_c",
        ]
        initial_signature = user_summary["notification_gate_signature"]
        assert isinstance(initial_signature, str) and len(initial_signature) == 16
        assert (
            initial["scheduler_hint"]["app_automation"]["stateful_backoff"][
                "notification_gate_signature"
            ]
            == initial_signature
        )

        state = build_scheduler_state(
            **scope,
            reset_token="prior",
            identity_signature="prior",
            progression_index=0,
            progression_minutes=[30, 60],
            last_applied_rrule=host,
            updated_at=failed_at,
            host_update_failure={
                "schema_version": "scheduler_host_update_failure_v0",
                "target_rrule": "FREQ=MINUTELY;INTERVAL=30",
                "observed_host_rrule": host,
                "failure_kind": "timeout",
                "failure_count": 1,
                "failed_at": failed_at,
                "notification_gate_signature": initial_signature,
            },
        )
        write_scheduler_state(fixture["runtime"], state, **scope)
        before = load_scheduler_state(fixture["runtime"], **scope)

        unchanged = call_scheduler_cli(fixture, *guard, "--turn-instance-id", TURN + "-unchanged")
        assert unchanged["interaction_contract"]["user_channel"]["notify"] == "DONT_NOTIFY"
        assert unchanged["scheduler_hint"]["app_automation"]["host_action"] == "none_recorded_host_failure"
        assert not unchanged["should_run"]

        # Reorder the same 6-gate set (and churn another agent's gate) so the
        # displayed top-2 change completely without changing this agent's set.
        advance_canonical_fixture_authority(
            fixture["runtime"], GOAL,
            _gate_projection(
                list(reversed(initial_gates)),
                other_gate_id="todo_gate_other_agent_v2",
            ),
            operation_id="reorder-six-open-gates",
        )
        reordered = call_scheduler_cli(fixture, *guard, "--turn-instance-id", TURN + "-reordered")
        assert reordered["user_todo_summary"]["open_count"] == 6
        assert [row["todo_id"] for row in reordered["user_todo_summary"]["gate_open_items"]] == [
            "todo_gate_f", "todo_gate_e",
        ]
        assert reordered["user_todo_summary"]["notification_gate_signature"] == initial_signature
        assert reordered["interaction_contract"]["user_channel"]["notify"] == "DONT_NOTIFY"
        assert reordered["scheduler_hint"]["app_automation"]["host_action"] == "none_recorded_host_failure"
        assert not reordered["should_run"]

        # Replace only the 6th gate beyond both the 3-row TS cap and 2-row payload cap.
        advance_canonical_fixture_authority(
            fixture["runtime"], GOAL,
            _gate_projection([
                "todo_gate_a", "todo_gate_b", "todo_gate_c",
                "todo_gate_d", "todo_gate_e", "todo_gate_g",
            ]),
            operation_id="replace-tail-open-gate",
        )
        replaced = call_scheduler_cli(fixture, *guard, "--turn-instance-id", TURN + "-tail-replaced")
        assert replaced["user_todo_summary"]["open_count"] == 6
        assert [row["todo_id"] for row in replaced["user_todo_summary"]["gate_open_items"]] == [
            "todo_gate_a", "todo_gate_b",
        ]
        assert [row["todo_id"] for row in replaced["user_todo_summary"]["first_open_items"]] == [
            "todo_gate_a", "todo_gate_b", "todo_gate_c",
        ]
        assert replaced["user_todo_summary"]["notification_gate_signature"] != initial_signature
        assert replaced["interaction_contract"]["user_channel"]["notify"] == "NOTIFY"
        assert replaced["scheduler_hint"]["app_automation"]["host_action"] == "none_recorded_host_failure"
        assert not replaced["should_run"]
        assert not replaced["interaction_contract"]["cli_channel"]["spend_allowed_now"]

        # The committed NOTIFY heartbeat anchors the replacement gate-set cooldown.
        later = call_scheduler_cli(fixture, *guard, "--turn-instance-id", TURN + "-tail-later")
        assert later["interaction_contract"]["user_channel"]["notify"] == "DONT_NOTIFY"
        assert later["scheduler_hint"]["app_automation"]["host_action"] == "none_recorded_host_failure"
        assert not later["should_run"]
        assert load_scheduler_state(fixture["runtime"], **scope) == before
    finally:
        restart_effect_runtime(wait_for_exit=True)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_elapsed_quiet_backoff_reads_host_and_resets_for_native_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    fixture = make_scheduler_fixture(tmp_path, provider, "monitor")
    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", "synthetic-thread")
    automation = codex_home / "automations" / "fixture" / "automation.toml"
    _write_host_rrule(automation, 30)
    try:
        packet = call_scheduler_cli(fixture, *fixture["guard"])
        authority = scheduler_authority_snapshot(fixture)
        # The existing 30-minute state belongs to the profile actually
        # projected by the CLI. Seed that identity in the disposable store.
        proposed = packet["scheduler_hint"]["app_automation"]
        backoff = proposed["stateful_backoff"]
        assert proposed["example_progression_minutes"] == [15, 30, 60]
        scope = {"goal_id": GOAL, "agent_id": AGENT,
                 "state_key": APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY}
        state = build_scheduler_state(
            **scope,
            reset_token=backoff["reset_token"],
            identity_signature=backoff["identity_signature"],
            progression_index=1,
            progression_minutes=[15, 30, 60],
            last_applied_rrule="FREQ=MINUTELY;INTERVAL=30",
            updated_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        )
        write_scheduler_state(fixture["runtime"], state, **scope)

        guard = [*fixture["guard"], "--turn-instance-id", TURN + "-elapsed"]
        elapsed = call_scheduler_cli(fixture, *guard)
        assert elapsed["interaction_contract"]["user_channel"]["notify"] == "DONT_NOTIFY"
        assert elapsed["interaction_contract"]["agent_channel"]["must_attempt"] is False
        app = elapsed["scheduler_hint"]["app_automation"]
        assert app["recommended_interval_minutes"] == 60
        assert app["stateful_backoff"]["host_observation"]["current_rrule"] == (
            "FREQ=MINUTELY;INTERVAL=30"
        )
        _write_host_rrule(automation, 60)
        ack_args = app["ack_hint"]["cli_args"]
        ack = call_scheduler_cli(fixture, *ack_args)
        assert ack["ok"] is True, ack
        assert ack["scheduler_commit"]["state"]["progression_index"] == 2
        restart_effect_runtime(wait_for_exit=True)
        replay = call_scheduler_cli(fixture, *ack_args)
        assert replay["scheduler_commit"]["replayed"] is True
        assert replay["scheduler_commit"]["written"] is False
        held = call_scheduler_cli(
            fixture, *fixture["guard"], "--turn-instance-id", TURN + "-early",
        )
        assert held["scheduler_hint"]["app_automation"]["apply"] == "none_already_applied"
        assert scheduler_authority_snapshot(fixture) == authority
        events = load_rollout_events(rollout_event_log_path(fixture["runtime"], GOAL))
        assert not {"refresh_state", "quota_spend"}.intersection(
            event["event_kind"] for event in events
        )

        added = call_scheduler_cli(
            fixture, "todo", "add", "--goal-id", GOAL, "--role", "agent",
            "--claimed-by", AGENT, "--text", "Validate the newly available source.",
            "--task-class", "advancement_task", "--action-kind", "validate",
            "--operation-id", "source-became-actionable",
        )
        fresh = call_scheduler_cli(
            fixture, *fixture["guard"], "--turn-instance-id", TURN + "-work",
        )
        assert fresh["selected_todo"]["todo_id"] == added["todo_id"]
        assert fresh["scheduler_hint"]["action"] == "run_now"
        assert fresh["scheduler_hint"]["app_automation"]["recommended_interval_minutes"] == 3
    finally:
        restart_effect_runtime(wait_for_exit=True)
