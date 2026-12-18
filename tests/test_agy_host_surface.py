"""End-to-end host contract for the Antigravity CLI (agy) surface.

Installing discoverable files is not the same as being a usable LoopX host. The
generated `/loopx` facade tells the agent to run `start-goal ... --host-surface
<exact-current-host>`, so these tests execute that path for real: if agy is
missing from the CLI choices, the selection gate or the activation dispatch,
the facade dead-ends at argparse and the surface is decorative.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shlex

import pytest
from host_surface_cli_probes import (
    connected_project,
    onboarding_setup_command_installs,
    run_cli,
    selection_gate_offers_surface,
    start_goal_accepts_surface,
)

from loopx.agent_onboarding import _start_instruction, _surface_install_command
from loopx.host_loop_activation import (
    _heartbeat_commands,
    build_agent_type_catalog,
    build_host_loop_activation_packet,
    normalize_agent_type,
    scheduler_command_binding_for_agent_type,
)
from loopx.slash_command_install import install_slash_commands
from loopx.workflow_skill_install import workflow_skill_install
from loopx.doctor import collect_doctor
from loopx.control_plane.scheduler.execution_context import (
    ExecutionMode,
    HostSurface,
    SchedulerOwner,
    SchedulerRuntimeProfile,
    resolve_scheduler_execution_context,
    scheduler_execution_context_for_runtime_profile,
)
from loopx.hosts.agy import (
    AGY_GOAL_CANCELLED_TOKEN,
    AGY_GOAL_COMMAND,
    AGY_GOAL_COMMAND_DESCRIPTION,
    AGY_GOAL_COMPLETE_TOKEN,
    AGY_NATIVE_WAKE_FACTS,
    AGY_NATIVE_WAKE_TOOLS,
    ANTIGRAVITY_APP_AGENT_TYPE,
    agy_home,
)

HOST_SURFACE = "agy"


@pytest.mark.parametrize(
    "entry", [
        ("bootstrap-command-pack", "--host-surface", "antigravity-app"),
        ("agent-onboard", "--agent-type", "antigravity-app"),
    ],
)
def test_antigravity_generated_commands_read_the_project_registry_from_another_directory(
    tmp_path: Path, entry: tuple[str, ...],
) -> None:
    project = connected_project(tmp_path / "project with spaces")
    registry = project / ".loopx" / "registry.json"
    runtime = tmp_path / "isolated-runtime"
    state = project / "ACTIVE_GOAL_STATE.md"
    state.write_text("# Goal\n\nUse the registered project state.\n", encoding="utf-8")
    data = json.loads(registry.read_text())
    data["common_runtime_root"] = str(runtime)
    data["goals"][0].update(
        state_file=state.name,
        coordination={"registered_agents": ["probe-agent"], "agent_model": "peer_v1"},
    )
    registry.write_text(json.dumps(data), encoding="utf-8")
    foreign = tmp_path / "other"
    foreign.mkdir()
    # The host may be in another project which happens to use the same Goal id.
    other = connected_project(foreign)
    foreign_registry = other / ".loopx" / "registry.json"
    foreign_registry.write_text(json.dumps({
        "goals": [{**data["goals"][0], "repo": str(other)}],
    }), encoding="utf-8")
    env = {**os.environ, "LOOPX_RUNTIME_ROOT": str(runtime), "LOOPX_USAGE_PING": "0"}
    env.pop("LOOPX_REGISTRY", None)
    result = run_cli(
        *entry, "--project", str(project), "--goal-id", "surface-goal",
        "--agent-id", "probe-agent", cwd=other, env=env,
    )
    assert result.returncode == 0, result.stderr
    activation = json.loads(result.stdout)["host_loop_activation"]
    assert activation["activation_allowed"]
    mutation = activation["host_mutation"]
    sidecar = mutation["sidecar_template"]
    prompt = sidecar["sidecar_json"]["args"][-1]
    bootstrap, = [line for line in prompt.splitlines() if " heartbeat-prompt " in line]
    for command in (bootstrap, activation["activation_input_command"]):
        argv = shlex.split(command)
        result = run_cli(*argv[1:], cwd=other, env=env)
        assert result.returncode == 0, result.stdout + result.stderr
        payload = json.loads(result.stdout)
        assert payload["ok"]
        guard = next(line for line in payload["task_body"].splitlines() if " quota should-run " in line)
        guard_argv = shlex.split(guard)
        assert Path(guard_argv[guard_argv.index("--registry") + 1]) == registry
    hook = shlex.split(mutation["hooks_template"]["loopx"]["Stop"][0]["command"])
    assert hook[hook.index("--registry") + 1] == str(registry)


def test_start_goal_accepts_the_agy_host_surface(tmp_path: Path) -> None:
    payload = start_goal_accepts_surface(HOST_SURFACE, tmp_path)
    activation = payload["command_pack"]["host_loop_activation"]
    assert activation["host_surface"] == "agy_agent_loop"


def test_host_selection_gate_offers_agy_and_its_rerun_command_works(
    tmp_path: Path,
) -> None:
    selection_gate_offers_surface(HOST_SURFACE, tmp_path)


def test_agent_onboarding_setup_command_installs_the_agy_surface(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("LOOPX_SKILLS_DIR", raising=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path / "home"),
    }
    if "PYTHONPATH" in os.environ:  # keep hermetic when run from a worktree
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]

    # agy reads skills from its fixed ~/.gemini/antigravity-cli/skills root,
    # flat layout (loopx.md), not a per-skill directory.
    onboarding_setup_command_installs(
        HOST_SURFACE,
        outside,
        env,
        expected_skill=(
            tmp_path / "home" / ".gemini" / "antigravity-cli" / "skills" / "loopx.md"
        ),
    )


def test_agy_home_is_the_documented_fixed_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The official CLI documents no home override, so LoopX exposes none:
    # only HOME itself (tests stay hermetic) and the internal injection
    # parameter move the root.
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert agy_home() == tmp_path / "home" / ".gemini" / "antigravity-cli"
    assert agy_home(str(tmp_path / "explicit")) == tmp_path / "explicit"


def test_installer_preserves_user_owned_agy_skill(tmp_path: Path) -> None:
    """The skills root is shared with the user's own skills; an unmarked file
    must never be overwritten, and a rerun over a managed file is a no-op."""
    skills_dir = tmp_path / "agy-home" / "skills"
    skill_path = skills_dir / "loopx.md"
    skill_path.parent.mkdir(parents=True)
    skill_path.write_text("user-owned skill body\n", encoding="utf-8")

    payload = install_slash_commands(
        execute=True,
        surfaces=["agy"],
        agy_home=str(tmp_path / "agy-home"),
    )
    statuses = {
        (item["surface"], item["command"]): item["status"] for item in payload["installed"]
    }
    assert statuses[("agy", "/loopx")] == "skipped_user_file"
    assert skill_path.read_text(encoding="utf-8") == "user-owned skill body\n"

    skill_path.write_text(
        "<!-- loopx-managed-slash-command:v1 command=/loopx surface=claude-skills -->\nold\n",
        encoding="utf-8",
    )
    payload = install_slash_commands(
        execute=True,
        surfaces=["agy"],
        agy_home=str(tmp_path / "agy-home"),
    )
    statuses = {
        (item["surface"], item["command"]): item["status"] for item in payload["installed"]
    }
    assert statuses[("agy", "/loopx")] == "updated"
    assert "user-owned skill body" not in skill_path.read_text(encoding="utf-8")

    retire = install_slash_commands(
        execute=True,
        uninstall=True,
        surfaces=["agy"],
        agy_home=str(tmp_path / "agy-home"),
    )
    assert not skill_path.exists()
    assert retire["ok"] is True


def test_agent_type_catalog_and_scheduler_binding() -> None:
    """A host with no scheduler binding falls through to the generic default and
    the loop it actually runs stops being visible to the control plane."""
    catalog = build_agent_type_catalog()
    entry = next(
        item
        for item in catalog["canonical_agent_types"]
        if item["agent_type"] == HOST_SURFACE
    )
    assert entry["display_name"] == "Antigravity CLI"
    assert entry["host_loop"]
    assert "gated" not in entry["host_loop"].lower()
    assert "advisory" in entry["host_loop"].lower()
    # The bare product name is what a user types.
    assert HOST_SURFACE in entry["accepted_inputs"]
    assert normalize_agent_type("agy") == HOST_SURFACE
    assert normalize_agent_type("antigravity") == HOST_SURFACE
    assert normalize_agent_type("antigravity-cli") == HOST_SURFACE
    assert scheduler_command_binding_for_agent_type(HOST_SURFACE) == {
        "runtime_profile": "generic_cli"
    }


def test_activation_binds_native_goal_and_wake_with_advisory_quota_entry() -> None:
    """Antigravity CLI owns both a native goal primitive (the `/goal` command
    with host-side forced continuation until `<!-- GOAL_COMPLETE -->`,
    live-verified in the TUI and headless `-p`) and a native in-session
    scheduler (the `schedule` tool plus background-task/subagent wakes).
    The packet has to state exactly that capability envelope: bind the
    objective via `/goal`, arm self-wakes with `schedule`, state advisory
    quota pacing without claiming host continuation interception, and admit
    the loop dies with the session — an overstated capability here is what
    makes an agent claim autonomous setup it cannot deliver."""
    packet = build_host_loop_activation_packet(
        agent_type=HOST_SURFACE,
        goal_id="surface-goal",
        agent_id="probe-agent",
        registered_agents=["probe-agent"],
    )
    assert (
        packet["activation_method"] == "bind_native_goal_with_advisory_quota_entry"
    )
    assert packet["host_mutation"]["cli_can_mutate_directly"] is False
    # Both native primitives are real and must be named, not denied.
    assert (
        packet["host_mutation"]["host_loop_primitive"] == "agy-/goal-and-schedule-tool"
    )
    assert (
        packet["host_mutation"]["loop_driver"]
        == "agy_native_goal_loop_with_schedule_wakes"
    )
    # The quota claim must be honest: advisory guidance, no host hook.
    assert (
        packet["host_mutation"]["quota_gate_enforcement"] == "advisory_only"
    )
    assert packet["host_mutation"]["native_goal_command"] == "/goal"
    assert packet["host_mutation"]["goal_complete_token"] == AGY_GOAL_COMPLETE_TOKEN
    assert packet["host_mutation"]["goal_cancelled_token"] == AGY_GOAL_CANCELLED_TOKEN
    assert "schedule" in packet["host_mutation"]["native_wake_tools"]
    assert "manage_task" in packet["host_mutation"]["native_wake_tools"]
    # The loop dies with the CLI session; the gate text must say so instead of
    # promising unattended heartbeat support.
    gate = packet["host_mutation"]["missing_host_tool_gate"]
    assert "only" in gate
    assert "alive" in gate
    assert "daemon" in gate
    assert "advisory" in gate
    steps = " ".join(packet["activation_steps"])
    assert "`/goal <task_body>`" in steps
    assert AGY_GOAL_COMPLETE_TOKEN in steps
    assert "`schedule` tool" in steps
    assert "MaxIterations" in steps
    assert "quota should-run" in steps
    assert "no host scheduler to fall back on" not in steps
    assert packet["setup_command"] == _surface_install_command(HOST_SURFACE, "loopx", ".")
    assert "quota should-run" in _start_instruction(HOST_SURFACE)
    assert "/goal" in _start_instruction(HOST_SURFACE)
    assert (
        packet["entry_command_hint"]
        == "the LoopX skill installed in ~/.gemini/antigravity-cli/skills"
    )
    # Ensure rendered heartbeat commands and scope contain no machine-gate semantics
    assert "gated" not in packet["activation_input_command"].lower()
    assert "advisory" in packet["activation_input_command"].lower()
    hb = _heartbeat_commands(
        goal_id="surface-goal",
        agent_type=HOST_SURFACE,
        cli_bin="loopx",
        agent_id="probe-agent",
    )
    assert "gated" not in hb["heartbeat_prompt"].lower()
    assert "gated" not in hb["heartbeat_prompt_json"].lower()
    assert "advisory" in hb["heartbeat_prompt"].lower()
    assert "advisory" in hb["heartbeat_prompt_json"].lower()


def test_native_goal_and_wake_facts_match_the_live_probes() -> None:
    """The host-facts constants are the single source the activation packet,
    README and PR narrative cite; they must stay pinned to what the live
    agy 1.1.18 probes actually demonstrated."""
    assert AGY_GOAL_COMMAND == "/goal"
    assert "completely finished" in AGY_GOAL_COMMAND_DESCRIPTION
    assert AGY_GOAL_COMPLETE_TOKEN == "<!-- GOAL_COMPLETE -->"
    assert AGY_GOAL_CANCELLED_TOKEN == "<!-- GOAL_CANCELLED -->"
    facts = " ".join(AGY_NATIVE_WAKE_FACTS)
    assert "DurationSeconds" in facts
    assert "Prompt" in facts
    assert "MaxIterations" in facts
    assert "hooks.json" in facts
    assert set(AGY_NATIVE_WAKE_TOOLS) >= {
        "schedule",
        "manage_task",
        "invoke_subagent",
        "send_message",
        "manage_inbox",
    }


def test_antigravity_app_first_class_host_surface_and_schedule_sidecar_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Antigravity 2.0 (antigravity-app) is a first-class host surface alongside agy."""
    start_dir = tmp_path / "start"
    start_dir.mkdir()
    payload = start_goal_accepts_surface(ANTIGRAVITY_APP_AGENT_TYPE, start_dir)
    assert (
        payload["command_pack"]["host_loop_activation"]["host_surface"]
        == "antigravity_app_loop"
    )
    activation = build_host_loop_activation_packet(
        agent_type=ANTIGRAVITY_APP_AGENT_TYPE,
        goal_id="surface-goal",
        agent_id="probe-agent",
        registered_agents=["probe-agent"],
    )
    assert activation["host_surface"] == "antigravity_app_loop"
    assert (
        activation["activation_method"]
        == "bind_antigravity_schedule_loop_and_sidecar"
    )
    mutation = activation["host_mutation"]
    assert mutation["host_loop_primitive"] == "antigravity-schedule-tool-and-sidecar"
    assert mutation["in_session_schedule_call"]["tool"] == "schedule"
    assert "DurationSeconds" in mutation["in_session_schedule_call"]["arguments"]
    assert "waiting_external" in mutation["in_session_schedule_call"]["when_to_use"]
    assert (
        mutation["sidecar_template"]["schema_version"]
        == "loopx_antigravity_sidecar_template_v0"
    )
    assert (
        mutation["sidecar_template"]["sidecar_config_path"]
        == "~/.gemini/config/sidecars/loopx-antigravity-heartbeat/sidecar.json"
    )
    sidecar_json = mutation["sidecar_template"]["sidecar_json"]
    assert sidecar_json["builtin"] == "schedule"
    assert sidecar_json["restart_policy"] == "always"
    assert sidecar_json["args"][1:5] == [
        "agentapi",
        "new-conversation",
        "--model=pro",
        "--",
    ]
    assert (
        "antigravity_app"
        in mutation["sidecar_template"]["sidecar"]["loopx-heartbeat"]["gate_command"]
    )
    assert mutation["hooks_template"]["loopx"]["Stop"][0]["type"] == "command"
    assert mutation["sidecar_template"]["sidecar_json"]["args"][0] == "CRON_TZ=UTC */3 * * * *"

    gate_dir = tmp_path / "gate"
    gate_dir.mkdir()
    selection_gate_offers_surface(ANTIGRAVITY_APP_AGENT_TYPE, gate_dir)

    assert normalize_agent_type("antigravity-app") == ANTIGRAVITY_APP_AGENT_TYPE
    assert normalize_agent_type("agy-app") == ANTIGRAVITY_APP_AGENT_TYPE
    assert normalize_agent_type("antigravity 2.0") == ANTIGRAVITY_APP_AGENT_TYPE
    assert scheduler_command_binding_for_agent_type(ANTIGRAVITY_APP_AGENT_TYPE) == {
        "runtime_profile": "antigravity_app"
    }

    from loopx.hosts.agy import cron_for_interval_minutes
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_context import validate_quota_command_context_request
    from loopx.control_plane.scheduler.state import (
        APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
    )
    from tests.control_plane.scheduler_arbitration_fixture import (
        build_native_scheduler_hint,
    )

    # Verify antigravity_app runtime profile maps to HOST_AUTOMATION + HOSTED_AUTOMATION
    # with first-class app_automation stateful backoff (matching Codex App & Trae App),
    # while emitting --antigravity_app (never -A / --codex-app).
    from loopx.control_plane.scheduler.execution_context import (
        APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES,
        VISIBLE_GOAL_SETTLEMENT_RUNTIME_PROFILES,
    )

    assert (
        SchedulerRuntimeProfile.ANTIGRAVITY_APP
        in APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES
    )
    assert (
        SchedulerRuntimeProfile.ANTIGRAVITY_APP
        not in VISIBLE_GOAL_SETTLEMENT_RUNTIME_PROFILES
    )
    runtime_ctx = scheduler_execution_context_for_runtime_profile(
        SchedulerRuntimeProfile.ANTIGRAVITY_APP
    )
    assert runtime_ctx.ok
    assert runtime_ctx.context is not None
    assert runtime_ctx.context.host_surface is HostSurface.ANTIGRAVITY_APP
    assert runtime_ctx.context.scheduler_owner is SchedulerOwner.HOST_AUTOMATION
    assert runtime_ctx.context.execution_mode is ExecutionMode.HOSTED_AUTOMATION
    assert runtime_ctx.context.app_automation_applicable is True
    assert "codex_app_applicability" not in runtime_ctx.projection()
    assert (
        runtime_ctx.projection()["app_automation_applicability"] == "applicable"
    )

    # Invalid owner/mode combinations on antigravity_app are rejected cleanly
    invalid_ctx = resolve_scheduler_execution_context(
        {
            "host_surface": HostSurface.ANTIGRAVITY_APP.value,
            "scheduler_owner": SchedulerOwner.AGENT_CLI_LOOP.value,
            "execution_mode": ExecutionMode.INTERACTIVE.value,
        }
    )
    assert not invalid_ctx.ok
    assert (
        invalid_ctx.projection()["app_automation_applicability"]
        == "blocked_invalid_context"
    )

    # Verify build_scheduler_hint projects scheduler_hint.app_automation with
    # --antigravity_app and --surface antigravity_app (and no -A / codex_app)
    hint = build_native_scheduler_hint(
        {
            "goal_id": "surface-goal",
            "agent_identity": {"agent_id": "probe-agent"},
            "should_run": True,
            "effective_action": "normal_run",
            "recommended_action": "Advance the public fixture.",
            "heartbeat_recommendation": {
                "recommended_mode": "normal_run",
                "spend_policy": "spend only after validated writeback",
            },
            "execution_obligation": {
                "must_attempt_work": True,
                "spend_policy": "spend only after validated writeback",
            },
            "automation_liveness": {
                "automation_action": "execute_bounded_work",
                "spend_policy": "spend only after validated writeback",
            },
            "interaction_contract": {
                "schema_version": "loopx_interaction_contract_v0",
                "mode": "normal_run",
                "user_channel": {"action_required": False, "notify": "DONT_NOTIFY"},
                "agent_channel": {
                    "must_attempt": True,
                    "delivery_allowed": True,
                    "quiet_noop_allowed": False,
                },
                "cli_channel": {"next_cli_actions": [], "spend_allowed_now": False},
            },
        },
        include_detail=True,
        scheduler_execution_context=runtime_ctx,
    )
    assert "codex_app" not in hint
    app_hint = hint["app_automation"]
    assert app_hint["host_surface"] == "antigravity_app"
    assert (
        app_hint["stateful_backoff"]["state_key"]
        == APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY
    )
    assert app_hint["recommended_interval_minutes"] == 3
    ack_cli_args = app_hint["ack_hint"]["cli_args"]
    assert "--antigravity_app" in ack_cli_args
    assert "-A" not in ack_cli_args
    assert "--codex-app" not in ack_cli_args
    assert "--surface" in ack_cli_args
    assert "antigravity_app" in ack_cli_args

    assert (
        cron_for_interval_minutes(app_hint["recommended_interval_minutes"])
        == "*/3 * * * *"
    )

    # Verify quota scheduler follow-up parser defaults to antigravity_app + app_automation state key
    followup_args = build_parser().parse_args(
        [
            "quota",
            "scheduler-fail-current",
            "--goal-id",
            "surface-goal",
            "--agent-id",
            "probe-agent",
            "--antigravity_app",
            "--failed-rrule",
            "FREQ=MINUTELY;INTERVAL=3",
            "--execute",
        ]
    )
    validate_quota_command_context_request(followup_args)
    assert followup_args.surface == "antigravity_app"
    assert followup_args.state_key == APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY

    # Verify hooks_template includes --goal-id and --agent-id when bound, and sidecar uses
    # scheduler_hint.app_automation.recommended_interval_minutes.
    hook_command = mutation["hooks_template"]["loopx"]["Stop"][0]["command"]
    assert "--goal-id surface-goal" in hook_command
    assert "--agent-id probe-agent" in hook_command
    assert (
        mutation["sidecar_template"]["sidecar"]["loopx-heartbeat"][
            "suspend_on_waiting_external"
        ]["interval_minutes_field"]
        == "scheduler_hint.app_automation.recommended_interval_minutes"
    )
    assert (
        mutation["sidecar_template"]["sidecar"]["loopx-heartbeat"][
            "stateful_backoff"
        ]["state_key"]
        == APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY
    )


