"""Real CLI policy readback and App scheduling projections; no live automation mutation."""

import json
from pathlib import Path

from examples.control_plane.quota_plan_fixtures import (
    SCOPED_AGENT_ID,
    write_cli_fixture,
)
from loopx.cli_commands.automation_cadence import _render_automation_cadence
from loopx.control_plane.testing.canary_harness import run_json_cli_result
from tests.control_plane.scheduler_arbitration_fixture import build_native_scheduler_hint as build_scheduler_hint
from loopx.control_plane.scheduler.execution_context import (
    scheduler_execution_context_for_runtime_profile,
)
from loopx.host_loop_activation import build_host_loop_activation_packet


def _payload(floor: int | None = None):
    result = {
        "goal_id": "fixture",
        "agent_identity": {"agent_id": "agent"},
        "should_run": True,
        "effective_action": "normal_run",
        "execution_obligation": {"must_attempt_work": True},
    }
    if floor is not None:
        result["automation_cadence"] = {
            "min_interval_minutes": floor,
            "configuration_revision": 2,
            "enforcement": "scheduler_recommendation",
            "sources": [],
        }
    return result


def test_codex_app_daily_floor_survives_reset_and_retains_honest_guarantee():
    for action in ("normal_run", "monitor_quiet_skip", "user_gate_blocked"):
        source = _payload(1440)
        source["effective_action"] = action
        hint = build_scheduler_hint(
            source,
            scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
                "codex_app_heartbeat"
            ),
            include_detail=True,
            codex_app_current_rrule="FREQ=MINUTELY;INTERVAL=3",
        )
        app = hint["app_automation"]
        assert app["recommended_interval_minutes"] >= 1440
        assert app["recommended_rrule"] == "FREQ=MINUTELY;INTERVAL=1440"
        assert app["stateful_backoff"]["apply_needed"] is True
        assert hint["reset_policy"]["app_automation_initial_interval_minutes"] >= 1440
        assert app["guarantee"]["pre_model_atomic_admission"] == "not_qualified"
        assert app["guarantee"]["model_wakeup_tokens_prevented"] is False
        assert "fallback_hint" not in app
    off = build_scheduler_hint(
        _payload(),
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            "codex_app_heartbeat"
        ),
        include_detail=True,
    )["app_automation"]
    assert "execution_interval_policy" not in off
    assert "guarantee" not in off
    matched = build_scheduler_hint(
        _payload(1440),
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            "codex_app_heartbeat"
        ),
        codex_app_current_rrule="FREQ=MINUTELY;INTERVAL=1440",
    )["app_automation"]
    assert matched["stateful_backoff"]["apply_needed"] is False


def test_policy_configured_by_real_cli_reaches_quota_app_hint(tmp_path: Path):
    registry, runtime, project = write_cli_fixture(
        tmp_path / "fixture", scoped_agents=True
    )
    kwargs = dict(registry_path=registry, runtime_root=runtime, cwd=project)
    common = [
        "automation-cadence",
        "--goal-id",
        "needs-operator",
        "--agent-id",
        SCOPED_AGENT_ID,
    ]
    code, original = run_json_cli_result(*common, **kwargs)
    assert code == 0 and original["configuration_revision"] == 0
    assert original["eligibility"]["state"] == "unconfigured"
    code, configured = run_json_cli_result(
        *common,
        "--min-interval-minutes",
        "1440",
        "--expected-revision",
        "0",
        "--owner-reference",
        "fixture-owner-instruction",
        "--execute",
        **kwargs,
    )
    assert code == 0 and configured["written"] is True
    assert configured["eligibility"]["state"] == "eligible"
    assert configured["sources"][0]["revision"] == 1
    code, reread = run_json_cli_result(*common, **kwargs)
    assert code == 0 and reread["min_interval_minutes"] == 1440
    code, rejected = run_json_cli_result(
        *common,
        "--min-interval-minutes",
        "3",
        "--expected-revision",
        "1",
        "--owner-reference",
        "fixture",
        "--execute",
        **kwargs,
    )
    assert code != 0
    code, guard = run_json_cli_result(
        "quota",
        "should-run",
        "--goal-id",
        "needs-operator",
        "--agent-id",
        SCOPED_AGENT_ID,
        "--codex-app",
        "--turn-instance-id",
        "cadence-fixture",
        **kwargs,
    )
    assert code == 0, guard
    if guard.get("schema_version") == "context_capture_navigation_v1":
        code, page = run_json_cli_result(
            "quota", "context-read", "--reference-file", guard["reference_file"],
            "--select", "/scheduler_hint", "--page-bytes", "64000",
            "--max-page-output-bytes", "64000", **kwargs,
        )
        assert code == 0 and page["eof"] is True, page
        selected = json.loads(page["content"])["selections"]
        assert len(selected) == 1 and selected[0]["pointer"] == "/scheduler_hint"
        scheduler = selected[0]["value"]
    else:
        scheduler = guard["scheduler_hint"]
    assert scheduler["app_automation"]["recommended_interval_minutes"] >= 1440


