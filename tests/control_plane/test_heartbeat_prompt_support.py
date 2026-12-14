from __future__ import annotations

import runpy
from pathlib import Path

import pytest

from loopx.control_plane.agents.profile import (
    AGENT_PROFILE_SCOPE_SUMMARY_MAX_CHARS,
    normalize_agent_profile,
)
from loopx.control_plane.heartbeat.agent import (
    agent_prompt_command_args,
    agent_profile_scopes,
    normalize_agent_scopes,
)
from loopx.control_plane.heartbeat.agent_input import project_heartbeat_agent_input
from loopx.control_plane.heartbeat.budget import (
    REWARD_MEMORY_OUTCOME_PROMPT_HEADROOM_CHARS,
    build_interface_budget,
    heartbeat_prompt_mode,
    prompt_budget_text,
)
from loopx.control_plane.heartbeat.host import (
    uses_ark_managed_agent_goal_host,
    uses_native_goal_host_loop,
)
from loopx.control_plane.heartbeat.rules import SCOPE_BOUNDED_WORK_RULE
from loopx.control_plane.heartbeat.task_body import render_heartbeat_generator_inputs_markdown
from loopx.control_plane.heartbeat.visible_goal import (
    build_visible_goal_initial_runtime_capability_projection,
    validate_visible_goal_policy_rule,
)
from loopx.heartbeat_prompt import (
    build_heartbeat_prompt,
    render_heartbeat_prompt_markdown,
)


def test_heartbeat_prompt_mode_defaults_to_thin() -> None:
    assert heartbeat_prompt_mode() == "thin"
    assert heartbeat_prompt_mode(full=True) == "full"
    assert heartbeat_prompt_mode(compact=True) == "compact"
    assert heartbeat_prompt_mode(brief=True) == "brief"
    assert heartbeat_prompt_mode(thin=True) == "thin"


def test_prompt_budget_text_redacts_goal_and_active_state() -> None:
    rendered = prompt_budget_text(
        "goal loopx-meta at state file",
        goal_id="loopx-meta",
        active_state="file",
    )
    assert "<GOAL_ID>" in rendered
    assert "<ACTIVE_STATE>" in rendered
    assert "loopx-meta" not in rendered
    assert "file" not in rendered


def test_interface_budget_uses_visible_goal_mode() -> None:
    budget = build_interface_budget(
        task_body="short task body",
        goal_id="loopx-meta",
        active_state="active",
        native_goal_host=True,
    )
    assert budget["mode"] == "visible_goal"
    assert budget["max_chars"] == 4000
    assert budget["within_budget"] is True


def test_native_profile_long_routes_retain_one_complete_settlement_contract() -> None:
    root = Path("/fixture") / ("native-profile-" + "x" * 62)
    cli = str(root / "profile/bin/loopx")
    registry = str(root / "project/.loopx/registry.json")
    runtime = str(root / "project/.loopx/runtime")
    payload = build_heartbeat_prompt(
        goal_id="native-goal-profile-smoke",
        agent_id="native-goal-smoke-agent",
        registered_agents=["native-goal-smoke-agent"],
        runtime_profile="codex_app_ssh_goal",
        cli_bin=cli, registry_path=registry, runtime_root=runtime,
        available_capabilities=["shell", "filesystem_write"], thin=True,
    )
    body = payload["task_body"]
    assert len(body) <= 4000
    for route in (cli, registry, runtime):
        assert route in body
    for obligation in (
        "selection_command", "settlement_plan.ordered_steps", "next_cli_actions",
        "identities/effect ids and actual outcomes", "Preserve command flags",
        "truthful evidence", "ambiguous effects need readback/recovery",
        "Add this Goal's lasting duties to its objective and Todo",
        "Explicit new Goals use creation",
        "Flag scope conflicts",
        "keeping cumulative requirements",
        "root continuation, budget and stops",
    ):
        assert obligation in body, obligation


