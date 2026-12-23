"""Generated host commands keep the selected authority, including from another cwd."""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import test_quota_settlement_cli as cli
import test_quota_authority_settlement_journey as journey

from loopx.heartbeat_prompt import (
    build_heartbeat_prompt,
    build_heartbeat_prompt_error_payload,
    render_heartbeat_prompt_markdown,
)
from loopx.control_plane.heartbeat.budget import build_interface_budget
from loopx.control_plane.quota.settlement import read_heartbeat_settlement
from loopx import project_prompt


@pytest.mark.parametrize("raw", [
    '{"delivery_allowed":true}', '{"agent_scopes":"scope"}', '{"permission_rule":false}',
])
def test_caller_guidance_rejects_authority_fields_and_malformed_values(raw):
    from loopx.control_plane.heartbeat.agent import parse_heartbeat_guidance

    with pytest.raises(ValueError):
        parse_heartbeat_guidance(raw)


def _route(command: str, registry: Path, runtime: Path) -> None:
    argv = shlex.split(command)
    assert argv.count("--registry") == 1
    assert argv[argv.index("--registry") + 1] == str(registry)
    assert argv[argv.index("--runtime-root") + 1] == str(runtime)


def test_budget_normalizes_shell_quoted_registry_before_goal_substrings():
    # The raw route must still exceed thin's current allowance before normalization.
    registry = "/fixture/route-fixture's authority/" + "long-directory/" * 400 + "registry.json"
    body = "loopx --registry " + shlex.quote(registry) + " quota should-run --goal-id route-fixture"
    budget = build_interface_budget(
        task_body=body, goal_id="route-fixture", active_state="/fixture/state.md",
        registry_path=registry, thin=True,
    )
    assert budget["char_count"] == len(body) > budget["max_chars"]
    expected = "loopx --registry <REGISTRY_PATH> quota should-run --goal-id <GOAL_ID>"
    assert budget["budget_char_count"] == len(expected)
    assert budget["within_budget"] is True


@pytest.mark.parametrize("windows_shell", [False, True])
def test_budget_normalizes_complete_nested_routes_before_goal_substrings(monkeypatch, windows_shell):
    monkeypatch.setattr(project_prompt, "_is_windows_host", lambda: windows_shell)
    runtime = "/fixture/route-fixture's runtime/" + "long-directory/" * 300
    registry = runtime + "registry.json"
    active_state = runtime + "goals/route-fixture/ACTIVE_GOAL_STATE.md"
    body = " ".join((
        "loopx --runtime-root", project_prompt.shell_arg_for_host(runtime),
        "--registry", project_prompt.shell_arg_for_host(registry),
        "heartbeat-prompt --active-state", project_prompt.shell_arg_for_host(active_state),
        "--goal-id route-fixture",
    ))
    budget = build_interface_budget(
        task_body=body, goal_id="route-fixture", active_state=active_state,
        registry_path=registry, runtime_root=runtime, thin=True,
    )
    expected = ("loopx --runtime-root <RUNTIME_ROOT> --registry <REGISTRY_PATH> "
                "heartbeat-prompt --active-state <ACTIVE_STATE> --goal-id <GOAL_ID>")
    assert budget["budget_char_count"] == len(expected)
    assert budget["char_count"] == len(body) > budget["max_chars"]
    assert budget["within_budget"] is True
    # Unknown paths and authored text still count; no generic path scrubber.
    undeclared = build_interface_budget(
        task_body=body, goal_id="route-fixture", active_state="/other/state.md",
        registry_path="/other/registry.json", runtime_root="/other/runtime", thin=True,
    )
    assert undeclared["budget_char_count"] > undeclared["max_chars"]
    assert undeclared["within_budget"] is False


