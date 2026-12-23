"""Ordinary CI covers policy/transport; no test here invokes a model."""

import asyncio
from copy import deepcopy
import importlib.util
import json
import os
import shlex
import subprocess
from pathlib import Path
import sys

import pytest

from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("claude_release", REPO / "scripts/qualify-claude-goal-release.py")
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


def test_default_never_probes_or_calls_model(monkeypatch, capsys):
    def forbidden(*_):
        raise AssertionError("must not execute")
    monkeypatch.setattr(runner, "qualify", forbidden)
    monkeypatch.setattr(runner, "prerequisite_failure", forbidden)
    assert runner.main([]) == 0
    assert json.loads(capsys.readouterr().out)["model_executed"] is False
    assert runner.main(["--scenario", "replan"]) == 0
    assert json.loads(capsys.readouterr().out)["model_executed"] is False


def test_missing_environment_skips_but_attempted_failure_fails(monkeypatch, capsys):
    monkeypatch.setattr(runner, "prerequisite_failure", lambda _: "ark_api_key_unavailable")
    assert runner.main(["--release-live"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "skipped"
    monkeypatch.setattr(runner, "prerequisite_failure", lambda _: None)
    def failure(*_):
        raise RuntimeError("private sentinel must not reach public result")
    monkeypatch.setattr(runner, "qualify", failure)
    assert runner.main(["--release-live"]) == 1
    assert json.loads(capsys.readouterr().out) == {"status": "failed", "error_kind": "RuntimeError"}


def test_provider_binding_does_not_inherit_another_anthropic_account(monkeypatch, tmp_path):
    monkeypatch.setenv("ARK_API_KEY", "synthetic-ark-key")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "synthetic-other-provider-key")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://example.com")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "synthetic-oauth")
    env = runner.host_environment(tmp_path, tmp_path / "bin/loopx")
    assert env["ANTHROPIC_API_KEY"] == "synthetic-ark-key"
    assert env["ANTHROPIC_BASE_URL"] == runner.ARK_ANTHROPIC_BASE
    assert env["ANTHROPIC_MODEL"] == "doubao-seed-evolving"
    assert "ANTHROPIC_AUTH_TOKEN" not in env and "CLAUDE_CODE_OAUTH_TOKEN" not in env
    assert os.environ["ANTHROPIC_AUTH_TOKEN"] == "synthetic-other-provider-key"


def test_child_environment_allowlist_drops_unrelated_secrets_and_operator_home(monkeypatch, tmp_path):
    monkeypatch.setenv("ARK_API_KEY", "synthetic-provider-key")
    forbidden = ("GH_TOKEN", "DATABASE_URL", "CUSTOM_AUTH", "SSH_AUTH_SOCK",
                 "AWS_SECRET_ACCESS_KEY", "NODE_OPTIONS", "BASH_ENV", "CODEX_HOME")
    for key in forbidden:
        monkeypatch.setenv(key, "synthetic-unrelated-value")
    env = runner.host_environment(tmp_path, tmp_path / "bin/loopx")
    # Execute a real child, not just an assertion on a builder's keys.
    result = subprocess.run([sys.executable, "-c", "import os,json; print(json.dumps(dict(os.environ)))"],
                            env=env, capture_output=True, text=True, check=True)
    actual = json.loads(result.stdout)
    assert all(key not in actual for key in (*forbidden, "ARK_API_KEY"))
    assert actual["HOME"] == str(tmp_path / "home")
    assert actual["ANTHROPIC_API_KEY"] == "synthetic-provider-key"


def test_claude_loop_uses_current_contract_not_segment_or_empty_list_stop():
    from loopx.hosts.claude_goal_mode.scripts.goalmode_cmd import loop_execution_content, loop_md_content
    from loopx.control_plane.heartbeat.rules import SCOPE_BOUNDED_WORK_RULE

    bootstrap = loop_md_content("goal-a", "agent-a")
    assert "host_prompt" in bootstrap and "loopx:armed" in bootstrap
    assert "writeback/spend" not in bootstrap
    prompt = loop_execution_content("goal-a", "agent-a")
    assert SCOPE_BOUNDED_WORK_RULE in prompt
    assert "interaction_contract" in prompt and "notification" in prompt
    assert "ONE bounded segment" not in prompt and "no open todos remain" not in prompt
    assert "Complete only finished Todos, not partial work" in prompt
    assert 'agent_id="agent-a"' in prompt
    assert "That MCP operation owns writeback/spend" in prompt
    assert "successor_todo_ids" in prompt
    assert "unavailable/incomplete contract" in prompt


def test_host_timeout_fails_and_reaps_the_spawned_process(tmp_path, monkeypatch):
    original = subprocess.Popen
    children = []
    def capture(*args, **kwargs):
        child = original(*args, **kwargs)
        children.append(child)
        return child
    monkeypatch.setattr(runner.subprocess, "Popen", capture)
    with pytest.raises(subprocess.TimeoutExpired):
        runner.run_host([sys.executable, "-c", "import time; time.sleep(30)"],
                        cwd=tmp_path, env=dict(os.environ), timeout=0.1)
    assert len(children) == 1 and children[0].poll() is not None


def test_host_nonzero_is_not_reported_as_a_successful_model_turn(tmp_path):
    with pytest.raises(AssertionError, match="claude_host_failed"):
        runner.run_host([sys.executable, "-c", "raise SystemExit(2)"],
                        cwd=tmp_path, env=dict(os.environ), timeout=10)


@pytest.mark.parametrize("failed", [False, True])
@pytest.mark.parametrize("expected_todos", [None, {"todo_successor"}])
def test_mcp_oracle_requires_successful_transactions_not_only_invocations(failed, expected_todos):
    events = []
    for todo in sorted(runner.shared.TODOS if expected_todos is None else expected_todos):
        events.append({"message": {"content": [{"type": "tool_use", "id": todo,
            "name": "mcp__loopx__complete_task", "input": {"todo_id": todo}}]}})
        result = {"ok": not failed, "completed": True, "todo_id": todo,
                  "settlement": {"ok": not failed}}
        events.append({"message": {"content": [{"type": "tool_result", "tool_use_id": todo,
            "content": json.dumps({"result": json.dumps(result)})}]}})
    if failed:
        with pytest.raises(AssertionError, match="mcp_delivery_transactions_not_completed"):
            runner.verify_mcp_completions(events, expected_todos)
    else:
        runner.verify_mcp_completions(events, expected_todos)


def test_real_claude_stdio_mcp_binding_and_identity_gate(tmp_path):
    pytest.importorskip("mcp.server.fastmcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from loopx.hosts.claude_goal_mode.scripts.goalmode_cmd import write_loop_md

    project, _, launcher = runner.shared.setup(tmp_path)
    write_loop_md(project, runner.shared.GOAL, runner.shared.AGENT)
    state = project / "ACTIVE_GOAL_STATE.md"
    before = state.read_bytes()
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO / "loopx/hosts/claude_goal_mode/mcp/loopx_mcp.py")],
        cwd=str(project), env=runner.shared.host_environment(tmp_path, launcher),
    )
    async def exercise():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tools = await session.list_tools()
                assert {"host_prompt", "should_run", "claim_task", "complete_task"} <= {t.name for t in tools.tools}
                loaded = await session.call_tool("host_prompt", {})
                current = json.loads(loaded.content[0].text)
                assert current["ok"] and current["goal_id"] == runner.shared.GOAL
                assert current["agent_id"] == runner.shared.AGENT
                assert "complete_task" in current["task_body"]
                assert "call the bound LoopX `host_prompt`" not in current["task_body"]
                complete = next(t for t in tools.tools if t.name == "complete_task")
                assert "successor_todo_ids" in complete.inputSchema["properties"]
                assert "agent_vision" in complete.inputSchema["properties"]
                assert "review_task_vision" in {t.name for t in tools.tools}
                review = next(t for t in tools.tools if t.name == "review_task_vision")
                assert review.inputSchema["required"] == ["todo_id", "agent_id"]
                assert "read_context_id" in review.inputSchema["properties"]
                guard = await session.call_tool("should_run", {})
                payload = json.loads(guard.content[0].text)
                assert payload["ok"] is True and payload["selected_todo"]["todo_id"] == "todo_reducer"
                contract = payload["interaction_contract"]
                channel = contract["cli_channel"]
                assert channel["turn_binding_required"] is True
                assert payload["normal_delivery_allowed"] is False
                action, = channel["next_cli_actions"]
                argv = shlex.split(action)
                assert argv[argv.index("quota"):][:2] == ["quota", "should-run"]
                assert argv[argv.index("--turn-instance-id") + 1] == "<unique-work-iteration-id-reuse-on-retry>"
                assert contract["mcp_channel"]["delivery_executor"] == "complete_task"
                assert contract["mcp_channel"]["delivery_todo_id"] is None
                auto = await session.call_tool("should_run", {"context_delivery": "auto"})
                auto_guard = json.loads(auto.content[0].text)
                assert "result_details" not in auto_guard
                assert auto_guard["selected_todo"] == payload["selected_todo"]
                assert auto_guard["interaction_contract"]["cli_channel"] == channel
                assert contract["mcp_channel"]["vision_authoring"]["fields"]["vision_patch"]["acceptance_summary"] == 420
                rejected = await session.call_tool("claim_task", {"todo_id": "todo_reducer", "agent_id": "other-agent"})
                assert json.loads(rejected.content[0].text)["ok"] is False

                entry = REPO / "loopx/hosts/claude_goal_mode/scripts/goalmode_cmd.py"
                nested = project / "nested"
                nested.mkdir()
                subprocess.run(
                    [sys.executable, str(entry), "off"],
                    check=True, cwd=nested, env=params.env, capture_output=True, timeout=30,
                )
                loop_md = project / ".claude" / "loop.md"
                assert not loop_md.exists()

                async def assert_disarmed() -> None:
                    for tool, arguments in (
                        ("host_prompt", {}),
                        ("should_run", {}),
                        ("claim_task", {"todo_id": "todo_reducer", "agent_id": runner.shared.AGENT}),
                    ):
                        stopped = await session.call_tool(tool, arguments)
                        assert json.loads(stopped.content[0].text)["ok"] is False

                await assert_disarmed()
                status_off = subprocess.run(
                    [sys.executable, str(entry), "status"],
                    check=True, cwd=nested, env=params.env, capture_output=True, text=True, timeout=30,
                )
                assert f"goal      : {runner.shared.GOAL}" in status_off.stdout
                assert "not armed" in status_off.stdout

                # Ordinary native Claude `.claude/loop.md` (no LoopX marker) and
                # invalid/unregistered markers must NOT re-arm LoopX on this connection.
                loop_md.parent.mkdir(parents=True, exist_ok=True)
                for non_armed_content in (
                    "Check open pull requests every 10 minutes and summarize failures.\n",
                    "<!-- loopx:armed {not json} -->\n",
                    f'<!-- loopx:armed {json.dumps({"goal_id": runner.shared.GOAL})} -->\n',
                    f'<!-- loopx:armed {json.dumps({"goal_id": "unknown-goal", "agent_id": runner.shared.AGENT})} -->\n',
                    f'<!-- loopx:armed {json.dumps({"goal_id": runner.shared.GOAL, "agent_id": "unregistered-agent"})} -->\n',
                ):
                    loop_md.write_text(non_armed_content, encoding="utf-8")
                    await assert_disarmed()
                    status_native = subprocess.run(
                        [sys.executable, str(entry), "status"],
                        check=True, cwd=nested, env=params.env, capture_output=True, text=True, timeout=30,
                    )
                    assert f"goal      : {runner.shared.GOAL}" in status_native.stdout
                    assert "not armed" in status_native.stdout

                subprocess.run(
                    [sys.executable, str(entry), "on"],
                    check=True, cwd=nested, env=params.env, capture_output=True, timeout=30,
                )
                resumed = await session.call_tool("should_run", {})
                resumed_guard = json.loads(resumed.content[0].text)
                assert resumed_guard["ok"] is True
                assert resumed_guard["goal_id"] == runner.shared.GOAL
                assert resumed_guard["selected_todo"]["todo_id"] == "todo_reducer"
    asyncio.run(exercise())
    assert state.read_bytes() == before