@pytest.mark.parametrize("mode,limit", [
    ("full", 13100), ("compact", 8000), ("brief", 5800),
    ("thin", 5100), ("visible_goal", 4000),
])
def test_prompt_body_limit_remains_independent_of_json_envelope(mode: str, limit: int) -> None:
    for size in (limit, limit + 1):
        budget = build_interface_budget(
            task_body="x" * size,
            goal_id="fixture-goal",
            active_state="fixture-state",
            **({mode: True} if mode != "visible_goal" else {}),
            native_goal_host=mode == "visible_goal",
        )
        assert budget["max_chars"] == limit
        assert budget["within_budget"] is (size <= limit)


def test_heartbeat_envelope_and_body_overflow_are_both_rejected() -> None:
    smoke = runpy.run_path(str(
        Path(__file__).resolve().parents[2]
        / "examples/control_plane/hot-path-interface-budget-smoke.py"
    ))
    check = smoke["assert_surface"]
    payload = build_heartbeat_prompt(
        goal_id="interface-budget-goal", thin=True,
        runtime_profile="codex_app_heartbeat", agent_id="worker-a",
        agent_scopes=["implementation", "review"],
    )
    check("heartbeat_prompt_json", project_heartbeat_agent_input(payload))
    # Check the envelope boundary independently of the real prompt's remaining
    # headroom: adding a metadata key can already put a valid prompt over budget.
    envelope = {"interface_budget": payload["interface_budget"], "extra": ""}
    envelope["extra"] = "x" * (5400 - smoke["json_size"](envelope))
    check("heartbeat_prompt_json", envelope)
    envelope["extra"] += "x"
    with pytest.raises(AssertionError):
        check("heartbeat_prompt_json", envelope)
    # A small envelope cannot waive the independently evaluated body budget.
    with pytest.raises(AssertionError):
        check("heartbeat_prompt_json", {"interface_budget": {"within_budget": False}})


def test_agent_scope_normalization_dedupes_and_rejects_angle_brackets() -> None:
    assert normalize_agent_scopes(["a b", "a  b", "c"]) == ["a b", "c"]
    with pytest.raises(ValueError, match="angle brackets"):
        normalize_agent_scopes(["bad<scope>"])


def test_agent_profile_scopes_reads_common_profile_keys() -> None:
    profile = {"scope_summary": "one", "default_scopes": ["two three"]}
    assert agent_profile_scopes(profile) == ["one", "two three"]


def test_heartbeat_accepts_the_full_authored_profile_scope() -> None:
    agent_id = "codex-product-capability"
    scope = "x" * AGENT_PROFILE_SCOPE_SUMMARY_MAX_CHARS
    profile = normalize_agent_profile(
        {"agent_id": agent_id, "scope_summary": scope},
        registered_agents=[agent_id],
    )
    payload = build_heartbeat_prompt(
        goal_id="profile-scope-limit",
        thin=True,
        agent_id=agent_id,
        registered_agents=[agent_id],
        agent_profile=profile,
    )
    assert payload["ok"] is True
    assert payload["agent_scopes"] == [scope]
    assert payload["agent_scope_source"] == "agent_profile_v1"
    assert scope in payload["task_body"]

    explicit = build_heartbeat_prompt(
        goal_id="profile-scope-limit",
        thin=True,
        agent_id=agent_id,
        agent_scopes=["explicit bounded task"],
        registered_agents=[agent_id],
        agent_profile=profile,
    )
    assert explicit["agent_scopes"] == ["explicit bounded task"]
    assert explicit["agent_scope_source"] == "argument"
    assert "explicit bounded task" in explicit["task_body"]

    # Explicit scope must not validate an unused profile fallback first.
    legacy_profile = {"scope_summary": "x" * (AGENT_PROFILE_SCOPE_SUMMARY_MAX_CHARS + 1)}
    explicit_with_legacy_profile = build_heartbeat_prompt(
        goal_id="profile-scope-limit",
        thin=True,
        agent_id=agent_id,
        agent_scopes=["explicit bounded task"],
        registered_agents=[agent_id],
        agent_profile=legacy_profile,
    )
    assert explicit_with_legacy_profile["agent_scopes"] == ["explicit bounded task"]