def test_long_selected_routes_cannot_waive_native_goal_host_transport_limit():
    runtime = "/fixture/" + "long-directory/" * 100
    with pytest.raises(ValueError, match="4000"):
        build_heartbeat_prompt(
            goal_id="route-fixture", runtime_root=runtime,
            registry_path=runtime + "registry.json", thin=True,
            runtime_profile="codex_app_ssh_goal", reward_memory_enabled=False,
        )


@pytest.mark.parametrize("windows_shell", [False, True])
def test_regeneration_replays_explicit_rules_as_literal_arguments(tmp_path, monkeypatch, windows_shell):
    monkeypatch.setattr(project_prompt, "_is_windows_host", lambda: windows_shell)
    # A rule can begin with a dash or contain an apostrophe.
    permission = "--only use the owner's fixture"
    material = "Keep $(fixture) as text."
    opts = dict(goal_id="route-fixture", registry_path=tmp_path / "registry.json",
                permission_rule=permission, material_queue_rule=material)
    prompt = build_heartbeat_prompt(**opts, full=True, runtime_profile="codex_app_heartbeat")
    failure = build_heartbeat_prompt_error_payload(**opts, error="fixture")
    for source in (prompt, failure):
        for name in ("expanded", "compact", "brief", "thin"):
            command = source[f"{name}_prompt_command"]
            if windows_shell:
                assert "'--permission-rule=--only use the owner''s fixture'" in command
                assert "'--material-rule=Keep $(fixture) as text.'" in command
            else:
                argv = shlex.split(command)
                assert f"--permission-rule={permission}" in argv
                assert f"--material-rule={material}" in argv

    default = build_heartbeat_prompt(goal_id="route-fixture", full=True)
    assert "--permission-rule" not in default["thin_prompt_command"]
    assert "--material-rule" not in default["thin_prompt_command"]


def _extract_commonmark_code_spans(text: str) -> list[str]:
    """Parse CommonMark inline code spans (spec section 6.1) from a single line."""
    spans: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "`":
            i += 1
            continue
        open_end = i
        while open_end < n and text[open_end] == "`":
            open_end += 1
        tick_len = open_end - i
        j = open_end
        closing_start = -1
        while j < n:
            if text[j] == "`":
                close_end = j
                while close_end < n and text[close_end] == "`":
                    close_end += 1
                if close_end - j == tick_len:
                    closing_start = j
                    break
                j = close_end
            else:
                j += 1
        if closing_start == -1:
            i = open_end
            continue
        content = text[open_end:closing_start]
        if len(content) >= 2 and content.startswith(" ") and content.endswith(" ") and content.strip():
            content = content[1:-1]
        spans.append(content)
        i = closing_start + tick_len
    return spans


