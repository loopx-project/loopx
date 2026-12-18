"""Verify Self-Hosted Ark MA enables local progressive + delta context delivery while keeping remote-only parity."""
from __future__ import annotations

import copy
import importlib.util
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.native_chat.steward_turn_context import build_steward_turn_prompt
from loopx.capabilities.native_chat.steward_turn_execution import _is_remote_only_ma_adapter
from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.control_plane.turn_driver.ark_ma_turn_host import (
    ARK_MA_HOST_KIND,
    ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION,
)
from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    isolate_sqlite_runtime,
)


def _fixture_module():
    path = Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"
    spec = importlib.util.spec_from_file_location("ark_ma_progressive_context_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build_captured_request(
    tmp_path: Path,
    fixture: Any,
    runtime: Path,
    registry: Path,
    *,
    tid: str,
) -> dict[str, Any]:
    code, plan = fixture._run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime),
            "--format",
            "json",
            "turn",
            "plan",
            "--goal-id",
            fixture.GOAL_ID,
            "--agent-id",
            fixture.AGENT_ID,
            "--turn-instance-id",
            tid,
            "--host",
            "generic-cli",
            "--iteration-context",
            "fresh",
            "--execution-mode",
            "isolated-headless",
            "--include-transaction-detail",
        ]
    )
    assert code == 0, plan
    captured = prepare_turn_decision_capture(
        copy.deepcopy(plan),
        journal_path=tmp_path / tid / "journal.json",
        decision=plan["work_contract"],
        existing_journal=False,
    )
    return build_loopx_turn_host_request(captured)


class _StubPromptHost:
    controller = None


def _render_ma_prompt(
    *,
    adapter: ArkMaChatAdapter,
    native_request: Mapping[str, Any],
    runtime: Path,
    session_id: str,
    goal_id: str,
    agent_id: str,
    execution_policy: Mapping[str, Any] | None = None,
) -> str:
    policy = dict(
        execution_policy
        or {
            "type": "remote_managed_sandbox",
            "admittedWriteScope": "workspace_write",
            "self_hosted_tools": adapter.self_hosted_tools,
        }
    )
    remote_only_ma = _is_remote_only_ma_adapter(adapter)
    authority = extract_turn_authority(
        native_request,
        allow_local_capture_reader=not remote_only_ma,
    )
    deliver_model_input = managed_session_model_delivery(
        root=runtime / "context-delivery",
        host=ARK_MA_HOST_KIND,
        native_session=adapter.upstream_thread_id,
        session_id=session_id,
        identity=authority["_work_identity"],
        policy=policy,
        capture_id=str(native_request["turn_key"]),
        epoch=adapter.context_generation,
        remote_sandbox=remote_only_ma,
    )
    return build_steward_turn_prompt(
        _StubPromptHost(),
        actor={
            "schema_version": "loopx_managed_session_actor_v0",
            "goal_id": goal_id,
            "agent_id": agent_id,
        },
        session_id=session_id,
        request={"host": ARK_MA_HOST_KIND},
        authority=authority,
        context={},
        report_work=False,
        governance_work=False,
        managed_turn_active=True,
        steward_advancement=False,
        report_context="",
        deliver_model_input=deliver_model_input,
        remote_only_sandbox=remote_only_ma,
    )


