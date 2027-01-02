from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..control_plane.effect_runtime import EffectRuntimeRemoteError
from ..control_plane.quota.effective_action import EffectiveAction
from ..control_plane.runtime.effect_client_errors import node_probe_diagnostic_fields
from ..control_plane.turn_driver import (
    LOOPX_TURN_EXECUTION_SCHEMA_VERSION,
    TurnRecoveryBlockedError,
)
from ..control_plane.turn_driver.host_failure import quota_reset_fields, turn_host_error_code
from ..presentation.renderers.turn_envelope_markdown import (
    turn_envelope_budget_warning_lines,
)


def project_turn_plan_inspection(plan: dict[str, Any], runtime_root: Path) -> None:
    """Copy display fields from the original Python values, then pin the rest."""
    paths = plan.pop("_inspection_paths", None)
    if not paths or not plan.get("ok"):
        return
    source = plan["work_contract"]
    preview: dict[str, Any] = {}
    for path in paths:
        value = source
        for field in path:
            if not isinstance(value, dict) or field not in value:
                break
            value = value[field]
        else:
            target = preview
            for field in path[:-1]:
                target = target.setdefault(field, {})
            target[path[-1]] = value

    from .context_machine import capture_context_recovery

    detail = capture_context_recovery(source, runtime_root=runtime_root, index_and_select=False)
    if detail.get("available") is False:
        return  # The original complete plan is the fallback.
    plan["work_contract"] = preview
    plan["detail_ref"] = {**detail, "instruction": (
        "This inspection shows the current decision and authoring guidance. "
        "Before a decision or action that depends on other Goal requirements or evidence, "
        "append --list or --select '<pointer>' to the command to read the necessary fields from this exact work contract. "
        "The plan and its saved source grant no execution authority."
    )}


def _turn_start_observation_lines(payload: Mapping[str, object]) -> list[str]:
    dispatch = payload.get("turn_start_capability_hook_dispatch")
    if not isinstance(dispatch, Mapping):
        return []
    lines = []
    for result in dispatch.get("results", []):
        readback = result.get("readback")
        if isinstance(readback, Mapping):
            lines.extend(f"- {result['capability_id']}: {line}" for line in readback.get("summary_lines", []))
    return lines