@pytest.mark.parametrize("mode", ["full", "compact", "brief", "thin"])
def test_markdown_regeneration_commands_do_not_split_on_backticks(tmp_path, mode):
    permission = "Only read `public` input files."
    material = "Keep ``code`` and ````fence```` intact."
    registry = tmp_path / "registry.json"
    runtime = tmp_path / "runtime"
    payload = build_heartbeat_prompt(
        goal_id="route-fixture",
        registry_path=registry,
        runtime_root=runtime,
        permission_rule=permission,
        material_queue_rule=material,
        **{mode: True},
    )
    rendered = render_heartbeat_prompt_markdown(payload)

    # Outer task-body fence must be wider than any inner backtick run (including ````).
    fence_match = re.search(r"^(`{4,})text\n(.*?)\n\1$", rendered, flags=re.MULTILINE | re.DOTALL)
    assert fence_match is not None
    assert len(fence_match.group(1)) >= 5
    assert fence_match.group(2) == payload["task_body"]

    # Every Generator Inputs regeneration command line must parse as a single code span.
    expected_key = (
        "thin_prompt_command"
        if mode == "thin"
        else "brief_prompt_command"
        if mode == "brief"
        else "expanded_prompt_command"
    )
    command_lines = [
        line for line in rendered.splitlines() if line.startswith(f"- {expected_key}: ")
    ]
    assert len(command_lines) == 1
    spans = _extract_commonmark_code_spans(command_lines[0].split(": ", 1)[1])
    assert len(spans) == 1, command_lines[0]
    copied_command = spans[0]
    assert copied_command == payload[expected_key]

    # Replaying the copied command through argv must preserve both rules literally.
    argv = shlex.split(copied_command)
    assert f"--permission-rule={permission}" in argv
    assert f"--material-rule={material}" in argv

    # Brief and compact bodies embed an inline detail regeneration command too.
    if mode == "brief":
        detail_line = next(
            line for line in payload["task_body"].splitlines() if "heartbeat-prompt --compact" in line
        )
        detail_spans = _extract_commonmark_code_spans(detail_line)
        assert len(detail_spans) == 1, detail_line
        detail_argv = shlex.split(detail_spans[0])
        assert "--compact" in detail_argv
        assert f"--permission-rule={permission}" in detail_argv
        assert f"--material-rule={material}" in detail_argv
    elif mode == "compact":
        detail_line = next(
            line for line in payload["task_body"].splitlines() if line.startswith("Detail: ")
        )
        detail_spans = _extract_commonmark_code_spans(detail_line)
        assert detail_spans == [payload["expanded_prompt_command"]]

    # Error-recovery Markdown must also keep single code spans for backtick rules.
    error_payload = build_heartbeat_prompt_error_payload(
        goal_id="route-fixture",
        error="missing identity",
        registry_path=registry,
        runtime_root=runtime,
        permission_rule=permission,
        material_queue_rule=material,
        **{mode: True},
    )
    error_md = render_heartbeat_prompt_markdown(error_payload)
    error_keys = (
        ("thin_prompt_command",)
        if mode == "thin"
        else ("brief_prompt_command",)
        if mode == "brief"
        else ("expanded_prompt_command", "compact_prompt_command", "brief_prompt_command", "thin_prompt_command")
    )
    for key in error_keys:
        line = next(ln for ln in error_md.splitlines() if ln.startswith(f"- {key}: "))
        assert _extract_commonmark_code_spans(line.split(": ", 1)[1]) == [error_payload[key]]

    # Default rules without backticks preserve standard single-backtick spans.
    plain = render_heartbeat_prompt_markdown(
        build_heartbeat_prompt(goal_id="route-fixture", registry_path=registry, **{mode: True})
    )
    plain_line = next(ln for ln in plain.splitlines() if ln.startswith(f"- {expected_key}: "))
    assert plain_line.split(": ", 1)[1].startswith("`loopx ")
    assert not plain_line.split(": ", 1)[1].startswith("``")


@pytest.mark.parametrize("mode", ["full", "compact", "brief", "thin"])
def test_cli_markdown_copy_replay_preserves_backtick_rules_verbatim(tmp_path, mode):
    state = tmp_path / "STATE.md"
    state.write_text("# Fixture Goal\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({
            "common_runtime_root": str(runtime),
            "goals": [{"id": "route-fixture", "repo": str(tmp_path), "state_file": "STATE.md"}],
        }),
        encoding="utf-8",
    )
    permission = "Only read `public` input files."
    env = dict(os.environ, PYTHONPATH=str(cli.REPO_ROOT), HOME=str(tmp_path / "home"))
    first = subprocess.run(
        [
            sys.executable, "-m", "loopx.entrypoint",
            "--registry", str(registry), "--runtime-root", str(runtime),
            "heartbeat-prompt", f"--{mode}", "--goal-id", "route-fixture",
            "--permission-rule", permission,
        ],
        cwd=tmp_path, env=env, text=True, capture_output=True, check=False,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    expected_key = (
        "thin_prompt_command"
        if mode == "thin"
        else "brief_prompt_command"
        if mode == "brief"
        else "compact_prompt_command"
        if mode == "compact"
        else "expanded_prompt_command"
    )
    cmd_line = next(
        ln for ln in first.stdout.splitlines() if ln.startswith(f"- {expected_key}: ")
    )
    spans = _extract_commonmark_code_spans(cmd_line.split(": ", 1)[1])
    assert len(spans) == 1, cmd_line
    copied_argv = shlex.split(spans[0])
    assert copied_argv[0] == "loopx"
    assert f"--permission-rule={permission}" in copied_argv
    replayed = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *copied_argv[1:]],
        cwd=tmp_path, env=env, text=True, capture_output=True, check=False,
    )
    assert replayed.returncode == 0, replayed.stdout + replayed.stderr
    assert replayed.stdout == first.stdout