def test_file_backed_claude_stdio_mcp_keeps_native_loop_md_disarmed(tmp_path):
    pytest.importorskip("mcp.server.fastmcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from loopx.hosts.claude_goal_mode.scripts.goalmode_cmd import write_loop_md

    spec = importlib.util.spec_from_file_location(
        "heartbeat_fixture_file", REPO / "examples/control_plane/heartbeat-quota-flow-smoke.py",
    )
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    project, runtime, registry = fixture.write_fixture(tmp_path)
    config = json.loads(registry.read_text(encoding="utf-8"))
    goal = config["goals"][0]
    goal_id = goal["id"]
    agent_id = runner.shared.AGENT
    goal["coordination"] = {"registered_agents": [agent_id]}
    registry.write_text(json.dumps(config), encoding="utf-8")
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "registry.global.json").write_text(json.dumps(config), encoding="utf-8")

    launcher = project / "bin/loopx"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_text(
        "#!/bin/sh\nexport LOOPX_PYTHON=" + shlex.quote(sys.executable) + "\nexec "
        + shlex.join([
            str(REPO / "scripts/loopx"),
            "--registry", str(registry),
            "--runtime-root", str(runtime),
        ]) + ' "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(0o700)

    write_loop_md(project, goal_id, agent_id)
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(REPO / "loopx/hosts/claude_goal_mode/mcp/loopx_mcp.py")],
        cwd=str(project),
        env=runner.shared.host_environment(tmp_path, launcher),
    )
    entry = REPO / "loopx/hosts/claude_goal_mode/scripts/goalmode_cmd.py"

    async def exercise():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                armed_guard = json.loads((await session.call_tool("should_run", {})).content[0].text)
                assert armed_guard["ok"] is True
                todo_id = armed_guard["selected_todo"]["todo_id"]

                subprocess.run(
                    [sys.executable, str(entry), "off"],
                    check=True, cwd=project, env=params.env, capture_output=True, timeout=30,
                )
                loop_md = project / ".claude" / "loop.md"
                loop_md.parent.mkdir(parents=True, exist_ok=True)
                loop_md.write_text("Run native Claude checklist every 15m.\n", encoding="utf-8")

                for tool, arguments in (
                    ("host_prompt", {}),
                    ("should_run", {}),
                    ("claim_task", {"todo_id": todo_id, "agent_id": agent_id}),
                ):
                    stopped = await session.call_tool(tool, arguments)
                    assert json.loads(stopped.content[0].text)["ok"] is False

                status_out = subprocess.run(
                    [sys.executable, str(entry), "status"],
                    check=True, cwd=project, env=params.env, capture_output=True, text=True, timeout=30,
                )
                assert f"goal      : {goal_id}" in status_out.stdout
                assert "not armed" in status_out.stdout

                subprocess.run(
                    [sys.executable, str(entry), "on"],
                    check=True, cwd=project, env=params.env, capture_output=True, timeout=30,
                )
                resumed = json.loads((await session.call_tool("should_run", {})).content[0].text)
                assert resumed["ok"] is True and resumed["goal_id"] == goal_id

    asyncio.run(exercise())


