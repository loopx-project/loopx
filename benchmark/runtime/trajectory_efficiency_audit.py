"""Three-dimensional trajectory efficiency auditor and stream-JSON telemetry parser.

Measures control-plane and execution efficiency across three orthogonal axes:
1. Tool-call efficiency (control-plane tool steps / total steps, wasted/failed/repeat
   tool-step rate, tool steps per positive score gain).
2. Context occupancy efficiency (step-weighted cumulative ``token-steps``, control-plane
   prompt/CLI context share, and oversized ``>=4KB`` tool-output bloat share).
3. Host wall-clock, pure active compute budget (excluding quota waits), and
   cold-prefill / KV-cache amortization.

Also provides benchmark-side retention compaction and trigger helpers aligned with
Core's ``LONG_HORIZON_MIN_NET_SAVINGS_TOKENS = 4096`` cache-amortization gate and
``checkpoint_ratchet`` rollback/counterfactual fork semantics.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import math
from pathlib import Path
import re
from typing import Any, Mapping, Sequence


TRAJECTORY_EFFICIENCY_AUDIT_SCHEMA = "loopx_trajectory_efficiency_audit_v0"
LONG_HORIZON_AUTO_FOLD_MIN_NET_SAVINGS_TOKENS = 4096
DEFAULT_FOLD_AMORTIZATION_DIVISOR = 20
DEFAULT_OVERSIZED_TOOL_OUTPUT_BYTES = 4096

_LOOPX_CP_CMD_RE = re.compile(
    r"(?:/loopx\b|\bloopx\s+(?:quota|todo|project|turn|status|goal|check|pr-review|canary)\b"
    r"|quota\s+context-read|replan-view|manager-inbox|ACTIVE_GOAL_STATE|\.loopx/|/logs/agent/wakes)"
)
_LOOPX_CONTEXT_READ_RE = re.compile(r"(?:quota\s+context-read|replan-view)")
_LOOPX_CLI_STATE_RE = re.compile(r"\bloopx\b.*(?:status|quota|todo|project|turn|goal)")
_SOLVER_WORK_RE = re.compile(
    r"(?:perf_takehome|solution\.py|verifier|tester|problem\.py|kernel_builder|eval_grid|score_|pytest)"
)
_FAILURE_MARKERS = (
    "process exited with code 1",
    "process exited with code 2",
    "process exited with code 127",
    "command exited with code 1",
    "command exited with code 2",
    "exit code: 1",
    "exit code: 2",
    "traceback (most recent call last)",
    "syntaxerror:",
    "assertionerror",
    "command failed",
    "no such file or directory",
    "timed out",
    "verification failed",
)
_QUOTA_ERROR_MARKERS = (
    "exhausted your capacity",
    "quota will reset",
    "rate_limit",
    "resource_exhausted",
    "429",
    "too many requests",
)


def _approx_tokens(text_chars: int) -> int:
    if text_chars <= 0:
        return 0
    return int(math.ceil(text_chars / 4.0))


def _is_failed_tool_output(text: str, exit_code: Any = None) -> bool:
    if exit_code is not None and str(exit_code).strip() not in ("", "0"):
        return True
    head = text[:800].lower()
    return any(marker in head for marker in _FAILURE_MARKERS)


def _positive_score_gain(
    *,
    base_score: float | None,
    best_score: float | None,
    score_direction: str = "higher_is_better",
) -> float | None:
    if base_score is None or best_score is None:
        return None
    if score_direction == "lower_is_better":
        return round(float(base_score) - float(best_score), 6)
    if score_direction == "higher_is_better":
        return round(float(best_score) - float(base_score), 6)
    raise ValueError(f"Unsupported score_direction: {score_direction!r}")


def parse_agy_stream_json_turn(stream_path: Path) -> dict[str, Any]:
    """Parse one Antigravity ``--output-format stream-json`` turn log accurately.

    Sums exact per-step ``step_update`` (``state == "DONE"``) usage records instead
    of trusting cumulative conversation-wide ``result.usage`` totals. When a turn
    aborts with 0 usage steps (for example, a 429 quota-exhausted refusal on a
    resumed conversation), ``peak_step_context_tokens`` stays ``0`` rather than
    inheriting cumulative conversation totals from ``result.usage``.
    """
    path = Path(stream_path)
    conversation_id: str | None = None
    usage_steps_done = 0
    uncached_input_tokens = 0
    cache_read_tokens = 0
    output_tokens = 0
    thinking_tokens = 0
    peak_step_context_tokens = 0
    cumulative_token_steps = 0
    step_contexts: list[int] = []
    errors: list[str] = []
    quota_exhausted = False
    final_status = "unknown"
    result_usage_fallback: dict[str, int] | None = None

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(event, dict):
                continue

            cid = event.get("conversation_id") or event.get("conversationId")
            if isinstance(cid, str) and cid.strip():
                conversation_id = cid.strip()

            etype = event.get("type")
            if etype == "step_update" and event.get("state") == "DONE":
                usage = event.get("usage")
                if isinstance(usage, Mapping):
                    inp = int(usage.get("input_tokens") or 0)
                    cr = int(usage.get("cache_read_tokens") or 0)
                    out = int(usage.get("output_tokens") or 0)
                    think = int(usage.get("thinking_tokens") or 0)
                    if inp + cr + out + think > 0:
                        usage_steps_done += 1
                        uncached_input_tokens += inp
                        cache_read_tokens += cr
                        output_tokens += out
                        thinking_tokens += think
                        step_ctx = inp + cr
                        step_contexts.append(step_ctx)
                        cumulative_token_steps += step_ctx
                        if step_ctx > peak_step_context_tokens:
                            peak_step_context_tokens = step_ctx
            elif etype in ("error", "warning"):
                msg = str(event.get("message") or event.get("error") or "")
                if msg:
                    errors.append(msg[:300])
                    low = msg.lower()
                    if any(m in low for m in _QUOTA_ERROR_MARKERS):
                        quota_exhausted = True
            elif etype == "result":
                st = event.get("status")
                if isinstance(st, str) and st:
                    final_status = st
                err = event.get("error")
                if isinstance(err, str) and err:
                    errors.append(err[:300])
                    if any(m in err.lower() for m in _QUOTA_ERROR_MARKERS):
                        quota_exhausted = True
                usage = event.get("usage")
                if isinstance(usage, Mapping):
                    result_usage_fallback = {
                        "input_tokens": int(usage.get("input_tokens") or 0),
                        "cache_read_tokens": int(usage.get("cache_read_tokens") or 0),
                        "output_tokens": int(usage.get("output_tokens") or 0),
                        "thinking_tokens": int(usage.get("thinking_tokens") or 0),
                    }

    # Never fall back to cumulative result.usage when usage_steps_done == 0;
    # that prevents resumed 429 quota-error turns from inflating Peak Ctx.
    total_input = uncached_input_tokens + cache_read_tokens
    cache_hit_rate = round(cache_read_tokens / total_input, 6) if total_input > 0 else 0.0
    return {
        "conversation_id": conversation_id,
        "final_status": final_status,
        "quota_exhausted": quota_exhausted,
        "usage_steps_done": usage_steps_done,
        "uncached_input_tokens": uncached_input_tokens,
        "cache_read_tokens": cache_read_tokens,
        "output_tokens": output_tokens,
        "thinking_tokens": thinking_tokens,
        "peak_step_context_tokens": peak_step_context_tokens,
        "cumulative_token_steps": cumulative_token_steps,
        "mean_step_context_tokens": (
            round(cumulative_token_steps / usage_steps_done, 2) if usage_steps_done > 0 else 0.0
        ),
        "cache_hit_rate": cache_hit_rate,
        "step_contexts": step_contexts,
        "result_usage_ignored_on_zero_steps": bool(
            usage_steps_done == 0 and result_usage_fallback is not None
        ),
        "errors": errors,
    }


def audit_agy_transcript_3d(
    transcript_path: Path,
    *,
    base_score: float | None = None,
    best_score: float | None = None,
    score_direction: str = "higher_is_better",
    control_plane_coverage_mode: str = "wrapper_only",
    oversized_threshold_bytes: int = DEFAULT_OVERSIZED_TOOL_OUTPUT_BYTES,
) -> dict[str, Any]:
    """Audit an Antigravity ``transcript_full.jsonl`` across all 3 efficiency dimensions."""
    path = Path(transcript_path)
    planner_steps: list[dict[str, Any]] = []
    tool_by_name: collections.Counter[str] = collections.Counter()
    cmd_counter: collections.Counter[str] = collections.Counter()
    file_read_counter: collections.Counter[str] = collections.Counter()

    total_tool_calls = 0
    control_plane_tool_calls = 0
    total_tool_results = 0
    failed_tool_results = 0
    tool_output_chars_total = 0
    oversized_tool_output_count = 0
    oversized_tool_output_chars = 0
    user_prompt_chars_total = 0

    # Each context entry enters at planner_step_idx and persists for (N - entered_at) steps.
    context_entries: list[tuple[str, int, int]] = []
    planner_idx = 0
    current_turn = 0

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue

            rtype = rec.get("type")
            if rtype == "USER_INPUT":
                current_turn += 1
                text = str(rec.get("content") or "")
                user_prompt_chars_total += len(text)
                context_entries.append(("control_wrapper_prompt", len(text), planner_idx))
            elif rtype == "PLANNER_RESPONSE":
                inp = int(rec.get("input_tokens") or 0)
                cr = int(rec.get("cache_read_tokens") or 0)
                out = int(rec.get("output_tokens") or 0)
                tcs = rec.get("tool_calls") or []
                if inp + cr + out > 0:
                    planner_idx += 1
                    planner_steps.append({
                        "step": planner_idx,
                        "turn": current_turn,
                        "uncached_input": inp,
                        "cache_read": cr,
                        "step_context": inp + cr,
                        "output": out,
                        "tool_call_count": len(tcs) if isinstance(tcs, list) else 0,
                    })
                if isinstance(tcs, list):
                    for tc in tcs:
                        if not isinstance(tc, Mapping):
                            continue
                        total_tool_calls += 1
                        tname = str(tc.get("name") or "unknown")
                        tool_by_name[tname] += 1
                        args = tc.get("args") or tc.get("arguments") or {}
                        args_text = json.dumps(args, ensure_ascii=False) if isinstance(args, Mapping) else str(args)
                        if _LOOPX_CP_CMD_RE.search(args_text):
                            control_plane_tool_calls += 1
                        if isinstance(args, Mapping):
                            if isinstance(args.get("Path"), str) and args["Path"].strip():
                                file_read_counter[args["Path"].strip()] += 1
                            cmd_val = args.get("CommandLine") or args.get("cmd")
                            if isinstance(cmd_val, str) and cmd_val.strip():
                                norm = re.sub(r"\s+", " ", cmd_val.strip())[:120]
                                cmd_counter[norm] += 1
            elif rtype == "GENERIC":
                total_tool_results += 1
                text = str(rec.get("content") or "")
                nchars = len(text)
                tool_output_chars_total += nchars
                if _is_failed_tool_output(text, exit_code=rec.get("exit_code")):
                    failed_tool_results += 1
                if nchars >= oversized_threshold_bytes:
                    oversized_tool_output_count += 1
                    oversized_tool_output_chars += nchars
                context_entries.append(("tool_output", nchars, planner_idx))

    total_steps = len(planner_steps)
    cumulative_token_steps = sum(s["step_context"] for s in planner_steps)
    total_uncached = sum(s["uncached_input"] for s in planner_steps)
    total_cached = sum(s["cache_read"] for s in planner_steps)
    total_output = sum(s["output"] for s in planner_steps)
    peak_step_ctx = max((s["step_context"] for s in planner_steps), default=0)
    mean_step_ctx = round(cumulative_token_steps / total_steps, 2) if total_steps > 0 else 0.0
    cache_hit_rate = round(total_cached / cumulative_token_steps, 6) if cumulative_token_steps > 0 else 0.0

    # Cold prefill: first step of each turn OR any cache cliff (>30% drop from >=20k cached prefix).
    cold_prefill_tokens = 0
    cold_prefill_steps = 0
    cache_cliff_count = 0
    prev_cr = 0
    prev_turn = 0
    for s in planner_steps:
        is_turn_start = s["turn"] != prev_turn
        is_cache_cliff = prev_cr >= 20000 and s["cache_read"] < prev_cr * 0.7
        if is_turn_start or is_cache_cliff:
            cold_prefill_tokens += s["uncached_input"]
            cold_prefill_steps += 1
        if is_cache_cliff:
            cache_cliff_count += 1
        prev_cr = s["cache_read"]
        prev_turn = s["turn"]

    # Step-weighted token-steps attribution across remaining planner steps.
    control_prompt_token_steps = 0.0
    tool_output_token_steps = 0.0
    oversized_token_steps = 0.0
    for kind, nchars, entered_at in context_entries:
        rem_steps = max(0, total_steps - entered_at)
        est_tok = nchars / 4.0
        if kind == "control_wrapper_prompt":
            control_prompt_token_steps += est_tok * rem_steps
        elif kind == "tool_output":
            tool_output_token_steps += est_tok * rem_steps
            if nchars >= oversized_threshold_bytes:
                oversized_token_steps += est_tok * rem_steps

    duplicate_cmds = sum(cnt - 1 for cnt in cmd_counter.values() if cnt > 1)
    duplicate_file_reads = sum(cnt - 1 for cnt in file_read_counter.values() if cnt > 1)
    wasted_tool_steps = failed_tool_results + duplicate_cmds
    score_gain = _positive_score_gain(
        base_score=base_score,
        best_score=best_score,
        score_direction=score_direction,
    )
    tool_steps_per_gain = (
        round(total_tool_calls / score_gain, 4)
        if score_gain is not None and score_gain > 0
        else None
    )
    denom_ts = max(1, cumulative_token_steps)
    denom_tools = max(1, total_tool_calls)

    return {
        "schema_version": TRAJECTORY_EFFICIENCY_AUDIT_SCHEMA,
        "source_format": "agy_transcript_full",
        "control_plane_coverage_mode": control_plane_coverage_mode,
        "turns": current_turn,
        "planner_steps": total_steps,
        "tool_call_efficiency": {
            "total_tool_steps": total_tool_calls,
            "control_plane_tool_steps": control_plane_tool_calls,
            "control_plane_tool_step_ratio": round(control_plane_tool_calls / denom_tools, 6),
            "failed_tool_steps": failed_tool_results,
            "failed_tool_step_rate": round(failed_tool_results / max(1, total_tool_results), 6),
            "duplicate_command_steps": duplicate_cmds,
            "duplicate_file_read_steps": duplicate_file_reads,
            "wasted_tool_steps": wasted_tool_steps,
            "wasted_tool_step_rate": round(wasted_tool_steps / denom_tools, 6),
            "tool_steps_per_score_gain": tool_steps_per_gain,
            "score_gain": score_gain,
            "tool_calls_by_name": dict(tool_by_name.most_common()),
        },
        "context_occupancy_efficiency": {
            "cumulative_token_steps": cumulative_token_steps,
            "peak_step_context_tokens": peak_step_ctx,
            "mean_step_context_tokens": mean_step_ctx,
            "control_plane_context_tokens": _approx_tokens(user_prompt_chars_total),
            "control_plane_token_steps": round(control_prompt_token_steps),
            "control_plane_token_steps_share": round(control_prompt_token_steps / denom_ts, 6),
            "tool_output_tokens": _approx_tokens(tool_output_chars_total),
            "tool_output_token_steps": round(tool_output_token_steps),
            "tool_output_token_steps_share": round(tool_output_token_steps / denom_ts, 6),
            "oversized_threshold_bytes": oversized_threshold_bytes,
            "oversized_tool_output_count": oversized_tool_output_count,
            "oversized_tool_output_tokens": _approx_tokens(oversized_tool_output_chars),
            "oversized_tool_output_share": round(
                oversized_tool_output_chars / max(1, tool_output_chars_total), 6
            ),
            "oversized_tool_output_token_steps": round(oversized_token_steps),
            "oversized_tool_output_token_steps_share": round(oversized_token_steps / denom_ts, 6),
        },
        "cache_and_prefill_efficiency": {
            "uncached_input_tokens": total_uncached,
            "cached_input_tokens": total_cached,
            "output_tokens": total_output,
            "cache_hit_rate": cache_hit_rate,
            "cold_prefill_steps": cold_prefill_steps,
            "cold_prefill_tokens": cold_prefill_tokens,
            "cold_prefill_ratio": round(cold_prefill_tokens / max(1, total_uncached), 6),
            "cache_cliff_count": cache_cliff_count,
        },
    }


def audit_codex_rollout_3d(
    rollout_path: Path,
    *,
    oversized_threshold_bytes: int = DEFAULT_OVERSIZED_TOOL_OUTPUT_BYTES,
) -> dict[str, Any]:
    """Audit a native Codex JSONL rollout across tool-call, context, and cache axes."""
    path = Path(rollout_path)
    total_tool_calls = 0
    category_calls: collections.Counter[str] = collections.Counter()
    category_output_chars: collections.Counter[str] = collections.Counter()
    call_meta: dict[str, tuple[str, int]] = {}
    cmd_counter: collections.Counter[str] = collections.Counter()
    failed_tool_calls = 0
    total_output_chars = 0
    oversized_4k_count = 0
    oversized_4k_chars = 0
    oversized_16k_chars = 0
    compactions = 0
    token_events: list[tuple[int, int, int]] = []
    # Track output chunks with approximate token-steps within each compaction epoch.
    epoch_outputs: list[list[tuple[str, int, int]]] = [[]]
    epoch_token_steps_counts: list[int] = [0]

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue

            etype = ev.get("type")
            payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
            ptype = payload.get("type")

            if etype == "compacted" or ptype == "context_compacted":
                compactions += 1
                epoch_outputs.append([])
                epoch_token_steps_counts.append(0)
                continue

            if etype == "event_msg" and ptype == "token_count":
                info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                last_u = info.get("last_token_usage") if isinstance(info.get("last_token_usage"), dict) else {}
                if last_u:
                    tup = (
                        int(last_u.get("input_tokens") or 0),
                        int(last_u.get("cached_input_tokens") or 0),
                        int(last_u.get("output_tokens") or 0),
                    )
                    if not token_events or tup != token_events[-1]:
                        token_events.append(tup)
                        epoch_token_steps_counts[-1] += 1
                continue

            if etype == "response_item" and ptype in ("function_call", "custom_tool_call"):
                total_tool_calls += 1
                cid = str(payload.get("call_id") or f"call-{total_tool_calls}")
                args_raw = payload.get("arguments") or payload.get("input") or ""
                cmd_text = ""
                if isinstance(args_raw, str):
                    try:
                        parsed = json.loads(args_raw)
                        if isinstance(parsed, dict):
                            cmd_text = str(parsed.get("cmd") or parsed.get("command") or args_raw)
                        else:
                            cmd_text = args_raw
                    except json.JSONDecodeError:
                        cmd_text = args_raw
                else:
                    cmd_text = json.dumps(args_raw, ensure_ascii=False)

                has_cp = bool(_LOOPX_CP_CMD_RE.search(cmd_text))
                has_solver = bool(_SOLVER_WORK_RE.search(cmd_text))
                if has_cp and not has_solver:
                    if _LOOPX_CONTEXT_READ_RE.search(cmd_text):
                        cat = "pure_cp_context_read_replan"
                    elif _LOOPX_CLI_STATE_RE.search(cmd_text):
                        cat = "pure_cp_cli_state"
                    else:
                        cat = "pure_cp_wake_or_artifact_read"
                elif has_cp and has_solver:
                    cat = "mixed_cp_and_solver_batch"
                elif has_solver:
                    cat = "pure_solver_work"
                else:
                    cat = "pure_general_shell_or_edit"

                category_calls[cat] += 1
                norm_cmd = re.sub(r"\s+", " ", cmd_text.strip())[:140]
                if norm_cmd:
                    cmd_counter[norm_cmd] += 1
                call_meta[cid] = (cat, epoch_token_steps_counts[-1])

            elif etype == "response_item" and ptype in ("function_call_output", "custom_tool_call_output"):
                cid = str(payload.get("call_id") or "")
                out = payload.get("output") or ""
                if not isinstance(out, str):
                    out = json.dumps(out, ensure_ascii=False)
                nchars = len(out)
                cat, entered_step = call_meta.get(cid, ("pure_general_shell_or_edit", epoch_token_steps_counts[-1]))
                category_output_chars[cat] += nchars
                total_output_chars += nchars
                if _is_failed_tool_output(out):
                    failed_tool_calls += 1
                if nchars >= oversized_threshold_bytes:
                    oversized_4k_count += 1
                    oversized_4k_chars += nchars
                if nchars >= 16384:
                    oversized_16k_chars += nchars
                epoch_outputs[-1].append((cat, nchars, entered_step))

    cumulative_token_steps = sum(inp for inp, _, _ in token_events)
    cumulative_cached = sum(cr for _, cr, _ in token_events)
    cumulative_uncached = sum(max(0, inp - cr) for inp, cr, _ in token_events)
    total_output_tok = sum(out for _, _, out in token_events)
    peak_ctx = max((inp for inp, _, _ in token_events), default=0)
    mean_ctx = round(cumulative_token_steps / len(token_events), 2) if token_events else 0.0
    cache_hit_rate = round(cumulative_cached / cumulative_token_steps, 6) if cumulative_token_steps > 0 else 0.0

    cache_cliff_count = 0
    cache_cliff_uncached_tokens = 0
    prev_cr = 0
    for inp, cr, _ in token_events:
        uncached = max(0, inp - cr)
        if prev_cr >= 30000 and cr < prev_cr * 0.7:
            cache_cliff_count += 1
            cache_cliff_uncached_tokens += uncached
        prev_cr = cr

    # Step-weighted token-steps within each compaction epoch.
    cp_categories = {
        "pure_cp_context_read_replan",
        "pure_cp_cli_state",
        "pure_cp_wake_or_artifact_read",
    }
    cp_output_token_steps = 0.0
    oversized_token_steps = 0.0
    for ep_items, ep_steps in zip(epoch_outputs, epoch_token_steps_counts):
        for cat, nchars, entered_step in ep_items:
            rem = max(0, ep_steps - entered_step)
            est_tok = nchars / 4.0
            if cat in cp_categories:
                cp_output_token_steps += est_tok * rem
            if nchars >= oversized_threshold_bytes:
                oversized_token_steps += est_tok * rem

    pure_cp_calls = sum(category_calls[c] for c in cp_categories)
    pure_cp_output_chars = sum(category_output_chars[c] for c in cp_categories)
    duplicate_cmds = sum(cnt - 1 for cnt in cmd_counter.values() if cnt > 1)
    denom_tools = max(1, total_tool_calls)
    denom_ts = max(1, cumulative_token_steps)

    return {
        "schema_version": TRAJECTORY_EFFICIENCY_AUDIT_SCHEMA,
        "source_format": "codex_native_rollout",
        "control_plane_coverage_mode": "full_control_plane_cli" if pure_cp_calls > 0 else "unmeasured",
        "compactions": compactions,
        "token_steps_events": len(token_events),
        "tool_call_efficiency": {
            "total_tool_steps": total_tool_calls,
            "control_plane_tool_steps": pure_cp_calls,
            "control_plane_tool_step_ratio": round(pure_cp_calls / denom_tools, 6),
            "mixed_cp_and_solver_steps": category_calls["mixed_cp_and_solver_batch"],
            "failed_tool_steps": failed_tool_calls,
            "failed_tool_step_rate": round(failed_tool_calls / denom_tools, 6),
            "duplicate_command_steps": duplicate_cmds,
            "wasted_tool_steps": failed_tool_calls + duplicate_cmds,
            "wasted_tool_step_rate": round((failed_tool_calls + duplicate_cmds) / denom_tools, 6),
            "category_calls": dict(category_calls),
            "category_output_bytes": dict(category_output_chars),
        },
        "context_occupancy_efficiency": {
            "cumulative_token_steps": cumulative_token_steps,
            "peak_step_context_tokens": peak_ctx,
            "mean_step_context_tokens": mean_ctx,
            "control_plane_context_tokens": _approx_tokens(pure_cp_output_chars),
            "control_plane_output_share": round(pure_cp_output_chars / max(1, total_output_chars), 6),
            "control_plane_token_steps": round(cp_output_token_steps),
            "control_plane_token_steps_share": round(cp_output_token_steps / denom_ts, 6),
            "tool_output_tokens": _approx_tokens(total_output_chars),
            "oversized_threshold_bytes": oversized_threshold_bytes,
            "oversized_tool_output_count": oversized_4k_count,
            "oversized_tool_output_tokens": _approx_tokens(oversized_4k_chars),
            "oversized_tool_output_share": round(oversized_4k_chars / max(1, total_output_chars), 6),
            "oversized_16k_output_share": round(oversized_16k_chars / max(1, total_output_chars), 6),
            "oversized_tool_output_token_steps": round(oversized_token_steps),
            "oversized_tool_output_token_steps_share": round(oversized_token_steps / denom_ts, 6),
        },
        "cache_and_prefill_efficiency": {
            "uncached_input_tokens": cumulative_uncached,
            "cached_input_tokens": cumulative_cached,
            "output_tokens": total_output_tok,
            "cache_hit_rate": cache_hit_rate,
            "cache_cliff_count": cache_cliff_count,
            "cache_cliff_uncached_tokens": cache_cliff_uncached_tokens,
            "cold_prefill_ratio": round(cache_cliff_uncached_tokens / max(1, cumulative_uncached), 6),
        },
    }


def compact_oversized_tool_output_for_fold(
    text: str,
    *,
    max_retained_chars: int = 2400,
    head_chars: int = 1200,
    tail_chars: int = 800,
    source_ref: str = "inline_tool_output",
) -> dict[str, Any]:
    """Compact an oversized tool output for fold retention while preserving digest & head/tail."""
    raw_bytes = len(text.encode("utf-8"))
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if len(text) <= max_retained_chars:
        return {
            "compacted": False,
            "raw_bytes": raw_bytes,
            "retained_bytes": raw_bytes,
            "bytes_saved": 0,
            "sha256": digest,
            "text": text,
        }
    omitted_chars = max(0, len(text) - head_chars - tail_chars)
    compacted_text = (
        f"{text[:head_chars]}\n"
        f"... [compacted {omitted_chars} chars | source_ref={source_ref} | sha256={digest[:16]}] ...\n"
        f"{text[-tail_chars:]}"
    )
    retained_bytes = len(compacted_text.encode("utf-8"))
    return {
        "compacted": True,
        "raw_bytes": raw_bytes,
        "retained_bytes": retained_bytes,
        "bytes_saved": max(0, raw_bytes - retained_bytes),
        "sha256": digest,
        "text": compacted_text,
    }


def evaluate_long_horizon_auto_fold_gate(
    *,
    baseline_tokens: int,
    replacement_tokens: int,
    min_net_savings_tokens: int = LONG_HORIZON_AUTO_FOLD_MIN_NET_SAVINGS_TOKENS,
    amortization_divisor: int = DEFAULT_FOLD_AMORTIZATION_DIVISOR,
) -> dict[str, Any]:
    """Mirror Core's long-horizon 4,096-token cache-amortization break-even gate for benchmark drivers."""
    if min_net_savings_tokens < LONG_HORIZON_AUTO_FOLD_MIN_NET_SAVINGS_TOKENS:
        raise ValueError(
            f"long_horizon auto-fold requires min_net_savings_tokens >= {LONG_HORIZON_AUTO_FOLD_MIN_NET_SAVINGS_TOKENS}"
        )
    if amortization_divisor <= 0:
        raise ValueError("amortization_divisor must be positive")
    raw_net = int(baseline_tokens) - int(replacement_tokens)
    amortization = int(math.ceil(max(0, int(replacement_tokens)) / float(amortization_divisor)))
    amortized_net = raw_net - amortization
    passed = raw_net > 0 and amortized_net >= min_net_savings_tokens
    return {
        "should_fold": passed,
        "fallback_reason": None if passed else "below_long_horizon_cache_amortization_floor",
        "baseline_tokens": int(baseline_tokens),
        "replacement_tokens": int(replacement_tokens),
        "raw_net_savings_tokens": raw_net,
        "cold_prefill_amortization_tokens": amortization,
        "amortized_net_savings_tokens": amortized_net,
        "min_net_savings_tokens": int(min_net_savings_tokens),
    }