def test_heartbeat_scope_over_profile_limit_is_rejected() -> None:
    over_limit = "x" * (AGENT_PROFILE_SCOPE_SUMMARY_MAX_CHARS + 1)
    with pytest.raises(ValueError, match="at most 320 characters"):
        normalize_agent_scopes([over_limit])
    with pytest.raises(ValueError, match="at most 320 characters"):
        normalize_agent_profile(
            {"agent_id": "peer-a", "scope_summary": over_limit},
            registered_agents=["peer-a"],
        )


def test_agent_prompt_command_args_quotes_scopes() -> None:
    args = agent_prompt_command_args(
        agent_id="codex-main-control",
        agent_scopes=["peer task claims"],
    )
    assert "--agent-id codex-main-control" in args
    assert "--agent-scope 'peer task claims'" in args


def test_host_detection_prefers_runtime_profile() -> None:
    assert (
        uses_native_goal_host_loop(
            runtime_profile="codex_cli",
            scheduler_execution_context=None,
        )
        is True
    )
    assert (
        uses_native_goal_host_loop(
            runtime_profile="generic_cli",
            scheduler_execution_context=None,
        )
        is False
    )
    assert (
        uses_ark_managed_agent_goal_host(
            runtime_profile="ark_managed_agent_goal",
            scheduler_execution_context=None,
        )
        is True
    )


def test_visible_goal_capability_projection_filters_control_vocabulary() -> None:
    projection = build_visible_goal_initial_runtime_capability_projection(
        ["loop", "network", "external_evidence_poll"]
    )
    assert projection is not None
    assert "loop" not in projection["capabilities"]
    assert projection["capabilities"] == ["network", "external_evidence_poll"]
    assert projection["scope"] == "visible_goal_session"


def test_visible_goal_policy_rejects_heartbeat_only_vocabulary() -> None:
    with pytest.raises(ValueError, match="heartbeat-only"):
        validate_visible_goal_policy_rule(
            field="permission_rule",
            value="use rrule now",
        )


def test_public_facade_still_builds_and_renders_prompts() -> None:
    payload = build_heartbeat_prompt(goal_id="loopx-meta")
    assert payload["ok"] is True
    assert payload["goal_id"] == "loopx-meta"
    assert payload["task_body"]
    assert render_heartbeat_prompt_markdown(payload)


def test_thin_markdown_diagnostics_only_show_the_selected_prompt_command() -> None:
    payload = build_heartbeat_prompt(goal_id="loopx-meta", thin=True)
    rendered = render_heartbeat_prompt_markdown(payload)

    assert payload["task_body"] in rendered
    assert "- thin_prompt_command:" in rendered
    assert "- expanded_prompt_command:" not in rendered
    assert "- compact_prompt_command:" not in rendered
    assert "- brief_prompt_command:" not in rendered
    assert payload["quota_guard_command"] in payload["task_body"].splitlines()
    assert rendered.count(payload["quota_guard_command"]) == 1
    assert "- quota_guard_command: in task body" in rendered


@pytest.mark.parametrize("key", ["pr_review_pre_quota_command", "quota_guard_command"])
@pytest.mark.parametrize("body_kind", ["missing", "prefix", "different", "error"])
def test_markdown_keeps_diagnostics_without_a_successful_exact_body_command(key, body_kind) -> None:
    command = "loopx --registry '/fixture path/registry.json' quota should-run --goal-id fixture"
    body = {
        "missing": "",
        "prefix": command + " --todo-id another-todo",
        "different": "loopx quota should-run --goal-id another-goal",
        "error": command,
    }[body_kind]
    rendered = render_heartbeat_generator_inputs_markdown({
        "ok": body_kind != "error",
        "task_body": body,
        key: command,
    })
    assert f"- {key}: `{command}`" in rendered
    assert f"- {key}: in task body" not in rendered