def test_self_hosted_ark_ma_enables_progressive_and_delta_context_with_remote_only_parity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Self-hosted Ark MA offloads large capture sections via local progressive pointers; remote-only MA keeps inline parity."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture progressive context-read requires POSIX")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=8)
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

    req1 = _build_captured_request(tmp_path, fixture, runtime, registry, tid="ma-prog-t1")
    req2 = _build_captured_request(tmp_path, fixture, runtime, registry, tid="ma-prog-t2")

    # Default remote-only MA (self_hosted_tools=False) preserves inline delivery and remote detail instruction.
    remote_adapter = ArkMaChatAdapter(
        work_dir=project,
        ark_agent_id="agent-remote-test",
        session_id="sess-remote-01",
        self_hosted_tools=False,
    )
    assert _is_remote_only_ma_adapter(remote_adapter) is True
    assert _is_remote_only_ma_adapter(object()) is False
    remote_cold = _render_ma_prompt(
        adapter=remote_adapter,
        native_request=req1,
        runtime=runtime,
        session_id="chat-remote",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
    )
    remote_warm = _render_ma_prompt(
        adapter=remote_adapter,
        native_request=req2,
        runtime=runtime,
        session_id="chat-remote",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
    )
    assert ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION in remote_cold
    assert '"mode":"delta"' in remote_warm
    assert len(remote_warm.encode("utf-8")) < len(remote_cold.encode("utf-8"))

    # Self-hosted MA (self_hosted_tools=True) runs tools on the local LoopX host and unlocks progressive capture pointers.
    self_hosted_adapter = ArkMaChatAdapter(
        work_dir=project,
        ark_agent_id="agent-self-hosted-test",
        session_id="sess-local-01",
        self_hosted_tools=True,
    )
    assert _is_remote_only_ma_adapter(self_hosted_adapter) is False
    local_cold = _render_ma_prompt(
        adapter=self_hosted_adapter,
        native_request=req1,
        runtime=runtime,
        session_id="chat-local",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
    )
    local_warm = _render_ma_prompt(
        adapter=self_hosted_adapter,
        native_request=req2,
        runtime=runtime,
        session_id="chat-local",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
    )
    assert ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION not in local_cold
    assert "context-read" in local_cold
    assert len(local_cold.encode("utf-8")) < len(remote_cold.encode("utf-8"))
    assert '"mode":"delta"' in local_warm
    assert len(local_warm.encode("utf-8")) < len(local_cold.encode("utf-8"))

    # Rotating context_generation (e.g., after compaction) re-baselines cleanly.
    self_hosted_adapter.context_generation = "post-compaction-epoch-2"
    local_rebased = _render_ma_prompt(
        adapter=self_hosted_adapter,
        native_request=req2,
        runtime=runtime,
        session_id="chat-local",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
    )
    assert '"mode":"delta"' not in local_rebased
    assert "context-read" in local_rebased
    assert len(local_rebased.encode("utf-8")) < len(remote_cold.encode("utf-8"))

    # Read-only self-hosted MA policy disables general bash -> must keep verified inline context
    # Read-only self-hosted MA (both read_only_advisory policy and machine-configured
    # read_only_tools=True bindings) shares the unified progressive/delta context-read path
    # and executes strictly validated read-only `quota context-read` without opening general bash.
    from loopx.control_plane.turn_driver.ark_ma_self_hosted_tools import (
        build_workspace_self_hosted_tool_executor,
    )
    from loopx.command_invocation import current_loopx_cli_argv

    read_only_policy = {
        "type": "remote_managed_sandbox",
        "sandboxEnforced": True,
        "readOnlyEnforced": False,
        "workspacePath": str(project),
        "admittedWriteScope": "read_only_advisory",
    }
    assert _is_remote_only_ma_adapter(self_hosted_adapter) is False
    read_only_prompt = _render_ma_prompt(
        adapter=self_hosted_adapter,
        native_request=req1,
        runtime=runtime,
        session_id="chat-local-ro",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
        execution_policy=read_only_policy,
    )
    assert ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION not in read_only_prompt
    assert "context-read" in read_only_prompt
    assert len(read_only_prompt.encode("utf-8")) < len(remote_cold.encode("utf-8"))

    ro_binding_adapter = ArkMaChatAdapter(
        work_dir=project,
        ark_agent_id="agent-self-hosted-ro-binding",
        client=object(),
        session_id="sesn-self-hosted-ro-binding",
        self_hosted_tools=True,
        default_read_only_tools=True,
        default_read_only_bash_prefixes=("git status",),
    )
    writable_policy = {
        "type": "workspaceWrite",
        "sandboxEnforced": True,
        "readOnlyEnforced": False,
        "workspacePath": str(project),
        "admittedWriteScope": "workspace_write",
    }
    assert _is_remote_only_ma_adapter(ro_binding_adapter) is False
    ro_binding_prompt = _render_ma_prompt(
        adapter=ro_binding_adapter,
        native_request=req1,
        runtime=runtime,
        session_id="chat-local-ro-binding",
        goal_id=fixture.GOAL_ID,
        agent_id=fixture.AGENT_ID,
        execution_policy=writable_policy,
    )
    assert ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION not in ro_binding_prompt
    assert "context-read" in ro_binding_prompt
    assert len(ro_binding_prompt.encode("utf-8")) < len(remote_cold.encode("utf-8"))

    # Both empty-prefix and prefix-allowlisted read-only executors execute the emitted
    # `quota context-read` command while still failing closed on mutating/other commands.
    import shlex

    help_cmd = shlex.join([*current_loopx_cli_argv(), "--format", "json", "quota", "context-read", "--help"])
    ro_empty = build_workspace_self_hosted_tool_executor(work_dir=project, read_only=True)
    out_empty, err_empty = ro_empty({"name": "bash", "input": {"command": help_cmd}})
    assert err_empty is False and "context-read" in out_empty
    out_blocked, err_blocked = ro_empty({"name": "bash", "input": {"command": "echo nope"}})
    assert err_blocked is True and "disabled" in out_blocked.lower()

    ro_prefix_executor = build_workspace_self_hosted_tool_executor(
        work_dir=project,
        read_only=True,
        read_only_bash_prefixes=("git status",),
    )
    out_pref, err_pref = ro_prefix_executor({"name": "bash", "input": {"command": help_cmd}})
    assert err_pref is False and "context-read" in out_pref
    mut_cmd = shlex.join([*current_loopx_cli_argv(), "todo", "add", "--goal-id", "demo", "--text", "x", "--execute"])
    mut_out, mut_err = ro_prefix_executor({"name": "bash", "input": {"command": mut_cmd}})
    assert mut_err is True and "allowlist" in mut_out.lower()