def evaluate_checkpoint_ratchet_trigger(
    *,
    best_score: float,
    observed_score: float | None,
    eval_passed: bool,
    score_direction: str = "lower_is_better",
    consecutive_non_advancing_turns: int = 0,
    min_stall_steps: int = 3,
    fork_on_verification_failure: bool = True,
    rollback_on_regression: bool = True,
) -> dict[str, Any]:
    """Evaluate Checkpoint Ratchet rollback and counterfactual fork triggers on a settled turn.

    Directly addresses empirical failure modes observed in real deep-water VLIW/Grid runs:
    - Immediate workspace rollback when a turn regresses from the verified incumbent
      (preventing multi-turn manual undo loops that burn hundreds of thousands of uncached tokens).
    - Counterfactual clean-session fork when verification breaks after an incumbent or
      when consecutive zero-gain turns reach ``min_stall_steps``.
    """
    if min_stall_steps < 2:
        raise ValueError("min_stall_steps must be >= 2")
    regressed = False
    improved = False
    if eval_passed and observed_score is not None:
        if score_direction == "lower_is_better":
            improved = observed_score < best_score
            regressed = observed_score > best_score
        elif score_direction == "higher_is_better":
            improved = observed_score > best_score
            regressed = observed_score < best_score
        else:
            raise ValueError(f"Unsupported score_direction: {score_direction!r}")

    if not eval_passed:
        return {
            "action": "rollback_and_fork" if fork_on_verification_failure else "rollback_incumbent_only",
            "reason": "verification_failed_after_incumbent",
            "restore_incumbent": True,
            "fork_clean_session": bool(fork_on_verification_failure),
            "improved": False,
            "regressed": True,
        }
    if improved:
        return {
            "action": "advance_incumbent",
            "reason": "strict_verified_improvement",
            "restore_incumbent": False,
            "fork_clean_session": False,
            "improved": True,
            "regressed": False,
        }
    if regressed and rollback_on_regression:
        fork = consecutive_non_advancing_turns >= min_stall_steps
        return {
            "action": "rollback_and_fork" if fork else "rollback_incumbent_only",
            "reason": "plateau_after_regression" if fork else "incumbent_regression_rollback",
            "restore_incumbent": True,
            "fork_clean_session": fork,
            "improved": False,
            "regressed": True,
        }
    if consecutive_non_advancing_turns >= min_stall_steps:
        return {
            "action": "rollback_and_fork",
            "reason": "plateau_stall_counterfactual_fork",
            "restore_incumbent": True,
            "fork_clean_session": True,
            "improved": False,
            "regressed": False,
        }
    return {
        "action": "continue",
        "reason": "within_exploration_window",
        "restore_incumbent": False,
        "fork_clean_session": False,
        "improved": False,
        "regressed": False,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_stream = sub.add_parser("agy-stream", help="Parse one Antigravity stream-json turn file")
    p_stream.add_argument("path", type=Path)

    p_agy = sub.add_parser("agy-transcript", help="Audit an Antigravity transcript_full.jsonl")
    p_agy.add_argument("path", type=Path)
    p_agy.add_argument("--base-score", type=float, default=None)
    p_agy.add_argument("--best-score", type=float, default=None)
    p_agy.add_argument(
        "--score-direction",
        choices=("higher_is_better", "lower_is_better"),
        default="lower_is_better",
    )
    p_agy.add_argument(
        "--coverage-mode",
        choices=("full_control_plane_cli", "wrapper_only", "unmeasured"),
        default="wrapper_only",
    )

    p_codex = sub.add_parser("codex-rollout", help="Audit a native Codex JSONL rollout")
    p_codex.add_argument("path", type=Path)

    args = parser.parse_args(argv)
    if args.command == "agy-stream":
        out = parse_agy_stream_json_turn(args.path)
    elif args.command == "agy-transcript":
        out = audit_agy_transcript_3d(
            args.path,
            base_score=args.base_score,
            best_score=args.best_score,
            score_direction=args.score_direction,
            control_plane_coverage_mode=args.coverage_mode,
        )
    else:
        out = audit_codex_rollout_3d(args.path)
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
