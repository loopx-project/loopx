from __future__ import annotations

import contextlib
import io
import json
import shlex
import subprocess
from pathlib import Path
from types import MappingProxyType
from typing import Any

import pytest

import loopx.bootstrap_command_pack as command_pack_module
from loopx.bootstrap_command_pack import (
    build_start_goal_guided_packet,
)
from loopx.capabilities.issue_fix.candidate_preflight import (
    build_issue_fix_candidate_preflight_packet,
    candidate_preflight_input_contract,
)
from loopx.cli import build_parser, main as cli_main
from loopx.cli_commands.todo_argument_validation import (
    validate_shared_todo_options,
    validate_todo_add_options,
)
from loopx.control_plane import effect_program, effect_runtime
from loopx.slash_commands import build_slash_command_catalog

GOAL_ID = "guided-projection-goal"
AGENT_ID = "codex-guided-projection"
GOAL_TEXT = "Ship a bounded public issue triage workflow."


@pytest.fixture(autouse=True)
def _isolate_ambient_ssh_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_CLIENT", raising=False)


def _write_connected_project(root: Path, *, todos_body: str | None = None) -> Path:
    project = root / "project"
    state_file = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("# Active Goal State\n" + (
        f"## Objective\n{GOAL_TEXT}\n## Agent Todo\n{todos_body}\n"
        if todos_body is not None else ""), encoding="utf-8")
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(root / "runtime"),
                "goals": [
                    {
                        "id": GOAL_ID,
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state_file.relative_to(project)),
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": [AGENT_ID],
                        },
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source
    from loopx.control_plane.todos.todo_summary import canonical_todo_read_record, structured_todo_item

    active, _, _ = parse_todo_source(state_file.read_text())
    records = [canonical_todo_read_record(structured_todo_item(
        item, role="agent", source_section="Agent Todo", text_limit=None,
    )) for item in active["agent"]]
    initialize_canonical_authority(root / "runtime", GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=records), state_path=state_file)
    return project


def _build(project: Path, *, include_detail: bool) -> dict[str, Any]:
    return build_start_goal_guided_packet(
        project=project,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        cli_bin="loopx",
        host_surface="codex-app",
        goal_text=GOAL_TEXT,
        available_capabilities=["network"],
        include_command_pack_detail=include_detail,
    )


def _host_shadow_document(payload: dict[str, Any]) -> dict[str, Any]:
    command_pack = payload["command_pack"]
    transaction = payload["guided_transaction"]
    recommendation = dict(payload["recommended_next_step"])
    if "plan_prompt_ref" in recommendation:
        assert "plan_prompt" not in recommendation
        recommendation["plan_prompt"] = _resolve_pointer(payload, recommendation.pop("plan_prompt_ref"))
    return {
        "schema_version": payload["schema_version"],
        "project": payload["project"],
        "command_cwd_source": transaction["command_cwd_source"],
        "goal_id": payload["goal_id"],
        "agent_id": payload["agent_id"],
        "host_surface": payload["host_surface"],
        "goal_text": payload["goal_text"],
        "recommended_next_step": recommendation,
        "ordered_steps": transaction["ordered_steps"],
        "idempotency_policy": transaction["idempotency_policy"],
        "preserve_todos_policy": transaction["preserve_todos_policy"],
        "goal_start_contract": command_pack["goal_start_contract"],
        "commands": command_pack["commands"],
        "host_loop_activation": command_pack["host_loop_activation"],
        "safety_contract": payload["safety_contract"],
    }


def _resolve_pointer(payload: Any, pointer: str) -> Any:
    assert pointer.startswith("#/")
    current = payload
    for escaped_part in pointer[2:].split("/"):
        part = escaped_part.replace("~1", "/").replace("~0", "~")
        current = current[int(part)] if isinstance(current, list) else current[part]
    return current


def _invoke_detail_command(command: str) -> dict[str, Any]:
    argv = shlex.split(command)
    assert argv[0] == "loopx"
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(argv[1:])
    assert exit_code == 0
    payload = json.loads(output.getvalue())
    assert isinstance(payload, dict)
    return payload


def _invoke_start_goal_for_host(
    project: Path,
    host_surface: str,
    *,
    include_detail: bool = False,
) -> tuple[int, dict[str, Any]]:
    args = [
        "--format",
        "json",
        "start-goal",
        "--guided",
        "--project",
        str(project),
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--host-surface",
        host_surface,
        "--goal-text",
        GOAL_TEXT,
    ]
    if include_detail:
        args.append("--include-command-pack-detail")
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(args)
    payload = json.loads(output.getvalue())
    assert isinstance(payload, dict)
    return exit_code, payload


def _invoke_ark_start_goal_cli(
    project: Path,
    *goal_input_args: str,
) -> tuple[int, dict[str, Any]]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--format",
                "json",
                "start-goal",
                "--guided",
                "--project",
                str(project),
                "--goal-id",
                GOAL_ID,
                "--agent-id",
                AGENT_ID,
                "--host-surface",
                "ark-managed-agent",
                *goal_input_args,
            ]
        )
    payload = json.loads(output.getvalue())
    assert isinstance(payload, dict)
    return exit_code, payload


def _invoke_start_goal_with_slash_arguments(
    project: Path,
    raw_arguments: str,
    *,
    extra_arguments: tuple[str, ...] = (),
) -> tuple[int, dict[str, Any]]:
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--format",
                "json",
                "start-goal",
                "--guided",
                "--project",
                str(project),
                "--goal-id",
                GOAL_ID,
                "--host-surface",
                "codex-app",
                *extra_arguments,
                f"--slash-command-arguments={raw_arguments}",
            ]
        )
    payload = json.loads(output.getvalue())
    assert isinstance(payload, dict)
    return exit_code, payload


def _block_effect_runtime_startup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    diagnostic_code: str = "node_unavailable",
    message: str = "TypeScript Effect runtime could not serve the request",
) -> None:
    request = effect_program.effect_runtime_result

    def unavailable(method, params, **kwargs):
        if method == "effect.program_from_ordered_steps":
            raise effect_runtime.EffectRuntimeStartupError(
                message,
                diagnostic_code=diagnostic_code,
            )
        return request(method, params, **kwargs)

    monkeypatch.setattr(effect_program, "effect_runtime_result", unavailable)


def _start_guided_goal(project):
    return cli_main(
        [
            "--format",
            "json",
            "start-goal",
            "--guided",
            "--project",
            str(project),
            "--goal-id",
            GOAL_ID,
            "--agent-id",
            AGENT_ID,
            "--host-surface",
            "shell",
            "--goal-text",
            GOAL_TEXT,
        ]
    )