@pytest.mark.parametrize("resolved", ["same", "different", None])
def test_markdown_diagnostics_keep_complete_distinct_or_shared_state_routes(resolved) -> None:
    # Native path spelling is data here; this exercises the renderer on every OS.
    active = r"C:\LoopX Fixture\project\.codex\goals\route-fixture\ACTIVE_GOAL_STATE.md"
    resolved_path = active if resolved == "same" else (
        r"C:\LoopX Fixture\other\.codex\goals\route-fixture\ACTIVE_GOAL_STATE.md"
        if resolved == "different" else None
    )
    rendered = render_heartbeat_generator_inputs_markdown({
        "active_state": active,
        "active_state_source": "explicit",
        "resolved_active_state": resolved_path,
    })
    assert f"`{active}`" in rendered
    assert "- active_state_source: `explicit`" in rendered
    if resolved == "same":
        assert rendered.count(active) == 1
        assert "active_state = resolved_active_state" in rendered
    else:
        assert "active_state = resolved_active_state" not in rendered
        assert f"- active_state: `{active}`" in rendered
        assert f"- resolved_active_state: `{resolved_path}`" in rendered


@pytest.mark.parametrize("review_enabled", [False, True])
def test_markdown_diagnostics_keep_available_prequota_commands(review_enabled) -> None:
    payload = build_heartbeat_prompt(
        goal_id="prompt-command-fixture", agent_id="agent-a", thin=True,
        available_capabilities=["external_evidence_poll"] if review_enabled else [],
    )
    rendered = render_heartbeat_prompt_markdown(payload)
    assert payload["task_body"] in rendered
    for key in ("thin_prompt_command", "quota_spend_command"):
        assert f"- {key}: `{payload[key]}`" in rendered
    assert payload["quota_guard_command"] in payload["task_body"].splitlines()
    assert rendered.count(payload["quota_guard_command"]) == 1
    if review_enabled:
        prequota = payload["pr_review_pre_quota_command"]
        assert "heartbeat-prequota" in prequota
        assert prequota in payload["task_body"].splitlines()
        assert rendered.count(prequota) == 1
        assert "- pr_review_pre_quota_command: in task body" in rendered
    else:
        assert payload["pr_review_pre_quota_command"] is None
        assert "- pr_review_pre_quota_command:" not in rendered


@pytest.mark.parametrize("memory_enabled", [False, True])
def test_thin_body_only_separates_present_policy_sections(memory_enabled: bool) -> None:
    payload = build_heartbeat_prompt(
        goal_id="fixture", thin=True, reward_memory_enabled=memory_enabled,
        material_queue_rule="Use only explicitly requested materials.",
        permission_rule="Confirm the current operation's authority.",
    )
    body = payload["task_body"]
    policy_start = body.index("P0 blocked:")
    sections = body[policy_start:].split("\n\n")
    assert sections[-1] == "Use only explicitly requested materials. Confirm the current operation's authority."
    assert all(section and not section.startswith("\n") for section in sections)
    assert len(sections) == (3 if memory_enabled else 2)
    if memory_enabled:
        assert "--reward-memory-reflection-json" in sections[1]


@pytest.mark.parametrize("mode", ["full", "compact", "brief", "thin"])
def test_visible_chat_reply_exception_survives_quiet_output_guidance(mode: str) -> None:
    payload = build_heartbeat_prompt(
        goal_id="quiet-reply-fixture",
        agent_id="worker-a",
        runtime_profile="codex_app_heartbeat",
        **{mode: True},
    )
    body = payload["task_body"]
    assert "DONT_NOTIFY: no chat text" in body
    assert "silent completion" in body
    assert "required host quiet result in full" in body
    assert "never bare DONT_NOTIFY as chat" in body
    assert "1-3 concise progress lines" in body
    assert "1 idle line" in body
    assert "Under `DONT_NOTIFY`, stay quiet after the work." not in body
    assert "otherwise stay quiet" not in body


def test_brief_diagnostics_keep_only_the_selected_prompt_command() -> None:
    payload = build_heartbeat_prompt(goal_id="loopx-meta", brief=True)
    rendered = render_heartbeat_prompt_markdown(payload)

    assert payload["brief_prompt_command"]
    assert "compact_prompt_command" not in payload
    assert "expanded_prompt_command" not in payload
    assert "thin_prompt_command" not in payload
    assert "heartbeat-prompt --compact" in payload["task_body"]
    assert "- brief_prompt_command:" in rendered
    assert "- expanded_prompt_command:" not in rendered
    assert "- compact_prompt_command:" not in rendered
    assert "- thin_prompt_command:" not in rendered


