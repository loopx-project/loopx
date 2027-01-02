"""Hook-boundary handler for receipt-gated Todo semantic-unit anchor and fold swaps.

Semantic validation, anti-whitewashing receipt construction, net token gating,
and KeepRaw rollback stay owned by TypeScript (`quota/stage_then_swap.ts`).
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import json

from ...hosts.codex_capabilities import (
    CODEX_CLI_HOOKS_HOST_CAPABILITIES as CODEX_CLI_HOOKS_HOST_CAPABILITIES,
)
from ..effect_runtime import EffectRuntimeRejected, EffectRuntimeRemoteError, EffectRuntimeStartupError
from ..quota.turn_envelope import (
    build_semantic_unit_fold_swap,
    evaluate_semantic_unit_verifier_gate,
    plan_stage_then_swap_prefetch,
    record_semantic_unit_anchor,
    validate_replayed_semantic_unit_verifier_gate,
)
from .epoch_prefetch import (
    DEFAULT_TOKENIZER_ENCODING,
    count_verifiable_tokens,
    run_bounded_prefetch_subprocess as run_bounded_prefetch_subprocess,
)


def _as_object_dict(value: object) -> dict[str, object]:
    if isinstance(value, Mapping):
        return {str(k): v for k, v in value.items()}
    return {}


def _as_str_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    return [item for item in value if isinstance(item, str)]


def _opt_int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _semantic_unit_fold_replay_key(
    fold_cfg: Mapping[str, object],
    context_epoch: str,
) -> str | None:
    todo_id = fold_cfg.get("todo_id")
    turn_id = fold_cfg.get("turn_instance_id")
    receipt = fold_cfg.get("completion_receipt")
    receipt_id = receipt.get("completion_receipt_id") if isinstance(receipt, Mapping) else None
    if (
        isinstance(todo_id, str)
        and todo_id
        and isinstance(turn_id, str)
        and turn_id
        and isinstance(receipt_id, str)
        and receipt_id
        and context_epoch
    ):
        return f"{todo_id}:{turn_id}:{receipt_id}:{context_epoch}"
    return None


def _run_semantic_unit_obs_command(
    fold_cfg: Mapping[str, object],
    *,
    anchor: Mapping[str, object] | None,
    todo_id: str,
    turn_instance_id: str,
    context_epoch: str,
    prefix_digest: str | None,
    quiescent_boundary: bool,
    cwd: object,
    encoding_name: str,
    baseline_tokens: int | None,
    tokenizer: Mapping[str, object] | None,
) -> tuple[dict[str, object] | None, bool]:
    raw_obs = fold_cfg.get("obs_next_cmd")
    if not isinstance(raw_obs, Mapping):
        return None, False
    obs: dict[str, object] = {str(k): v for k, v in raw_obs.items()}
    if "output" in obs and "exit_code" in obs:
        return obs, False
    cmd = obs.get("prefetch_command") if obs.get("prefetch_command") is not None else obs.get("command")
    receipt = fold_cfg.get("completion_receipt")
    pre_valid = (
        cmd is not None
        and quiescent_boundary
        and isinstance(anchor, Mapping)
        and anchor.get("todo_id") == todo_id
        and anchor.get("turn_instance_id") == turn_instance_id
        and anchor.get("context_epoch") == context_epoch
        and anchor.get("prefix_digest") == prefix_digest
        and isinstance(receipt, Mapping)
        and receipt.get("todo_id") == todo_id
        and receipt.get("exit_code") == 0
    )
    if not pre_valid:
        return obs, False
    raw_vg = fold_cfg.get("verifier_gate")
    if raw_vg is True or (isinstance(raw_vg, Mapping) and raw_vg.get("enabled") is True):
        receipt_obligations = _as_str_list(receipt.get("open_obligations")) if isinstance(receipt, Mapping) else []
        cfg_obligations = _as_str_list(fold_cfg.get("open_obligations"))
        raw_goal_id = fold_cfg.get("goal_id") or (anchor.get("goal_id") if isinstance(anchor, Mapping) else None)
        goal_id = raw_goal_id.strip() if isinstance(raw_goal_id, str) and raw_goal_id.strip() else None
        try:
            gate_eval = evaluate_semantic_unit_verifier_gate(
                verifier_gate=raw_vg,
                todo_id=todo_id,
                context_epoch=context_epoch,
                goal_id=goal_id,
                has_open_obligations=bool(receipt_obligations or cfg_obligations),
            )
            if not gate_eval.get("passed"):
                return obs, False
        except (EffectRuntimeRejected, EffectRuntimeRemoteError, EffectRuntimeStartupError, ValueError, TypeError):
            return obs, False
    safety = plan_stage_then_swap_prefetch(
        epoch_prefetch={
            "enabled": True,
            "initiator": obs.get("initiator") or "turn_driver",
            "prefetch_command": cmd,
            "timeout_ms": _opt_int(obs.get("timeout_ms")) or 5000,
            "max_output_bytes": _opt_int(obs.get("max_output_bytes")) or 16384,
            "reject_on_truncation": obs.get("reject_on_truncation", True),
            "tokenizer_encoding": encoding_name,
        },
        fold_baseline={"baseline_tokens": baseline_tokens, "tokenizer": tokenizer},
    )
    if safety.get("fallback_reason") == "token_estimation_unavailable":
        # There is no observation to evaluate. The fold owner reports the
        # metering failure while keeping the original context.
        return None, False
    if not safety.get("eligible"):
        return obs, False
    argv = list(safety["safety"]["argv"])
    run_result = run_bounded_prefetch_subprocess(
        argv,
        timeout_ms=int(safety["timeout_ms"]),
        max_output_bytes=int(safety["max_output_bytes"]),
        cwd=str(cwd) if isinstance(cwd, str) and cwd else None,
    )
    obs["prefetch_command"] = argv
    obs["exit_code"] = run_result["exit_code"]
    obs["timed_out"] = run_result["timed_out"]
    obs["truncated"] = run_result["truncated"]
    obs["output"] = run_result.get("prefetched_output", "")
    obs["latency_ms"] = run_result["latency_ms"]
    return obs, run_result.get("executed") is not False


def _format_semantic_unit_hook_output(
    hook_name: str,
    receipt: Mapping[str, object],
    *,
    anchor: Mapping[str, object] | None = None,
) -> dict[str, object]:
    if receipt.get("operator") == "FoldToReceipt" and isinstance(receipt.get("replacement_text"), str):
        additional_context = str(receipt["replacement_text"])
    else:
        facts = json.dumps(receipt.get("preserved_failure_facts", []), ensure_ascii=False, sort_keys=True)
        obligations = json.dumps(receipt.get("preserved_open_obligations", []), ensure_ascii=False, sort_keys=True)
        reason_note = str(
            receipt.get("error_observation") or "Semantic-unit fold kept raw context intact (KeepRaw)."
        )
        additional_context = (
            f"{reason_note}\n"
            f"Preserved failure facts: {facts}\n"
            f"Preserved open obligations: {obligations}"
        )
    hook_out: dict[str, object] = {
        "hookEventName": hook_name,
        "additionalContext": additional_context,
        "semanticUnitFold": {str(k): v for k, v in receipt.items()},
    }
    if anchor is not None:
        hook_out["semanticUnitAnchor"] = {str(k): v for k, v in anchor.items()}
    return {"hookSpecificOutput": hook_out}


def _current_hook_epoch(updated: Mapping[str, object], request: Mapping[str, object]) -> str | None:
    """Only the post-transition host state selects the epoch. Events may pin it."""
    current = updated.get("context_epoch")
    if not isinstance(current, str) or not current.strip():
        return None
    return current if request.get("context_epoch", current) == current else None


def _record_semantic_unit_anchor_if_present(
    updated: dict[str, object],
    event: Mapping[str, object],
) -> dict[str, object] | None:
    raw_req = event.get("semantic_unit_anchor")
    if not (isinstance(raw_req, Mapping) and raw_req.get("enabled", True) is not False):
        return None
    target_epoch = _current_hook_epoch(updated, raw_req)
    if target_epoch is None:
        return None
    step_idx = _opt_int(raw_req.get("anchor_step_index"))
    try:
        recorded = record_semantic_unit_anchor(
            todo_id=str(raw_req.get("todo_id") or ""),
            turn_instance_id=str(raw_req.get("turn_instance_id") or ""),
            anchor_step_index=step_idx if step_idx is not None else -1,
            prefix_digest=str(raw_req.get("prefix_digest") or ""),
            context_epoch=target_epoch,
            anchor_surface_seq=_opt_int(raw_req.get("anchor_surface_seq")),
            goal_id=raw_req.get("goal_id") if isinstance(raw_req.get("goal_id"), str) else None,
            agent_id=raw_req.get("agent_id") if isinstance(raw_req.get("agent_id"), str) else None,
        )
    except (EffectRuntimeRejected, EffectRuntimeRemoteError, EffectRuntimeStartupError, ValueError, TypeError):
        return None
    anchors = _as_object_dict(updated.get("semantic_unit_anchors"))
    anchors[str(recorded["todo_id"])] = recorded
    updated["semantic_unit_anchors"] = anchors
    return recorded


def replayed_fold_satisfies_verifier_gate(
    cached_fold: Mapping[str, object],
    fold_req: Mapping[str, object],
    *,
    anchor: Mapping[str, object] | None = None,
    todo_id: str | None = None,
    context_epoch: str | None = None,
    goal_id: str | None = None,
) -> bool:
    """Validate cached FoldToReceipt against the active verifier_gate via the single TS owner."""
    raw_vg = fold_req.get("verifier_gate")
    if raw_vg is not True and not (isinstance(raw_vg, Mapping) and raw_vg.get("enabled") is True):
        return True
    resolved_todo = (
        todo_id.strip()
        if isinstance(todo_id, str) and todo_id.strip()
        else str(fold_req.get("todo_id") or cached_fold.get("todo_id") or "").strip()
    )
    resolved_epoch = (
        context_epoch.strip()
        if isinstance(context_epoch, str) and context_epoch.strip()
        else str(fold_req.get("context_epoch") or cached_fold.get("context_epoch") or "").strip()
    )
    raw_goal_id = (
        goal_id
        or fold_req.get("goal_id")
        or (anchor.get("goal_id") if isinstance(anchor, Mapping) else None)
    )
    resolved_goal = raw_goal_id.strip() if isinstance(raw_goal_id, str) and raw_goal_id.strip() else None
    receipt = fold_req.get("completion_receipt")
    receipt_obligations = _as_str_list(receipt.get("open_obligations")) if isinstance(receipt, Mapping) else []
    cfg_obligations = _as_str_list(fold_req.get("open_obligations"))
    try:
        validation = validate_replayed_semantic_unit_verifier_gate(
            cached_fold=cached_fold,
            verifier_gate=raw_vg,
            todo_id=resolved_todo,
            context_epoch=resolved_epoch,
            goal_id=resolved_goal,
            has_open_obligations=bool(receipt_obligations or cfg_obligations),
            mode="same_scope_replay",
        )
    except (EffectRuntimeRejected, EffectRuntimeRemoteError, EffectRuntimeStartupError, ValueError, TypeError):
        return False
    return validation.get("valid") is True


def _lookup_replayed_fold(
    state: Mapping[str, object],
    updated: Mapping[str, object],
    replay_key: str | None,
    fold_req: Mapping[str, object] | None = None,
    *,
    anchor: Mapping[str, object] | None = None,
    todo_id: str | None = None,
    context_epoch: str | None = None,
) -> dict[str, object] | None:
    if not replay_key:
        return None
    container = (
        updated.get("semantic_unit_folds")
        if "semantic_unit_folds" in updated
        else state.get("semantic_unit_folds")
    )
    if isinstance(container, Mapping) and isinstance(container.get(replay_key), Mapping):
        cached = container[replay_key]
        if fold_req is not None and not replayed_fold_satisfies_verifier_gate(
            cached,
            fold_req,
            anchor=anchor,
            todo_id=todo_id,
            context_epoch=context_epoch,
        ):
            return None
        return {**_as_object_dict(cached), "replayed": True, "executed": False}
    return None


def _resolve_semantic_unit_anchor(
    fold_req: Mapping[str, object],
    state: Mapping[str, object],
    updated: Mapping[str, object],
    todo_id: str,
) -> dict[str, object] | None:
    if isinstance(fold_req.get("anchor"), Mapping):
        return _as_object_dict(fold_req["anchor"])
    same_epoch = str(updated.get("context_epoch") or "") == str(state.get("context_epoch") or "")
    anchors_map = (
        updated.get("semantic_unit_anchors")
        if isinstance(updated.get("semantic_unit_anchors"), Mapping)
        else (state.get("semantic_unit_anchors") if same_epoch else None)
    )
    stored = anchors_map.get(todo_id) if isinstance(anchors_map, Mapping) and todo_id else None
    return _as_object_dict(stored) if isinstance(stored, Mapping) else None


def _evaluate_semantic_unit_fold(
    *,
    fold_req: Mapping[str, object],
    anchor: Mapping[str, object] | None,
    todo_id: str,
    turn_instance_id: str,
    context_epoch: str,
    quiescent: bool,
    cwd: object,
    token_counter: Callable[[str], int] | None,
) -> dict[str, object]:
    raw_prefix = fold_req.get("prefix_digest")
    prefix_digest = raw_prefix if isinstance(raw_prefix, str) else None
    encoding_name = str(fold_req.get("tokenizer_encoding") or DEFAULT_TOKENIZER_ENCODING)
    baseline_tokens = _opt_int(fold_req.get("baseline_tokens"))
    baseline_bytes = _opt_int(fold_req.get("baseline_bytes"))
    tokenizer_meta: dict[str, object] | None = (
        _as_object_dict(fold_req.get("tokenizer")) if isinstance(fold_req.get("tokenizer"), Mapping) else None
    )
    baseline_text = fold_req.get("baseline_text")
    if baseline_tokens is None and isinstance(baseline_text, str):
        measured_base = count_verifiable_tokens(
            baseline_text, encoding_name=encoding_name, token_counter=token_counter, allow_fold_fallback=True,
        )
        if measured_base is not None:
            baseline_tokens = measured_base[0]
            if tokenizer_meta is None:
                tokenizer_meta = _as_object_dict(measured_base[1])
        if baseline_bytes is None:
            baseline_bytes = len(baseline_text.encode("utf-8"))

    obs_payload, obs_executed = _run_semantic_unit_obs_command(
        fold_req,
        anchor=anchor,
        todo_id=todo_id,
        turn_instance_id=turn_instance_id,
        context_epoch=context_epoch,
        prefix_digest=prefix_digest,
        quiescent_boundary=quiescent,
        cwd=cwd,
        encoding_name=encoding_name,
        baseline_tokens=baseline_tokens,
        tokenizer=tokenizer_meta,
    )
    replacement_tokens = _opt_int(fold_req.get("replacement_tokens"))
    raw_receipt = fold_req.get("completion_receipt")
    raw_caps = fold_req.get("supported_capabilities")
    supported_caps = _as_str_list(raw_caps) if isinstance(raw_caps, (list, tuple)) else None
    raw_host_id = fold_req.get("host_id")
    raw_iter = fold_req.get("iteration_context")
    raw_action = fold_req.get("session_action")
    raw_forced = fold_req.get("forced_session_mode")
    raw_surface = fold_req.get("surface_op")
    raw_goal_id = fold_req.get("goal_id")
    goal_id = raw_goal_id if isinstance(raw_goal_id, str) and raw_goal_id.strip() else None
    raw_verifier_gate = fold_req.get("verifier_gate")
    verifier_gate: Mapping[str, object] | bool | None = (
        raw_verifier_gate
        if isinstance(raw_verifier_gate, (Mapping, bool))
        else None
    )

    def call_fold(
        *,
        rep_tokens: int | None,
        min_sav: int | None,
        cold_amort: int | None,
        tok_meta: dict[str, object] | None,
    ) -> dict[str, object]:
        return build_semantic_unit_fold_swap(
            enabled=True,
            anchor=anchor,
            todo_id=todo_id,
            turn_instance_id=turn_instance_id,
            context_epoch=context_epoch,
            prefix_digest=prefix_digest,
            now_step_index=_opt_int(fold_req.get("now_step_index")),
            now_surface_seq=_opt_int(fold_req.get("now_surface_seq")),
            completion_receipt=raw_receipt if isinstance(raw_receipt, Mapping) else None,
            baseline_tokens=baseline_tokens,
            replacement_tokens=rep_tokens,
            baseline_bytes=baseline_bytes,
            min_net_savings_tokens=min_sav,
            cold_prefill_amortization_tokens=cold_amort,
            tokenizer_encoding=encoding_name,
            tokenizer=tok_meta,
            obs_next_cmd=obs_payload,
            surface_prefix_intact=fold_req.get("surface_prefix_intact", True) is not False,
            tool_pairing_valid=fold_req.get("tool_pairing_valid", True) is not False,
            quiescent_boundary=quiescent,
            failure_facts=_as_str_list(fold_req.get("failure_facts")),
            open_obligations=_as_str_list(fold_req.get("open_obligations")),
            host_id=str(raw_host_id) if isinstance(raw_host_id, str) and raw_host_id else None,
            supported_capabilities=supported_caps,
            iteration_context=str(raw_iter) if isinstance(raw_iter, str) and raw_iter else None,
            session_action=str(raw_action) if isinstance(raw_action, str) and raw_action else None,
            forced_session_mode=str(raw_forced) if isinstance(raw_forced, str) and raw_forced else None,
            surface_op=str(raw_surface) if isinstance(raw_surface, str) and raw_surface else None,
            goal_id=goal_id,
            verifier_gate=verifier_gate,
        )

    if replacement_tokens is None and baseline_tokens is not None and tokenizer_meta is not None:
        preview = call_fold(rep_tokens=1, min_sav=1, cold_amort=0, tok_meta=tokenizer_meta)
        preview_text = preview.get("replacement_text")
        measured_rep = (
            count_verifiable_tokens(
                preview_text, encoding_name=encoding_name, token_counter=token_counter, allow_fold_fallback=True,
            )
            if isinstance(preview_text, str)
            else None
        )
        if measured_rep is not None:
            replacement_tokens = measured_rep[0]
            tokenizer_meta = _as_object_dict(measured_rep[1])
        elif isinstance(preview_text, str):
            tokenizer_meta = None

    receipt = call_fold(
        rep_tokens=replacement_tokens,
        min_sav=_opt_int(fold_req.get("min_net_savings_tokens")),
        cold_amort=_opt_int(fold_req.get("cold_prefill_amortization_tokens")),
        tok_meta=tokenizer_meta,
    )
    return {**_as_object_dict(receipt), "replayed": False, "executed": obs_executed}


def apply_codex_context_semantic_unit_hook(
    *,
    hook_name: str,
    state: Mapping[str, object],
    updated: dict[str, object],
    event: Mapping[str, object],
    token_counter: Callable[[str], int] | None = None,
) -> dict[str, object] | None:
    """Emit or consume default-off Todo semantic-unit anchors and fold receipts on quiescent hooks."""
    recorded_anchor = _record_semantic_unit_anchor_if_present(updated, event)
    raw_fold_req = event.get("semantic_unit_fold")
    fold_req = _as_object_dict(raw_fold_req)
    context_epoch = _current_hook_epoch(updated, fold_req)
    anchor_pin = fold_req.get("anchor")
    if (fold_req.get("enabled") is not True or context_epoch is None
            or (isinstance(anchor_pin, Mapping) and _current_hook_epoch(updated, anchor_pin) is None)):
        return (
            {"hookSpecificOutput": {"hookEventName": hook_name, "semanticUnitAnchor": recorded_anchor}}
            if recorded_anchor is not None
            else None
        )
    todo_id = str(fold_req.get("todo_id") or "")
    resolved_anchor = _resolve_semantic_unit_anchor(fold_req, state, updated, todo_id)
    replay_key = _semantic_unit_fold_replay_key(fold_req, context_epoch)
    replayed = _lookup_replayed_fold(
        state,
        updated,
        replay_key,
        fold_req=fold_req,
        anchor=resolved_anchor,
        todo_id=todo_id,
        context_epoch=context_epoch,
    )
    if replayed is not None:
        return _format_semantic_unit_hook_output(hook_name, replayed, anchor=recorded_anchor)
    quiescent = (
        not bool(event.get("tool_in_flight"))
        and not bool(event.get("unpaired_tool_calls"))
        and not bool(state.get("pending"))
        and not bool(updated.get("pending"))
        and fold_req.get("quiescent_boundary", True) is not False
    )
    receipt = _evaluate_semantic_unit_fold(
        fold_req=fold_req,
        anchor=resolved_anchor,
        todo_id=todo_id,
        turn_instance_id=str(fold_req.get("turn_instance_id") or ""),
        context_epoch=context_epoch,
        quiescent=quiescent,
        cwd=event.get("cwd"),
        token_counter=token_counter,
    )
    if replay_key:
        if receipt.get("operator") == "FoldToReceipt":
            folds = _as_object_dict(
                updated.get("semantic_unit_folds")
                if "semantic_unit_folds" in updated
                else state.get("semantic_unit_folds")
            )
            folds[replay_key] = receipt
            updated["semantic_unit_folds"] = folds
        else:
            existing_folds = _as_object_dict(
                updated.get("semantic_unit_folds")
                if "semantic_unit_folds" in updated
                else state.get("semantic_unit_folds")
            )
            if replay_key in existing_folds:
                existing_folds.pop(replay_key, None)
                updated["semantic_unit_folds"] = existing_folds
    return _format_semantic_unit_hook_output(hook_name, receipt, anchor=recorded_anchor)


def semantic_unit_event_active(event: Mapping[str, object]) -> bool:
    """Return True only when an opt-in Todo semantic-unit anchor or fold hook is active."""
    fold = event.get("semantic_unit_fold")
    return isinstance(event.get("semantic_unit_anchor"), Mapping) or (
        isinstance(fold, Mapping) and fold.get("enabled") is True
    )


def run_locked_semantic_unit_hook(
    *,
    hook_name: object,
    session: str,
    state: Mapping[str, object],
    updated: dict[str, object],
    event: Mapping[str, object],
) -> dict[str, object] | None:
    """Run opt-in Todo semantic-unit hook persistence cleanly inside the codex_context lock."""
    same_binding = (
        isinstance(hook_name, str)
        and updated.get("session_id") == session
        and updated.get("cwd") == event.get("cwd")
    )
    active_output: dict[str, object] | None = None
    if same_binding and semantic_unit_event_active(event) and hook_name in {
        "PreCompact",
        "PostCompact",
        "SessionStart",
        "PostToolUse",
    }:
        active_output = apply_codex_context_semantic_unit_hook(
            hook_name=hook_name,
            state=state,
            updated=updated,
            event=event,
        )
    handoff_output: dict[str, object] | None = None
    if same_binding and hook_name == "SessionStart" and event.get("source") == "compact":
        handoff = _as_object_dict(updated.get("compaction_fold_handoff"))
        additional_ctx = handoff.get("additional_context")
        if (
            handoff
            and handoff.get("target_epoch") == updated.get("context_epoch")
            and handoff.get("delivered") is not True
            and isinstance(additional_ctx, str)
            and additional_ctx.strip()
        ):
            updated["compaction_fold_handoff"] = {**handoff, "delivered": True}
            handoff_output = {
                "hookSpecificOutput": {
                    "hookEventName": hook_name,
                    "additionalContext": additional_ctx,
                    "semanticUnitCompactionHandoff": {
                        "schema_version": handoff.get("schema_version"),
                        "source_epoch": handoff.get("source_epoch"),
                        "target_epoch": handoff.get("target_epoch"),
                        "fold_count": handoff.get("fold_count"),
                        "folds": handoff.get("folds"),
                    },
                }
            }
    if active_output is not None and handoff_output is not None:
        return merge_semantic_unit_hook_output(active_output, handoff_output)
    return active_output if active_output is not None else handoff_output


def merge_semantic_unit_hook_output(
    target: dict[str, object],
    semantic_output: Mapping[str, object] | None,
) -> dict[str, object]:
    """Attach semanticUnitAnchor / semanticUnitFold / compaction handoff onto an existing hook output."""
    if semantic_output is None:
        return target
    fold_out = semantic_output.get("hookSpecificOutput")
    target_out = target.get("hookSpecificOutput")
    if isinstance(fold_out, Mapping) and isinstance(target_out, dict):
        for key in ("semanticUnitAnchor", "semanticUnitFold", "semanticUnitCompactionHandoff"):
            if key in fold_out:
                target_out[key] = fold_out[key]
        extra_ctx = fold_out.get("additionalContext")
        if isinstance(extra_ctx, str) and extra_ctx.strip():
            existing_ctx = target_out.get("additionalContext")
            if isinstance(existing_ctx, str) and existing_ctx.strip():
                if extra_ctx not in existing_ctx:
                    target_out["additionalContext"] = f"{existing_ctx}\n\n{extra_ctx}"
            else:
                target_out["additionalContext"] = extra_ctx
    return target