@pytest.mark.parametrize(
    (
        "diagnostic_code",
        "expected_action_fragment",
        "mentions_node_installation",
        "mentions_generic_runtime_recovery",
    ),
    [
        ("node_unavailable", "Install or activate Node.js", True, True),
        ("invalid_idle_timeout", "could not serve the request", False, False),
        ("future_runtime_diagnostic", "runtime remains unavailable", False, True),
    ],
)
def test_cli_reports_effect_runtime_startup_failure_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    diagnostic_code: str,
    expected_action_fragment: str,
    mentions_node_installation: bool,
    mentions_generic_runtime_recovery: bool,
) -> None:
    project = _write_connected_project(tmp_path)
    _block_effect_runtime_startup(monkeypatch, diagnostic_code=diagnostic_code)

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = _start_guided_goal(project)

    raw_output = output.getvalue()
    payload = json.loads(raw_output)
    assert exit_code == 1
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_start_goal_guided_v0"
    assert payload["error"] == "LoopX TypeScript control-plane runtime is unavailable"
    assert payload["diagnostic_code"] == diagnostic_code
    assert payload["runtime_requirement"]["minimum_node_version"] == "24.21.0"
    action = payload["recommended_action"]
    assert expected_action_fragment in action
    assert ("Node.js" in action) is mentions_node_installation
    if not mentions_node_installation:
        assert "Install or activate Node.js" not in action
    if mentions_generic_runtime_recovery:
        assert "loopx doctor --deep" in action
    else:
        assert "loopx doctor --deep" not in action
        assert "reinstall" not in action
    assert "Traceback" not in raw_output


def test_guided_markdown_keeps_a_present_command_with_an_empty_first_line() -> None:
    step = MappingProxyType({
        "id": "preview",
        "kind": "read_only",
        "purpose": "Read a saved preview",
        "command": "\nRead only the original evidence.",
        "command_template": "fallback must stay unused",
    })
    rendered = command_pack_module.render_start_goal_guided_markdown({
        "guided_transaction": {"ordered_steps": [step]},
    })
    assert "1. `preview` (read_only): Read a saved preview\n   - ``\n" in rendered
    assert "fallback must stay unused" not in rendered


def test_cli_reports_effect_runtime_startup_failure_in_default_markdown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_connected_project(tmp_path)
    _block_effect_runtime_startup(monkeypatch)

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "start-goal",
                "--guided",
                "--project",
                str(project),
                "--goal-id",
                GOAL_ID,
                "--agent-id",
                AGENT_ID,
                "--host-surface",
                "shell",
                "--goal-text",
                GOAL_TEXT,
            ]
        )

    raw_output = output.getvalue()
    assert exit_code == 1
    assert "# Guided Start Goal" in raw_output
    assert "LoopX TypeScript control-plane runtime is unavailable" in raw_output
    assert "diagnostic_code: `node_unavailable`" in raw_output
    assert "loopx doctor --deep" in raw_output
    assert "Traceback" not in raw_output