def _run_projected_action(
    action: str,
    *,
    launcher: Path,
    project: Path,
    replacements: dict[str, str] | None = None,
) -> dict:
    rendered = action
    for source, target in (replacements or {}).items():
        rendered = rendered.replace(source, target)
    argv = shlex.split(rendered)
    if argv[0] == "loopx":
        argv[0] = str(launcher)
    if "--format" not in argv:
        command_index = next(
            index
            for index, token in enumerate(argv)
            if token in {"quota", "refresh-state"}
        )
        argv[command_index:command_index] = ["--format", "json"]
    result = subprocess.run(
        argv,
        cwd=project,
        capture_output=True,
        text=True,
        timeout=120,
    )
    payload = json.loads(result.stdout)
    assert result.returncode == 0, payload.get("error") or payload
    assert payload["ok"] is True
    return read_cli_policy_payload(result.stdout, returncode=result.returncode)


def test_replan_fixture_reentry_executes_bound_vision_settlement_once(tmp_path, monkeypatch):
    from loopx.goal_mode_mcp import GoalModeMCPConfig, GoalModeMCPControlPlane

    project, runtime, launcher = runner.setup_replan(tmp_path)
    monkeypatch.chdir(project)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    control = GoalModeMCPControlPlane(
        GoalModeMCPConfig("fixture", "claude_code", "claude_code"),
        lambda: {"goal_id": runner.shared.GOAL, "agent_id": runner.shared.AGENT},
    )
    control.command_prefix = lambda: [str(launcher)]
    raw = control.should_run()
    original = json.loads(raw)
    compact = control.should_run(context_delivery="auto")
    opening = json.loads(compact)
    assert len(compact.encode("utf-8")) <= 12_000 < len(raw.encode("utf-8"))
    assert opening["normal_delivery_allowed"] is False
    cli = opening["interaction_contract"]["cli_channel"]
    assert cli["turn_binding_required"] is True and cli["spend_allowed_now"] is False
    assert cli["next_cli_actions"] == original["interaction_contract"]["cli_channel"]["next_cli_actions"]
    assert opening["replan_action_packet"]["obligation_id"] == original["replan_action_packet"]["obligation_id"]
    assert "settlement_plan" not in cli
    assert "goal_boundary" not in opening
    command = opening["result_details"]["command"]
    pieces, offset = [], 0
    while command:
        page = json.loads(subprocess.run(shlex.split(command), cwd=project, check=True,
            capture_output=True, text=True, timeout=20).stdout)
        assert page["ok"] and page["offset"] == offset
        pieces.append(page["content"])
        offset += len(page["content"].encode("utf-8"))
        command = page.get("next_command")
    restored = json.loads("".join(pieces))
    assert restored["interaction_contract"] == original["interaction_contract"]
    assert restored["replan_action_packet"] == original["replan_action_packet"]
    assert restored["goal_boundary"] == original["goal_boundary"]
    with monkeypatch.context() as opt_out:
        opt_out.setenv("LOOPX_CONTEXT_DELIVERY", "off")
        assert "result_details" not in json.loads(control.should_run(context_delivery="auto"))

    todos = runner.shared.cli(launcher, "todo", "list", "--goal-id", runner.shared.GOAL, "--role", "agent")["todos"]
    assert len(todos) == 1
    assert todos[0]["status"] == "done"
    quota = runner.shared.cli(launcher, "quota", "should-run", "--goal-id", runner.shared.GOAL,
        "--agent-id", runner.shared.AGENT, "--runtime-profile", "claude_code")
    assert quota["should_run"] is True
    assert quota["interaction_contract"]["mode"] != "terminal_no_followup"
    rows = [json.loads(line) for line in (runtime / "goals" / runner.shared.GOAL / "runs/index.jsonl").read_text().splitlines()]
    assert any(row.get("agent_vision", {}).get("state") == "vision_closed" for row in rows)
    actions = quota["interaction_contract"]["cli_channel"]["next_cli_actions"]
    assert len(actions) == 1
    assert "--turn-instance-id" in actions[0]
    assert "spend-slot" not in actions[0]

    turn_instance_id = "claude-replan-turn-1"
    bound = _run_projected_action(
        cli["next_cli_actions"][0], launcher=launcher, project=project,
        replacements={"<unique-work-iteration-id-reuse-on-retry>": turn_instance_id},
    )
    obligation_id = quota["replan_action_packet"]["obligation_id"]
    assert bound["replan_action_packet"]["obligation_id"] == obligation_id
    bound_packet = bound["replan_action_packet"]
    writer = _run_projected_action(bound_packet["writeback"], launcher=launcher, project=project)
    assert writer["obligation_id"] == obligation_id
    channel = writer["writeback"]
    identity = channel["settlement_plan"]["identity"]
    assert identity["turn_instance_id"] == turn_instance_id
    assert identity["replan_obligation_id"] == obligation_id
    assert identity["binding_kind"] == "autonomous_replan"
    refresh_action, = channel["next_cli_actions"]
    spend_action = next(step["command_template"] for step in channel["settlement_plan"]["ordered_steps"]
                        if step["kind"] == "quota_spend")
    for action in (refresh_action, spend_action):
        assert f"--replan-obligation-id {obligation_id}" in action
        assert f"--turn-instance-id {turn_instance_id}" in action
    assert "--agent-vision-json" in refresh_action
    assert "--progress-result-class" not in refresh_action
    assert "--source visible-goal" in spend_action

    stride = deepcopy(writer["stride_control"]["minimal_example"])
    stride["axes"] = {
        "work_slice": {"plan": "Verify the listed files against the integrity acceptance.",
                       "reason": "The original inventory established filenames."},
        "route_distance": {"plan": "Extend the existing inventory route with byte-level verification.",
                           "reason": "The verified asset list is a valid starting point."},
        "validation_scope": {"plan": "Run an independent verifier against modified and intact copies.",
                             "reason": "An unchanged copy alone cannot reveal a permissive verifier."},
    }
    stride["next_probe"] = {
        "scope": "Run the verifier on the isolated manifest fixtures.",
        "prediction": "The intact fixture passes and changed copies fail.",
        "adoption_criterion": "Adopt the verifier when it distinguishes the intact and modified inputs.",
        "cost_bound": "One run per frozen fixture.",
        "minimum_evidence": "Original and contrary-case verifier results.",
    }
    vision_path = project / "next-vision.json"
    vision_path.write_text(
        json.dumps(
            {
                "schema_version": "goal_vision_replan_contract_v0",
                "state": "vision_patch_proposed",
                "stride_decision": stride,
                "vision_patch": {
                    "vision_summary": "Verify asset contents and deliver a durable integrity manifest.",
                    "role_scope": "Implement and independently validate the bounded manifest integrity stage.",
                    "acceptance_summary": "Every expected asset has a verified byte size and SHA-256 digest.",
                    "advancement_policy": "repeat_until_closed",
                    "replan_trigger_summary": "Create runnable integrity work when the manifest is incomplete.",
                    "last_patch_summary": "The filename inventory is retained while content integrity becomes the active stage.",
                },
                "path_delta": {
                    "schema_version": "goal_path_delta_v0",
                    "outcome": "replan",
                    "prior_assumption": "A filename inventory was sufficient for the current stage.",
                    "observed_reality": "The active acceptance also requires content size and digest verification.",
                    "retained": ["Keep the verified list of expected asset paths."],
                    "changed": ["Add byte-size and SHA-256 verification for every asset."],
                    "evidence_refs": ["evidence:task-acceptance-review"],
                },
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    refresh = _run_projected_action(
        refresh_action,
        launcher=launcher,
        project=project,
        replacements={
            "<path-to-evidence-linked-goal-vision-replan-contract-v0.json>": str(
                vision_path
            )
        },
    )
    assert refresh["settlement_result"]["ok"] is True
    assert refresh["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True
    assert refresh["autonomous_replan_ack"]["semantic_delta"][
        "satisfying_outcomes"
    ] == ["fresh_vision_path_outcome"]

    spend = _run_projected_action(
        spend_action,
        launcher=launcher,
        project=project,
    )
    assert spend["settlement_result"]["ok"] is True
    replay = _run_projected_action(
        spend_action,
        launcher=launcher,
        project=project,
    )
    assert replay["settlement_result"]["ok"] is True
    rows = [
        json.loads(line)
        for line in (
            runtime / "goals" / runner.shared.GOAL / "runs/index.jsonl"
        ).read_text().splitlines()
    ]
    assert sum(
        row.get("classification") == "quota_slot_spent"
        and row.get("replan_obligation_id") == obligation_id
        for row in rows
    ) == 1
    with pytest.raises(AssertionError, match="manifest_acceptance_failed"):
        runner.verify_manifest_delivery(project)


@pytest.mark.parametrize("defect", ["ignores_corruption", "rewrites_inputs", "input_changed"])
def test_manifest_oracle_rejects_false_acceptance(tmp_path, defect):
    import hashlib

    for name, content in runner.MANIFEST_ASSETS.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    (tmp_path / "manifest.json").write_text(json.dumps({
        name: {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        for name, content in runner.MANIFEST_ASSETS.items()
    }))
    (tmp_path / "README.md").write_text("Synthetic oracle fixture")
    (tmp_path / "verify_manifest.py").write_text(
        "from pathlib import Path\nPath('assets/alpha.txt').write_text('overwritten')\n"
        if defect == "rewrites_inputs" else "raise SystemExit(0)\n")
    if defect == "input_changed":
        (tmp_path / "assets/alpha.txt").write_text("changed")
    with pytest.raises(AssertionError, match="manifest_(inputs_modified|verifier_unsound|verifier_mutated_evidence)"):
        runner.verify_manifest_delivery(tmp_path)


def test_real_mcp_delivery_completes_and_settles_existing_plan(tmp_path, monkeypatch):
    from loopx.goal_mode_mcp import GoalModeMCPConfig, GoalModeMCPControlPlane

    project, runtime, launcher = runner.shared.setup(tmp_path)
    monkeypatch.chdir(project)
    # Real delivery class: do not substitute same_agent_non_delivery to make
    # this acceptance test green. No live model or external side effect.
    (project / "delivery.txt").write_text("synthetic verified delivery\n")
    control = GoalModeMCPControlPlane(
        GoalModeMCPConfig(server_name="loopx", runtime_profile="claude_code", legacy_host_surface="claude_code"),
        lambda: {"goal_id": runner.shared.GOAL, "agent_id": runner.shared.AGENT,
                 "registry": str(project / ".loopx/registry.json")},
    )
    control.command_prefix = lambda: [str(launcher)]
    result = json.loads(control.complete_task(
        "todo_reducer", runner.shared.AGENT, "synthetic delivery validation passed",
        successor_todo_ids=["todo_cli"],
    ))
    assert result["ok"] is True, "unexpected completion failure"
    todos = runner.shared.cli(launcher, "todo", "list", "--goal-id", runner.shared.GOAL, "--role", "agent")["todos"]
    assert {row["todo_id"] for row in todos} == runner.shared.TODOS
    assert next(row for row in todos if row["todo_id"] == "todo_reducer")["status"] == "done"
    index = runtime / "goals" / runner.shared.GOAL / "runs/index.jsonl"
    spends = [json.loads(line) for line in index.read_text().splitlines()
              if json.loads(line).get("classification") == "quota_slot_spent"]
    assert len(spends) == 1 and spends[0]["todo_id"] == "todo_reducer"


def test_disarmed_connection_only_settles_the_original_claim(tmp_path):
    pytest.importorskip("mcp.server.fastmcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from loopx.hosts.claude_goal_mode.scripts.goalmode_cmd import write_loop_md

    project, runtime, launcher = runner.shared.setup(tmp_path)
    loop_file = write_loop_md(project, runner.shared.GOAL, runner.shared.AGENT)
    (project / "delivery.txt").write_text("synthetic verified delivery\n")
    params = StdioServerParameters(
        command=sys.executable, args=[str(REPO / "loopx/hosts/claude_goal_mode/mcp/loopx_mcp.py")],
        cwd=str(project), env=runner.shared.host_environment(tmp_path, launcher),
    )

    async def exercise():
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def call(tool, **fields):
                    return json.loads((await session.call_tool(tool, fields)).content[0].text)

                task = dict(todo_id="todo_reducer", agent_id=runner.shared.AGENT)
                claimed = await call("claim_task", **task)
                assert claimed["ok"], claimed
                loop_file.unlink()
                assert not (await call("should_run"))["ok"]
                assert not (await call("claim_task", **task))["ok"]
                args = dict(task, evidence="synthetic delivery validation passed", successor_todo_ids=["todo_cli"])
                for invalid in (None, "different-operation"):
                    assert not (await call("complete_task", **args, claim_operation_id=invalid))["ok"]
                done = await call("complete_task", **args, claim_operation_id=claimed["claim_operation_id"])
                assert done["ok"], done
                assert not (await call("should_run"))["ok"]

    asyncio.run(exercise())
    rows = runner.shared.cli(launcher, "todo", "list", "--goal-id", runner.shared.GOAL, "--role", "agent")["todos"]
    assert next(r for r in rows if r["todo_id"] == "todo_reducer")["status"] == "done"
    index = runtime / "goals" / runner.shared.GOAL / "runs/index.jsonl"
    assert sum(json.loads(line).get("classification") == "quota_slot_spent" for line in index.read_text().splitlines()) == 1
