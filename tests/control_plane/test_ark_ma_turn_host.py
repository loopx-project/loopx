"""Offline qualification tests for Managed LoopX Turn -> Ark Managed Agent Host Adapter."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

import pytest

from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.control_plane.turn_driver.ark_ma_turn_host import (
    ArkMaClientError,
    reduce_ark_ma_turn_events,
    run_ark_ma_turn_host,
)
from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)


def _fixture_module():
    path = Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"
    spec = importlib.util.spec_from_file_location("ark_ma_turn_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeArkMaClient:
    """Scripted MA client replaying structured NDJSON session event shapes."""

    def __init__(self, scripted_events: list[list[dict[str, Any]]], *, session_id: str = "sesn-fixture-01") -> None:
        self._scripted = list(scripted_events)
        self._session_id = session_id
        self.created_sessions: list[dict[str, Any]] = []
        self.sent_turns: list[dict[str, Any]] = []

    def create_session(
        self,
        *,
        agent_id: str,
        environment_id: str | None = None,
        title: str,
        vault_ids: tuple[str, ...] | list[str] = (),
        timeout_seconds: float | None = None,
    ) -> dict[str, Any]:
        self.created_sessions.append({
            "agent_id": agent_id,
            "environment_id": environment_id,
            "title": title,
            "vault_ids": list(vault_ids),
        })
        return {"Result": {"Id": self._session_id}}

    def send_turn_events(
        self,
        *,
        session_id: str,
        text: str,
        session_thread_id: str | None = None,
        timeout_seconds: float | None = None,
    ) -> list[dict[str, Any]]:
        self.sent_turns.append({
            "session_id": session_id,
            "text": text,
            "session_thread_id": session_thread_id,
            "timeout_seconds": timeout_seconds,
        })
        if not self._scripted:
            raise ArkMaClientError("no scripted MA turn events remaining")
        return self._scripted.pop(0)


def _ok_turn_events(
    candidate: dict[str, Any],
    *,
    turn_id: str = "turn-ma-001",
    thread_id: str = "sthr-ma-001",
    provider: str = "custom-provider",
    compacted: bool = False,
) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = [
        {"type": "user.message", "turn_id": turn_id, "session_thread_id": thread_id},
        {"type": "span.model_request_start", "turn_id": turn_id, "session_thread_id": thread_id},
    ]
    if compacted:
        events.append({"type": "session.context_compaction", "turn_id": turn_id, "session_thread_id": thread_id})
    events.extend([
        {
            "type": "agent.message",
            "turn_id": turn_id,
            "session_thread_id": thread_id,
            "content": [{"type": "text", "text": json.dumps(candidate)}],
        },
        {
            "type": "span.model_request_end",
            "turn_id": turn_id,
            "session_thread_id": thread_id,
            "provider": provider,
            "model_usage": {
                "input_tokens": 1200,
                "output_tokens": 180,
                "cache_read_input_tokens": 8000,
                "cache_creation_input_tokens": 400,
            },
        },
        {
            "type": "session.thread_status_idle",
            "turn_id": turn_id,
            "session_thread_id": thread_id,
            "stop_reason": {"type": "end_turn"},
        },
    ])
    return events


def _build_captured_request(tmp_path: Path, fixture, project: Path, runtime: Path, registry: Path, *, tid: str, action: str) -> dict[str, Any]:
    code, plan = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "turn", "plan",
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", tid, "--host", "generic-cli",
        "--iteration-context", "fresh", "--execution-mode", "isolated-headless",
        "--include-transaction-detail",
    ])
    assert code == 0, plan
    captured = prepare_turn_decision_capture(
        copy.deepcopy(plan),
        journal_path=tmp_path / tid / "journal.json",
        decision=plan["work_contract"],
        existing_journal=False,
    )
    req = build_loopx_turn_host_request(captured)
    req["session"] = {
        **(req.get("session") or {}),
        "action": action,
        "context_policy": {"mode": "fresh" if action == "start_new" else "resume", "binding_scope": "todo"},
    }
    return req


def test_reduce_ark_ma_turn_events_parses_error_and_usage_shapes():
    events = [
        {"type": "user.message", "turn_id": "turn-1", "session_thread_id": "sthr-1"},
        {"type": "span.model_request_start", "turn_id": "turn-1", "session_thread_id": "sthr-1"},
        {
            "type": "span.model_request_end",
            "turn_id": "turn-1",
            "session_thread_id": "sthr-1",
            "provider": "ark",
            "is_error": True,
            "model_usage": {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
        },
        {
            "type": "session.error",
            "turn_id": "turn-1",
            "error": {"type": "model_request_failed_error", "message": "AccessDenied"},
        },
        {
            "type": "session.thread_status_idle",
            "turn_id": "turn-1",
            "session_thread_id": "sthr-1",
            "stop_reason": {"type": "retries_exhausted"},
        },
    ]
    summary = reduce_ark_ma_turn_events(events)
    assert summary.session_thread_id == "sthr-1"
    assert summary.upstream_turn_id == "turn-1"
    assert summary.terminal_error_type == "model_request_failed_error"
    assert summary.stop_reason == "retries_exhausted"
    assert summary.providers == ("ark",)
    assert summary.model_calls == 1


def test_ark_ma_turn_host_lifecycle_delta_compaction_and_fail_closed_guards(tmp_path: Path, monkeypatch):
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    local = tmp_path / "skills"
    local.mkdir()
    monkeypatch.setenv("LOOPX_SKILLS_DIR", str(local))
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=3)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    candidate = {
        "result_kind": "validated_progress",
        "classification": "ma_smoke_progress",
        "summary": "Executed bounded work in Ark Managed Agent.",
        "recommended_action": "Continue next turn.",
        "next_action": "Run follow-up verification.",
        "delivery_batch_scale": "focused_fix",
        "delivery_outcome": "partial_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Goal trajectory unchanged.",
        "work_evidence": ["Verified artifact in cloud sandbox"],
        "validation_evidence": ["Unit check passed"],
    }
    ordinary_wait = {
        **candidate,
        "result_kind": "wait",
        "classification": "waiting_external_ci",
        "summary": "Waiting on external CI.",
    }
    recovery_wait = {
        **candidate,
        "result_kind": "wait",
        "classification": "remote_context_recovery_required",
        "summary": "Required prior work_context sources are missing after unannounced truncation.",
    }
    client = _FakeArkMaClient([
        _ok_turn_events(candidate, turn_id="turn-1", thread_id="sthr-1", compacted=False),
        _ok_turn_events(candidate, turn_id="turn-2", thread_id="sthr-1", compacted=True),
        _ok_turn_events(candidate, turn_id="turn-3", thread_id="sthr-1", compacted=False),
        _ok_turn_events(ordinary_wait, turn_id="turn-4", thread_id="sthr-1", compacted=False),
        _ok_turn_events(recovery_wait, turn_id="turn-5", thread_id="sthr-1", compacted=False),
        _ok_turn_events(candidate, turn_id="turn-6", thread_id="sthr-1", compacted=False),
    ])

    req1 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="ma-t1", action="start_new")
    observed_summaries = []
    res1 = run_ark_ma_turn_host(
        req1,
        ark_agent_id="agent-fixture-01",
        runtime_root=runtime,
        environment_id="env-fixture-default",
        env="sandbox",
        client=client,
        on_event_summary=observed_summaries.append,
    )
    assert res1["result_kind"] == "validated_progress"
    assert len(observed_summaries) == 1
    assert observed_summaries[0].session_thread_id == "sthr-1"
    assert observed_summaries[0].usage_payload() == {
        "input_tokens": 1200,
        "output_tokens": 180,
        "cache_read_input_tokens": 8000,
        "cache_creation_input_tokens": 400,
        "model_calls": 1,
        "providers": ["custom-provider"],
    }
    assert len(client.created_sessions) == 1
    turn1_prompt = client.sent_turns[0]["text"]
    assert "Turn request:" in turn1_prompt
    assert "not a prerequisite filesystem read for inline evidence" in turn1_prompt
    assert "Missing or invalid evidence blocks dependent work and closure" in turn1_prompt
    assert "`loopx-project`" in turn1_prompt
    assert "Loaded LoopX workflow skills" not in turn1_prompt
    assert "local-only guidance" not in turn1_prompt
    assert "remote managed sandbox cannot access control-plane host files" in turn1_prompt
    assert '"sources_offloaded":true' not in turn1_prompt
    assert '"context_read"' not in turn1_prompt
    assert '"sources":[' in turn1_prompt
    assert '"captured_decision":{' in turn1_prompt and '"sha256":' in turn1_prompt

    # Turn 2 resumes the same MA session -> uses compact same-epoch delta AND observes compaction.
    req2 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="ma-t2", action="resume")
    res2 = run_ark_ma_turn_host(
        req2,
        ark_agent_id="agent-fixture-01",
        runtime_root=runtime,
        environment_id="env-fixture-default",
        env="sandbox",
        client=client,
    )
    assert res2["result_kind"] == "validated_progress"
    assert len(client.created_sessions) == 1
    turn2_prompt = client.sent_turns[1]["text"]
    assert '"continuity_basis":"captured_file"' in turn2_prompt
    assert len(turn2_prompt.encode()) < len(turn1_prompt.encode())
    assert "remote managed sandbox cannot access control-plane host files" in turn2_prompt
    assert "recovery.command" not in turn2_prompt
    assert "detail_ref.context_read" not in turn2_prompt
    assert '"recovery":{' not in turn2_prompt

    # Turn 3 after compaction observed in Turn 2 -> resets cleanly to full cold opening.
    req3 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="ma-t3", action="resume")
    res3 = run_ark_ma_turn_host(
        req3,
        ark_agent_id="agent-fixture-01",
        runtime_root=runtime,
        environment_id="env-fixture-default",
        env="sandbox",
        client=client,
    )
    assert res3["result_kind"] == "validated_progress"
    turn3_prompt = client.sent_turns[2]["text"]
    assert "Turn request:" in turn3_prompt
    assert "remote managed sandbox cannot access control-plane host files" in turn3_prompt
    assert '"sources_offloaded":true' not in turn3_prompt
    assert '"sources":[' in turn3_prompt
    assert '"captured_decision":{' in turn3_prompt and '"sha256":' in turn3_prompt

    # Turn 4 (warm delta): ordinary wait preserves continuity -> Turn 5 stays warm delta.
    # Turn 5 (warm delta): typed remote_context_recovery_required wait rotates epoch (no provider compaction)
    #   -> Turn 6 sends a single full validated cold prompt with inline work_context.sources.
    req4 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="ma-t4", action="resume")
    res4 = run_ark_ma_turn_host(
        req4, ark_agent_id="agent-fixture-01", runtime_root=runtime,
        environment_id="env-fixture-default", env="sandbox", client=client,
    )
    assert res4["result_kind"] == "wait"
    assert '"continuity_basis":"captured_file"' in client.sent_turns[3]["text"]
    assert "remote_context_recovery_required" in client.sent_turns[3]["text"]

    req5 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="ma-t5", action="resume")
    res5 = run_ark_ma_turn_host(
        req5, ark_agent_id="agent-fixture-01", runtime_root=runtime,
        environment_id="env-fixture-default", env="sandbox", client=client,
    )
    assert res5["result_kind"] == "wait"
    assert '"continuity_basis":"captured_file"' in client.sent_turns[4]["text"]

    req6 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="ma-t6", action="resume")
    res6 = run_ark_ma_turn_host(
        req6, ark_agent_id="agent-fixture-01", runtime_root=runtime,
        environment_id="env-fixture-default", env="sandbox", client=client,
    )
    assert res6["result_kind"] == "validated_progress"
    turn6_prompt = client.sent_turns[5]["text"]
    assert "Turn request:" in turn6_prompt
    assert '"sources":[' in turn6_prompt
    assert '"sources_offloaded":true' not in turn6_prompt
    assert '"captured_decision":{' in turn6_prompt and '"sha256":' in turn6_prompt

    # Profile drift on resume must fail closed.
    with pytest.raises(BuiltInHostError, match="profile changed"):
        run_ark_ma_turn_host(
            req3,
            ark_agent_id="agent-fixture-01",
            runtime_root=runtime,
            environment_id="env-fixture-alt",
            env="sandbox",
            client=client,
        )

    # Session error event must fail closed without falsely committing.
    err_client = _FakeArkMaClient([[
        {"type": "session.error", "turn_id": "turn-err", "error": {"type": "model_request_failed_error", "message": "AccessDenied"}},
        {"type": "session.thread_status_idle", "turn_id": "turn-err", "stop_reason": {"type": "retries_exhausted"}},
    ]])
    with pytest.raises(BuiltInHostError, match="model_request_failed_error"):
        run_ark_ma_turn_host(
            req3,
            ark_agent_id="agent-fixture-01",
            runtime_root=runtime,
            environment_id="env-fixture-default",
            env="sandbox",
            client=err_client,
        )


def test_public_cli_turn_plan_and_run_once_end_to_end_for_ark_managed_agent(tmp_path: Path, monkeypatch):
    """Public `loopx turn plan` and `turn run-once --host ark-managed-agent --execute` create, resume, validate, and settle once."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("executable fake CLI and private captures require POSIX")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, workspace, registry = fixture._write_fixture(tmp_path, turn_count=3)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    # Control check: generic-cli plans ready_for_host, unknown host is rejected.
    g_code, g_plan = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "cli-ctrl-1", "--host", "generic-cli",
    ])
    assert g_code == 0 and g_plan["route"]["kind"] == "ready_for_host", g_plan

    with pytest.raises(SystemExit) as bad_exit:
        fixture._run_cli([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "plan", "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
            "--turn-instance-id", "cli-bad-1", "--host", "unknown-host",
        ])
    assert bad_exit.value.code == 2

    # Executable fake MA CLI recording calls to a JSONL log and returning real NDJSON events.
    call_log = tmp_path / "fake-ma-calls.jsonl"
    fake_cli = tmp_path / "fake-ma-cli"
    fake_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        f"log = pathlib.Path({str(call_log)!r})\n"
        "argv = sys.argv[1:]\n"
        "with log.open('a', encoding='utf-8') as fh:\n"
        "    fh.write(json.dumps(argv) + '\\n')\n"
        "if 'create' in argv:\n"
        "    print(json.dumps({'Result': {'Id': 'sesn-cli-e2e-01'}}))\n"
        "    raise SystemExit(0)\n"
        "if 'send' in argv:\n"
        "    send_count = sum(1 for row in log.read_text(encoding='utf-8').splitlines() if 'send' in json.loads(row))\n"
        "    candidate = {\n"
        "        'result_kind': 'validated_progress',\n"
        "        'classification': 'cli_e2e_progress',\n"
        "        'summary': 'Completed one bounded turn via fake MA CLI.',\n"
        "        'recommended_action': 'Continue next step.',\n"
        "        'next_action': 'Verify follow-up.',\n"
        "        'delivery_batch_scale': 'implementation',\n"
        "        'delivery_outcome': 'outcome_progress',\n"
        "        'path_delta_mode': 'unchanged',\n"
        "        'vision_unchanged_reason': 'Goal path unchanged.',\n"
        "        'work_evidence': ['Executed fake MA CLI turn'],\n"
        "        'validation_evidence': ['Core validation passed'],\n"
        "    }\n"
        "    events = [\n"
        "        {'type': 'user.message', 'turn_id': 'turn-e2e', 'session_thread_id': 'sthr-e2e'},\n"
        "        {'type': 'agent.message', 'turn_id': 'turn-e2e', 'session_thread_id': 'sthr-e2e', 'content': [{'type': 'text', 'text': json.dumps(candidate)}]},\n"
        "        {'type': 'span.model_request_end', 'turn_id': 'turn-e2e', 'session_thread_id': 'sthr-e2e', 'provider': 'custom-provider', **({'model_id': 'model-fixture-01'} if send_count == 1 else {}), 'model_usage': {'input_tokens': 500, 'output_tokens': 80, 'cache_read_input_tokens': 300, 'cache_creation_input_tokens': 0}},\n"
        "        {'type': 'session.thread_status_idle', 'turn_id': 'turn-e2e', 'session_thread_id': 'sthr-e2e', 'stop_reason': {'type': 'end_turn'}},\n"
        "    ]\n"
        "    for ev in events:\n"
        "        print(json.dumps(ev))\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    fake_cli.chmod(fake_cli.stat().st_mode | stat.S_IXUSR)

    # 1. Public `turn plan --host ark-managed-agent` returns ready_for_host.
    p_code, ma_plan = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "cli-ma-plan-1", "--host", "ark-managed-agent",
        "--ark-ma-agent-id", "agent-fixture-01",
    ])
    assert p_code == 0 and ma_plan["route"]["kind"] == "ready_for_host", ma_plan

    # 2. First `turn run-once --host ark-managed-agent --execute` creates session and settles once.
    validator_json = json.dumps([sys.executable, "-c", "print('validated ok')"])
    r1_code, r1 = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--project", str(project),
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "cli-ma-run-1", "--host", "ark-managed-agent",
        "--iteration-context", "fresh",
        "--ark-ma-agent-id", "agent-fixture-01",
        "--ark-ma-environment-id", "env-fixture-default",
        "--ark-ma-cli", str(fake_cli),
        "--validation-command-json", validator_json,
        "--execute",
    ])
    assert r1_code == 0 and r1["ok"] is True, r1
    assert r1["status"] == "committed"
    assert r1["effects"]["host_invoked"] is True
    assert r1["effects"]["quota_spent"] is True
    assert r1["quota_slot_spend_count"] == 1

    # Replaying the exact settled Turn must not re-invoke the host or spend quota twice.
    r1_replay_code, r1_replay = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--project", str(project),
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--resume-turn-key", r1["resume_turn_key"], "--host", "ark-managed-agent",
        "--iteration-context", "fresh",
        "--ark-ma-agent-id", "agent-fixture-01",
        "--ark-ma-environment-id", "env-fixture-default",
        "--ark-ma-cli", str(fake_cli),
        "--validation-command-json", validator_json,
        "--execute",
    ])
    assert r1_replay_code == 0 and r1_replay["ok"] is True and r1_replay["replayed"] is True, r1_replay
    assert r1_replay["quota_slot_spend_count"] == 1

    # 3. Second `turn run-once --host ark-managed-agent --iteration-context resume --execute`
    # reuses the persisted session without creating a new one and settles once.
    r2_code, r2 = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--project", str(project),
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "cli-ma-run-2", "--host", "ark-managed-agent",
        "--iteration-context", "resume",
        "--ark-ma-agent-id", "agent-fixture-01",
        "--ark-ma-environment-id", "env-fixture-default",
        "--ark-ma-cli", str(fake_cli),
        "--validation-command-json", validator_json,
        "--execute",
    ])
    assert r2_code == 0 and r2["ok"] is True, r2
    assert r2["status"] == "committed"
    assert r2["effects"]["quota_spent"] is True
    assert r2["quota_slot_spend_count"] == 1

    calls = [json.loads(line) for line in call_log.read_text(encoding="utf-8").splitlines()]
    create_calls = [c for c in calls if "create" in c]
    send_calls = [c for c in calls if "send" in c]
    assert len(create_calls) == 1
    assert len(send_calls) == 2
    assert "sesn-cli-e2e-01" in send_calls[0]
    assert "sesn-cli-e2e-01" in send_calls[1]

    # Verify both committed Turn journals persisted typed host_attempt_usage with Ark provenance,
    # recording explicit model_id on Turn 1 and explicit "unknown" (never agent_id) when omitted on Turn 2.
    for turn_result, expected_model in ((r1, "model-fixture-01"), (r2, "unknown")):
        j_code, inspected = fixture._run_cli([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "turn", "inspect-journal", "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
            "--turn-key", turn_result["resume_turn_key"],
        ])
        assert j_code == 0 and inspected["ok"] is True, inspected
        usage = inspected.get("host_attempt_usage") or {}
        assert usage.get("recorded_attempts") == 1, usage
        assert usage.get("unobserved_attempts") == 0, usage
        measurements = usage.get("measurements") or []
        assert len(measurements) == 1, usage
        row = measurements[0]["usage"]
        assert row["provider"] == "ark-managed-agent"
        assert row["model"] == expected_model
        assert row["model"] != "agent-fixture-01"
        assert row["input_tokens"] == 500
        assert row["output_tokens"] == 80
        assert row["cache_tokens"] == 300