def test_antigravity_dual_skills_mcp_hooks_workflow_skills_and_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ~/.gemini/config/skills/<name>/SKILL.md dual compatibility,
    --agy-home override, optional mcp_config.json + hooks.json registration,
    workflow-skills --install, and doctor checks."""
    import loopx.slash_command_install as sci

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("AGY_HOME", raising=False)
    monkeypatch.delenv("ANTIGRAVITY_HOME", raising=False)
    monkeypatch.setattr(
        sci,
        "_loopx_mcp_command",
        lambda: ("/usr/bin/python3", "/opt/loopx/mcp_server.py"),
    )

    # 1. Default `agy` surface installs BOTH legacy flat ~/.gemini/antigravity-cli/skills/<name>.md
    #    AND Antigravity 2.0 ~/.gemini/config/skills/<name>/SKILL.md
    dual_payload = install_slash_commands(
        execute=True,
        surfaces=["agy"],
    )
    assert dual_payload["ok"] is True
    assert (
        tmp_path / "home" / ".gemini" / "antigravity-cli" / "skills" / "loopx.md"
    ).is_file()
    assert (
        tmp_path / "home" / ".gemini" / "config" / "skills" / "loopx" / "SKILL.md"
    ).is_file()

    # 2. Explicit --agy-home with --with-agy-mcp and --with-agy-hooks
    custom_agy_home = tmp_path / "custom-agy-config"
    app_payload = install_slash_commands(
        execute=True,
        surfaces=["antigravity-app"],
        agy_home=str(custom_agy_home),
        with_agy_mcp=True,
        with_agy_hooks=True,
    )
    assert app_payload["ok"] is True
    assert (custom_agy_home / "skills" / "loopx" / "SKILL.md").is_file()
    assert (custom_agy_home / "mcp_config.json").is_file()
    assert (custom_agy_home / "hooks.json").is_file()

    # Uninstall retires managed MCP, hooks, and skill files cleanly
    uninstall_payload = install_slash_commands(
        execute=True,
        uninstall=True,
        surfaces=["antigravity-app"],
        agy_home=str(custom_agy_home),
        with_agy_mcp=True,
        with_agy_hooks=True,
    )
    assert uninstall_payload["ok"] is True
    assert not (custom_agy_home / "skills" / "loopx" / "SKILL.md").exists()

    # 3. workflow-skills --install --host-surface antigravity-app --agy-home
    wf_payload = workflow_skill_install(
        execute=True,
        host_surface="antigravity-app",
        agy_home=str(custom_agy_home),
    )
    assert wf_payload["ok"] is True
    assert (custom_agy_home / "skills" / "loopx-project" / "SKILL.md").is_file()
    assert (custom_agy_home / "skills" / "loopx" / "SKILL.md").is_file()

    # 4. doctor --agent-type antigravity-app checks the Antigravity config home
    monkeypatch.setenv("AGY_HOME", str(custom_agy_home))
    doc = collect_doctor(agent_type="antigravity-app")
    assert "antigravity" in doc
    assert doc["antigravity"]["config_home"] == str(custom_agy_home)
    assert doc["antigravity"]["workflow_skills_readback"]["ready"] is True
    agy_check = next(
        c for c in doc["checks"] if c["id"] == "antigravity_host_surface_ready"
    )
    assert agy_check["ok"] is True


def test_antigravity_app_real_cli_ack_and_stateful_backoff_identity(
    tmp_path: Path,
) -> None:
    """Verify Antigravity App (`--antigravity_app`) runs real CLI `quota should-run`,
    `quota scheduler-ack-current`, and `quota scheduler-fail-current` with independent
    `antigravity_app` state persistence and zero `-A` / `--codex-app` leakage."""
    from examples.control_plane.quota_plan_fixtures import (
        SCOPED_AGENT_ID,
        write_cli_fixture,
    )
    from loopx.control_plane.scheduler.state import (
        APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
        load_scheduler_state,
    )
    from loopx.control_plane.testing.canary_harness import (
        run_json_cli,
        run_json_cli_result,
    )

    goal_id = "needs-operator"
    registry_path, runtime_root, project = write_cli_fixture(
        tmp_path / "fixture",
        scoped_agents=True,
    )
    _returncode, first = run_json_cli_result(
        "quota",
        "should-run",
        "--goal-id",
        goal_id,
        "--agent-id",
        SCOPED_AGENT_ID,
        "--antigravity_app",
        "--turn-instance-id",
        "2026-11-02T04:00:00Z",
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project,
    )
    assert "codex_app" not in first["scheduler_hint"]
    app = first["scheduler_hint"]["app_automation"]
    assert app["host_surface"] == "antigravity_app"
    assert (
        app["stateful_backoff"]["state_key"]
        == APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY
    )
    assert "--antigravity_app" in app["ack_hint"]["cli_args"]
    assert "-A" not in app["ack_hint"]["cli_args"]

    ack = run_json_cli(
        *app["ack_hint"]["cli_args"],
        registry_path=registry_path,
        runtime_root=runtime_root,
        cwd=project,
    )
    assert ack["scheduler_state_mutated"] is True
    assert ack["surface"] == "antigravity_app"
    assert ack["state_key"] == APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY
    persisted = load_scheduler_state(
        runtime_root,
        goal_id=goal_id,
        agent_id=SCOPED_AGENT_ID,
        surface="antigravity_app",
        state_key=APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
    )
    assert persisted is not None
    assert (
        load_scheduler_state(
            runtime_root,
            goal_id=goal_id,
            agent_id=SCOPED_AGENT_ID,
            surface="codex_app",
            state_key=APP_AUTOMATION_STATEFUL_BACKOFF_STATE_KEY,
        )
        is None
    )


def test_antigravity_ambient_conversation_id_facade_and_bound_hooks_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Antigravity fixed sessions resolve ANTIGRAVITY_CONVERSATION_ID, bind hooks.json
    atomically, and receive in-place schedule(DurationSeconds>=180) + .worktrees/ guidance."""
    project = connected_project(tmp_path / "proj", goal_id="resident-goal")
    registry_path = project / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"
    state_path = project / ".loopx" / "goals" / "resident-goal" / "ACTIVE_GOAL_STATE.md"
    state_path.parent.mkdir(parents=True)
    state_path.write_text("# Goal\n\n## Agent Todo\n", encoding="utf-8")
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["common_runtime_root"] = str(runtime_root)
    registry["goals"][0].update(
        state_file=".loopx/goals/resident-goal/ACTIVE_GOAL_STATE.md",
        coordination={"registered_agents": ["antigravity"], "agent_model": "peer_v1"},
    )
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    from loopx.global_registry import sync_project_registry_to_global
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )

    initialize_canonical_source_fixture(
        runtime_root,
        "resident-goal",
        state_path=state_path,
    )
    sync_project_registry_to_global(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id="resident-goal",
        dry_run=False,
    )

    custom_agy_home = tmp_path / "agy-cfg"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGY_HOME", str(custom_agy_home))
    monkeypatch.delenv("ANTIGRAVITY_CONVERSATION_ID", raising=False)

    # Preview and execute bind-agent-thread --with-agy-hooks
    conv_id = "conv-fixed-1234"
    preview = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", conv_id,
        "--host-surface", "agy",
        "--agent-id", "antigravity",
        "--with-agy-hooks",
        "--agy-home", str(custom_agy_home),
        cwd=project,
    )
    assert preview.returncode == 0, preview.stderr
    preview_payload = json.loads(preview.stdout)
    assert preview_payload["antigravity_hooks"]["status"] == "would_write"
    assert not (custom_agy_home / "hooks.json").exists()

    bound_res = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", conv_id,
        "--host-surface", "agy",
        "--agent-id", "antigravity",
        "--with-agy-hooks",
        "--agy-home", str(custom_agy_home),
        "--execute",
        cwd=project,
    )
    assert bound_res.returncode == 0, bound_res.stderr
    bound_payload = json.loads(bound_res.stdout)
    assert bound_payload["ok"] is True
    assert bound_payload["antigravity_hooks"]["status"] == "written"
    hooks_data = json.loads((custom_agy_home / "hooks.json").read_text(encoding="utf-8"))
    assert hooks_data["loopx"]["enabled"] is True
    stop_cmd = hooks_data["loopx"]["Stop"][0]["command"]
    assert f"--conversation-id {conv_id}" in stop_cmd
    assert "--goal-id resident-goal" in stop_cmd
    assert "--agent-id antigravity" in stop_cmd

    # Non-Antigravity host surfaces reject --with-agy-hooks cleanly
    bad_surface = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", "codex-t",
        "--host-surface", "codex-app",
        "--agent-id", "antigravity",
        "--with-agy-hooks",
        cwd=project,
    )
    assert bad_surface.returncode == 1
    assert "--with-agy-hooks requires" in json.loads(bad_surface.stdout)["error"]

    # Ambient ANTIGRAVITY_CONVERSATION_ID resolves the agy binding when invoking antigravity-app
    env = {**os.environ, "ANTIGRAVITY_CONVERSATION_ID": conv_id, "LOOPX_RUNTIME_ROOT": str(runtime_root)}
    for surface in ("agy", "antigravity-app"):
        start_res = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "start-goal", "--guided",
            "--project", str(project),
            "--goal-id", "resident-goal",
            "--host-surface", surface,
            "--goal-text", "继续原地巡检",
            cwd=project,
            env=env,
        )
        assert start_res.returncode == 0, start_res.stderr
        start_payload = json.loads(start_res.stdout)
        assert start_payload["thread_id"] == conv_id
        assert start_payload["agent_id"] == "antigravity"
        assert start_payload["thread_agent_binding"]["status"] == "bound"

    # slash-commands --install --surface antigravity-app --with-agy-hooks supports bound flags & /loopx guidance
    sc_dir = tmp_path / "sc-agy"
    sc_res = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "slash-commands", "--install",
        "--surface", "antigravity-app",
        "--agy-home", str(sc_dir),
        "--with-agy-hooks",
        "--goal-id", "resident-goal",
        "--agent-id", "antigravity",
        "--conversation-id", conv_id,
        cwd=project,
    )
    assert sc_res.returncode == 0, sc_res.stderr
    sc_hooks = json.loads((sc_dir / "hooks.json").read_text(encoding="utf-8"))
    assert sc_hooks["loopx"]["enabled"] is True
    assert f"--conversation-id {conv_id}" in sc_hooks["loopx"]["Stop"][0]["command"]
    loopx_skill = (sc_dir / "skills" / "loopx" / "SKILL.md").read_text(encoding="utf-8")
    for phrase in (
        "antigravity-app",
        "Conversation ID",
        "ANTIGRAVITY_CONVERSATION_ID",
        "--with-agy-hooks",
        ".worktrees/",
        "DurationSeconds",
        "3 -> 6 -> 10",
    ):
        assert phrase in loopx_skill, phrase

    activation = build_host_loop_activation_packet(
        agent_type=ANTIGRAVITY_APP_AGENT_TYPE,
        goal_id="resident-goal",
        agent_id="antigravity",
        registered_agents=["antigravity"],
    )
    patrol_contract = activation["host_mutation"]["fixed_session_patrol_contract"]
    assert patrol_contract["min_duration_seconds"] == 180
    assert patrol_contract["backoff_progression_minutes"] == [3, 6, 10]
    assert patrol_contract["detached_sidecar_required"] is False

    # CLI unbind-agent-thread reads back with exact_surface=True even when a sibling surface shares (thread_id, agent_id)
    bind_app = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", conv_id,
        "--host-surface", "antigravity-app",
        "--agent-id", "antigravity",
        "--execute",
        cwd=project,
    )
    assert bind_app.returncode == 0, bind_app.stderr
    assert json.loads(bind_app.stdout)["ok"] is True

    unbind_app = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "unbind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", conv_id,
        "--host-surface", "antigravity-app",
        "--agent-id", "antigravity",
        "--execute",
        cwd=project,
    )
    assert unbind_app.returncode == 0, unbind_app.stderr
    unbind_payload = json.loads(unbind_app.stdout)
    assert unbind_payload["ok"] is True
    assert unbind_payload["registration_readback"] == {"verified": True}

    # Sibling agy binding remains intact after unbinding antigravity-app
    resolve_agy = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "resolve-agent-thread",
        "--thread-id", conv_id,
        "--host-surface", "agy",
        cwd=project,
    )
    assert resolve_agy.returncode == 0, resolve_agy.stderr
    assert json.loads(resolve_agy.stdout)["status"] == "bound"

    # slash-commands --with-agy-hooks run from an empty directory without --registry omits nonexistent CWD .loopx/registry.json
    empty_cwd = tmp_path / "empty-cwd"
    empty_cwd.mkdir()
    sc_no_reg_dir = tmp_path / "sc-agy-no-reg"
    env_no_reg = {k: v for k, v in os.environ.items() if k != "LOOPX_REGISTRY"}
    sc_no_reg = run_cli(
        "--runtime-root", str(runtime_root),
        "slash-commands", "--install",
        "--surface", "antigravity-app",
        "--agy-home", str(sc_no_reg_dir),
        "--with-agy-hooks",
        "--goal-id", "resident-goal",
        "--agent-id", "antigravity",
        "--conversation-id", conv_id,
        cwd=empty_cwd,
        env=env_no_reg,
    )
    assert sc_no_reg.returncode == 0, sc_no_reg.stderr
    no_reg_hooks = json.loads((sc_no_reg_dir / "hooks.json").read_text(encoding="utf-8"))
    no_reg_stop = no_reg_hooks["loopx"]["Stop"][0]["command"]
    assert f"--conversation-id {conv_id}" in no_reg_stop
    assert "--registry" not in no_reg_stop
    assert str(empty_cwd) not in no_reg_stop

    # Antigravity installed skill facades match doctor readback when scoped to antigravity-app
    from loopx.slash_command_install import inspect_skill_facades

    agy_facades = inspect_skill_facades(
        sc_no_reg_dir / "skills",
        host_surface="antigravity-app",
    )
    assert agy_facades["loopx"]["readback_status"] == "ready"
    monkeypatch.setenv("AGY_HOME", str(sc_no_reg_dir))
    assert collect_doctor(agent_type="antigravity-app")["antigravity"]["command_facades_ready"] is True

    # Multi-session --with-agy-hooks --with-agy-watchdog preview/bind/unbind preserves sibling sessions
    multi_agy_home = tmp_path / "multi-agy-cfg"
    multi_agents_dir = tmp_path / "LaunchAgents"
    multi_state_dir = tmp_path / "watchdog-state"
    fake_cli = tmp_path / "fake-venv" / ("Scripts" if os.name == "nt" else "bin") / ("loopx.exe" if os.name == "nt" else "loopx")
    fake_cli.parent.mkdir(parents=True, exist_ok=True)
    fake_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_cli.chmod(0o755)
    for agent_name in ("worker-alpha", "worker-beta"):
        reg_agent = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "register-agent",
            "--goal-id", "resident-goal",
            "--agent-id", agent_name,
            "--execute",
            cwd=project,
        )
        assert reg_agent.returncode == 0, reg_agent.stderr

    # Preview writes neither hooks.json nor plist
    wd_preview = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", "conv-sibling-a",
        "--host-surface", "agy",
        "--agent-id", "worker-alpha",
        "--with-agy-hooks",
        "--with-agy-watchdog",
        "--agy-home", str(multi_agy_home),
        "--launch-agents-dir", str(multi_agents_dir),
        "--watchdog-state-dir", str(multi_state_dir),
        "--cli-bin", str(fake_cli),
        "--no-load",
        cwd=project,
    )
    assert wd_preview.returncode == 0, wd_preview.stderr
    wd_preview_payload = json.loads(wd_preview.stdout)
    assert wd_preview_payload["antigravity_hooks"]["status"] == "would_write"
    assert wd_preview_payload["antigravity_watchdog"]["dry_run"] is True
    assert not (multi_agy_home / "hooks.json").exists()
    assert not multi_agents_dir.exists()

    # Bind two sessions with hooks + launchd watchdogs (--no-load keeps CI OS-neutral)
    plist_paths: dict[str, Path] = {}
    for thread_name, agent_name in (("conv-sibling-a", "worker-alpha"), ("conv-sibling-b", "worker-beta")):
        wd_bind = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "bind-agent-thread",
            "--goal-id", "resident-goal",
            "--thread-id", thread_name,
            "--host-surface", "agy",
            "--agent-id", agent_name,
            "--with-agy-hooks",
            "--with-agy-watchdog",
            "--agy-home", str(multi_agy_home),
            "--launch-agents-dir", str(multi_agents_dir),
            "--watchdog-state-dir", str(multi_state_dir),
            "--watchdog-interval-seconds", "180",
            "--cli-bin", str(fake_cli),
            "--no-load",
            "--execute",
            cwd=project,
        )
        assert wd_bind.returncode == 0, wd_bind.stderr
        wd_payload = json.loads(wd_bind.stdout)
        assert wd_payload["ok"] is True
        assert wd_payload["antigravity_hooks"]["status"] == "written"
        assert wd_payload["antigravity_watchdog"]["written"] is True
        plist_paths[thread_name] = Path(str(wd_payload["antigravity_watchdog"]["plist_path"]))
        assert plist_paths[thread_name].is_file()

    coexisting_hooks = json.loads((multi_agy_home / "hooks.json").read_text(encoding="utf-8"))
    assert len(coexisting_hooks["loopx"]["Stop"]) == 2
    assert "--conversation-id conv-sibling-a" in coexisting_hooks["loopx"]["Stop"][0]["command"]
    assert "--conversation-id conv-sibling-b" in coexisting_hooks["loopx"]["Stop"][1]["command"]

    # Non-Antigravity host surfaces reject --with-agy-watchdog cleanly
    bad_wd_surface = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", "codex-wd-t",
        "--host-surface", "codex-app",
        "--agent-id", "worker-alpha",
        "--with-agy-watchdog",
        cwd=project,
    )
    assert bad_wd_surface.returncode == 1
    assert "--with-agy-watchdog requires" in json.loads(bad_wd_surface.stdout)["error"]

    # Unbind conv-sibling-a with --with-agy-hooks --with-agy-watchdog -> removes only A's hook & plist
    wd_unbind = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "unbind-agent-thread",
        "--goal-id", "resident-goal",
        "--thread-id", "conv-sibling-a",
        "--host-surface", "agy",
        "--agent-id", "worker-alpha",
        "--with-agy-hooks",
        "--with-agy-watchdog",
        "--agy-home", str(multi_agy_home),
        "--launch-agents-dir", str(multi_agents_dir),
        "--cli-bin", str(fake_cli),
        "--no-load",
        "--execute",
        cwd=project,
    )
    assert wd_unbind.returncode == 0, wd_unbind.stderr
    wd_unbind_payload = json.loads(wd_unbind.stdout)
    assert wd_unbind_payload["ok"] is True
    assert wd_unbind_payload["antigravity_hooks"]["status"] == "retired"
    assert wd_unbind_payload["antigravity_watchdog"]["uninstalled"] is True
    assert not plist_paths["conv-sibling-a"].exists()
    assert plist_paths["conv-sibling-b"].is_file()
    remaining_hooks = json.loads((multi_agy_home / "hooks.json").read_text(encoding="utf-8"))
    assert len(remaining_hooks["loopx"]["Stop"]) == 1
    assert "--conversation-id conv-sibling-b" in remaining_hooks["loopx"]["Stop"][0]["command"]


