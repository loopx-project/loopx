"""Exercise handoff and rollback in interleaved Todo-bound Codex CLI sessions."""

import json
import subprocess
import sys
from textwrap import dedent

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime
from loopx.capabilities.context_strategy import read_context_strategy_state
from loopx.cli import main
from loopx.control_plane.turn_driver.codex_sessions import _read_codex_cli_session_document
from tests.test_loopx_turn_driver import _write_live_fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_interleaved_todos_keep_their_own_epoch_reset(tmp_path, monkeypatch, capsys, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path,
        provider=provider,
        extra_agent_todo_lines=(
            "- [ ] [P1] Run the separate Beta fixture.",
            "  <!-- loopx:todo todo_id=todo_fixture0002 status=open "
            "task_class=advancement_task action_kind=fixture claimed_by=codex-fixture priority=P1 -->",
        ),
    )
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    codex_home = tmp_path / "codex-runtime"
    (codex_home / "sessions").mkdir(parents=True)
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    observations = tmp_path / "delivered.jsonl"
    binary = tmp_path / "fake-codex"
    binary.write_text(f"#!{sys.executable}\n" + dedent(r'''
        import json
        import os
        from pathlib import Path
        import sys

        args = sys.argv[1:]
        if "--version" in args:
            print("codex-cli 0.169.1", flush=True)
            raise SystemExit(0)
        if "app-server" in args and "--help" in args:
            print("Usage: codex app-server [OPTIONS]", flush=True)
            raise SystemExit(0)

        def _send(payload):
            sys.stdout.write(json.dumps(payload) + "\n")
            sys.stdout.flush()

        log = Path(sys.argv[0]).with_name("delivered.jsonl")
        turn_number = len(log.read_text().splitlines()) + 1 if log.exists() else 1
        session_id = f"todo-session-{turn_number}"
        is_resume = False

        for raw in sys.stdin:
            line = raw.strip()
            if not line:
                continue
            msg = json.loads(line)
            method, req_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
            if method == "initialize":
                _send({"id": req_id, "result": {"userAgent": "codex-cli/0.169.1"}})
            elif method in ("thread/start", "thread/resume"):
                is_resume = method == "thread/resume"
                session_id = params.get("threadId") or f"todo-session-{turn_number}"
                _send({"id": req_id, "result": {
                    "thread": {"id": session_id, "cwd": params.get("cwd") or os.getcwd(), "turns": []},
                    "model": params.get("model") or "fixture-model",
                    "approvalPolicy": "never",
                    "sandbox": {"type": "readOnly"},
                }})
            elif method == "turn/start":
                prompt = "".join(p.get("text", "") for p in (params.get("input") or []) if isinstance(p, dict))
                _send({"id": req_id, "result": {"turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
                _send({"method": "turn/started", "params": {"threadId": session_id, "turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
                request, _ = json.JSONDecoder().raw_decode(prompt.split("Turn request:\n", 1)[1])
                todo_id = request["task_context"]["selected_todo"]["todo_id"]
                rollout = Path(os.environ["CODEX_HOME"]) / "sessions" / f"rollout-{session_id}.jsonl"
                is_new_rollout = not rollout.exists()
                with rollout.open("a") as stream:
                    if is_new_rollout:
                        stream.write(json.dumps({"type": "session_meta", "payload": {"id": session_id}}) + "\n")
                    stream.write(json.dumps({"type": "event_msg", "payload": {
                        "type": "agent_trace", "text": "Rejected the redundant index scan during Alpha exploration. " * 450
                        if turn_number == 1 else "Independent fixture work."
                    }}) + "\n")
                proposal = {
                    "schema_version": "turn_context_strategy_proposal_v0",
                    "proposed_operator": "EpochReset",
                    "boundary_kind": "replan_checkpoint",
                    "rationale": "The Alpha trace is settled. Preserve its check for the next Alpha turn.",
                    "open_obligations": ["Confirm the original Alpha check."],
                }
                result = {
                    "schema_version": "loopx_turn_result_v0",
                    "turn_key": request["turn_key"],
                    "result_kind": "validated_progress",
                    "completed_phases": ["host_execute", "typed_result"],
                    "classification": "fixture_checkpoint",
                    "recommended_action": "continue",
                    "next_action": "advance",
                    "delivery_batch_scale": "single_surface",
                    "delivery_outcome": "outcome_progress",
                    "vision_unchanged_reason": "The current task remains relevant.",
                    "path_delta_mode": "unchanged",
                    "agent_vision_json": "",
                    "progress_observation_json": "",
                    "replan_successor_json": "",
                    "summary": "Recorded a bounded, independently checked observation.",
                    "work_evidence": [f"artifact:{todo_id}"],
                    "validation_evidence": ["The local check exited successfully."],
                    "context_strategy_proposal_json": json.dumps(proposal) if turn_number == 1 else "",
                }
                with log.open("a") as stream:
                    stream.write(json.dumps({
                        "session_id": session_id, "resume": is_resume, "todo_id": todo_id,
                        "alpha_handoff": "Confirm the original Alpha check." in prompt,
                    }) + "\n")
                _send({"method": "item/completed", "params": {"threadId": session_id, "turnId": "turn-1", "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}}})
                _send({"method": "turn/completed", "params": {"threadId": session_id, "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None}}})
            elif req_id is not None:
                _send({"id": req_id, "result": {}})
    '''))
    binary.chmod(0o700)

    def run(turn, todo, *, validate=True):
        code = main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "run-once", "--host", "codex-cli", "--goal-id", "loopx-turn-fixture",
            "--agent-id", "codex-fixture", "--todo-id", todo, "--session-scope", "todo",
            "--scheduler-owner", "outer_controller", "--iteration-context", "resume",
            "--context-strategy-mode", "auto", "--turn-instance-id", turn,
            "--project", str(project), "--codex-bin", str(binary),
            "--validation-command-json", json.dumps([sys.executable, "-c", f"raise SystemExit({0 if validate else 7})"]),
            "--validation-command-scope", "selected_todo", "--no-global-sync", "--execute",
        ])
        result = json.loads(capsys.readouterr().out)
        assert code == int(not validate), result.get("error", result.get("status"))
        assert result["status"] == ("committed" if validate else "failed")
        return result

    def state(todo):
        return read_context_strategy_state(
            runtime, goal_id="loopx-turn-fixture", agent_id="codex-fixture", session_scope="todo", todo_id=todo,
        )

    def session_id(todo):
        binding = _read_codex_cli_session_document(
            runtime, session_scope="todo",
            lineage={"goal_id": "loopx-turn-fixture", "agent_id": "codex-fixture", "todo_id": todo},
        )
        assert binding is not None
        return binding["session_id"]

    alpha, beta = "todo_fixture0001", "todo_fixture0002"
    run("alpha-boundary", alpha)
    pending = state(alpha)["pending_handoff"]
    assert pending is not None and pending["status"] == "staged_for_next_turn"
    assert pending["staged_provenance"]["native_rollout_present"] is True
    assert pending["staged_provenance"]["native_session_id"] == session_id(alpha) == "todo-session-1"

    run("beta-progress", beta)
    assert state(alpha)["pending_handoff"] == pending
    assert state(beta)["pending_handoff"] is None

    rejected = run("alpha-rejected-candidate", alpha, validate=False)
    assert rejected["effects"]["quota_spent"] is False
    assert session_id(alpha) == "todo-session-1"
    assert session_id(beta) == "todo-session-2"
    assert state(alpha)["pending_handoff"] == pending

    run("alpha-accepted-candidate", alpha)
    rows = [json.loads(line) for line in observations.read_text().splitlines()]
    assert [row["todo_id"] for row in rows] == [alpha, beta, alpha, alpha]
    assert [row["alpha_handoff"] for row in rows] == [False, False, True, True]
    assert not any(row["resume"] for row in rows)
    assert session_id(alpha) == "todo-session-4"
    assert session_id(beta) == "todo-session-2"
    assert state(alpha)["pending_handoff"] is None
    assert state(alpha)["last_settled_epoch_reset"]["status"] == "adopted_and_settled"