def test_public_cli_ark_managed_agent_enforces_explicit_timeout_seconds(tmp_path: Path, monkeypatch):
    """An Ark Managed Agent Turn exceeding --timeout-seconds must fail closed without validating or spending quota."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("executable fake CLI and private captures require POSIX")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    slow_cli = tmp_path / "slow-ma-cli"
    slow_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys, time\n"
        "argv = sys.argv[1:]\n"
        "if 'create' in argv:\n"
        "    print(json.dumps({'Result': {'Id': 'sesn-cli-timeout-01'}}))\n"
        "    raise SystemExit(0)\n"
        "if 'send' in argv:\n"
        "    time.sleep(2.5)\n"
        "    print(json.dumps({'type': 'session.thread_status_idle', 'stop_reason': {'type': 'end_turn'}}))\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    slow_cli.chmod(slow_cli.stat().st_mode | stat.S_IXUSR)

    validator_json = json.dumps([sys.executable, "-c", "print('validated ok')"])
    code, res = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "run-once", "--project", str(project),
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "cli-ma-timeout-1", "--host", "ark-managed-agent",
        "--iteration-context", "fresh",
        "--timeout-seconds", "1",
        "--ark-ma-agent-id", "agent-fixture-01",
        "--ark-ma-environment-id", "env-fixture-default",
        "--ark-ma-cli", str(slow_cli),
        "--validation-command-json", validator_json,
        "--execute",
    ])
    assert code != 0 and res["ok"] is False, res
    assert res["status"] != "committed", res
    assert res["effects"]["quota_spent"] is False, res
    assert res["quota_slot_spend_count"] == 0, res
    assert (res.get("host_failure") or {}).get("kind") == "executor_timeout", res


def test_ark_ma_subprocess_client_tolerates_bad_stderr_but_rejects_corrupt_stdout(
    tmp_path: Path,
) -> None:
    """Diagnostic stderr tolerates invalid UTF-8 bytes; structured JSON/NDJSON stdout fails closed without rewriting IDs."""
    import stat
    from loopx.control_plane.turn_driver.ark_ma_turn_host import (
        ArkMaClientError,
        ArkMaSubprocessClient,
    )

    bad_stderr_cli = tmp_path / "bad_stderr_cli.py"
    bad_stderr_cli.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "sys.stderr.buffer.write(b'warn: truncated \\xe4\\xb8 utf8\\n')\n"
        "if 'create' in sys.argv:\n"
        "    print(json.dumps({'Result': {'Id': 'sesn-clean-01'}}))\n"
        "    raise SystemExit(0)\n"
        "if 'send' in sys.argv:\n"
        "    print(json.dumps({'type': 'session.thread_status_idle', 'stop_reason': {'type': 'end_turn'}}))\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    bad_stderr_cli.chmod(bad_stderr_cli.stat().st_mode | stat.S_IXUSR)

    ok_client = ArkMaSubprocessClient(cli_executable=str(bad_stderr_cli))
    created = ok_client.create_session(agent_id="a1", environment_id="e1", title="test")
    assert created["Result"]["Id"] == "sesn-clean-01"
    events = ok_client.send_turn_events(session_id="sesn-clean-01", text="hi")
    assert len(events) == 1

    corrupt_stdout_cli = tmp_path / "corrupt_stdout_cli.py"
    corrupt_stdout_cli.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "if 'create' in sys.argv:\n"
        "    sys.stdout.buffer.write(b'{\"Result\":{\"Id\":\"sesn-\\xff-bad\"}}\\n')\n"
        "    raise SystemExit(0)\n"
        "if 'send' in sys.argv:\n"
        "    sys.stdout.buffer.write(b'{\"type\":\"\\xff\"}\\n')\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    corrupt_stdout_cli.chmod(corrupt_stdout_cli.stat().st_mode | stat.S_IXUSR)

    bad_client = ArkMaSubprocessClient(cli_executable=str(corrupt_stdout_cli))
    with pytest.raises(ArkMaClientError) as create_exc:
        bad_client.create_session(agent_id="a1", environment_id="e1", title="test")
    assert create_exc.value.failure_kind == "contract_rejected"
    assert "non-UTF-8 stdout" in str(create_exc.value)

    with pytest.raises(ArkMaClientError) as send_exc:
        bad_client.send_turn_events(session_id="sesn-clean-01", text="hi")
    assert send_exc.value.failure_kind == "contract_rejected"
    assert "non-UTF-8 stdout" in str(send_exc.value)


@pytest.mark.parametrize(
    ("binding_mode", "expect_model_auth_header"),
    [
        (None, True),
        (True, True),
        (False, False),
    ],
)
def test_public_cli_turn_run_once_honors_per_agent_use_model_auth_over_loopback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    binding_mode: bool | None,
    expect_model_auth_header: bool,
) -> None:
    """Public `loopx turn run-once --host ark-managed-agent --execute` honors per-agent `use_model_auth=False`."""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    from loopx.control_plane.turn_driver.ark_ma_machine_config import (
        ARK_MANAGED_AGENT_NAMESPACE,
        ARK_MANAGED_AGENT_SCHEMA,
    )

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=1)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    observed_user_message_headers: list[dict[str, str]] = []
    created_agent_ids: list[str] = []
    captured_turn_key: dict[str, str] = {}

    class _LoopbackHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt: str, *_args: object) -> None:
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path.endswith("/sessions"):
                raw_agent = body.get("agent")
                created_agent_ids.append(
                    str(raw_agent.get("id") if isinstance(raw_agent, dict) else (raw_agent or body.get("agent_id") or ""))
                )
                self._send_json(200, {"id": "sesn-loopback-auth", "status": "idle"})
                return
            if self.path.endswith("/events"):
                observed_user_message_headers.append({k.lower(): v for k, v in self.headers.items()})
                import re as _re

                match = _re.search(r"sha256:[0-9a-f]{64}", json.dumps(body))
                if match:
                    captured_turn_key["value"] = match.group(0)
                self._send_json(200, {"data": [{"id": "sevt-user-1"}]})
                return
            self._send_json(404, {"error": "not_found"})

        def do_GET(self) -> None:  # noqa: N802
            if "/events" in self.path:
                if not observed_user_message_headers:
                    self._send_json(200, {"data": []})
                    return
                turn_result = json.dumps(
                    {
                        "schema_version": "loopx_turn_result_v0",
                        "turn_key": captured_turn_key.get("value", ""),
                        "result_kind": "wait",
                        "completed_phases": ["host_execute", "typed_result"],
                        "summary": "loopback ok",
                    }
                )
                self._send_json(
                    200,
                    {
                        "data": [
                            {"id": "sevt-user-1", "type": "user.message"},
                            {
                                "id": "sevt-agent-2",
                                "type": "agent.message",
                                "content": [{"type": "text", "text": turn_result}],
                            },
                            {
                                "id": "sevt-idle-3",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "end_turn"},
                            },
                        ]
                    },
                )
                return
            self._send_json(200, {"id": "sesn-loopback-auth", "status": "idle"})

    server = HTTPServer(("127.0.0.1", 0), _LoopbackHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        entry: dict[str, Any] = {"ark_agent_id": "agent-upstream-native-check"}
        if binding_mode is not None:
            entry["use_model_auth"] = binding_mode
        cfg_path = runtime / "machine" / "configuration.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {fixture.AGENT_ID: entry},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", f"http://127.0.0.1:{port}/api/v3")
        monkeypatch.setenv("ARK_API_KEY", "platform-key")
        monkeypatch.setenv("LOOPX_ARK_MA_MODEL_AUTH_ENV", "BYOK_SECRET_TOKEN")
        monkeypatch.setenv("BYOK_SECRET_TOKEN", "secret-byok-token")
        monkeypatch.setenv("LOOPX_ARK_MA_MODEL_AUTH_HEADER", "X-User-Model-Header-Authorization")
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)

        run_code, run_payload = fixture._run_cli(
            [
                "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                "turn", "run-once", "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
                "--project", str(project),
                "--turn-instance-id", f"cli-auth-{binding_mode}", "--host", "ark-managed-agent",
                "--execute",
            ]
        )
        assert run_code == 0, run_payload
        assert created_agent_ids == ["agent-upstream-native-check"]
        assert len(observed_user_message_headers) == 1
        headers = observed_user_message_headers[0]
        if expect_model_auth_header:
            assert headers.get("x-user-model-header-authorization") == "Bearer secret-byok-token", headers
        else:
            assert "x-user-model-header-authorization" not in headers, headers
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_turn_host_resumes_pre_upgrade_binding_without_use_model_auth_key(tmp_path: Path, monkeypatch) -> None:
    """Existing Ark MA session bindings created before `use_model_auth` existed must still resume when unset,
    while switching to an explicit `use_model_auth=False` or `True` must still reject profile mismatch."""
    import hashlib

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    req = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="t-pre-upgrade-1", action="start_new")
    first_events = _ok_turn_events(
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req["turn_key"],
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "summary": "turn 1",
        }
    )
    client = _FakeArkMaClient([first_events])
    res1 = run_ark_ma_turn_host(
        req,
        ark_agent_id="agent-upgrade-compat",
        runtime_root=runtime,
        environment_id="env-upgrade-compat",
        env="sandbox",
        use_model_auth=None,
        client=client,
    )
    assert res1["result_kind"] == "wait"

    # Verify the persisted digest matches the pre-upgrade schema (no `use_model_auth` key).
    legacy_digest = hashlib.sha256(
        json.dumps(
            {
                "env": "sandbox",
                "ark_agent_id": "agent-upgrade-compat",
                "environment_id": "env-upgrade-compat",
                "profile": "",
                "base_url": "",
                "vault_ids": [],
            },
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()
    binding_docs = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in runtime.rglob("*.json")
        if "session_profile_digest" in path.read_text(encoding="utf-8")
    ]
    assert binding_docs, "expected persisted session binding file"
    assert any(doc.get("session_profile_digest") == legacy_digest for doc in binding_docs), binding_docs

    # Resuming with use_model_auth=None reuses the pre-upgrade session seamlessly.
    req2 = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid="t-pre-upgrade-2", action="resume")
    second_events = _ok_turn_events(
        {
            "schema_version": "loopx_turn_result_v0",
            "turn_key": req2["turn_key"],
            "result_kind": "wait",
            "completed_phases": ["host_execute", "typed_result"],
            "summary": "turn 2",
        },
        turn_id="turn-ma-002",
    )
    client2 = _FakeArkMaClient([second_events])
    res2 = run_ark_ma_turn_host(
        req2,
        ark_agent_id="agent-upgrade-compat",
        runtime_root=runtime,
        environment_id="env-upgrade-compat",
        env="sandbox",
        use_model_auth=None,
        client=client2,
    )
    assert res2["result_kind"] == "wait"
    assert len(client2.created_sessions) == 0, "must reuse existing session on upgrade without creating a new one"

    # Switching to explicit use_model_auth=False still rejects incompatible reuse.
    with pytest.raises(BuiltInHostError, match="profile changed"):
        run_ark_ma_turn_host(
            req2,
            ark_agent_id="agent-upgrade-compat",
            runtime_root=runtime,
            environment_id="env-upgrade-compat",
            env="sandbox",
            use_model_auth=False,
            client=_FakeArkMaClient([second_events]),
        )
