"""Parity, Unicode, and >8 MiB local-snapshot tests for heartbeat.task_body."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import subprocess
import types
from typing import TypedDict

import pytest

from loopx import install_contract, project_prompt
from loopx.control_plane.heartbeat import rules, task_body as current_task_body


class _BaseTaskBodyKwargs(TypedDict):
    goal_id: str
    active_state: str
    cli_preflight: str
    pr_review_pre_quota_command: str
    quota_guard_command: str
    quota_spend_command: str
    refresh_state_command: str
    progress_refresh_state_command: str
    material_queue_rule: str
    permission_rule: str
    cli_bin: str
    agent_scope_instruction: str
    expanded_prompt_command: str
    compact_prompt_command: str
    brief_prompt_command: str
    thin_prompt_command: str


def _load_baseline_task_body() -> types.ModuleType | None:
    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        ["git", "show", "origin/main:loopx/control_plane/heartbeat/task_body.py"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    mod = types.ModuleType("_baseline_heartbeat_task_body")
    mod.__package__ = "loopx.control_plane.heartbeat"
    mod.__file__ = str(repo_root / "loopx/control_plane/heartbeat/task_body.py")
    exec(compile(proc.stdout, mod.__file__, "exec"), mod.__dict__)
    return mod


def test_task_body_adapter_zero_any_and_compact_size() -> None:
    path = Path(__file__).resolve().parents[2] / "loopx/control_plane/heartbeat/task_body.py"
    source = path.read_text(encoding="utf-8")
    assert len(source.splitlines()) <= 300, f"task_body.py too large: {len(source.splitlines())}"
    assert re.search(r"#\s*type:\s*ignore\b", source) is None
    tree = ast.parse(source)
    any_refs = sum(
        1
        for node in ast.walk(tree)
        if (isinstance(node, ast.Name) and node.id == "Any")
        or (isinstance(node, ast.Attribute) and node.attr == "Any")
        or (isinstance(node, ast.alias) and node.name == "Any")
    )
    assert any_refs == 0, f"task_body.py has {any_refs} Any references"


def test_task_body_ts_actions_match_python_adapter_exactly() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    py_source = (repo_root / "loopx/control_plane/heartbeat/task_body.py").read_text(encoding="utf-8")
    ts_source = (repo_root / "loopx/control_plane/heartbeat/task_body_policy.ts").read_text(
        encoding="utf-8"
    )
    py_actions = set(re.findall(r'_evaluate_str\(\s*"([^"]+)"', py_source))
    ts_actions = set(re.findall(r'case "([^"]+)":', ts_source))
    assert py_actions == ts_actions, (
        f"task_body.py and task_body_policy.ts actions diverged: "
        f"only_in_py={sorted(py_actions - ts_actions)}, "
        f"only_in_ts={sorted(ts_actions - py_actions)}"
    )
    assert "select_and_render_task_body" not in ts_actions
    assert "selectTaskBodyMode" not in ts_source
    assert "selectAndRenderTaskBody" not in ts_source


def test_exact_byte_for_byte_parity_against_origin_main(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    baseline = _load_baseline_task_body()
    if baseline is None:
        pytest.skip("git origin/main unavailable in this checkout")

    assert current_task_body.FINE_GRAINED_TURN_RULE_POINTER == baseline.FINE_GRAINED_TURN_RULE_POINTER

    emoji_cjk_scope = (
        "Equal peer `peer-🚀` (peer_v1); scope: 中文任务🚀 + 𠮷 supplementary + $& literal {{goal_id}}."
    )
    base_kwargs: _BaseTaskBodyKwargs = {
        "goal_id": "goal-parity-🚀-中文",
        "active_state": "/fixture/ACTIVE_STATE_𠮷.md",
        "cli_preflight": "command -v loopx >/dev/null",
        "pr_review_pre_quota_command": "loopx heartbeat-prequota -g goal-parity -a agent-a",
        "quota_guard_command": 'loopx quota should-run --goal-id goal-parity --turn-instance-id "${LOOPX_TURN:?}"',
        "quota_spend_command": "loopx quota spend-slot --goal-id goal-parity",
        "refresh_state_command": "loopx refresh-state --goal-id goal-parity",
        "progress_refresh_state_command": "loopx refresh-state --goal-id goal-parity --classification delivery",
        "material_queue_rule": rules.DEFAULT_MATERIAL_QUEUE_RULE,
        "permission_rule": rules.DEFAULT_PERMISSION_RULE,
        "cli_bin": "loopx",
        "agent_scope_instruction": emoji_cjk_scope,
        "expanded_prompt_command": "loopx heartbeat-prompt --full --goal-id goal-parity",
        "compact_prompt_command": "loopx heartbeat-prompt --compact --goal-id goal-parity",
        "brief_prompt_command": "loopx heartbeat-prompt --brief --goal-id goal-parity",
        "thin_prompt_command": "loopx heartbeat-prompt --thin --goal-id goal-parity",
    }

    # Test compact policy tail variations.
    for mat_rule in (rules.DEFAULT_MATERIAL_QUEUE_RULE, "Custom material rule 🚀", ""):
        for perm_rule in (rules.DEFAULT_PERMISSION_RULE, "Custom perm rule 𠮷", ""):
            assert current_task_body._render_compact_policy_tail(
                material_queue_rule=mat_rule, permission_rule=perm_rule,
            ) == baseline._render_compact_policy_tail(
                material_queue_rule=mat_rule, permission_rule=perm_rule,
            )

    # Test all heartbeat modes with and without antigravity_app, reward_memory_rule, scope, prequota.
    for antigravity_app in (False, True):
        for scope in ("", emoji_cjk_scope):
            for prequota in ("", base_kwargs["pr_review_pre_quota_command"]):
                scoped_kwargs: _BaseTaskBodyKwargs = {
                    **base_kwargs,
                    "agent_scope_instruction": scope,
                    "pr_review_pre_quota_command": prequota,
                }
                for reward_rule in ("", rules.REWARD_MEMORY_OUTCOME_RULE, rules.REWARD_MEMORY_OUTCOME_COMPACT_RULE):
                    for name in (
                        "render_heartbeat_task_body",
                        "render_brief_heartbeat_task_body",
                        "render_compact_heartbeat_task_body",
                        "render_thin_heartbeat_task_body",
                    ):
                        assert getattr(current_task_body, name)(
                            **scoped_kwargs,
                            reward_memory_rule=reward_rule,
                            antigravity_app=antigravity_app,
                        ) == getattr(baseline, name)(
                            **scoped_kwargs,
                            reward_memory_rule=reward_rule,
                            antigravity_app=antigravity_app,
                        ), (name, antigravity_app, bool(scope), bool(prequota), bool(reward_rule))
                assert current_task_body.render_thin_heartbeat_task_body(
                    **scoped_kwargs,
                    antigravity_app=antigravity_app,
                    resumed_codex_session=True,
                ) == baseline.render_thin_heartbeat_task_body(
                    **scoped_kwargs,
                    antigravity_app=antigravity_app,
                    resumed_codex_session=True,
                )

    # Test visible goal / traex / ark / internal goal renderer.
    for captured_context in (False, True):
        assert current_task_body.render_visible_goal_task_body(
            **base_kwargs, captured_context=captured_context,
        ) == baseline.render_visible_goal_task_body(
            **base_kwargs, captured_context=captured_context,
        )
    assert current_task_body.render_traex_visible_goal_task_body(
        **base_kwargs
    ) == baseline.render_traex_visible_goal_task_body(**base_kwargs)
    assert current_task_body.render_ark_managed_agent_goal_task_body(
        **base_kwargs
    ) == baseline.render_ark_managed_agent_goal_task_body(**base_kwargs)

    # Test exact turn settlement binding on POSIX and Windows PowerShell.
    for windows_mode in (False, True):
        monkeypatch.setattr(project_prompt, "_is_windows_host", lambda wm=windows_mode: wm)
        monkeypatch.setattr(install_contract, "_is_windows_host", lambda wm=windows_mode: wm)
        body = current_task_body.render_thin_heartbeat_task_body(**base_kwargs)
        assert body == baseline.render_thin_heartbeat_task_body(**base_kwargs)
        for turn_id in (None, "turn-2026-12-11T16:00:00Z", "turn-$&-$$-🚀"):
            assert current_task_body.bind_exact_turn_settlement_task_body(
                body, turn_instance_id=turn_id,
            ) == baseline.bind_exact_turn_settlement_task_body(
                body, turn_instance_id=turn_id,
            )

    monkeypatch.setattr(project_prompt, "_is_windows_host", lambda: False)
    monkeypatch.setattr(install_contract, "_is_windows_host", lambda: False)

    # Test observed app wake.
    for wake_prequota in (None, "loopx heartbeat-prequota -g goal-wake -a peer-1"):
        wake_payload: dict[str, object] = {
            "goal_id": "goal-wake-🚀",
            "agent_id": "peer-1",
            "agent_scopes": ["中文范围𠮷.", "second scope!"],
            "cli_bin": "loopx",
            "quota_guard_command": "loopx quota should-run --goal-id goal-wake",
            "pr_review_pre_quota_command": wake_prequota,
            "material_queue_rule": rules.DEFAULT_MATERIAL_QUEUE_RULE,
            "permission_rule": "Custom permission rule.",
        }
        assert current_task_body.render_observed_app_wake(wake_payload) == (
            baseline.render_observed_app_wake(wake_payload)
        )

    # Test markdown renderers across all styles, profiles, quotes, and error paths.
    sample_body = current_task_body.render_thin_heartbeat_task_body(**base_kwargs)
    markdown_payloads: list[dict[str, object]] = [
        {
            "ok": True,
            "goal_id": "goal-md-🚀",
            "active_state": "/path/state.md",
            "active_state_source": "explicit",
            "resolved_active_state": "/path/state.md",
            "compact": False,
            "brief": False,
            "thin": True,
            "cli_bin": "loopx",
            "agent_id": "agent-a",
            "agent_model": "peer_v1",
            "agent_role": "peer-agent",
            "agent_scopes": ["scope 'single'", 'scope "double"', "中文🚀𠮷"],
            "thin_prompt_command": "loopx heartbeat-prompt --thin",
            "pr_review_pre_quota_command": base_kwargs["pr_review_pre_quota_command"],
            "quota_guard_command": base_kwargs["quota_guard_command"],
            "quota_spend_command": base_kwargs["quota_spend_command"],
            "cli_preflight": base_kwargs["cli_preflight"],
            "runtime_profile": "antigravity_app",
            "interface_budget": {
                "mode": "thin",
                "budget_char_count": 1234,
                "max_chars": 5100,
                "within_budget": True,
            },
            "task_body": sample_body,
        },
        {
            "ok": True,
            "goal_id": "goal-traex",
            "visible_goal_host": "traex-cli",
            "active_state": "/a/state.md",
            "resolved_active_state": "/b/state.md",
            "brief": True,
            "thin": False,
            "compact": False,
            "brief_prompt_command": "loopx heartbeat-prompt --brief",
            "pr_review_pre_quota_command": None,
            "quota_guard_command": "loopx quota should-run",
            "task_body": "different body",
        },
        {
            "ok": True,
            "goal_id": "goal-full",
            "compact": False,
            "brief": False,
            "thin": False,
            "runtime_profile": "trae_app",
            "expanded_prompt_command": "e",
            "compact_prompt_command": "c",
            "brief_prompt_command": "b",
            "thin_prompt_command": "t",
            "task_body": "body",
        },
        {
            "ok": False,
            "goal_id": "goal-err",
            "error": "boom 🚀",
            "compact": True,
            "brief": False,
            "thin": False,
        },
        {
            "ok": False,
            "goal_id": "goal-err-empty",
            "error": "",
        },
    ]
    for payload in markdown_payloads:
        assert current_task_body.render_heartbeat_generator_inputs_markdown(payload) == (
            baseline.render_heartbeat_generator_inputs_markdown(payload)
        )
        assert current_task_body.render_heartbeat_prompt_error_markdown(payload) == (
            baseline.render_heartbeat_prompt_error_markdown(payload)
        )
        assert current_task_body.render_heartbeat_prompt_markdown(payload) == (
            baseline.render_heartbeat_prompt_markdown(payload)
        )


def test_over_8mib_payload_uses_local_snapshot_transport_without_request_too_large() -> None:
    # Exceed the 8 MiB inline JSON-RPC request limit to prove
    # effect_runtime_projection_result transparently falls back to local snapshot.
    large_scope = "SCOPE_CHUNK_🚀_𠮷_" + ("x" * (8 * 1024 * 1024 + 512 * 1024))
    rendered = current_task_body.render_thin_heartbeat_task_body(
        goal_id="large-snapshot-goal",
        active_state="/fixture/ACTIVE_STATE.md",
        cli_preflight="",
        pr_review_pre_quota_command="",
        quota_guard_command="loopx quota should-run --goal-id large-snapshot-goal",
        quota_spend_command="",
        refresh_state_command="",
        progress_refresh_state_command="",
        material_queue_rule=rules.DEFAULT_MATERIAL_QUEUE_RULE,
        permission_rule=rules.DEFAULT_PERMISSION_RULE,
        cli_bin="loopx",
        agent_scope_instruction=large_scope,
        expanded_prompt_command="",
        compact_prompt_command="",
        brief_prompt_command="",
        thin_prompt_command="",
    )
    assert rendered.startswith("Advance `large-snapshot-goal` from /fixture/ACTIVE_STATE.md.")
    assert large_scope in rendered
    assert len(rendered.encode("utf-8")) > 8 * 1024 * 1024