def test_human_policy_readback_renders_owner_timestamp_without_countdown():
    rendered = _render_automation_cadence(
        {
            "min_interval_minutes": 60,
            "configuration_revision": 4,
            "sources": [{"revision": 3}, {"revision": 4}],
            "eligibility": {
                "state": "waiting",
                "reason": "minimum_interval_wait",
                "eligible_now": False,
                "next_eligible_at_ms": 1_000,
            },
            "enforcement": "managed_turn_atomic_admission_and_schedule_recommendation",
        }
    )

    assert "Source revisions: 3, 4" in rendered
    assert (
        "Minimum-interval condition: waiting (minimum_interval_wait)" in rendered
    )
    assert "Interval threshold time: 1970-01-01T00:00:01.000Z" in rendered
    assert "remaining" not in rendered


def test_activation_reads_owner_policy_before_selecting_schedule():
    packet = build_host_loop_activation_packet(
        agent_type="codex-app",
        goal_id="fixture",
        agent_id="agent",
        registered_agents=["agent"],
    )
    assert "automation-cadence" in packet["commands"]["automation_cadence_json"]
    assert any("--check-codex-heartbeat" in step for step in packet["activation_steps"])
    assert any("configured minimum" in step for step in packet["activation_steps"])
    assert any("verify its actual RRULE" in step for step in packet["activation_steps"])


def test_codex_heartbeat_check_tracks_host_lifecycle(tmp_path, monkeypatch):
    import sqlite3

    from loopx.control_plane.heartbeat.automation_upgrade import bootstrap_prompt

    registry, runtime, project = write_cli_fixture(tmp_path / "fixture", scoped_agents=True)
    goal_id = "needs-operator"
    data = json.loads(registry.read_text())
    goal = next(g for g in data["goals"] if g["id"] == goal_id)
    goal.setdefault("coordination", {})["thread_agent_bindings"] = [
        {"host_surface": "codex-app", "thread_id": "fixture-thread", "agent_id": SCOPED_AGENT_ID}
    ]
    registry.write_text(json.dumps(data))
    home = tmp_path / "codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("CODEX_THREAD_ID", "fixture-thread")
    common = ["automation-cadence", "--goal-id", goal_id, "--agent-id", SCOPED_AGENT_ID]
    kwargs = dict(registry_path=registry, runtime_root=runtime, cwd=project)

    def check():
        code, result = run_json_cli_result(*common, "--check-codex-heartbeat", **kwargs)
        assert code == 0, result
        return result["codex_heartbeat"]

    assert "codex_heartbeat" not in run_json_cli_result(*common, **kwargs)[1]
    assert check()["action"] == "hold"  # Missing store is not evidence of absence.
    (home / "sqlite").mkdir(parents=True)
    directory = home / "automations" / "fixture"
    directory.mkdir(parents=True)
    manifest = directory / "automation.toml"
    db = sqlite3.connect(home / "sqlite/codex.db")
    db.execute("CREATE TABLE automations(id, kind, prompt, status, target_thread_id, rrule)")
    assert check() == {"action": "create", "ready": False, "interval_minutes": 3}
    code, _ = run_json_cli_result(*common, "--min-interval-minutes", "60",
        "--expected-revision", "0", "--owner-reference", "fixture", "--execute", **kwargs)
    assert code == 0 and check()["interval_minutes"] == 60
    prompt = bootstrap_prompt(registry=registry, goal_id=goal_id, agent_id=SCOPED_AGENT_ID,
                              runtime_root=str(runtime))
    row = dict(id="fixture", kind="heartbeat", prompt=prompt, status="ACTIVE",
               target_thread_id="fixture-thread", rrule="FREQ=MINUTELY;INTERVAL=120")

    def install(**changes):
        item = {**row, **changes}
        manifest.write_text("".join(f"{k} = {json.dumps(v)}\n" for k, v in item.items()))
        db.execute("DELETE FROM automations")
        db.execute("INSERT INTO automations VALUES (?,?,?,?,?,?)", tuple(item.values()))
        db.commit()

    install()
    before = manifest.read_bytes()
    assert check() == {"action": "preserve", "ready": True, "automation_id": "fixture",
                       "rrule": row["rrule"]}
    assert manifest.read_bytes() == before
    install(rrule="FREQ=MINUTELY;INTERVAL=3")
    assert check()["reason"] == "minimum_interval_unconfirmed"
    install(status="PAUSED")
    assert check()["action"] == "hold"
    install()
    db.execute("UPDATE automations SET status='PAUSED'")
    db.commit()
    assert check()["action"] == "hold"
    install(prompt="private task")
    assert check()["action"] == "hold" and "private task" not in str(check())
    install(prompt=prompt.replace(goal_id, "another-goal"))
    assert check()["action"] == "hold"
    install()
    db.execute("DELETE FROM automations")
    db.commit()
    assert check()["action"] == "hold"
    manifest.unlink()
    assert check()["action"] == "create"  # Same bound thread after prior cleanup.
    goal["activation"] = {"state": "stopped"}
    registry.write_text(json.dumps(data))
    assert check()["action"] == "hold"
    del goal["activation"]
    registry.write_text(json.dumps(data))
    monkeypatch.setenv("CODEX_THREAD_ID", "unbound-thread")
    assert check()["action"] == "hold"
    db.close()