def format_turn_journal_observation(
    journal_readback: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Build the canonical `journal_observation` projection for failed/error Turn payloads."""
    return {
        "scope": "original_turn",
        "status": "observed" if journal_readback is not None else "unavailable",
        **({key: journal_readback[key] for key in (
            "journal_consistent", "journal_status", "completed_phases",
            "recorded_effects", "recovery_decision",
        )} if journal_readback is not None else {}),
    }


def read_turn_journal_readback(
    runtime_root: Path,
    *,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    inspect_journal: Callable[..., Mapping[str, Any] | None],
    retry_failed: bool = False,
) -> Mapping[str, Any] | None:
    """Safely inspect an original Turn journal, returning None when unavailable."""
    if not turn_key:
        return None
    try:
        kwargs: dict[str, Any] = {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "turn_key": turn_key,
        }
        if retry_failed:
            kwargs["retry_failed"] = True
        return inspect_journal(runtime_root, **kwargs)
    except Exception:  # noqa: BLE001 - retain original error and unknown effects
        return None


def attach_failed_turn_journal_observation(
    result: dict[str, Any],
    *,
    payload: Mapping[str, Any],
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    inspect_journal: Callable[..., Mapping[str, Any] | None],
    retry_failed: bool = False,
) -> None:
    """Ensure normal failed Turn execution payloads carry canonical `journal_observation`."""
    if result.get("ok") is False and "journal_observation" not in result:
        transaction = payload.get("transaction")
        transaction_map = transaction if isinstance(transaction, Mapping) else {}
        turn_key = str(result.get("resume_turn_key") or transaction_map.get("turn_key") or "")
        readback = read_turn_journal_readback(
            runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            turn_key=turn_key,
            inspect_journal=inspect_journal,
            retry_failed=retry_failed,
        )
        result["journal_observation"] = format_turn_journal_observation(readback)


def build_turn_error_payload(
    planned: dict[str, Any], exc: Exception, *, turn_command: str,
    execution_started: bool = False,
    journal_readback: Mapping[str, Any] | None = None,
    prior_decision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Preserve the failed Turn's identity and effect readback at the CLI edge."""

    transaction = planned.get("transaction")
    transaction = transaction if isinstance(transaction, Mapping) else {}
    turn_key = str(transaction.get("turn_key") or "")
    run_once = turn_command == "run-once"
    if run_once and prior_decision is None:
        route = planned.get("route")
        source = planned.get("work_contract")
        if (isinstance(route, Mapping) and route.get("would_invoke_host") is False
                and route.get("effective_action") == EffectiveAction.UNSETTLED_HOST_TURN_RECOVERY.value
                and isinstance(source, Mapping)):
            recovery = source.get("unsettled_host_turn_recovery")
            if isinstance(recovery, Mapping):
                prior_decision = source
                execution_started = False
    resume: dict[str, object] = {}
    prior_recovery = prior_decision.get("unsettled_host_turn_recovery") if prior_decision is not None else None
    if run_once and isinstance(prior_recovery, Mapping):
        resume["unsettled_host_turn_recovery"] = dict(prior_recovery)
        prior_instance = prior_recovery.get("resume_turn_instance_id")
        if isinstance(prior_instance, str) and prior_instance:
            resume["resume_turn_instance_id"] = prior_instance
        else:
            contract = prior_decision.get("interaction_contract") if prior_decision is not None else None
            cli = contract.get("cli_channel") if isinstance(contract, Mapping) else None
            actions = cli.get("next_cli_actions") if isinstance(cli, Mapping) else None
            if isinstance(actions, list) and actions and all(isinstance(action, str) for action in actions):
                resume["next_cli_actions"] = actions
    elif run_once and turn_key:
        resume = {
            "resume_turn_key": turn_key,
            "journal_ref": f"turn:{turn_key.removeprefix('sha256:')[:16]}",
        }
    error_code = getattr(exc, "code", None)
    if not isinstance(error_code, str) or not error_code:
        error_code = turn_host_error_code(exc)
    if not isinstance(error_code, str) and isinstance(exc, EffectRuntimeRemoteError):
        error_code = exc.diagnostic_code
    error_payload = getattr(exc, "payload", None)
    planned_effects = planned.get("effects")
    planned_effects = planned_effects if isinstance(planned_effects, Mapping) else {}
    # Once the executor was entered an exception can follow a protected effect.
    #  The original journal is
    # projected separately so a replay never looks like a second host launch.
    effects = {
        key: True if planned_effects.get(key) is True else None if execution_started else False
        for key in ("host_invoked", "state_written", "scheduler_acknowledged", "quota_spent")
    }
    preparation_effects = getattr(exc, "execution_effects", None)
    if isinstance(preparation_effects, Mapping):
        effects.update({key: preparation_effects[key] for key in effects if key in preparation_effects})
    return {
        **({"error_code": error_code, **(error_payload if isinstance(error_payload, Mapping) else {})}
           if isinstance(error_code, str) else {}),
        **quota_reset_fields(exc, error_code),
        **node_probe_diagnostic_fields(exc),
        "ok": False,
        "schema_version": (
            LOOPX_TURN_EXECUTION_SCHEMA_VERSION if run_once else "loopx_turn_plan_v0"
        ),
        "mode": "run_once" if run_once else "plan",
        "error": str(exc),
        "effects": effects,
        "effects_scope": "current_invocation",
        **({"journal_observation": format_turn_journal_observation(journal_readback)}
           if execution_started else {}),
        **resume,
        **({"recovery_decision": exc.decision}
           if isinstance(exc, TurnRecoveryBlockedError) else {}),
    }


def attach_bound_turn_recovery_locator(
    err_payload: dict[str, Any],
    *,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    turn_instance_id: str | None,
    goal_ref: Mapping[str, object] | None,
) -> None:
    """Offer replay only for a unique journal bound to the current receipt."""
    recovery = err_payload.get("unsettled_host_turn_recovery")
    if not (turn_instance_id and isinstance(recovery, Mapping) and recovery.get("scope") == "current_turn"
            and recovery.get("turn_instance_id") == turn_instance_id and recovery.get("binding_kind") == "todo"
            and isinstance(recovery.get("binding_id"), str) and recovery["binding_id"]):
        return
    from ..control_plane.turn_driver.journal_store import find_loopx_turn_key_by_instance

    # An instance alone is not a stable journal locator. Preserve the bound
    # recovery actions if the original journal is missing or ambiguous.
    err_payload.pop("resume_turn_instance_id", None)
    err_payload.pop("resume_turn_key", None)
    try:
        original = find_loopx_turn_key_by_instance(
            runtime_root, goal_id=goal_id, agent_id=agent_id, turn_instance_id=turn_instance_id,
            receipt_todo_id=recovery["binding_id"], receipt_goal_ref=goal_ref,
        )
    except Exception:  # noqa: BLE001 - preserve the bounded recovery action and original error
        return
    if original is not None:
        err_payload["resume_turn_instance_id"] = turn_instance_id
        err_payload["resume_turn_key"] = original
        err_payload["error"] += f". Use --resume-turn-key {original} to read the original Turn journal."


def _turn_plan_readback_lines(payload: Mapping[str, object]) -> list[str]:
    """Render the existing inspection source; never recompute admission here."""
    source = payload.get("work_contract")
    if payload.get("schema_version") != "loopx_turn_plan_v1" or not isinstance(source, Mapping):
        return []
    lines = [
        "Inspection only; this plan does not authorize execution.",
        f"- should_run: {source.get('should_run')}",
        f"- effective_action: {source.get('effective_action')}",
    ]
    reason = source.get("reason")
    if isinstance(reason, str) and reason:
        lines.append(f"- reason: {reason}")
    selected = source.get("selected_todo")
    if isinstance(selected, Mapping) and selected.get("todo_id"):
        lines.extend([
            "", "## Selected work (summary)",
            f"- todo_id: {selected['todo_id']}",
        ])
        text = selected.get("text")
        if isinstance(text, str) and text:
            lines.append(text)
    # The explicit detail surface carries the original contract and transaction.
    # Keep every field, including future owner additions, instead of introducing
    # a second hand-maintained projection of their execution semantics.
    return [*lines, "", "## Full plan (inspection only)", "```json",
            json.dumps(payload, ensure_ascii=False, indent=2), "```", ""]


def render_loopx_turn_plan_markdown(
    payload: dict[str, object], *, include_transaction_detail: bool = False,
) -> str:
    if not payload.get("ok"):
        error = payload.get("error") or "invalid TurnEnvelope contract"
        return f"LoopX Turn plan failed: {error}"
    host = payload.get("host") if isinstance(payload.get("host"), dict) else {}
    route = payload.get("route") if isinstance(payload.get("route"), dict) else {}
    capability = payload.get("capability_action") if isinstance(payload.get("capability_action"), dict) else {}
    intent = capability.get("intent") if isinstance(capability.get("intent"), dict) else {}
    envelope = payload.get("turn_envelope")
    observation = payload.get("turn_start_capability_hook_dispatch")
    return "\n".join(
        [
            "# LoopX Turn Plan",
            *(_turn_plan_readback_lines(payload) if include_transaction_detail else []),
            f"- host: {host.get('kind')}",
            f"- execution_mode: {host.get('execution_mode')}",
            f"- route: {route.get('kind')}",
            *([str(route["reason"])] if route.get("material_review_source") and route.get("reason") else []),
            f"- would_invoke_host: {route.get('would_invoke_host')}",
            ("- side_effects: registered capability observation"
             if isinstance(observation, dict) and (observation.get("uncertain_local_effects") or any(
                 row.get("local_private_state_mutated") is not False for row in observation.get("results", [])))
             else "- side_effects: none"),
            *_turn_start_observation_lines(payload),
            *(["- capability_action: required (not executed)",
               f"- next_command: {capability.get('command') or intent.get('command')}"] if capability else []),
            *turn_envelope_budget_warning_lines(
                envelope if isinstance(envelope, dict) else {}
            ),
        ]
    )


def _codex_role_preview_lines(payload: dict[str, object]) -> list[str]:
    role_preview = payload.get("codex_role_preview")
    if not isinstance(role_preview, dict):
        return []
    observed = role_preview.get("observed_roles")
    roles = ", ".join(role for role in observed if role in ("controller", "worker")) if isinstance(observed, list) else ""
    lines = [f"- native_role_attempt: {role_preview.get('attempt') or 'not started'}",
             f"- native_roles_observed: {roles or 'none'}"]
    configuration = payload.get("codex_role_configuration")
    if isinstance(configuration, dict):
        lines.append(f"- native_iteration_context: {configuration['iteration_context']}")
        lines.append(f"- native_operator_input: {'enabled' if configuration['operator_input'] else 'disabled'}")
    native_calls = role_preview.get("native_calls")
    if isinstance(native_calls, dict):
        for role in ("controller", "worker"):
            call = native_calls.get(role)
            if isinstance(call, dict):
                status = "returned" if call.get("returned") else "result unobserved"
                if call.get("receipt_correction") is True:
                    status += ", receipt correction"
                lines.append(f"- {role}_native_call: {call.get('sequence')} ({status})")
    token_usage = role_preview.get("token_usage")
    if isinstance(token_usage, dict):
        for role in ("controller", "worker"):
            counters = token_usage.get(role)
            if isinstance(counters, dict):
                lines.append(f"- {role}_token_usage: {json.dumps(counters, sort_keys=True)}")
    unobserved = role_preview.get("unobserved_usage_roles")
    if isinstance(unobserved, list) and unobserved:
        lines.append(f"- unobserved_usage_roles: {', '.join(role for role in unobserved if role in ('controller', 'worker'))}")
    return lines


def _effective_launch_config_lines(payload: dict[str, object]) -> list[str]:
    cfg = payload.get("effective_launch_config")
    if not isinstance(cfg, dict):
        return []
    lines: list[str] = []
    short_fp = cfg.get("startup_fingerprint_short")
    full_fp = cfg.get("startup_fingerprint")
    if isinstance(short_fp, str) and short_fp:
        suffix = f" ({full_fp})" if isinstance(full_fp, str) and full_fp else ""
        lines.append(f"- startup_fingerprint: {short_fp}{suffix}")
    fold = cfg.get("fold")
    if isinstance(fold, dict):
        reason = fold.get("fallback_reason")
        reason_part = f", reason={reason}" if isinstance(reason, str) and reason else ""
        tier = fold.get("host_tier") or "unknown"
        lines.append(
            f"- effective_fold_mode: {fold.get('effective_mode')} "
            f"(configured={fold.get('configured_mode')}, source={fold.get('source')}, "
            f"host_tier={tier}, keep_raw_fallback={fold.get('keep_raw_fallback')}{reason_part})"
        )
    ws = cfg.get("workspace_isolation")
    if isinstance(ws, dict):
        lines.append(
            f"- workspace_isolation: {ws.get('mode')} "
            f"(rollback_safe={ws.get('rollback_safe')}, non_git_degraded={ws.get('non_git_degraded')})"
        )
    return lines


def render_loopx_turn_execution_markdown(payload: dict[str, object]) -> str:
    effects = payload.get("effects") if isinstance(payload.get("effects"), dict) else {}
    raw_admission = payload.get("admission")
    admission: dict[str, Any] = raw_admission if isinstance(raw_admission, dict) else {}
    next_ms = admission.get("next_eligible_at_ms")
    next_at = (
        datetime.fromtimestamp(next_ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        if isinstance(next_ms, (int, float)) and not isinstance(next_ms, bool)
        else None
    )
    receipt = payload.get("receipt") if isinstance(payload.get("receipt"), dict) else {}
    validation = (
        payload.get("validation") if isinstance(payload.get("validation"), dict) else {}
    )
    recovery = (
        payload.get("recovery") if isinstance(payload.get("recovery"), dict) else {}
    )
    planned = (
        recovery.get("planned")
        if isinstance(recovery.get("planned"), dict)
        else {}
    )
    actual = (
        recovery.get("actual") if isinstance(recovery.get("actual"), dict) else {}
    )
    managed_executor = (
        payload.get("managed_executor")
        if isinstance(payload.get("managed_executor"), dict)
        else {}
    )
    output_token_budget = (
        managed_executor.get("output_token_budget")
        if isinstance(managed_executor.get("output_token_budget"), dict)
        else {}
    )
    raw_host_failure = payload.get("host_failure")
    host_failure: dict[str, Any] = raw_host_failure if isinstance(raw_host_failure, dict) else {}
    retry = host_failure.get("retry")
    retry = retry if isinstance(retry, dict) else {}
    journal_observation = (
        payload.get("journal_observation")
        if isinstance(payload.get("journal_observation"), dict) else {}
    )
    prior_instance = payload.get("resume_turn_instance_id")
    next_actions = payload.get("next_cli_actions")
    return "\n".join(
        [
            "# LoopX Turn Run Once",
            f"- status: {payload.get('status')}",
            *_codex_role_preview_lines(payload),
            *_effective_launch_config_lines(payload),
            f"- result_kind: {payload.get('result_kind')}",
            *(
                [f"- interval_reason: {admission.get('reason')}",
                 *([f"- next_eligible_at: {next_at}"] if next_at else [])]
                if payload.get("status") == "interval_wait" else []
            ),
            *(
                [f"- execution_profile: {managed_executor['execution_profile']}"]
                if managed_executor.get("execution_profile") else []
            ),
            *(
                [f"- output_token_limit: {output_token_budget.get('max_tokens')}",
                 f"- output_token_limit_scope: {output_token_budget.get('scope')}"]
                if output_token_budget else []
            ),
            *(
                [f"- host_failure_kind: {host_failure.get('kind')}",
                 f"- host_failure_retryable: {host_failure.get('retryable')}",
                 *([f"- host_failure_attempt: {host_failure['attempt']}"]
                   if "attempt" in host_failure else []),
                 *([f"- host_failure_max_attempts: {retry.get('max_attempts')}",
                    f"- host_failure_backoff_seconds: {retry.get('backoff_seconds')}",
                    "Retry policy is a scheduling hint. Recovery must still be admitted against the original Turn journal."]
                   if retry else []),
                 *([f"- failure_reason: {payload.get('reason')}"]
                   if host_failure.get("kind") == "output_budget_exhausted" else [])]
                if host_failure else []
            ),
            f"- validation: {validation.get('status')}",
            f"- recovery_kind: {validation.get('recovery_kind')}",
            f"- next_phase: {receipt.get('next_phase')}",
            f"- host_invoked: {effects.get('host_invoked')}",
            f"- state_written: {effects.get('state_written')}",
            f"- quota_spent: {effects.get('quota_spent')}",
            *_turn_start_observation_lines(payload),
            *([f"- error: {payload['error']}"] if payload.get("error") else []),
            *([f"- resume original Turn with `--resume-turn-instance-id {shlex.quote(prior_instance)}`"]
              if isinstance(prior_instance, str) and prior_instance and not payload.get("resume_turn_key") else []),
            *([f"- {action}" for action in next_actions if isinstance(action, str)]
              if isinstance(next_actions, list) else []),
            *(
                [
                    f"- reason: {payload['error_code']}",
                    *([f"- claim_command: {payload['claim_command']}",
                       f"- next_step: {payload['next_step']}"] if payload.get("claim_command") else []),
                ]
                if payload.get("status") == "execution_preparation_required" else []
            ),
            *([f"- journal_readback: {journal_observation.get('status')}",
               f"- recorded_effects: {journal_observation.get('recorded_effects')}",
               f"- recovery_from: {(journal_observation.get('recovery_decision') or {}).get('resume_from')}",
               f"- recovery_reinvoke_host: {(journal_observation.get('recovery_decision') or {}).get('reinvoke_host')}"]
              if journal_observation else []),
            *(
                [
                    f"- recovery_plan: {planned.get('action')}",
                    f"- recovery_from: {planned.get('resume_from')}",
                    f"- recovery_reinvoke_host: {planned.get('reinvoke_host')}",
                    f"- recovery_reason: {planned.get('reason')}",
                    f"- recovery_actual: {actual.get('status')}",
                    f"- recovery_result_status: {actual.get('journal_status')}",
                ]
                if planned
                else []
            ),
        ]
    )


def render_loopx_turn_journal_inspection_markdown(
    payload: dict[str, object],
) -> str:
    if not payload.get("ok"):
        error = payload.get("error") or "Turn journal inspection failed"
        return f"LoopX Turn journal inspection failed: {error}"
    completed_phases = payload.get("completed_phases")
    violations = payload.get("violations")
    host_attempt_usage = payload.get("host_attempt_usage")
    host_attempt_runtime = payload.get("host_attempt_runtime")
    recovery = (
        payload.get("recovery_decision")
        if isinstance(payload.get("recovery_decision"), dict)
        else {}
    )
    last_recovery = (
        payload.get("last_recovery")
        if isinstance(payload.get("last_recovery"), dict)
        else {}
    )
    last_planned = (
        last_recovery.get("planned")
        if isinstance(last_recovery.get("planned"), dict)
        else {}
    )
    last_actual = (
        last_recovery.get("actual")
        if isinstance(last_recovery.get("actual"), dict)
        else {}
    )
    checks = recovery.get("checks") if isinstance(recovery.get("checks"), list) else []
    rendered_checks = ", ".join(
        ":".join(
            str(part)
            for part in (check.get("kind"), check.get("outcome"), check.get("reason"))
            if part
        )
        for check in checks
        if isinstance(check, dict)
    )
    return "\n".join(
        [
            "# LoopX Turn Journal Inspection",
            *_codex_role_preview_lines(payload),
            f"- recovery_action: {recovery.get('action')}",
            f"- recovery_can_continue: {recovery.get('can_continue')}",
            f"- recovery_from: {recovery.get('resume_from')}",
            f"- recovery_reinvoke_host: {recovery.get('reinvoke_host')}",
            f"- recovery_reason: {recovery.get('reason')}",
            f"- recovery_checks: {rendered_checks or 'none'}",
            f"- journal_consistent: {payload.get('journal_consistent')}",
            f"- original_turn_recorded_effects: {payload.get('recorded_effects')}",
            *(
                [f"- host_attempt_usage: {json.dumps(host_attempt_usage, ensure_ascii=False)}"]
                if isinstance(host_attempt_usage, dict)
                else []
            ),
            *(
                [f"- host_attempt_runtime: {json.dumps(host_attempt_runtime, ensure_ascii=False)}"]
                if isinstance(host_attempt_runtime, dict)
                else []
            ),
            *(
                [
                    f"- last_recovery_plan: {last_planned.get('action')}",
                    f"- last_recovery_from: {last_planned.get('resume_from')}",
                    f"- last_recovery_actual: {last_actual.get('status')}",
                    f"- last_recovery_result_status: {last_actual.get('journal_status')}",
                    f"- last_recovery_host_invoked: {last_actual.get('host_invoked')}",
                ]
                if last_recovery
                else []
            ),
            f"- replay_decision: {payload.get('decision')}",
            f"- journal_status: {payload.get('journal_status')}",
            f"- replay_legal: {payload.get('replay_legal')}",
            f"- goal_matches: {payload.get('goal_matches')}",
            f"- owner_matches: {payload.get('owner_matches')}",
            f"- turn_key_matches: {payload.get('turn_key_matches')}",
            (
                "- phases_form_ordered_prefix: "
                f"{payload.get('phases_form_ordered_prefix')}"
            ),
            "- completed_phases: "
            + (
                ", ".join(str(value) for value in completed_phases)
                if isinstance(completed_phases, list) and completed_phases
                else "none"
            ),
            f"- tombstone_retained: {payload.get('tombstone_retained')}",
            "- violations: "
            + (
                ", ".join(str(value) for value in violations)
                if isinstance(violations, list) and violations
                else "none"
            ),
            "- effects: none",
        ]
    )


def render_loopx_turn_journal_progress_markdown(
    payload: dict[str, object],
) -> str:
    """Render one allowlisted progress event from a Turn journal watch."""
    phases = payload.get("completed_phases")
    completed = (
        ", ".join(str(phase) for phase in phases)
        if isinstance(phases, list) and phases
        else "none"
    )
    return "\n".join(
        [
            "# LoopX Turn Progress",
            f"- journal_status: {payload.get('journal_status')}",
            f"- completed_phases: {completed}",
            *_codex_role_preview_lines(payload),
            "- effects: none",
        ]
    )


def render_loopx_turn_managed_step_markdown(payload: dict[str, object]) -> str:
    if not payload.get("ok"):
        error = payload.get("error") or "Turn managed step failed"
        return f"LoopX Turn managed step failed: {error}"
    continuation = (
        payload.get("retry_continuation")
        if isinstance(payload.get("retry_continuation"), dict)
        else {}
    )
    lineage = (
        payload.get("lineage") if isinstance(payload.get("lineage"), dict) else {}
    )
    return "\n".join(
        [
            "# LoopX Turn Managed Step",
            f"- disposition: {payload.get('disposition')}",
            f"- reason: {payload.get('reason')}",
            f"- turn_key: {payload.get('turn_key')}",
            f"- attempt: {payload.get('attempt')}"
            + (
                f"/{payload.get('max_attempts')}"
                if payload.get("max_attempts") is not None
                else ""
            ),
            f"- goal_id: {lineage.get('goal_id') or 'none'}",
            f"- agent_id: {lineage.get('agent_id') or 'none'}",
            f"- todo_id: {lineage.get('todo_id') or 'none'}",
            *(
                [
                    f"- retry_after_seconds: {continuation.get('retry_after_seconds')}",
                    f"- retry_strategy: {continuation.get('strategy')}",
                    "- same_turn: "
                    f"{continuation.get('same_turn')}; "
                    "retry_failed_turn: "
                    f"{continuation.get('retry_failed_turn')}",
                    "- fresh_envelope_required: "
                    f"{continuation.get('fresh_envelope_required')}; "
                    "model_fallback_allowed: "
                    f"{continuation.get('model_fallback_allowed')}",
                ]
                if continuation
                else ["- continuation: none"]
            ),
            "- execution_authority: none",
            "- effects: none",
        ]
    )
