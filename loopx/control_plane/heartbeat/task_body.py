"""Python adapter for the TypeScript-owned heartbeat task-body policy."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path

from ...project_prompt import render_turn_bootstrap
from ..effect_runtime import effect_runtime_projection_result
from .rules import (
    REWARD_MEMORY_OUTCOME_COMPACT_RULE,
    REWARD_MEMORY_OUTCOME_RULE,
    SCOPE_BOUNDED_WORK_RULE,
)

_TEMPLATE_BUNDLE: Mapping[str, object] = json.loads(
    Path(__file__).with_name("task_body_templates.json").read_text(encoding="utf-8")
)

# Native /goal bodies share a 4,000-character host cap with route arguments, so
# they carry this pointer and quota should-run delivers the full turn rule.
FINE_GRAINED_TURN_RULE_POINTER: str = str(_TEMPLATE_BUNDLE["fine_grained_turn_rule_pointer"])


def _plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(key): _plain_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(entry) for entry in value]
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    return str(value)


def _evaluate_str(action: str, **params: object) -> str:
    request: dict[str, object] = {"action": action}
    for key, value in params.items():
        request[key] = _plain_json(value)
    response = effect_runtime_projection_result("heartbeat.task_body.evaluate", request)
    result = response.get("result") if isinstance(response, Mapping) else None
    if not isinstance(result, str):
        raise RuntimeError(
            f"TypeScript heartbeat.task_body.evaluate ({action}) returned invalid payload"
        )
    return result


def _render_compact_policy_tail(*, material_queue_rule: str, permission_rule: str) -> str:
    return _evaluate_str(
        "render_compact_policy_tail",
        material_queue_rule=material_queue_rule,
        permission_rule=permission_rule,
    )


def bind_exact_turn_settlement_task_body(task_body: str, *, turn_instance_id: str | None) -> str:
    if turn_instance_id is None:
        return task_body
    return _evaluate_str(
        "bind_exact_turn_settlement_task_body",
        task_body=task_body,
        turn_instance_id=turn_instance_id,
        turn_bootstrap_bound=render_turn_bootstrap(value=turn_instance_id),
    )


def render_heartbeat_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str,
    reward_memory_rule: str = REWARD_MEMORY_OUTCOME_RULE, antigravity_app: bool = False,
    rules_in_guard: bool = False,
) -> str:
    return _evaluate_str(
        "render_heartbeat_task_body",
        goal_id=goal_id, active_state=active_state, cli_preflight=cli_preflight,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, quota_spend_command=quota_spend_command,
        refresh_state_command=refresh_state_command,
        progress_refresh_state_command=progress_refresh_state_command,
        material_queue_rule=material_queue_rule, permission_rule=permission_rule, cli_bin=cli_bin,
        agent_scope_instruction=agent_scope_instruction,
        expanded_prompt_command=expanded_prompt_command,
        compact_prompt_command=compact_prompt_command, brief_prompt_command=brief_prompt_command,
        thin_prompt_command=thin_prompt_command, reward_memory_rule=reward_memory_rule,
        antigravity_app=antigravity_app, rules_in_guard=rules_in_guard, turn_bootstrap=render_turn_bootstrap(),
    )


def render_brief_heartbeat_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str,
    reward_memory_rule: str = REWARD_MEMORY_OUTCOME_COMPACT_RULE, antigravity_app: bool = False,
    rules_in_guard: bool = False,
) -> str:
    return _evaluate_str(
        "render_brief_heartbeat_task_body",
        goal_id=goal_id, active_state=active_state, cli_preflight=cli_preflight,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, quota_spend_command=quota_spend_command,
        refresh_state_command=refresh_state_command,
        progress_refresh_state_command=progress_refresh_state_command,
        material_queue_rule=material_queue_rule, permission_rule=permission_rule, cli_bin=cli_bin,
        agent_scope_instruction=agent_scope_instruction,
        expanded_prompt_command=expanded_prompt_command,
        compact_prompt_command=compact_prompt_command, brief_prompt_command=brief_prompt_command,
        thin_prompt_command=thin_prompt_command, reward_memory_rule=reward_memory_rule,
        antigravity_app=antigravity_app, rules_in_guard=rules_in_guard, turn_bootstrap=render_turn_bootstrap(),
    )


def render_compact_heartbeat_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str,
    reward_memory_rule: str = REWARD_MEMORY_OUTCOME_COMPACT_RULE, antigravity_app: bool = False,
    rules_in_guard: bool = False,
) -> str:
    return _evaluate_str(
        "render_compact_heartbeat_task_body",
        goal_id=goal_id, active_state=active_state, cli_preflight=cli_preflight,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, quota_spend_command=quota_spend_command,
        refresh_state_command=refresh_state_command,
        progress_refresh_state_command=progress_refresh_state_command,
        material_queue_rule=material_queue_rule, permission_rule=permission_rule, cli_bin=cli_bin,
        agent_scope_instruction=agent_scope_instruction,
        expanded_prompt_command=expanded_prompt_command,
        compact_prompt_command=compact_prompt_command, brief_prompt_command=brief_prompt_command,
        thin_prompt_command=thin_prompt_command, reward_memory_rule=reward_memory_rule,
        antigravity_app=antigravity_app, rules_in_guard=rules_in_guard, turn_bootstrap=render_turn_bootstrap(),
    )


def render_visible_goal_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str, captured_context: bool = False,
) -> str:
    del (
        cli_preflight, quota_spend_command, refresh_state_command, progress_refresh_state_command,
        cli_bin, expanded_prompt_command, compact_prompt_command, brief_prompt_command,
        thin_prompt_command,
    )
    return _evaluate_str(
        "render_visible_goal_task_body",
        goal_id=goal_id, active_state=active_state,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, material_queue_rule=material_queue_rule,
        permission_rule=permission_rule, agent_scope_instruction=agent_scope_instruction,
        captured_context=captured_context,
    )


def render_traex_visible_goal_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str,
) -> str:
    del (
        cli_preflight, quota_spend_command, refresh_state_command, progress_refresh_state_command,
        cli_bin, expanded_prompt_command, compact_prompt_command, brief_prompt_command,
        thin_prompt_command,
    )
    return _evaluate_str(
        "render_traex_visible_goal_task_body",
        goal_id=goal_id, active_state=active_state,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, material_queue_rule=material_queue_rule,
        permission_rule=permission_rule, agent_scope_instruction=agent_scope_instruction,
    )


def _render_goal_task_body(
    *, goal_id: str, active_state: str, host_preamble: str, completion_subject: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, material_queue_rule: str,
    permission_rule: str, agent_scope_instruction: str, host_wait_rule: str,
    work_rule: str = SCOPE_BOUNDED_WORK_RULE, captured_context: bool = False,
) -> str:
    return _evaluate_str(
        "render_goal_task_body",
        goal_id=goal_id, active_state=active_state, host_preamble=host_preamble,
        completion_subject=completion_subject,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, material_queue_rule=material_queue_rule,
        permission_rule=permission_rule, agent_scope_instruction=agent_scope_instruction,
        host_wait_rule=host_wait_rule, work_rule=work_rule, captured_context=captured_context,
    )


def render_ark_managed_agent_goal_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str,
) -> str:
    del (
        cli_preflight, quota_spend_command, refresh_state_command, progress_refresh_state_command,
        cli_bin, expanded_prompt_command, compact_prompt_command, brief_prompt_command,
        thin_prompt_command,
    )
    return _evaluate_str(
        "render_ark_managed_agent_goal_task_body",
        goal_id=goal_id, active_state=active_state,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, material_queue_rule=material_queue_rule,
        permission_rule=permission_rule, agent_scope_instruction=agent_scope_instruction,
    )


def render_thin_heartbeat_task_body(
    *, goal_id: str, active_state: str, cli_preflight: str,
    pr_review_pre_quota_command: str, quota_guard_command: str, quota_spend_command: str,
    refresh_state_command: str, progress_refresh_state_command: str,
    material_queue_rule: str, permission_rule: str, cli_bin: str,
    agent_scope_instruction: str, expanded_prompt_command: str, compact_prompt_command: str,
    brief_prompt_command: str, thin_prompt_command: str,
    reward_memory_rule: str = REWARD_MEMORY_OUTCOME_COMPACT_RULE,
    antigravity_app: bool = False, resumed_codex_session: bool = False,
    rules_in_guard: bool = False,
) -> str:
    del (
        cli_preflight, quota_spend_command, refresh_state_command, progress_refresh_state_command,
        cli_bin, expanded_prompt_command, compact_prompt_command, brief_prompt_command,
        thin_prompt_command,
    )
    return _evaluate_str(
        "render_thin_heartbeat_task_body",
        goal_id=goal_id, active_state=active_state,
        pr_review_pre_quota_command=pr_review_pre_quota_command,
        quota_guard_command=quota_guard_command, material_queue_rule=material_queue_rule,
        permission_rule=permission_rule, agent_scope_instruction=agent_scope_instruction,
        reward_memory_rule=reward_memory_rule, antigravity_app=antigravity_app,
        resumed_codex_session=resumed_codex_session, rules_in_guard=rules_in_guard, turn_bootstrap=render_turn_bootstrap(),
    )


def render_observed_app_wake(payload: Mapping[str, object]) -> str:
    """Only unchanged unbound App loaders reuse an observed cold policy."""
    return _evaluate_str(
        "render_observed_app_wake",
        payload=payload,
        turn_bootstrap=render_turn_bootstrap(),
    )


def render_heartbeat_generator_inputs_markdown(payload: Mapping[str, object]) -> str:
    return _evaluate_str("render_heartbeat_generator_inputs_markdown", payload=payload)


def render_heartbeat_prompt_error_markdown(payload: Mapping[str, object]) -> str:
    return _evaluate_str("render_heartbeat_prompt_error_markdown", payload=payload)


def render_heartbeat_prompt_markdown(payload: Mapping[str, object]) -> str:
    return _evaluate_str("render_heartbeat_prompt_markdown", payload=payload)