@pytest.mark.parametrize(
    ("mode", "base_budget"),
    [("full", 13100), ("compact", 8000), ("brief", 5800), ("thin", 5100)],
)
@pytest.mark.parametrize("scope_chars", [0, 320])
@pytest.mark.parametrize("runtime_profile", ["codex_app_heartbeat", "generic_cli"])
@pytest.mark.parametrize("explicit_route", [False, True])
def test_reward_memory_prompt_headroom_is_fixed_and_feature_scoped(
    mode: str, base_budget: int, scope_chars: int, runtime_profile: str, explicit_route: bool,
) -> None:
    profile = {"scope_summary": "x" * scope_chars} if scope_chars else None
    route = {"registry_path": "/fixture/registry.json", "runtime_root": "/fixture/runtime"} if explicit_route else {}
    enabled = build_heartbeat_prompt(
        goal_id="reward-memory-budget-fixture",
        agent_id="worker-a",
        registered_agents=["worker-a"],
        agent_profile=profile,
        runtime_profile=runtime_profile,
        **route,
        **{mode: True},
        reward_memory_enabled=True,
    )
    disabled = build_heartbeat_prompt(
        goal_id="reward-memory-budget-fixture",
        agent_id="worker-a",
        registered_agents=["worker-a"],
        agent_profile=profile,
        runtime_profile=runtime_profile,
        **route,
        **{mode: True},
        reward_memory_enabled=False,
    )
    assert "--reward-memory-reflection-json" in enabled["task_body"]
    assert enabled["interface_budget"]["reward_memory_headroom_chars"] == (
        REWARD_MEMORY_OUTCOME_PROMPT_HEADROOM_CHARS
    )
    assert enabled["interface_budget"]["max_chars"] == (
        base_budget + REWARD_MEMORY_OUTCOME_PROMPT_HEADROOM_CHARS
    )
    assert "--reward-memory-reflection-json" not in disabled["task_body"]
    assert disabled["interface_budget"]["reward_memory_headroom_chars"] == 0
    assert disabled["interface_budget"]["max_chars"] == base_budget
    assert enabled["interface_budget"]["within_budget"]
    assert disabled["interface_budget"]["within_budget"]


def test_sizing_guidance_survives_prompt_compaction() -> None:
    payload = build_heartbeat_prompt(goal_id="sizing-fixture", thin=True)
    body = payload["task_body"]
    # Compaction must not discard how to size work while keeping only "one step".
    assert body.count(SCOPE_BOUNDED_WORK_RULE) == 1
    assert "bounded slice" not in body
    assert payload["interface_budget"]["within_budget"] is True
    # This is guidance, not a new execution profile, scheduler or authority field.
    assert "turn_mode" not in payload
    assert "--fine-grained" not in payload["quota_guard_command"]


def test_heartbeat_scopes_project_skill_to_material_changes() -> None:
    body = build_heartbeat_prompt(
        goal_id="goal-work-guidance", agent_id="agent-a",
        runtime_profile="codex_app_heartbeat", thin=True,
    )["task_body"]
    assert "Direct user requests use loopx-project" not in body
    for obligation in (
        "Material Goal or acceptance changes use loopx-project",
        "Add this Goal's lasting duties to its objective and Todo",
        "Explicit new Goals use creation",
        "Refine acceptance via inline goal_acceptance (inspect if absent), keeping cumulative requirements",
        "Routine steps need no outcome",
        "selection_command",
        "settlement_plan.ordered_steps",
    ):
        assert obligation in body, obligation


def test_timed_wait_guidance_survives_prompt_compaction(tmp_path: Path) -> None:
    payload = build_heartbeat_prompt(
        goal_id="timed-wait-fixture", agent_id="agent-wait",
        runtime_profile="codex_app_heartbeat", thin=True,
        decision_output_root=tmp_path, turn_instance_id="timed-wait-turn",
    )
    body = payload["task_body"]
    # Preserve the actual lifecycle choice and execution/settlement boundaries,
    # not an unconditional instruction to keep every kind of wait open.
    for obligation in (
        "No useful independent work", "save progress", "todo update --status deferred",
        "--resume-when resume_at:", "evidenced due time", "settle original Turn",
        "yield to host scheduler", "not model sleep/poll loops",
        "Fresh admission on resume", "Other waits: projected monitor/continuation",
        "No spend for waiting alone",
    ):
        assert obligation in body
    assert "Wait=open" not in body and "Wait: keep open" not in body
    assert payload["interface_budget"]["within_budget"] is True