def test_antigravity_macos_watchdog_autowired_across_slash_skill_start_goal_heartbeat_and_doctor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Regression & state-transition test for /loopx missing com.loopx.agy-watchdog LaunchAgent:
    1. /loopx SKILL.md explicitly instructs --with-agy-hooks --with-agy-watchdog --execute on macOS.
    2. start-goal --guided emits --with-agy-hooks --with-agy-watchdog on Darwin both when unbound
       AND when already bound without a com.loopx.agy-watchdog.* plist, then clears to None once installed.
    3. heartbeat-prompt --thin --runtime-profile antigravity_app injects a self-heal repair command
       only while the bound Darwin session lacks its plist (0-char No-Harm Gate once installed).
    4. collect_doctor(agent_type="antigravity-app") flags Stop-hooked sessions missing their plist.
    """
    import sys
    from loopx.hosts.agy.thread_activity import (
        ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV,
        antigravity_resident_bind_flags,
        antigravity_thread_missing_launchd_watchdog,
    )

    home = tmp_path / "home"
    agy_cfg = tmp_path / "agy-cfg"
    launch_dir = home / "Library" / "LaunchAgents"
    watchdog_state = tmp_path / "wd-state"
    project = tmp_path / "proj"
    runtime_root = tmp_path / "rt"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGY_HOME", str(agy_cfg))
    monkeypatch.setenv(ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV, str(launch_dir))

    # Cross-platform pure flag invariant: Darwin gets both flags, non-Darwin gets --with-agy-hooks only
    for surface in ("agy", "antigravity-app"):
        assert antigravity_resident_bind_flags(surface, platform="darwin") == " --with-agy-hooks --with-agy-watchdog"
        assert antigravity_resident_bind_flags(surface, platform="linux") == " --with-agy-hooks"
    assert antigravity_resident_bind_flags("codex-app", platform="darwin") == ""

    registry_path = project / ".loopx" / "registry.json"
    boot = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bootstrap",
        "--project", str(project),
        "--goal-id", "wd-autowire-goal",
        "--objective", "Verify Antigravity LaunchAgent autowiring",
        cwd=project,
    )
    assert boot.returncode == 0, boot.stderr
    reg = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "register-agent",
        "--goal-id", "wd-autowire-goal",
        "--agent-id", "antigravity-architect",
        "--execute",
        cwd=project,
    )
    assert reg.returncode == 0, reg.stderr

    # 1. Installed /loopx SKILL.md carries --with-agy-watchdog + rerun self-heal guidance
    sc_install = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "slash-commands", "--install",
        "--surface", "antigravity-app",
        "--agy-home", str(agy_cfg),
        cwd=project,
    )
    assert sc_install.returncode == 0, sc_install.stderr
    skill_md = (agy_cfg / "skills" / "loopx" / "SKILL.md").read_text(encoding="utf-8")
    assert "--with-agy-hooks --with-agy-watchdog --execute" in skill_md
    assert "com.loopx.agy-watchdog" in skill_md

    conv_id = "818ac7c0-0c86-4c4c-8828-e176b2622667"
    # The Doctor simulation below runs in this process. CLI children use their native platform.
    native_darwin = sys.platform == "darwin"
    fake_bin = tmp_path / "fake-launchctl-bin"
    fake_bin.mkdir(parents=True, exist_ok=True)
    mode_file = tmp_path / "launchctl_mode.txt"
    mode_file.write_text("unloaded\n", encoding="utf-8")
    fake_launchctl = fake_bin / "launchctl"
    fake_launchctl.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "from pathlib import Path",
                "import sys",
                f"mode = Path({str(mode_file)!r}).read_text(encoding='utf-8').strip()",
                "cmd = sys.argv[1] if len(sys.argv) > 1 else ''",
                "if cmd == 'bootout':",
                "    sys.exit(0)",
                "if cmd == 'bootstrap':",
                "    if mode == 'bootstrap_fail':",
                "        sys.stderr.write('Bootstrap failed: 5: Input/output error\\n')",
                "        sys.exit(5)",
                "    sys.exit(0)",
                "if cmd == 'print':",
                "    if mode == 'loaded':",
                "        sys.stdout.write('gui/501/service = { state = running }\\n')",
                "        sys.exit(0)",
                "    if mode == 'unknown':",
                "        sys.stderr.write('launchd ipc temporarily unavailable\\n')",
                "        sys.exit(2)",
                "    sys.stderr.write('Could not find service in domain\\n')",
                "    sys.exit(113)",
                "sys.exit(0)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    fake_launchctl.chmod(0o755)
    patched_path = f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"
    monkeypatch.setenv("PATH", patched_path)
    env = {
        **os.environ,
        "PATH": patched_path,
        "HOME": str(home),
        "AGY_HOME": str(agy_cfg),
        ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV: str(launch_dir),
        "ANTIGRAVITY_CONVERSATION_ID": conv_id,
    }

    # 2a. The guided command and required readback must agree on watchdog support.
    unbound_start = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "start-goal", "--guided",
        "--project", str(project),
        "--goal-id", "wd-autowire-goal",
        "--agent-id", "antigravity-architect",
        "--host-surface", "agy",
        "--goal-text", "boot resident architect",
        "--include-command-pack-detail",
        cwd=project,
        env=env,
    )
    assert unbound_start.returncode == 0, unbound_start.stderr
    unbound_payload = json.loads(unbound_start.stdout)
    bind_cmd_1 = unbound_payload["command_pack"]["commands"]["goal_start_bind_thread"]
    assert bind_cmd_1 is not None
    bind_step_1 = next(
        s for s in unbound_payload["guided_transaction"]["ordered_steps"] if s["id"] == "bind_thread_identity"
    )
    required = bind_step_1["result_contract"]["required_result"]
    if native_darwin:
        assert "--with-agy-hooks --with-agy-watchdog --execute" in bind_cmd_1
        assert required["antigravity_watchdog"] == {"ok": True}
    else:
        assert "--with-agy-hooks --execute" in bind_cmd_1
        assert "--with-agy-watchdog" not in bind_cmd_1
        assert "antigravity_watchdog" not in required

    # 2b. Counterexample state = bound with --with-agy-hooks ONLY (missing LaunchAgent plist)
    fake_cli = (
        tmp_path
        / "fake-venv"
        / ("Scripts" if os.name == "nt" else "bin")
        / ("loopx.exe" if os.name == "nt" else "loopx")
    )
    fake_cli.parent.mkdir(parents=True, exist_ok=True)
    fake_cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_cli.chmod(0o755)

    hooks_only_bind = run_cli(
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "wd-autowire-goal",
        "--thread-id", conv_id,
        "--host-surface", "agy",
        "--agent-id", "antigravity-architect",
        "--with-agy-hooks",
        "--agy-home", str(agy_cfg),
        "--cli-bin", str(fake_cli),
        "--execute",
        cwd=project,
        env=env,
    )
    assert hooks_only_bind.returncode == 0, hooks_only_bind.stderr
    assert antigravity_thread_missing_launchd_watchdog(
        goal_id="wd-autowire-goal",
        agent_id="antigravity-architect",
        thread_id=conv_id,
        host_surface="agy",
        launch_agents_dir=launch_dir,
        platform="darwin",
    ) is True
    assert antigravity_thread_missing_launchd_watchdog(
        goal_id="wd-autowire-goal",
        agent_id="antigravity-architect",
        thread_id=conv_id,
        host_surface="agy",
        launch_agents_dir=launch_dir,
        platform="linux",
    ) is False

    # Doctor flags the Stop-hooked session missing its LaunchAgent plist
    monkeypatch.setattr(sys, "platform", "darwin")
    doc_missing = collect_doctor(agent_type="antigravity-app")
    assert len(doc_missing["antigravity"]["missing_launchd_watchdogs"]) == 1
    assert doc_missing["antigravity"]["missing_launchd_watchdogs"][0]["agent_id"] == "antigravity-architect"
    assert any(
        "--with-agy-hooks --with-agy-watchdog --execute" in cmd
        for cmd in doc_missing["antigravity"]["repair_commands"]
    )

    if native_darwin:
        # Subprocess CLI runs on real Darwin: start-goal re-emits bind_thread_identity and heartbeat-prompt injects self-heal
        recheck_start = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "start-goal", "--guided",
            "--project", str(project),
            "--goal-id", "wd-autowire-goal",
            "--host-surface", "agy",
            "--goal-text", "resume resident architect",
            "--include-command-pack-detail",
            cwd=project,
            env=env,
        )
        assert recheck_start.returncode == 0, recheck_start.stderr
        recheck_payload = json.loads(recheck_start.stdout)
        assert recheck_payload["thread_agent_binding"]["status"] == "bound"
        assert "--with-agy-hooks --with-agy-watchdog --execute" in (
            recheck_payload["command_pack"]["commands"]["goal_start_bind_thread"] or ""
        )

        hb_missing = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "heartbeat-prompt", "--thin",
            "--runtime-profile", "antigravity_app",
            "--goal-id", "wd-autowire-goal",
            "--agent-id", "antigravity-architect",
            cwd=project,
            env=env,
        )
        assert hb_missing.returncode == 0, hb_missing.stderr
        hb_missing_payload = json.loads(hb_missing.stdout)
        assert hb_missing_payload["interface_budget"]["within_budget"] is True
        assert "Missing macOS LaunchAgent watchdog" in hb_missing_payload["task_body"]
        assert "--with-agy-hooks --with-agy-watchdog --execute" in hb_missing_payload["task_body"]

    # 2c. [P2] Regression: real installer writes plist on disk, then `launchctl bootstrap` FAILS (`written=True, loaded=False`).
    # While `launchctl print` confirms the service is still unloaded (113), ALL THREE recovery surfaces must remain active!
    mode_file.write_text("bootstrap_fail\n", encoding="utf-8")
    watchdog_args = (
        "--registry", str(registry_path),
        "--runtime-root", str(runtime_root),
        "bind-agent-thread",
        "--goal-id", "wd-autowire-goal",
        "--thread-id", conv_id,
        "--host-surface", "agy",
        "--agent-id", "antigravity-architect",
        "--with-agy-hooks",
        "--with-agy-watchdog",
        "--agy-home", str(agy_cfg),
        "--launch-agents-dir", str(launch_dir),
        "--watchdog-state-dir", str(watchdog_state),
        "--cli-bin", str(fake_cli),
        "--execute",
    )
    failed_bind = run_cli(*watchdog_args, cwd=project, env=env)
    assert failed_bind.returncode == 1
    watchdog = json.loads(failed_bind.stdout)["antigravity_watchdog"]
    assert watchdog["loaded"] is False
    if native_darwin:
        assert watchdog["error_kind"] == "launchctl_bootstrap_failed"
    else:
        assert watchdog["error_kind"] == "launchd_unsupported_platform"
        assert watchdog["written"] is False
        assert not Path(watchdog["plist_path"]).exists()
        # Stage the same unloaded plist for the simulated Darwin Doctor without calling launchctl.
        staged = run_cli(*watchdog_args, "--no-load", cwd=project, env=env)
        assert staged.returncode == 0, staged.stderr or staged.stdout
        watchdog = json.loads(staged.stdout)["antigravity_watchdog"]
        assert watchdog["loaded"] is False
    assert watchdog["written"] is True
    assert Path(watchdog["plist_path"]).is_file()

    assert antigravity_thread_missing_launchd_watchdog(
        goal_id="wd-autowire-goal",
        agent_id="antigravity-architect",
        thread_id=conv_id,
        host_surface="agy",
        launch_agents_dir=launch_dir,
        env=env,
        platform="darwin",
    ) is True

    doc_unloaded = collect_doctor(agent_type="antigravity-app")
    assert doc_unloaded["antigravity"]["written_watchdog_count"] == 1
    assert doc_unloaded["antigravity"]["loaded_watchdog_count"] == 0
    assert doc_unloaded["antigravity"]["unloaded_watchdog_count"] == 1
    assert doc_unloaded["antigravity"]["installed_watchdog_count"] == 0
    assert len(doc_unloaded["antigravity"]["missing_launchd_watchdogs"]) == 1
    assert doc_unloaded["antigravity"]["missing_launchd_watchdogs"][0]["written"] is True
    assert doc_unloaded["antigravity"]["missing_launchd_watchdogs"][0]["loaded"] is False
    assert doc_unloaded["antigravity"]["missing_launchd_watchdogs"][0]["load_state"] == "unloaded"
    assert any(
        "--with-agy-hooks --with-agy-watchdog --execute" in cmd
        for cmd in doc_unloaded["antigravity"]["repair_commands"]
    )

    if native_darwin:
        unloaded_start = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "start-goal", "--guided",
            "--project", str(project),
            "--goal-id", "wd-autowire-goal",
            "--host-surface", "agy",
            "--goal-text", "recover unloaded watchdog",
            "--include-command-pack-detail",
            cwd=project,
            env=env,
        )
        assert unloaded_start.returncode == 0, unloaded_start.stderr
        assert "--with-agy-hooks --with-agy-watchdog --execute" in (
            json.loads(unloaded_start.stdout)["command_pack"]["commands"]["goal_start_bind_thread"] or ""
        )

        hb_unloaded = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "heartbeat-prompt", "--thin",
            "--runtime-profile", "antigravity_app",
            "--goal-id", "wd-autowire-goal",
            "--agent-id", "antigravity-architect",
            cwd=project,
            env=env,
        )
        assert hb_unloaded.returncode == 0, hb_unloaded.stderr
        hb_unloaded_payload = json.loads(hb_unloaded.stdout)
        assert hb_unloaded_payload["interface_budget"]["within_budget"] is True
        assert "Unloaded macOS LaunchAgent watchdog" in hb_unloaded_payload["task_body"]
        assert "--with-agy-hooks --with-agy-watchdog --execute" in hb_unloaded_payload["task_body"]

        hb_unloaded_compact = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "heartbeat-prompt", "--compact",
            "--runtime-profile", "antigravity_app",
            "--goal-id", "wd-autowire-goal",
            "--agent-id", "antigravity-architect",
            cwd=project,
            env=env,
        )
        assert hb_unloaded_compact.returncode == 0, hb_unloaded_compact.stderr
        hb_unloaded_compact_payload = json.loads(hb_unloaded_compact.stdout)
        assert hb_unloaded_compact_payload["antigravity_watchdog"]["missing"][0]["written"] is True
        assert hb_unloaded_compact_payload["antigravity_watchdog"]["missing"][0]["load_state"] == "unloaded"

    # 2d. When `launchctl` readback is temporarily unavailable/inconclusive (`readback_unknown`),
    # diagnostics report `readback_unknown` without falsely claiming `loaded`!
    mode_file.write_text("unknown\n", encoding="utf-8")
    doc_unknown = collect_doctor(agent_type="antigravity-app")
    assert doc_unknown["antigravity"]["written_watchdog_count"] == 1
    assert doc_unknown["antigravity"]["loaded_watchdog_count"] == 0
    assert doc_unknown["antigravity"]["unknown_watchdog_count"] == 1
    assert doc_unknown["antigravity"]["watchdog_readback_status"] == "readback_unknown"
    assert doc_unknown["antigravity"]["missing_launchd_watchdogs"] == []
    assert len(doc_unknown["antigravity"]["unknown_launchd_watchdogs"]) == 1
    assert doc_unknown["antigravity"]["unknown_launchd_watchdogs"][0]["load_state"] == "readback_unknown"
    assert doc_unknown["antigravity"]["unknown_launchd_watchdogs"][0]["loaded"] is None

    # 2e. Once `launchctl bootstrap` succeeds AND `launchctl print` confirms `loaded`, all 3 surfaces converge to quiet steady state!
    mode_file.write_text("loaded\n", encoding="utf-8")
    if native_darwin:
        full_bind = run_cli(*watchdog_args, cwd=project, env=env)
        assert full_bind.returncode == 0, full_bind.stderr
        assert json.loads(full_bind.stdout)["antigravity_watchdog"]["loaded"] is True

    doc_clean = collect_doctor(agent_type="antigravity-app")
    assert doc_clean["antigravity"]["written_watchdog_count"] == 1
    assert doc_clean["antigravity"]["loaded_watchdog_count"] == 1
    assert doc_clean["antigravity"]["unloaded_watchdog_count"] == 0
    assert doc_clean["antigravity"]["unknown_watchdog_count"] == 0
    assert doc_clean["antigravity"]["installed_watchdog_count"] == 1
    assert doc_clean["antigravity"]["watchdog_readback_status"] == "verified"
    assert doc_clean["antigravity"]["missing_launchd_watchdogs"] == []
    assert doc_clean["antigravity"]["unknown_launchd_watchdogs"] == []

    if native_darwin:
        clean_start = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "start-goal", "--guided",
            "--project", str(project),
            "--goal-id", "wd-autowire-goal",
            "--host-surface", "agy",
            "--goal-text", "steady-state resident architect",
            "--include-command-pack-detail",
            cwd=project,
            env=env,
        )
        assert clean_start.returncode == 0, clean_start.stderr
        assert json.loads(clean_start.stdout)["command_pack"]["commands"]["goal_start_bind_thread"] is None

        hb_clean = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "heartbeat-prompt", "--thin",
            "--runtime-profile", "antigravity_app",
            "--goal-id", "wd-autowire-goal",
            "--agent-id", "antigravity-architect",
            cwd=project,
            env=env,
        )
        assert hb_clean.returncode == 0, hb_clean.stderr
        hb_clean_payload = json.loads(hb_clean.stdout)
        assert "LaunchAgent watchdog" not in hb_clean_payload["task_body"]
        assert "antigravity_watchdog" not in hb_clean_payload

    # 2f. [P2] Scoped watchdog probing & shared deadline regression:
    # Three unrelated Goals' plists whose `launchctl print` hangs (3s > 2s timeout) must NEVER be probed
    # or block a healthy bound Goal's `start-goal` / `heartbeat-prompt`; and multi-binding probes on one
    # Goal share a single `total_timeout_seconds` budget, preserving `readback_unknown` on exhaustion.
    import plistlib
    import time
    from loopx.hosts.agy.launchd_watchdog import build_antigravity_launchd_plist
    from loopx.hosts.agy.thread_activity import inspect_goal_antigravity_watchdog_health

    slow_labels: set[str] = set()
    for idx in (1, 2, 3):
        other_goal = f"other-slow-goal-{idx}"
        other_conv = f"00000000-0000-4000-8000-00000000000{idx}"
        other_plist = build_antigravity_launchd_plist(
            goal_id=other_goal,
            agent_id="other-agent",
            conversation_id=other_conv,
            cli_bin=str(fake_cli),
            registry=str(registry_path),
            runtime_root=str(runtime_root),
            state_dir=str(watchdog_state),
        )
        other_label = str(other_plist["Label"])
        slow_labels.add(other_label)
        (launch_dir / f"{other_label}.plist").write_bytes(plistlib.dumps(other_plist))

    multi_bindings: list[dict[str, str]] = []
    for idx in (1, 2, 3, 4):
        hang_conv = f"11111111-1111-4111-8111-11111111111{idx}"
        hang_plist = build_antigravity_launchd_plist(
            goal_id="shared-budget-goal",
            agent_id="antigravity-architect",
            conversation_id=hang_conv,
            cli_bin=str(fake_cli),
            registry=str(registry_path),
            runtime_root=str(runtime_root),
            state_dir=str(watchdog_state),
        )
        hang_label = str(hang_plist["Label"])
        slow_labels.add(hang_label)
        (launch_dir / f"{hang_label}.plist").write_bytes(plistlib.dumps(hang_plist))
        multi_bindings.append(
            {
                "agent_id": "antigravity-architect",
                "thread_id": hang_conv,
                "host_surface": "agy",
            }
        )

    slow_labels_file = tmp_path / "slow_labels.txt"
    slow_labels_file.write_text("\n".join(sorted(slow_labels)) + "\n", encoding="utf-8")
    probe_log = tmp_path / "launchctl_probes.log"
    fake_launchctl.write_text(
        "\n".join(
            [
                f"#!{sys.executable}",
                "from pathlib import Path",
                "import sys, time",
                "cmd = sys.argv[1] if len(sys.argv) > 1 else ''",
                "target = sys.argv[2] if len(sys.argv) > 2 else ''",
                "label = target.rsplit('/', 1)[-1]",
                f"slow = set(Path({str(slow_labels_file)!r}).read_text(encoding='utf-8').splitlines())",
                "if cmd == 'print':",
                f"    with Path({str(probe_log)!r}).open('a', encoding='utf-8') as fh:",
                "        fh.write(label + '\\n')",
                "    if label in slow:",
                "        time.sleep(3.0)",
                "    sys.stdout.write('gui/501/service = { state = running }\\n')",
                "    sys.exit(0)",
                "sys.exit(0)",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    fake_launchctl.chmod(0o755)

    probe_log.write_text("", encoding="utf-8")
    t0 = time.monotonic()
    assert antigravity_thread_missing_launchd_watchdog(
        goal_id="wd-autowire-goal",
        agent_id="antigravity-architect",
        thread_id=conv_id,
        host_surface="agy",
        launch_agents_dir=launch_dir,
        env=env,
        platform="darwin",
    ) is False
    direct_elapsed = time.monotonic() - t0
    direct_probes = [ln for ln in probe_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(direct_probes) == 1
    assert direct_probes[0] not in slow_labels
    assert direct_elapsed < 1.0

    if native_darwin:
        probe_log.write_text("", encoding="utf-8")
        t_hb = time.monotonic()
        hb_scoped = run_cli(
            "--registry", str(registry_path),
            "--runtime-root", str(runtime_root),
            "heartbeat-prompt", "--thin",
            "--runtime-profile", "antigravity_app",
            "--goal-id", "wd-autowire-goal",
            "--agent-id", "antigravity-architect",
            cwd=project,
            env=env,
        )
        hb_elapsed = time.monotonic() - t_hb
        assert hb_scoped.returncode == 0, hb_scoped.stderr
        hb_scoped_payload = json.loads(hb_scoped.stdout)
        assert "LaunchAgent watchdog" not in hb_scoped_payload["task_body"]
        hb_probes = [ln for ln in probe_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(hb_probes) == 1, hb_probes
        assert hb_probes[0] not in slow_labels
        assert hb_elapsed < 2.0, f"expected fast scoped heartbeat, took {hb_elapsed:.3f}s"

    # Shared round budget across multiple slow bindings on the SAME Goal caps total wait and keeps unprobed entries readback_unknown
    probe_log.write_text("", encoding="utf-8")
    t_budget = time.monotonic()
    budget_health = inspect_goal_antigravity_watchdog_health(
        {"coordination": {"thread_agent_bindings": multi_bindings}},
        goal_id="shared-budget-goal",
        agent_id="antigravity-architect",
        launch_agents_dir=launch_dir,
        env=env,
        platform="darwin",
        per_probe_timeout_seconds=2.0,
        total_timeout_seconds=0.35,
    )
    budget_elapsed = time.monotonic() - t_budget
    assert budget_elapsed < 1.2, f"shared deadline failed to cap round: {budget_elapsed:.3f}s"
    assert budget_health["missing"] == []
    assert len(budget_health["unknown"]) == 4
    assert all(item["load_state"] == "readback_unknown" and item["loaded"] is None for item in budget_health["unknown"])
    budget_probes = [ln for ln in probe_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(budget_probes) == 1, f"expected remaining bindings skipped after budget expiry, got {budget_probes}"
