"""An ordinary DSH Turn stays executable when a staged reset needs a newer SDK."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import runpy
from threading import Thread

import pytest

from loopx.capabilities.context_strategy.turn_hooks import (
    evaluate_and_commit_turn_context_strategy,
    resolve_context_strategy_config,
)
from tests.control_plane.test_autonomous_context_strategy import _proposal_json
from tests.control_plane.test_dsh_operation_sdk import _sdk_response_stream
from tests.test_loopx_turn_driver import _write_live_fixture


def _stage_reset(runtime, project, goal, agent, todo):
    prior = "sha256:" + "2" * 64
    obligation = "verify the earlier receipt before compaction"
    projected = evaluate_and_commit_turn_context_strategy(
        plan={
            "host": {"kind": "dsh"},
            "route": {"selected_todo": {"todo_id": todo}},
            "session": {"context_policy": {"binding_scope": "todo", "mode": "resume"}},
            "transaction": {"turn_key": prior},
        },
        result={
            "turn_key": prior,
            "result_kind": "validated_completion",
            "summary": "Prior work verified",
            "work_evidence": ["fixture:prior"],
            "validation_evidence": ["fixture:passed"],
            "context_strategy_proposal_json": _proposal_json(
                open_obligations=[obligation]
            ),
        },
        evidence={"task_validation": {"ok": True}, "writeback": {"ok": True}},
        strategy_config={
            "mode": "auto",
            "supported_capabilities_override": ["epoch_reset"],
            "exploratory_history_text": "Previously verified history. " * 800,
        },
        runtime_root=runtime,
        goal_id=goal,
        agent_id=agent,
        project=project,
    )
    assert projected["core_adoption"]["adopted_operator"] == "EpochReset"
    return obligation


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_staged_reset_allows_ordinary_turn_without_sdk_restore(
    tmp_path, monkeypatch, provider
):
    sdk = pytest.importorskip("deepseek_harness")
    if callable(getattr(sdk.DeepSeekHarness, "resume_session", None)):
        pytest.skip("this case exercises the SDK without native session restore")

    smoke = runpy.run_path(
        str(
            Path(__file__).resolve().parents[2]
            / "examples/loopx-turn-dsh-real-e2e-smoke.py"
        )
    )
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    goal, agent, todo = "loopx-turn-fixture", "codex-fixture", "todo_fixture0001"
    obligation = _stage_reset(runtime, project, goal, agent, todo)

    requests = []
    marker = project / smoke["MARKER_NAME"]
    marker.parent.mkdir(exist_ok=True)
    answer = {
        "result_kind": "validated_progress",
        "classification": "ordinary_dsh",
        "summary": "Created the fixture marker",
        "work_evidence": [f"artifact:{smoke['MARKER_NAME']}"],
        "validation_evidence": ["fixture:marker"],
        "next_action": "Read the marker",
        "vision_unchanged_reason": "The acceptance criterion still applies.",
    }

    class Model(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            marker.write_text(smoke["MARKER_VALUE"], encoding="utf-8")
            data = _sdk_response_stream(
                0,
                {"role": "assistant", "content": json.dumps(answer)},
                "stop",
                None,
                path=self.path,
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Model) as server:
        endpoint = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("DEEPSEEK_BASE_URL", endpoint)
        monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-loopback")
        for name in ("DSH_CWD", "DSH_HOME", "DSH_SESSION_ROOT"):
            monkeypatch.delenv(name, raising=False)
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            with smoke["_isolated_machine_profile"](tmp_path, endpoint):
                args = smoke["_base_argv"](
                    registry=registry,
                    runtime=runtime,
                    workspace=project,
                    dsh_home=tmp_path / "dsh-home",
                    cordis=smoke["_write_minimal_cordis"](tmp_path / "sessions"),
                    host="dsh",
                    timeout_seconds=30,
                )
                args[args.index("--goal-id") + 1] = goal
                args[args.index("--agent-id") + 1] = agent
                monkeypatch.chdir(project)
                code, result = smoke["_run_cli"](
                    [
                        *args,
                        "--context-strategy-mode",
                        "auto",
                        "--iteration-context",
                        "resume",
                        "--session-scope",
                        "todo",
                        "--execute",
                    ]
                )
        finally:
            server.shutdown()
            worker.join()
    assert code == 0 and result["status"] == "committed", result
    assert result["validation"]["ok"] and result["effects"]["quota_spent"]
    assert len(requests) == 1 and obligation not in json.dumps(requests[0]["messages"])


def test_runtime_override_cannot_claim_native_reset(monkeypatch):
    from loopx.hosts.dsh import session_profile

    monkeypatch.setattr(
        session_profile, "restorable_sdk_versions", lambda: {"sdk": "test"}
    )
    config = {"mode": "auto", "supported_capabilities_override": ["epoch_reset"]}
    for options, expected in [
        ({}, ["epoch_reset"]),
        ({"dsh_runtime_bin": "custom-dsh"}, []),
        ({"dsh_runner": "custom.py"}, []),
    ]:
        resolved = resolve_context_strategy_config(
            cli_json=config, host_id="dsh", host_options=options
        )
        assert resolved["supported_capabilities_override"] == expected


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_custom_runner_keeps_ordinary_session_across_staged_reset(
    tmp_path, monkeypatch, provider
):
    from loopx.hosts.dsh import session_profile
    from loopx import paths
    from loopx.entrypoint import main

    # The bundled SDK qualifies, but this command selects the separate runner interface.
    monkeypatch.setattr(
        session_profile, "restorable_sdk_versions", lambda: {"sdk": "qualified"}
    )
    project, runtime, registry = _write_live_fixture(tmp_path, provider=provider)
    goal, agent, todo = "loopx-turn-fixture", "codex-fixture", "todo_fixture0001"
    runner = tmp_path / "runner.py"
    runner.write_text(
        "import json\n"
        "def run_dsh_turn(**args):\n"
        '    with (args["workspace"] / "runner.jsonl").open("a") as stream:\n'
        '        print(json.dumps([args["session_id"], args["prompt"]]), file=stream)\n'
        '    return json.dumps({"result_kind":"wait","classification":"runner_wait",'
        '"summary":"Await the next fixture input","next_action":"Wait for input."})\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(paths, "DEFAULT_RUNTIME_ROOT", tmp_path / "machine")
    monkeypatch.setattr(paths, "LEGACY_RUNTIME_ROOT", tmp_path / "legacy")
    monkeypatch.chdir(project)

    def run(instance, strategy, iteration="resume"):
        return main([
            "--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
            "turn", "run-once", "--goal-id", goal, "--agent-id", agent, "--host", "dsh",
            "--execution-mode", "isolated-headless", "--project", str(project),
            "--dsh-runner", str(runner), "--dsh-home", str(tmp_path / "dsh-home"),
            "--session-scope", "todo", "--iteration-context", iteration,
            "--context-strategy-mode", strategy, "--turn-instance-id", instance,
            "--no-global-sync", "--execute",
        ])

    assert run("ordinary-before", "off") == 0
    obligation = _stage_reset(runtime, project, goal, agent, todo)
    assert run("ordinary-after", "auto") == 0
    assert run("explicit-fresh", "auto", "fresh") == 0
    earlier, later, fresh = [
        json.loads(row) for row in (project / "runner.jsonl").read_text().splitlines()
    ]
    assert later[0] == earlier[0] and fresh[0] != earlier[0]
    assert obligation not in later[1] and obligation not in fresh[1]