def test_codex_app_stop_obligations_survive_prompt_compaction() -> None:
    payload = build_heartbeat_prompt(
        goal_id="pause-fixture", runtime_profile="codex_app_heartbeat", thin=True
    )
    body = payload["task_body"]
    # Agent-consumed prose is behavior: compact modes must preserve the same
    # target, attempt limit, readback, failure and no-delivery obligations.
    assert "pause_or_delete_current_heartbeat" in body
    assert "pause current heartbeat once" in body
    assert "verify stopped" in body
    assert "unconfirmed/unavailable: never claim stopped" in body
    assert "end; no work/spend/retry/RRULE fallback" in body
    assert payload["interface_budget"]["within_budget"] is True


@pytest.mark.parametrize("mode", ["full", "compact", "brief", "thin"])
def test_reward_memory_outcome_gate_survives_app_prompt_compaction(mode: str) -> None:
    payload = build_heartbeat_prompt(
        goal_id="reward-memory-app-fixture",
        agent_id="agent-a",
        registered_agents=["agent-a"],
        runtime_profile="codex_app_heartbeat",
        **{mode: True},
    )
    body = payload["task_body"]
    assert "--reward-memory-reflection-json" in body
    assert "Todo validator" in body
    assert "exact" in body and "digest" in body and "evidence" in body
    assert "zero provider calls" in body
    assert "raw" in body and "private" in body
    if mode != "full":
        assert "Auto-ingest Todo" in body
        assert "refresh/spend readback" in body
        assert "no raw/private content" in body
    if mode != "full":
        assert payload["interface_budget"]["within_budget"] is True


def test_goal_hosts_preserve_sizing_and_terminal_boundary() -> None:
    payload = build_heartbeat_prompt(goal_id="sizing-fixture", runtime_profile="codex_cli")
    body = payload["task_body"]
    assert body.count(SCOPE_BOUNDED_WORK_RULE) == 1
    assert "no work/spend" in body
    assert "terminal no-follow-up" in body
    assert "settlement_plan.ordered_steps" in body
    assert payload["interface_budget"]["within_budget"] is True


def test_exact_turn_identity_is_preserved_across_heartbeat_modes() -> None:
    turn_id = "dsh-turn:2026-08-21T12:34:56Z"
    payload = build_heartbeat_prompt(
        goal_id="loopx-meta",
        agent_id="codex-main-control",
        runtime_profile="generic_cli",
        turn_instance_id=turn_id,
        thin=True,
    )

    assert payload["turn_instance_id"] == turn_id
    assert payload["schema_version"] == "loopx_heartbeat_prompt_v0"
    assert f"LOOPX_TURN={turn_id}" in payload["task_body"]
    assert "LOOPX_TURN=<current_time_iso>" not in payload["task_body"]
    assert '--turn-instance-id "${LOOPX_TURN:?}"' in payload["quota_guard_command"]
    assert "settlement_plan.ordered_steps" in payload["task_body"]
    for command_name in (
        "expanded_prompt_command",
        "compact_prompt_command",
        "brief_prompt_command",
        "thin_prompt_command",
    ):
        command = payload.get(command_name)
        if command is not None:
            assert f"--turn-instance-id {turn_id}" in command


def test_default_heartbeat_identity_behavior_remains_time_generated() -> None:
    payload = build_heartbeat_prompt(goal_id="loopx-meta")

    assert "turn_instance_id" not in payload
    assert "schema_version" not in payload
    assert "LOOPX_TURN=<current_time_iso>" in payload["task_body"]
    assert "--turn-instance-id" not in payload["thin_prompt_command"]


def test_exact_heartbeat_rejects_invalid_turn_identity() -> None:
    with pytest.raises(ValueError, match="turn_instance_id"):
        build_heartbeat_prompt(
            goal_id="loopx-meta",
            agent_id="codex-main-control",
            runtime_profile="generic_cli",
            turn_instance_id="bad id",
        )