@pytest.mark.parametrize("mode", ["full", "compact", "brief", "thin"])
def test_prompt_and_recovery_commands_keep_explicit_route(tmp_path, mode):
    registry = tmp_path / "selected authority" / "registry.json"
    runtime = tmp_path / "selected runtime"
    payload = build_heartbeat_prompt(
        goal_id="route-fixture", registry_path=registry, runtime_root=runtime,
        cli_bin="/fixture tools/loopx", agent_id="worker-a", registered_agents=["worker-a"],
        available_capabilities=["shell", "external_evidence_poll"],
        runtime_profile="codex_app_heartbeat", **{mode: True},
    )
    for key in ("quota_guard_command", "quota_spend_command", "refresh_state_command",
                "progress_refresh_state_command", "pr_review_pre_quota_command",
                "expanded_prompt_command", "compact_prompt_command",
                "brief_prompt_command", "thin_prompt_command"):
        if key not in payload:
            continue  # thin intentionally omits redundant regeneration metadata
        _route(payload[key], registry, runtime)
        assert shlex.split(payload[key])[0] == "/fixture tools/loopx"
    assert '--turn-instance-id "${LOOPX_TURN:?}"' in payload["quota_guard_command"]
    error = build_heartbeat_prompt_error_payload(
        goal_id="route-fixture", error="synthetic missing registration",
        registry_path=registry, runtime_root=runtime,
    )
    assert error["ok"] is False
    assert error["quota_guard_command"] is None
    for key in ("expanded_prompt_command", "compact_prompt_command",
                "brief_prompt_command", "thin_prompt_command"):
        _route(error[key], registry, runtime)


@pytest.mark.parametrize("mode", ["full", "compact", "brief", "thin"])
def test_external_poll_opt_out_keeps_prequota_out_of_every_host_prompt(tmp_path, mode):
    payload = build_heartbeat_prompt(goal_id="route-fixture", registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path / "runtime", agent_id="worker-a", registered_agents=["worker-a"],
        available_capabilities=["filesystem_read", "filesystem_write", "shell"],
        runtime_profile="codex_app_heartbeat", **{mode: True})
    assert "heartbeat-prequota" not in payload["task_body"]
    assert payload.get("pr_review_pre_quota_command") is None