def test_goal_start_packet_is_parity_complete_behavior_authority(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    payload = _build(project, include_detail=False)

    contract = payload["command_pack"]["goal_start_contract"]
    assert "ordered_steps + goal_start_contract" in contract["behavior_authority"]
    assert "passes raw arguments" in contract["behavior_authority"]
    assert contract["activation"]["host_surfaces"]["trae_app"] == (
        "Trae App heartbeat automation"
    )
    slash_catalog = build_slash_command_catalog()
    goal_start = next(
        command
        for command in slash_catalog["commands"]
        if command["command"] == "/loopx <goal text>"
    )
    assert goal_start["agent_contract"]["host_loop_activation_by_agent_type"][
        "trae_app"
    ].startswith("create/update Trae App heartbeat automation")

    invariants = contract["execution_invariants"]
    for marker in (
        "fresh public-safe agent",
        "explicit takeover",
        "bind/readback before Todo",
        "loopx agent-onboard --list-agent-types",
        "selected_capability_route",
        "never infer from text/URLs",
        "#/activation",
        "#/stop_conditions",
        "Agent advancement_task",
        "business Todo before work",
        "current evidence + next Todo",
        "chat not durable",
        "returned typed quota_guard",
        "one bounded validation+writeback",
        "exact blocker",
        "explicit apply",
    ):
        assert marker in invariants

    prompt = payload["command_pack"]["commands"]["goal_start_plan_prompt"]
    for required_text in (
        "stable unbound host gets a fresh public-safe agent",
        "selected_capability_route",
        "no `--priority`",
        "current Todo evidence + next executable Todo",
        "Chat/model summaries are not durable state",
        "Codex App heartbeat automation",
        "returned typed `quota_guard`",
        "surface the exact pasteable gate",
    ):
        assert required_text in prompt


def test_issue_fix_goal_projects_capability_guard_without_todo_fields(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    payload = build_start_goal_guided_packet(
        project=project,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        cli_bin="loopx",
        host_surface="ark-managed-agent",
        goal_text=(
            "Autonomously deliver review-ready fixes for two distinct open "
            "repository issues in one long-running Goal."
        ),
        available_capabilities=["network"],
        capability_route="issue-fix",
    )

    transaction = payload["guided_transaction"]
    assert transaction["command_cwd_source"] == "#/project"
    assert payload["project"] == str(project)
    route = transaction["selected_capability_route"]
    assert route == {
        "schema_version": "loopx_goal_capability_route_v0",
        "capability_id": "issue-fix",
        "selection_source": "explicit_capability_route",
        "selection_reason_code": "capability_route_enabled",
        "entry_command_key": "issue_fix_workflow_plan_template",
        "admission_command_key": "issue_fix_feasibility_template",
        "candidate_authority": "public_open_tracker_issue",
        "authority_refresh_required": "current issue body and latest comments",
        "candidate_preflight": candidate_preflight_input_contract(),
        "implementation_admission": {
            "status": "qualification_required",
            "state_owner": "issue_fix",
            "route_scope": "start_goal_bootstrap_only",
            "candidate_receipt_stream": "candidate-preflight",
            "feasibility_required_for_route": "proceed",
            "durable_execution_binding": {
                "schema_version": "capability_execution_binding_v0",
                "capability_id": "issue-fix",
                "todo_binding_ref_field": "capability_binding_ref",
                "authority_source": "admission_result.capability_execution_binding",
                "authority_stream": "feasibility",
                "authority_packet_schema_version": "issue_fix_feasibility_v0",
                "bound_todo_fields": ["action_kind", "target_key"],
                "legacy_unbound_todo_fallback": {
                    "authority": "current_feasibility_row",
                    "match": "exact_action_kind_and_target_key",
                    "prefix_match_allowed": False,
                },
            },
        },
        "activation_condition": (
            "after selecting a public issue candidate and before substantive "
            "implementation"
        ),
    }
    guard = transaction["ordered_steps"][2]
    assert guard["id"] == "qualify_selected_capability"
    assert guard["candidate_discovery_command_template"].startswith(
        "gh issue list "
    )
    assert guard["command_source"].endswith(
        "/commands/issue_fix_workflow_plan_template"
    )
    assert guard["admission_command_source"].endswith(
        "/commands/issue_fix_feasibility_template"
    )
    assert guard["durable_successor_sources"] == {
        "proceed": "admission_result.transition.projected_todo",
        "non_proceed": "entry_result.ordered_loopx_todo_writeback_preview",
    }
    assert "for non-proceed" in guard["completion_condition"]
    assert "command_template" not in guard
    assert "admission_command_template" not in guard
    commands = payload["command_pack"]["commands"]
    assert commands[route["entry_command_key"]].startswith(
        "loopx issue-fix workflow-plan "
    )
    assert "--fetch-candidate-evidence" in commands[
        route["entry_command_key"]
    ]
    assert f"--goal-id {GOAL_ID}" in commands[route["entry_command_key"]]
    assert "--capability-route issue-fix" in payload["command_pack"][
        "canonical_cli_command"
    ]
    assert guard["candidate_preflight"]["required_before_implementation"] is True
    assert commands[route["admission_command_key"]].startswith(
        "loopx issue-fix feasibility "
    )
    rendered = command_pack_module.render_start_goal_guided_markdown(payload)
    assert "authority: open public issue; source clues are evidence only" in rendered
    assert "discover: `gh issue list " in rendered
    assert (
        "numeric_pr_evidence + semantic_pr_evidence + "
        "maintainer_comment_evidence"
    ) in rendered
    assert "only admitted proceed may start a new implementation" in rendered
    assert "loopx issue-fix workflow-plan " in rendered
    assert "loopx issue-fix feasibility " in rendered
    assert "proceed: `loopx issue-fix feasibility " in rendered
    # Full-body readback adds a routed command and authority/completeness guidance.
    assert len(rendered.replace(str(project), "<project>")) <= 4_100
    todo_command = next(
        step["command_template"]
        for step in transaction["ordered_steps"]
        if step["id"] == "write_ordered_todos"
    )
    assert "--project ." in todo_command
    assert "--action-kind <action_kind>" in todo_command
    assert "[--target-key <target_key>]" in todo_command
    refresh_command = next(
        step["command"]
        for step in transaction["ordered_steps"]
        if step["id"] == "refresh_state"
    )
    assert "--project ." in refresh_command
    assert all(
        field not in todo_command
        for field in ("issue_url", "issue_number", "base_sha", "acceptance")
    )


def test_candidate_preflight_rejects_unqualified_negative_evidence() -> None:
    def receipt(query_scope: str) -> dict[str, Any]:
        return {
            "repo": "volcengine/OpenViking",
            "issue_ref": "#3005",
            "query_scope": query_scope,
            "complete": True,
            "truncated": False,
            "rows": [],
        }

    complete = {
        "schema_version": "issue_fix_candidate_preflight_input_v0",
        "numeric_pr_evidence": receipt("issue_specific_all_states"),
        "semantic_pr_evidence": receipt("issue_specific_current_revision"),
        "maintainer_comment_evidence": receipt(
            "issue_specific_comment_metadata"
        ),
    }
    packet = build_issue_fix_candidate_preflight_packet(
        repo="volcengine/OpenViking",
        issue_ref="#3005",
        input_payload=complete,
        generated_at="2026-07-30T00:00:00Z",
    )
    assert packet["decision"]["route"] == "proceed"
    assert packet["input_contract"] == candidate_preflight_input_contract()

    missing_comment_evidence = dict(complete)
    missing_comment_evidence.pop("maintainer_comment_evidence")
    try:
        build_issue_fix_candidate_preflight_packet(
            repo="volcengine/OpenViking",
            issue_ref="#3005",
            input_payload=missing_comment_evidence,
            generated_at="2026-07-30T00:00:00Z",
        )
    except ValueError as error:
        assert "maintainer_comment_evidence" in str(error)
    else:
        raise AssertionError("missing comment evidence must not admit a candidate")

    invalid_inputs = [
        {
            **complete,
            "numeric_pr_evidence": {
                **complete["numeric_pr_evidence"],
                "truncated": True,
            },
        },
        {
            **complete,
            "semantic_pr_evidence": {
                **complete["semantic_pr_evidence"],
                "query_scope": "aggregate_recent_pull_requests",
            },
        },
    ]
    for payload in invalid_inputs:
        try:
            build_issue_fix_candidate_preflight_packet(
                repo="volcengine/OpenViking",
                issue_ref="#3005",
                input_payload=payload,
                generated_at="2026-07-30T00:00:00Z",
            )
        except (TypeError, ValueError):
            pass
        else:
            raise AssertionError("unqualified negative evidence must fail closed")

    try:
        build_issue_fix_candidate_preflight_packet(
            repo="volcengine/OpenViking",
            issue_ref="#3005",
            input_payload={**complete, "numeric_pr_evidence": []},
            generated_at="2026-07-30T00:00:00Z",
        )
    except TypeError as error:
        assert "one evidence receipt object, not a list" in str(error)
        assert "issue_specific_all_states" in str(error)
    else:
        raise AssertionError("receipt lists must fail with an actionable error")


def test_goal_text_never_selects_capability_route_without_switch(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    for goal_text in (
        "Improve the public onboarding documentation.",
        "Fix https://github.com/owner/repo/pull/42.",
        "Fix: https://github.com/owner/repo/issues/42.",
        "Review https://github.com/owner/repo/pull/42.",
        "Merge https://github.com/owner/repo/pull/42 after checks pass.",
        "Monitor https://github.com/owner/repo/pull/42.",
        "Summarize https://github.com/owner/repo/issues/42.",
        (
            "Run one long-lived engineering Goal: keep generic fixes separate "
            "from adapter changes, keep feature MR count small, and verify one "
            "real PR lifecycle transition."
        ),
        "Fix generic tests and follow the PR lifecycle.",
        "Resolve generic test failures\nTrack the PR lifecycle.",
        "Repair the adapter, then verify its pull request lifecycle.",
        "Use issue-fix to resolve the repository issue.",
    ):
        payload = build_start_goal_guided_packet(
            project=project,
            goal_id=GOAL_ID,
            agent_id=AGENT_ID,
            cli_bin="loopx",
            host_surface="ark-managed-agent",
            goal_text=goal_text,
            available_capabilities=["network", "issue-fix"],
        )
        transaction = payload["guided_transaction"]
        assert "selected_capability_route" not in transaction
        assert transaction["ordered_steps"][-1]["id"] == "quota_guard"
        assert (
            payload["command_pack"]["goal_start_contract"]
            ["selected_capability_route"]
            is None
        )

    explicit_route = build_start_goal_guided_packet(
        project=project,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        cli_bin="loopx",
        host_surface="ark-managed-agent",
        goal_text="Improve the public onboarding documentation.",
        capability_route="issue-fix",
    )
    route = explicit_route["guided_transaction"]["selected_capability_route"]
    assert route["selection_source"] == "explicit_capability_route"
    assert route["selection_reason_code"] == "capability_route_enabled"


def test_projection_materially_reduces_repetition_without_hiding_measurement(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    compact = _build(project, include_detail=False)
    detailed = _build(project, include_detail=True)
    compact_json = json.dumps(compact, ensure_ascii=False, sort_keys=True)
    detailed_json = json.dumps(detailed, ensure_ascii=False, sort_keys=True)

    # Both views carry one copy of the declaration/link recipe. Its roughly
    # 700 common characters contribute about 240 characters to the ratio
    # difference (34% of the added content). Keep the duplicate limits below.
    assert len(compact_json) <= int(len(detailed_json) * 0.66) + 240
    compact_duplication = compact["packet_summary"]["duplication_measurement"]
    detailed_duplication = detailed["packet_summary"]["duplication_measurement"]
    assert compact_duplication["objective_content"]["duplicate_occurrences"] <= 11
    assert compact_duplication["command_content"]["duplicate_occurrences"] <= 13
    assert (
        compact_duplication["objective_content"]["duplicate_occurrences"]
        < (detailed_duplication["objective_content"]["duplicate_occurrences"])
    )
    assert (
        compact_duplication["command_content"]["duplicate_occurrences"]
        < (detailed_duplication["command_content"]["duplicate_occurrences"])
    )


def test_projection_preserves_agent_identity_gate_actions(tmp_path: Path) -> None:
    project = _write_connected_project(tmp_path)
    registry_path = project / ".loopx" / "registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["goals"][0]["coordination"]["registered_agents"].append(
        "codex-guided-reviewer"
    )
    registry_path.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")

    common = {
        "project": project,
        "goal_id": GOAL_ID,
        "agent_id": None,
        "cli_bin": "loopx",
        "host_surface": "codex-app",
        "goal_text": GOAL_TEXT,
        "available_capabilities": ["network"],
    }
    compact = build_start_goal_guided_packet(
        **common,
        include_command_pack_detail=False,
    )
    detailed = build_start_goal_guided_packet(
        **common,
        include_command_pack_detail=True,
    )

    assert compact["guided_transaction"]["blocked_by"] == "agent_identity_selection"
    gate = compact["guided_transaction"]["identity_selection_gate"]
    assert gate["default_action"] == "select_agent_identity"
    assert gate["fresh_agent_registration"] is None
    assert all(
        choice["mode"] == "takeover_existing_agent"
        and choice["requires_explicit_takeover_intent"] is True
        and f"--agent-id {choice['agent_id']}" in choice["rerun_start_goal_command"]
        for choice in gate["choices"]
    )
    assert [
        step["id"] for step in compact["guided_transaction"]["ordered_steps"][:3]
    ] == ["inspect_connection", "connect_if_needed", "select_agent_identity"]
    assert _host_shadow_document(compact) == _host_shadow_document(detailed)


def _start_network_goal(project, *, agent_id, thread_id, host_surface, goal_text):
    return build_start_goal_guided_packet(
        project=project,
        goal_id=GOAL_ID,
        agent_id=agent_id,
        thread_id=thread_id,
        cli_bin="loopx",
        host_surface=host_surface,
        goal_text=goal_text,
        available_capabilities=["network"],
    )


@pytest.mark.parametrize(
    ("ambient", "bound_host", "explicit", "conflict", "expected_gate"),
    (
        ("bound-thread", "traex-cli", None, False, None),
        ("bound-thread", "trae_app", None, False, "fresh_agent_registration_required"),
        ("bound-thread", "traex-cli", None, True, "thread_binding_conflict"),
    ),
)
def test_cli_traex_thread_continuity_preserves_identity_fences(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ambient: str | None,
    bound_host: str,
    explicit: str | None,
    conflict: bool,
    expected_gate: str | None,
) -> None:
    project = _write_connected_project(tmp_path)
    registry_path = project / ".loopx" / "registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    coordination = registry["goals"][0]["coordination"]
    bindings = [
        {"thread_id": "bound-thread", "host_surface": bound_host, "agent_id": AGENT_ID}
    ]
    if conflict:
        coordination["registered_agents"].append("conflicting-agent")
        bindings.append(
            {"thread_id": "bound-thread", "host_surface": bound_host,
             "agent_id": "conflicting-agent"}
        )
    coordination["thread_agent_bindings"] = bindings
    registry_path.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
    before = registry_path.read_bytes()
    # Another host's ambient id cannot fill a missing TraeX id.
    monkeypatch.setenv("CODEX_THREAD_ID", "bound-thread")
    if ambient is None:
        monkeypatch.delenv("TRAECLI_THREAD_ID", raising=False)
    else:
        monkeypatch.setenv("TRAECLI_THREAD_ID", ambient)
    argv = [
        "--format", "json", "start-goal", "--guided", "--project", str(project),
        "--goal-id", GOAL_ID, "--host-surface", "traex-cli", "--goal-text", GOAL_TEXT,
    ]
    if explicit is not None:
        argv += ["--thread-id", explicit]
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(argv)
    assert exit_code == 0
    payload = json.loads(output.getvalue())
    assert payload["goal_text"] == GOAL_TEXT
    assert payload.get("thread_id") == (explicit or ambient)
    assert registry_path.read_bytes() == before
    gate = payload["guided_transaction"].get("identity_selection_gate")
    if expected_gate is None:
        assert gate is None
        assert payload["agent_id"] == AGENT_ID
        assert payload["thread_agent_binding"]["status"] == "bound"
    else:
        assert gate["state"] == expected_gate
        assert payload["agent_id"] is None
        assert payload["guided_transaction"]["blocked_by"] == "agent_identity_selection"


def test_start_goal_binds_selected_lane_before_todo_writeback(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    source_registry = project / ".loopx" / "registry.json"
    runtime = tmp_path / "runtime"
    runtime.mkdir(exist_ok=True)
    source_payload = json.loads(source_registry.read_text(encoding="utf-8"))
    source_payload["common_runtime_root"] = str(runtime)
    source_registry.write_text(
        json.dumps(source_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    global_payload = {
        **source_payload,
        "registry_role": "global-local",
    }
    global_payload["goals"][0]["source_registry"] = str(source_registry)
    (runtime / "registry.global.json").write_text(
        json.dumps(global_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    first = _start_network_goal(
        project,
        agent_id=AGENT_ID,
        thread_id="thread-first-selection",
        host_surface="codex-app",
        goal_text=GOAL_TEXT,
    )

    ordered_steps = first["guided_transaction"]["ordered_steps"]
    assert [step["id"] for step in ordered_steps[:4]] == [
        "inspect_connection",
        "connect_if_needed",
        "bind_thread_identity",
        "plan_ranked_todos",
    ]
    bind_step = ordered_steps[2]
    assert bind_step["must_stop_on_failure"] is True
    assert bind_step["result_contract"]["required_result"] == {
        "ok": True,
        "global_sync": {"ok": True},
        "registration_readback": {"verified": True},
    }

    output = io.StringIO()
    bind_argv = shlex.split(bind_step["command"])
    assert bind_argv[bind_argv.index("--runtime-root") + 1] == str(runtime)
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(bind_argv[1:])
    assert exit_code == 0, output.getvalue()

    second = _start_network_goal(
        project,
        agent_id=None,
        thread_id="thread-first-selection",
        host_surface="codex-app",
        goal_text="continue the same task",
    )
    assert second["agent_id"] == AGENT_ID
    assert second["thread_agent_binding"]["status"] == "bound"
    assert second["command_pack"]["commands"]["goal_start_bind_thread"] is None
    assert "bind_thread_identity" not in {
        step["id"] for step in second["guided_transaction"]["ordered_steps"]
    }


def test_start_goal_cli_preserves_explicit_runtime_root_in_registration_command(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    source_registry = project / ".loopx" / "registry.json"
    runtime = project / "explicit-runtime"
    runtime.mkdir()
    source_payload = json.loads(source_registry.read_text(encoding="utf-8"))
    source_payload["goals"][0]["coordination"]["registered_agents"] = []
    source_registry.write_text(
        json.dumps(source_payload, indent=2) + "\n",
        encoding="utf-8",
    )
    global_payload = {
        **source_payload,
        "registry_role": "global-local",
        "common_runtime_root": str(runtime),
    }
    global_payload["goals"][0]["source_registry"] = str(source_registry)
    global_registry = runtime / "registry.global.json"
    global_registry.write_text(
        json.dumps(global_payload, indent=2) + "\n",
        encoding="utf-8",
    )

    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        exit_code = cli_main(
            [
                "--runtime-root",
                "explicit-runtime",
                "--format",
                "json",
                "start-goal",
                "--guided",
                "--project",
                str(project),
                "--goal-id",
                GOAL_ID,
                "--agent-id",
                "explicit-runtime-agent",
                "--thread-id",
                "thread-explicit-runtime",
                "--host-surface",
                "codex-app",
                "--goal-text",
                GOAL_TEXT,
            ]
        )
    assert exit_code == 0, output.getvalue()

    payload = json.loads(output.getvalue())
    registration = payload["guided_transaction"]["identity_selection_gate"][
        "fresh_agent_registration"
    ]
    execute_args = shlex.split(registration["execute_command"])
    assert execute_args[execute_args.index("--runtime-root") + 1] == str(runtime)

    with contextlib.redirect_stdout(output):
        exit_code = cli_main(execute_args[1:])
    assert exit_code == 0, output.getvalue()

    registered_source = json.loads(source_registry.read_text(encoding="utf-8"))
    registered_global = json.loads(global_registry.read_text(encoding="utf-8"))
    assert registered_source["goals"][0]["coordination"]["registered_agents"] == [
        "explicit-runtime-agent"
    ]
    assert registered_global["goals"][0]["coordination"]["registered_agents"] == [
        "explicit-runtime-agent"
    ]


def test_dsh_native_start_goal_binds_the_exact_same_session_lane(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)

    payload = _start_network_goal(
        project,
        agent_id=AGENT_ID,
        thread_id="dsh-session-fixture",
        host_surface="deepseek-harness-native",
        goal_text=GOAL_TEXT,
    )

    assert payload["thread_id"] == "dsh-session-fixture"
    assert payload["thread_agent_binding"]["status"] == "missing"
    command_pack = payload["command_pack"]
    bind_command = command_pack["commands"]["goal_start_bind_thread"]
    assert "--host-surface deepseek-harness-native" in bind_command
    assert "--thread-id dsh-session-fixture" in bind_command
    activation = command_pack["host_loop_activation"]
    assert activation["activation_method"] == "same_session_plugin_driver"
    assert activation["host_mutation"]["host_loop_primitive"] == (
        "exact live Agent.followup"
    )


def test_cli_codex_app_fails_closed_when_codex_thread_runs_over_ssh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _write_connected_project(tmp_path)
    monkeypatch.setenv("CODEX_THREAD_ID", "thread-ssh-runtime")
    monkeypatch.setenv("SSH_CONNECTION", "client 1000 server 22")
    monkeypatch.setenv("SSH_CLIENT", "client 1000 22")

    wrong_exit_code, rejected = _invoke_start_goal_for_host(project, "codex-app")
    assert wrong_exit_code == 2
    assert rejected["ok"] is False
    assert rejected["error_code"] == "host_surface_environment_mismatch"
    assert rejected["blocked_by"] == "host_surface_environment_mismatch"
    assert rejected["safety_contract"] == {
        "writes_registry": False,
        "activates_host_loop": False,
    }
    assert rejected["host_surface_environment_gate"] == {
        "schema_version": "loopx_host_surface_environment_gate_v0",
        "state": "blocked",
        "requested_host_surface": "codex-app",
        "detected_runtime": "codex-app-over-ssh",
        "required_host_surface": "codex-app-ssh",
        "evidence_env_vars": ["CODEX_THREAD_ID", "SSH_CONNECTION", "SSH_CLIENT"],
    }

    correct_exit_code, accepted = _invoke_start_goal_for_host(
        project,
        "codex-app-ssh",
        include_detail=True,
    )
    assert correct_exit_code == 0
    activation = accepted["command_pack"]["host_loop_activation"]
    assert activation["activation_method"] == "set_visible_goal"
    thin_prompt_command = activation["commands"]["heartbeat_prompt"]
    assert "--thin" in thin_prompt_command
    assert "--runtime-profile codex_app_ssh_goal" in thin_prompt_command
    assert "--codex-app" not in thin_prompt_command


@pytest.mark.parametrize(
    ("raw_arguments", "expected_error"),
    [
        ("--new-peer", "must contain goal text after --new-peer"),
        (
            f"--new-peer --new-peer {GOAL_TEXT}",
            "duplicate leading --new-peer switch",
        ),
        ("--new-peer-extra " + GOAL_TEXT, "malformed leading --new-peer"),
    ],
)
def test_cli_rejects_ambiguous_new_peer_slash_arguments(
    tmp_path: Path,
    raw_arguments: str,
    expected_error: str,
) -> None:
    project = _write_connected_project(tmp_path)

    exit_code, payload = _invoke_start_goal_with_slash_arguments(
        project,
        raw_arguments,
    )

    assert exit_code == 2
    assert payload["ok"] is False
    assert expected_error in payload["error"]


def test_projection_preserves_multi_goal_selection_actions(tmp_path: Path) -> None:
    project = _write_connected_project(tmp_path)
    registry_path = project / ".loopx" / "registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    second_goal_id = "guided-projection-second-goal"
    second_state = (
        project / ".codex" / "goals" / second_goal_id / "ACTIVE_GOAL_STATE.md"
    )
    second_state.parent.mkdir(parents=True)
    second_state.write_text("# Second Active Goal State\n", encoding="utf-8")
    registry["goals"].append(
        {
            "id": second_goal_id,
            "status": "active",
            "repo": str(project),
            "state_file": str(second_state.relative_to(project)),
            "coordination": {
                "agent_model": "peer_v1",
                "registered_agents": ["codex-guided-second"],
            },
        }
    )
    registry_path.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")

    common = {
        "project": project,
        "goal_id": None,
        "agent_id": None,
        "cli_bin": "loopx",
        "host_surface": "codex-app",
        "goal_text": GOAL_TEXT,
        "available_capabilities": ["network"],
        "capability_route": "issue-fix",
    }
    compact = build_start_goal_guided_packet(
        **common,
        include_command_pack_detail=False,
    )
    detailed = build_start_goal_guided_packet(
        **common,
        include_command_pack_detail=True,
    )

    assert compact["guided_transaction"]["blocked_by"] == "goal_selection"
    assert [step["id"] for step in compact["guided_transaction"]["ordered_steps"]] == [
        "inspect_connection",
        "select_goal",
    ]
    assert compact["command_pack"]["host_loop_activation"] == {
        "activation_state": "goal_selection_required",
        "activation_allowed": False,
        "activation_required_after_todo_write": False,
        "host_surface": None,
        "activation_method": None,
    }
    assert _host_shadow_document(compact) == _host_shadow_document(detailed)
    for choice in compact["goal_selection_gate"]["choices"]:
        assert "--capability-route issue-fix" in choice["rerun_command"]
    assert "--capability-route issue-fix" in compact["command_pack"][
        "detail_command"
    ]


def test_guided_start_uses_one_registry_version_for_goal_selection(tmp_path: Path, monkeypatch) -> None:
    project = _write_connected_project(tmp_path)
    registry_path = project / ".loopx" / "registry.json"
    single_goal = registry_path.read_bytes()
    initial = json.loads(single_goal)
    second_goal_id = "guided-projection-second-goal"
    initial["goals"].append({**initial["goals"][0], "id": second_goal_id})
    registry_path.write_text(json.dumps(initial), encoding="utf-8")
    replacement = registry_path.with_name("registry.next")
    replacement.write_bytes(single_goal)
    load_registry = command_pack_module.load_registry

    def replace_after_first_read(path, **kwargs):
        document = load_registry(path, **kwargs)
        if path == registry_path and replacement.exists():
            replacement.replace(registry_path)
        return document

    monkeypatch.setattr(command_pack_module, "load_registry", replace_after_first_read)

    def preview():
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            assert cli_main([
                "--registry", str(registry_path), "--runtime-root", str(tmp_path / "runtime"),
                "--format", "json", "start-goal", "--guided", "--project", str(project),
                "--host-surface", "codex-app", "--thread-id", "snapshot-thread", "--goal-text", GOAL_TEXT,
            ]) == 0
        return json.loads(stdout.getvalue())

    first = preview()
    assert first["guided_transaction"]["blocked_by"] == "goal_selection"
    assert [choice["goal_id"] for choice in first["goal_selection_gate"]["choices"]] == [GOAL_ID, second_goal_id]
    assert first["agent_id"] is None
    assert registry_path.read_bytes() == single_goal

    next_preview = preview()
    assert next_preview["goal_id"] == GOAL_ID
    assert "goal_selection_gate" not in next_preview["guided_transaction"]


def test_start_goal_keeps_the_requested_linked_worktree(
    tmp_path: Path,
    monkeypatch,
) -> None:
    primary = tmp_path / "primary"
    primary.mkdir()
    subprocess.run(["git", "init"], cwd=primary, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "loopx@example.invalid"],
        cwd=primary,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "LoopX Test"],
        cwd=primary,
        check=True,
        capture_output=True,
    )
    (primary / "README.md").write_text("# primary\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "README.md"], cwd=primary, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=primary,
        check=True,
        capture_output=True,
    )

    worktree = tmp_path / "fresh-worktree"
    subprocess.run(
        ["git", "worktree", "add", "-b", "fresh-worktree", str(worktree)],
        cwd=primary,
        check=True,
        capture_output=True,
    )

    old_goal_id = "old-primary-goal"
    primary_registry = primary / ".loopx" / "registry.json"
    primary_registry.parent.mkdir(parents=True)
    old_goal = {
        "id": old_goal_id,
        "status": "active",
        "repo": str(primary),
        "state_file": f".codex/goals/{old_goal_id}/ACTIVE_GOAL_STATE.md",
    }
    primary_registry.write_text(
        json.dumps({"schema_version": "0.1", "goals": [old_goal]}, indent=2) + "\n",
        encoding="utf-8",
    )
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "registry.global.json").write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "goals": [
                    {
                        **old_goal,
                        "source_registry": str(primary_registry),
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_RUNTIME_ROOT", str(runtime))

    payload = build_start_goal_guided_packet(
        project=worktree,
        goal_id=None,
        agent_id=None,
        cli_bin="loopx",
        host_surface="ark-managed-agent",
        goal_text=GOAL_TEXT,
        available_capabilities=["network"],
    )

    assert Path(payload["project"]).resolve() == worktree.resolve()
    assert payload["goal_id"] == "fresh-worktree-goal"
    alias = payload["project_connection"]["canonical_project_alias"]
    assert alias["applied"] is False
    assert alias["kind"] == "exact_project_route"
    connect_command = payload["command_pack"]["commands"][
        "goal_start_connect_if_needed"
    ]
    assert str(worktree.resolve()) in connect_command
    assert old_goal_id not in json.dumps(payload)


def test_cli_without_host_returns_read_only_host_selection_gate(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    base_args = [
        "--format",
        "json",
        "start-goal",
        "--guided",
        "--project",
        str(project),
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--goal-text",
        GOAL_TEXT,
        "--capability-route",
        "issue-fix",
    ]

    compact_output = io.StringIO()
    with contextlib.redirect_stdout(compact_output):
        exit_code = cli_main(
            base_args
        )

    assert exit_code == 0
    payload = json.loads(compact_output.getvalue())
    assert payload["guided_transaction"]["blocked_by"] == "host_surface_selection"
    assert payload["safety_contract"]["writes_registry"] is False
    choices = payload["host_surface_selection_gate"]["choices"]
    assert [choice["host_surface"] for choice in choices] == [
        "codex-app",
        "trae_app",
        "codex-app-ssh",
        "codex-cli-tui",
        "claude-code",
        "shell",
        "other-agent",
    ]
    gate = payload["host_surface_selection_gate"]
    assert gate["choice_projection"] == "compact"
    assert gate["omitted_choice_count"] == 14
    assert "--include-command-pack-detail" in gate["full_choices_detail_command"]
    assert payload["packet_summary"]["compatibility"]["compact_projection_default"] is True
    assert "Choose Where This Agent Runs" in payload["message"]
    assert "Need another host (14 more)?" in payload["message"]

    detailed_output = io.StringIO()
    with contextlib.redirect_stdout(detailed_output):
        detailed_exit = cli_main([*base_args, "--include-command-pack-detail"])
    assert detailed_exit == 0
    detailed = json.loads(detailed_output.getvalue())
    full_choices = detailed["host_surface_selection_gate"]["choices"]
    assert [choice["host_surface"] for choice in full_choices] == [
        "codex-app",
        "trae_app",
        "codex-app-ssh",
        "codex-ide-plugin",
        "codex-cli-tui",
        "claude-code",
        "opencode",
        "opencode2",
        "traex-cli",
        "pi",
        "gemini-cli",
        "cursor-agent",
        "zcode",
        "agy",
        "antigravity-app",
        "kiro-cli",
        "deepseek-harness",
        "deepseek-harness-native",
        "ark-managed-agent",
        "shell",
        "other-agent",
    ]
    assert detailed["host_surface_selection_gate"]["choice_projection"] == "complete"
    assert detailed["host_surface_selection_gate"]["omitted_choice_count"] == 0
    ide = next(
        choice
        for choice in full_choices
        if choice["host_surface"] == "codex-ide-plugin"
    )
    assert "--host-surface codex-ide-plugin" in ide["rerun_command"]
    assert "--capability-route issue-fix" in ide["rerun_command"]


@pytest.mark.parametrize(
    ("raw_arguments", "extra_args", "expected_error"),
    [
        (
            "Fix the selected public issue.",
            ["--capability-route", "issue-fix"],
            "cannot be combined with --capability-route",
        ),
        (
            "--capability-route unknown Fix the selected public issue.",
            [],
            "unsupported --capability-route; expected one of: issue-fix",
        ),
        (
            "--capability-route issue-fix",
            [],
            "must contain goal text after --capability-route",
        ),
    ],
)
def test_cli_rejects_ambiguous_or_unsupported_slash_route_input(
    tmp_path: Path,
    raw_arguments: str,
    extra_args: list[str],
    expected_error: str,
) -> None:
    project = _write_connected_project(tmp_path)
    exit_code, payload = _invoke_ark_start_goal_cli(
        project,
        "--slash-command-arguments",
        raw_arguments,
        *extra_args,
    )

    assert exit_code == 2
    assert payload["ok"] is False
    assert expected_error in payload["error"]


def test_ark_managed_agent_plans_todos_before_one_shot_goal_activation(
    tmp_path: Path,
) -> None:
    project = _write_connected_project(tmp_path)
    payload = build_start_goal_guided_packet(
        project=project,
        goal_id=GOAL_ID,
        agent_id=AGENT_ID,
        cli_bin="loopx",
        host_surface="ark-managed-agent",
        goal_text=GOAL_TEXT,
        available_capabilities=["network"],
    )

    ordered_step_ids = [
        step["id"] for step in payload["guided_transaction"]["ordered_steps"]
    ]
    activation = payload["command_pack"]["host_loop_activation"]
    inspect_step = payload["guided_transaction"]["ordered_steps"][0]
    connect_step = payload["guided_transaction"]["ordered_steps"][1]

    assert ordered_step_ids.index("write_ordered_todos") < ordered_step_ids.index(
        "activate_host_loop"
    )
    assert inspect_step["command_source"] == "#/command_pack/canonical_cli_command"
    inspect_command = payload["command_pack"]["canonical_cli_command"]
    assert "--host-surface ark-managed-agent" in inspect_command
    assert "--available-capability network" in inspect_command
    assert f"--goal-text '{GOAL_TEXT}'" in inspect_command
    connect_command = connect_step["command"]
    assert "\n" in connect_command
    assert f"--objective {shlex.quote(GOAL_TEXT)}" in connect_command
    actionable_connect_command = (
        f"cd {shlex.quote(str(project))} && loopx bootstrap"
        " --project ."
        f" --goal-id {GOAL_ID}"
        f" --objective {shlex.quote(GOAL_TEXT)}"
        " --adapter-kind read_only_project_map_v0"
        " --adapter-status connected-read-only"
    )
    assert actionable_connect_command in payload["message"]
    assert "preview the issue-fix route before todo writeback" not in payload["message"]
    assert activation["agent_type"] == "ark-managed-agent"
    assert activation["host_surface"] == "ark_managed_agent_goal_mode"
    assert activation["activation_method"] == "submit_goal_once"
    assert activation["host_mutation"]["transport_contract"] == "goal_prompt_v0"
    assert activation["host_mutation"]["prompt_field"] == "task_body"
    assert "--runtime-profile ark_managed_agent_goal" in (
        activation["commands"]["heartbeat_prompt"]
    )


def _runnable_todo_add_argv(command_template: str) -> list[str]:
    """Drop the documented optional span so the template can be parsed as argv."""
    tokens = shlex.split(command_template)
    assert tokens[0] == "loopx"
    argv: list[str] = []
    inside_optional = False
    for token in tokens[1:]:
        if inside_optional:
            inside_optional = not token.endswith("]")
            continue
        if token.startswith("["):
            inside_optional = not token.endswith("]")
            continue
        argv.append(token)
    return argv


def _write_connected_project_with_todos(
    root: Path,
    *,
    todos_body: str,
) -> Path:
    return _write_connected_project(root, todos_body=todos_body)


def _write_connected_project_with_runnable_agent_todo(root: Path) -> Path:
    return _write_connected_project_with_todos(
        root,
        todos_body=(
            "- [ ] [P1] continue the scheduler coverage fix\n"
            "  <!-- loopx:todo status=open task_class=advancement_task "
            f"claimed_by={AGENT_ID} todo_id=todo_3586abcd0001 -->"
        ),
    )


def test_guided_takeover_with_runnable_frontier_projects_todo_delta(
    tmp_path: Path,
) -> None:
    project = _write_connected_project_with_runnable_agent_todo(tmp_path)
    payload = _build(project, include_detail=False)
    steps = payload["guided_transaction"]["ordered_steps"]
    step_ids = [step["id"] for step in steps]
    assert "write_ordered_todos" not in step_ids
    assert "plan_ranked_todos" not in step_ids
    assert "compare_planned_todos_with_frontier" in step_ids
    delta = next(step for step in steps if step["id"] == "apply_todo_delta")
    assert delta["kind"] == "operator_or_agent_actions"
    assert "reuse" in delta["todo_delta"]["rule"]
    todo_delta = delta["todo_delta"]
    assert "reuse" in todo_delta["rule"]
    assert any("scheduler coverage fix" in str(item) for item in todo_delta["frontier"])
    # add_new remains available as an explicit, template-backed escape hatch.
    add_args = build_parser().parse_args(
        _runnable_todo_add_argv(delta["add_new_command_template"])
    )
    validate_shared_todo_options(add_args)
    validate_todo_add_options(add_args)
    # The takeover continues through the normal refresh/host-loop/quota tail.
    assert step_ids.index("apply_todo_delta") < step_ids.index("read_back_authored_todos") < step_ids.index("refresh_state")
    assert "quota_guard" in step_ids
    rendered = command_pack_module.render_start_goal_guided_markdown(payload)
    assert "apply_todo_delta" in rendered
    assert "reuse" in rendered
    assert "todo_delta:" in rendered
    readback = next(step for step in steps if step["id"] == "read_back_authored_todos")
    assert readback["command_template"] in rendered
    assert "todo_detail_projection.source_complete=true" in rendered


def _write_connected_project_with_blocked_agent_todo(root: Path) -> Path:
    return _write_connected_project_with_todos(
        root,
        todos_body=(
            "- [ ] [P1] continue the scheduler coverage fix\n"
            "  <!-- loopx:todo status=blocked task_class=advancement_task "
            f"claimed_by={AGENT_ID} todo_id=todo_3586bbbb0001 -->"
        ),
    )


def _write_connected_project_with_peer_claimed_agent_todo(root: Path) -> Path:
    return _write_connected_project_with_todos(
        root,
        todos_body=(
            "- [ ] [P1] peer agent release work\n"
            "  <!-- loopx:todo status=open task_class=advancement_task "
            "claimed_by=peer-agent-3586 todo_id=todo_3586cccc0001 -->"
        ),
    )


def test_guided_takeover_filters_out_peer_claimed_todos_from_frontier(
    tmp_path: Path,
) -> None:
    project = _write_connected_project_with_todos(
        tmp_path,
        todos_body=(
            "- [ ] [P1] own advancement task\n"
            "  <!-- loopx:todo status=open task_class=advancement_task "
            f"claimed_by={AGENT_ID} todo_id=todo_3586own0001 -->\n"
            "- [ ] [P1] peer advancement task\n"
            "  <!-- loopx:todo status=open task_class=advancement_task "
            "claimed_by=peer-agent-3586 todo_id=todo_3586peer0001 -->"
        ),
    )
    payload = _build(project, include_detail=False)
    steps = payload["guided_transaction"]["ordered_steps"]
    delta = next(step for step in steps if step["id"] == "apply_todo_delta")
    todo_delta = delta["todo_delta"]
    assert todo_delta["runnable_frontier_count"] == 1
    assert any("own advancement task" in str(item) for item in todo_delta["frontier"])
    assert not any("peer advancement task" in str(item) for item in todo_delta["frontier"])


def _write_connected_project_with_open_blocker_agent_todo(root: Path) -> Path:
    return _write_connected_project_with_todos(
        root,
        todos_body=(
            "- [ ] [P0] investigate rate limit blocker\n"
            "  <!-- loopx:todo status=open task_class=blocker "
            f"claimed_by={AGENT_ID} todo_id=todo_3586blk0001 -->"
        ),
    )


def test_guided_takeover_with_resume_blocked_advancement_todo_keeps_unconditional_authoring(
    tmp_path: Path,
) -> None:
    # An open advancement Todo whose resume_when dependency is not satisfied
    # is not yet runnable (resume_ready=false): takeover must fail closed to
    # unconditional planning rather than projecting a premature delta.
    project = _write_connected_project_with_todos(
        tmp_path,
        todos_body=(
            "- [ ] [P1] resume-blocked advancement task\n"
            "  <!-- loopx:todo status=open task_class=advancement_task "
            f"claimed_by={AGENT_ID} resume_when=todo_done:todo_missing "
            "todo_id=todo_3586res0001 -->"
        ),
    )
    payload = _build(project, include_detail=False)
    step_ids = [step["id"] for step in payload["guided_transaction"]["ordered_steps"]]
    assert "write_ordered_todos" in step_ids
    assert "plan_ranked_todos" in step_ids
    assert "apply_todo_delta" not in step_ids


def test_guided_takeover_with_resume_ready_advancement_todo_projects_todo_delta(
    tmp_path: Path,
) -> None:
    # Once the resume_when prerequisite is completed (resume_ready=true), the
    # advancement Todo is actionable-open and enters the runnable frontier.
    project = _write_connected_project_with_todos(
        tmp_path,
        todos_body=(
            "- [x] [P1] prerequisite task\n"
            "  <!-- loopx:todo status=done task_class=advancement_task "
            f"claimed_by={AGENT_ID} todo_id=todo_3586prereq0001 -->\n"
            "- [ ] [P1] resume-ready advancement task\n"
            "  <!-- loopx:todo status=open task_class=advancement_task "
            f"claimed_by={AGENT_ID} resume_when=todo_done:todo_3586prereq0001 "
            "todo_id=todo_3586res0002 -->"
        ),
    )
    payload = _build(project, include_detail=False)
    steps = payload["guided_transaction"]["ordered_steps"]
    step_ids = [step["id"] for step in steps]
    assert "write_ordered_todos" not in step_ids
    assert "plan_ranked_todos" not in step_ids
    assert "compare_planned_todos_with_frontier" in step_ids
    delta = next(step for step in steps if step["id"] == "apply_todo_delta")
    todo_delta = delta["todo_delta"]
    assert todo_delta["runnable_frontier_count"] == 1
    assert any("resume-ready advancement task" in str(item) for item in todo_delta["frontier"])