def test_exact_heartbeat_requires_agent() -> None:
    with pytest.raises(ValueError, match="exact --agent-id"):
        build_heartbeat_prompt(
            goal_id="loopx-meta",
            runtime_profile="generic_cli",
            turn_instance_id="turn-exact",
        )


def test_visible_goal_can_recover_its_standard_prompt() -> None:
    profile = "claude_code"
    options = {"goal_id": "loopx-meta", "agent_id": "agent-a", "runtime_profile": profile, "thin": True}
    with pytest.raises(ValueError) as error:
        build_heartbeat_prompt(**options, turn_instance_id="turn-exact")
    message = str(error.value)
    for supported in ("generic_cli", "codex_app_heartbeat", "trae_app", "antigravity_app"):
        assert supported in message
    assert "omit --turn-instance-id and --decision-output-root" in message
    assert "quota should-run" in message
    prompt = build_heartbeat_prompt(**options)
    assert prompt["ok"]
    assert f"--runtime-profile {profile}" in prompt["quota_guard_command"]


def test_antigravity_app_heartbeat_prompt_guides_inplace_schedule_patrol_within_budget() -> None:
    for mode in ("full", "compact", "brief", "thin"):
        for scope_chars in (0, 320):
            for explicit_route in (False, True):
                for reward_memory_enabled in (False, True):
                    profile = {"scope_summary": "x" * scope_chars} if scope_chars else None
                    route = (
                        {"registry_path": "/fixture/registry.json", "runtime_root": "/fixture/runtime"}
                        if explicit_route
                        else {}
                    )
                    payload = build_heartbeat_prompt(
                        goal_id="reward-memory-budget-fixture",
                        agent_id="worker-a",
                        registered_agents=["worker-a"],
                        agent_profile=profile,
                        runtime_profile="antigravity_app",
                        reward_memory_enabled=reward_memory_enabled,
                        **route,
                        **{mode: True},
                    )
                    body = str(payload["task_body"])
                    assert payload["interface_budget"]["within_budget"] is True, (
                        mode,
                        scope_chars,
                        explicit_route,
                        reward_memory_enabled,
                    )
                    assert "automation_update" not in body, mode
                    assert "DurationSeconds=max(180, interval*60)" in body, mode
                    assert 'TimerCondition="any"' in body, mode
                    assert "3->6->10" in body, mode
                    assert ".worktrees/" in body, mode
                    assert "manage_task" in body, mode
                    assert "do not re-arm" in body, mode
                    assert "pause_or_delete_current_heartbeat" in body, mode

    codex_payload = build_heartbeat_prompt(
        goal_id="loopx-meta",
        agent_id="codex-side-bypass",
        registered_agents=["codex-side-bypass"],
        runtime_profile="codex_app_heartbeat",
        thin=True,
    )
    codex_body = str(codex_payload["task_body"])
    assert "automation_update" in codex_body
    assert 'TimerCondition="any"' not in codex_body
    assert "DurationSeconds=max(180, interval*60)" not in codex_body