def _execute(argv: list[str], cwd: Path):
    env = dict(os.environ, PYTHONPATH=str(cli.REPO_ROOT))
    result = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--format", "json", *argv],
                            cwd=cwd, env=env, text=True, capture_output=True, check=False)
    assert result.stdout, result.stderr
    payload = json.loads(result.stdout)
    # Progressive presentation retains the original decision behind a private,
    # digest-bound capture. Read it without repeating admission or changing the
    # generated command whose authority route this journey verifies.
    from loopx.control_plane.turn_driver.decision_capture import (
        read_context_capture_file, read_context_read_reference,
    )
    if payload.get("schema_version") == "context_capture_navigation_v1":
        _, reference = read_context_read_reference(payload["recovery"]["reference_file"])
        assert "selection" not in reference
        payload = read_context_capture_file(reference["path"], reference["sha256"], private=True)[2]
    elif isinstance(payload.get("captured_decision"), dict):
        reference = payload["captured_decision"]
        payload = read_context_capture_file(reference["path"], reference["sha256"], private=True)[2]
    return result.returncode, payload


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_prompt_and_bootstrap_measure_the_selected_routes(tmp_path, provider):
    measured = {}
    for name in ("public-route", "public-route-" + "x" * 120):
        project, runtime, registry, state, _ = journey._source(tmp_path / name, provider=provider)
        for bootstrap in (False, True):
            code, prompt = _execute([
                "--registry", str(registry), "--runtime-root", str(runtime), "heartbeat-prompt",
                "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
                "--active-state", str(state), "--codex-app", "--brief",
                *(["--bootstrap"] if bootstrap else []),
            ], project)
            assert code == 0 and prompt["ok"], prompt
            budget = prompt["interface_budget"]
            body = prompt["task_body"]
            assert budget["char_count"] == len(body)
            assert budget["within_budget"] is True
            measured[name, bootstrap] = budget
            if bootstrap:
                command = shlex.split(body.split("```sh\n", 1)[1].split("\n```", 1)[0])
                assert "--bootstrap" not in command
                _route(shlex.join(command), registry, runtime)
            else:
                _route(prompt["quota_guard_command"], registry, runtime)
        assert cli._spend_run_count(runtime) == 0
    for bootstrap in (False, True):
        short, long = (measured[name, bootstrap] for name in (
            "public-route", "public-route-" + "x" * 120,
        ))
        assert short["budget_char_count"] == long["budget_char_count"]
        assert short["char_count"] < long["char_count"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_generated_guard_selection_and_settlement_ignore_conflicting_cwd_registry(tmp_path, provider):
    project, runtime, original, _, _ = journey._source(tmp_path, provider=provider)
    registry = tmp_path / "selected authority's directory" / "registry.json"
    registry.parent.mkdir()
    registry.write_text(original.read_text())
    conflict = json.loads(original.read_text())
    conflict["goals"][0]["coordination"]["registered_agents"] = ["another-worker"]
    original.write_text(json.dumps(conflict))
    code, remembered = _execute([
        "--registry", str(registry), "--runtime-root", str(runtime),
        "semantic-preference", "agent", "remember",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--key", "review.collaboration", "--statement", "Use the designated reviewer.",
        "--source-ref", "owner-message-1", "--source-quote", "Use the designated reviewer.",
        "--expected-revision", "none", "--operation-id", "remember-1", "--execute",
    ], project)
    assert code == 0 and remembered["status"] == "applied", remembered
    policy = "Keep {todo_id} and the owner's sample."
    guidance = {"agent_scopes": ["Only sample files."], "permission_rule": policy}
    code, prompt = _execute([
        "--registry", str(registry), "--runtime-root", str(runtime), "heartbeat-prompt",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, "--codex-app", "--full",
        "--turn-instance-id", cli.TURN_ID, "--agent-scope", "Only sample files.", "--permission-rule", policy,
    ], project)
    assert code == 0, prompt
    _route(prompt["quota_guard_command"], registry, runtime)
    guard_argv = shlex.split(prompt["quota_guard_command"])[1:]
    guard_argv = [cli.TURN_ID if arg == "${LOOPX_TURN:?}" else arg for arg in guard_argv]
    # No test harness adds the registry/runtime or a missing Turn identity.
    code, unbound = _execute(guard_argv, project)
    assert code == 0, unbound
    channel = unbound["interaction_contract"]["cli_channel"]
    selection = (channel["selection_command"]["route_prefix"] + " "
                 + channel["selection_command"]["command_args_template"])
    _route(selection, registry, runtime)
    # Rejected selection's reentry also keeps the same route and Turn.
    rejected_argv = guard_argv + ["--todo-id", "todo_absent"]
    code, rejected = _execute(rejected_argv, project)
    assert code != 0 or rejected["interaction_contract"]["agent_channel"]["delivery_allowed"] is False
    recovery = rejected["interaction_contract"]["agent_channel"]["primary_action"]
    _route(recovery, registry, runtime)
    assert cli.TURN_ID in recovery
    recovery_words = shlex.split(recovery)
    encoded, = (word.split("=", 1)[1] for word in recovery_words if word.startswith("--heartbeat-guidance="))
    assert json.loads(encoded) == guidance

    code, guard = _execute(shlex.split(selection.replace("{todo_id}", cli.TODO_ID))[1:], project)
    assert code == 0, guard
    assert guard["selected_todo"]["todo_id"] == cli.TODO_ID
    work_context = guard["interaction_contract"]["agent_channel"]["work_context"]
    assert work_context["caller_guidance"] == guidance
    preference = next(source for source in work_context["sources"]
                      if source.get("kind") == "agent_preferences")
    assert preference["content"]["current"]["items"][0]["statement"] == "Use the designated reviewer."
    assert not any(read.get("kind") == "agent_preferences"
                   for read in guard["interaction_contract"]["agent_channel"]["required_reads"])
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    # A later no-argument reentry must retain the original choice and authority.
    code, guard = _execute(guard_argv, project)
    assert code == 0, guard
    assert guard["heartbeat_receipt"]["settlement_identity"] == identity
    channel = guard["interaction_contract"]["cli_channel"]
    for command in channel["next_cli_actions"]:
        if command.startswith("loopx "):
            _route(command, registry, runtime)
    plan = channel["settlement_plan"]
    for step in plan["ordered_steps"]:
        if isinstance(step, dict) and isinstance(step.get("command_template"), str):
            _route(step["command_template"], registry, runtime)
    assert cli._spend_run_count(runtime) == 0

    assert plan["schema_version"] == "quota_settlement_plan_v2"
    refresh = next(c for c in channel["next_cli_actions"] if "refresh-state" in c)
    replacements = {
        "<validated_progress>": "validated_progress", "<scale>": "implementation",
        "<outcome>": "outcome_progress",
    }
    for placeholder, value in replacements.items():
        refresh = refresh.replace(placeholder, value)
    refresh_args = shlex.split(refresh)[1:] + [
        "--vision-state", "vision_on_track",
        "--vision-summary", "Keep validating the selected work.",
        "--vision-acceptance", "The same Turn settles once against the selected authority.",
        "--no-global-sync", "--suppress-external-sinks",
    ]
    for replay in (False, True):
        code, refreshed = _execute(refresh_args, project)
        assert code == 0 and refreshed["settlement_result"]["ok"], refreshed
        assert refreshed["settlement_progress"]["state"] == "settled"
        assert [row["step_kind"] for row in refreshed["settlement_result"]["receipts"]] == [
            "validation", "durable_writeback", "quota_spend",
        ]
        assert refreshed.get("idempotent_replay", False) is replay
    assert cli._spend_run_count(runtime) == 1
    code, settled = _execute(guard_argv, project)
    assert code == 0 and settled["effective_action"] == "heartbeat_settled_skip", settled
    assert settled["heartbeat_receipt"]["settlement_identity"] == identity
    readback = read_heartbeat_settlement(
        runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID,
    )
    assert readback is not None and readback.replay_phase.value == "settled"


def test_invalid_selected_registry_does_not_fall_back_to_valid_local_roster(tmp_path):
    project, runtime, original = cli._write_fixture(tmp_path)
    registry = tmp_path / "selected authority" / "registry.json"
    registry.parent.mkdir()
    selected = json.loads(original.read_text())
    selected["goals"][0]["coordination"]["registered_agents"] = ["another-worker"]
    registry.write_text(json.dumps(selected))
    code, error = _execute([
        "--registry", str(registry), "--runtime-root", str(runtime), "heartbeat-prompt",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, "--codex-app", "--full",
    ], project)
    assert code != 0
    assert error["ok"] is False
    assert error["quota_guard_command"] is None
    _route(error["thin_prompt_command"], registry, runtime)