@pytest.mark.parametrize(
    "runtime_profile",
    ("antigravity_app", "codex_app_heartbeat", "trae_app", "generic_cli"),
)
def test_unscoped_heartbeat_prompt_omits_turn_instance_id_and_executes_quota_guard(
    tmp_path: Path,
    runtime_profile: str,
) -> None:
    import json
    import shlex
    import subprocess
    import sys

    goal_id = f"unscoped-{runtime_profile.replace('_', '-')}"
    project = tmp_path / "project"
    project.mkdir(parents=True)
    registry = project / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True)

    boot = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "bootstrap",
            "--project",
            str(project),
            "--goal-id",
            goal_id,
            "--objective",
            "Verify unscoped heartbeat prompt guard execution",
            "--no-global-sync",
        ],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert boot.returncode == 0, boot.stderr or boot.stdout

    todo_add = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--priority",
            "P1",
            "--text",
            "Run one bounded task.",
        ],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert todo_add.returncode == 0, todo_add.stderr or todo_add.stdout

    unscoped = build_heartbeat_prompt(
        goal_id=goal_id,
        registry_path=registry,
        runtime_root=runtime_root,
        runtime_profile=runtime_profile,
        thin=True,
    )
    scoped = build_heartbeat_prompt(
        goal_id=goal_id,
        agent_id="worker-a",
        registry_path=registry,
        runtime_root=runtime_root,
        runtime_profile=runtime_profile,
        thin=True,
    )

    assert "--turn-instance-id" not in str(unscoped["quota_guard_command"])
    assert "--turn-instance-id" not in str(unscoped["task_body"])
    assert '--turn-instance-id "${LOOPX_TURN:?}"' in str(scoped["quota_guard_command"])
    assert "--agent-id worker-a" in str(scoped["quota_guard_command"])

    guard_tokens = shlex.split(str(unscoped["quota_guard_command"]))
    assert guard_tokens[0] == "loopx"
    completed = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *guard_tokens[1:], "--context-delivery", "off"],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    guard_payload = json.loads(completed.stdout)
    assert guard_payload["ok"] is True
    assert guard_payload["should_run"] is True
    assert guard_payload.get("error_code") != "QUOTA_VALIDATION_FAILED"
    interaction_actions = (
        guard_payload.get("interaction_contract", {})
        .get("cli_channel", {})
        .get("next_cli_actions", [])
    )
    assert all("--turn-instance-id" not in str(action) for action in interaction_actions)

    # Negative invariant: explicitly passing --turn-instance-id without --agent-id still fails closed.
    rejected = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            *guard_tokens[1:],
            "--turn-instance-id",
            "2026-12-14T00:00:00Z",
            "--context-delivery",
            "off",
        ],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    rejected_payload = json.loads(rejected.stdout)
    assert rejected_payload["ok"] is False
    assert rejected_payload["error_code"] == "QUOTA_VALIDATION_FAILED"


def test_unscoped_due_monitor_executes_projected_monitor_poll_without_turn_id(tmp_path: Path) -> None:
    import json
    import shlex
    import subprocess
    import sys

    goal_id = "unscoped-due-monitor-fixture"
    project = tmp_path / "project"
    project.mkdir(parents=True)
    registry = project / ".loopx" / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(parents=True)

    boot = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "bootstrap",
            "--project",
            str(project),
            "--goal-id",
            goal_id,
            "--objective",
            "Verify unscoped due monitor poll execution",
            "--no-global-sync",
        ],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert boot.returncode == 0, boot.stderr or boot.stdout

    monitor_add = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "todo",
            "add",
            "--goal-id",
            goal_id,
            "--role",
            "agent",
            "--priority",
            "P1",
            "--task-class",
            "continuous_monitor",
            "--action-kind",
            "external_evidence_poll",
            "--target-key",
            "watch:unscoped-fixture",
            "--cadence",
            "10m",
            "--next-due-at",
            "2020-01-01T00:00:00Z",
            "--expires-at",
            "2099-01-01T00:00:00Z",
            "--text",
            "Poll unscoped watch target.",
        ],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert monitor_add.returncode == 0, monitor_add.stderr or monitor_add.stdout

    unscoped = build_heartbeat_prompt(
        goal_id=goal_id,
        registry_path=registry,
        runtime_root=runtime_root,
        runtime_profile="antigravity_app",
        thin=True,
    )
    guard_tokens = shlex.split(str(unscoped["quota_guard_command"]))
    guard = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *guard_tokens[1:], "--context-delivery", "off"],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert guard.returncode == 0, guard.stderr or guard.stdout
    guard_payload = json.loads(guard.stdout)
    assert guard_payload["ok"] is True
    actions = guard_payload["interaction_contract"]["cli_channel"]["next_cli_actions"]
    assert all("--turn-instance-id" not in str(action) for action in actions)
    poll_commands = [str(action) for action in actions if "quota monitor-poll" in str(action)]
    assert poll_commands, actions

    poll_tokens = shlex.split(poll_commands[0])
    assert poll_tokens[0] == "loopx"
    poll = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *poll_tokens[1:]],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
    )
    assert poll.returncode == 0, poll.stderr or poll.stdout
    poll_payload = json.loads(poll.stdout)
    assert poll_payload["ok"] is True
    assert poll_payload["appended"] is True
