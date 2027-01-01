"""Read-only Antigravity cascade and quota observations for recovery and Steward."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import threading
import time
from typing import Callable, Mapping, Sequence
from urllib.parse import urlsplit
import uuid

from ...chat import parse_agent_response
from ...hosts.errors import CodexChatAgentError
from . import antigravity_cascade as _cascade
from .antigravity_cascade import (
    ANTIGRAVITY_MAX_TOTAL_TRANSIENT_STEP_RETRIES,
    ANTIGRAVITY_TRANSIENT_CONTINUE_PROMPT,
    ManagerInputMatcher,
    _SETTLED_STEP_STATUSES,
    _idle_total,
    _is_continuation_boundary_system_step,
    _is_detached_background_task_step,
    _is_same_execution_steering_input,
    _is_transient_continue_input,
    _native_completion_facts,
    _native_user_input_text,
    _observed_turn_steps,
    _open_idle_cascade,
    _parse_native_final_response,
    _read_cascade_steps,
    _split_turn_segments,
    _trailing_effective_step,
    _transient_continuation_budget_exhausted,
    _turn_steps_allow_completion,
    _verify_anchored_user_step,
)
from .manager_input import manager_input_matches
from .antigravity_contracts import (
    AntigravityCompletedResultDict,
    AntigravityInterruptedAnswerDict,
    AntigravityRpcResponseDict,
    IndexedStep,
    JsonDict,
    JsonMap,
    as_completed_result,
    as_interrupted_answer,
)
from .antigravity_discovery import (
    ANTIGRAVITY_DEFAULT_MODEL,
    DiscoverFn,
    EventSink,
    RpcPostFn,
    _as_int,
    _extract_user_model_quota,
    _is_dict,
    _is_strict_int,
    _opt_dict,
    _rpc_post,
    _subdict,
    discover_antigravity_language_server,
    resolve_antigravity_model_placeholder,
)

_TRANSIENT_NETWORK_ERROR_USER_MESSAGES = frozenset({
    "There was a network issue connecting to the server, please try again.",
})
_TRANSIENT_NETWORK_ERROR_MARKERS = (
    "stream reading error",
    "unexpected eof",
    ": eof",
    "connection reset",
    "tls handshake timeout",
    "model api is currently overloaded",
)
_NON_TRANSIENT_ERROR_MARKERS = (
    "quota_exhausted",
    "insufficient_g1_credits_balance",
    "individual quota reached",
    "resource_exhausted",
    "permission_denied",
    "unauthenticated",
    "invalid_argument",
    "invalid argument",
)
_NON_TRANSIENT_GRPC_CODES = frozenset({3, 7, 8, 16})
_TRANSIENT_HTTP_CODES = frozenset({502, 503, 504})
_INTERRUPTED_ALLOWED_EXTRA_KEYS = frozenset({"customExtensions", "taskDetails"})


def _turn_opening_inputs(indexed: Sequence[IndexedStep]) -> list[IndexedStep]:
    inputs: list[IndexedStep] = []
    active_seg_pos: int | None = None
    for pos, (i, step) in enumerate(indexed):
        if step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT":
            continue
        if active_seg_pos is not None:
            seg_prev = _trailing_effective_step(indexed[active_seg_pos:pos])
            if (
                step.get("status") == "CORTEX_STEP_STATUS_DONE"
                and _is_same_execution_steering_input(
                    step,
                    segment_open_step=indexed[active_seg_pos][1],
                    trailing_effective=seg_prev,
                )
            ):
                continue
        prev = _trailing_effective_step(indexed[:pos]) if pos > 0 else None
        if (
            prev is not None
            and _is_transient_continue_input(step)
            and prev[1].get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"
        ):
            active_seg_pos = pos
            continue
        inputs.append((i, step))
        active_seg_pos = pos
    return inputs


def observe_interrupted_answer(
    *,
    cascade_id: str,
    request_ref: str,
    message: str,
    started_at: str,
    completed_at: str,
    input_anchor: JsonMap,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
    manager_input_matches_fn: ManagerInputMatcher = manager_input_matches,
) -> AntigravityInterruptedAnswerDict | None:
    """Read a stable original segment for a read-only answer review only."""
    try:
        start = input_anchor.get("start_step_index")
        if input_anchor.get("thread_id") != cascade_id or not _is_strict_int(start) or start < 0:
            return None
        opened = _open_idle_cascade(
            cascade_id,
            timeout=10.0,
            discover_fn=discover_fn,
            rpc_post_fn=rpc_post_fn,
        )
        if opened is None:
            return None
        _, _, read, before, total = opened
        if total <= start + 2:
            return None
        first_read = _read_cascade_steps(read, start=start, total=total)
        if first_read is None:
            return None
        indexed, covered = first_read
        if covered != total or not indexed or indexed[0][0] != start:
            return None
        turn_inputs = _turn_opening_inputs(indexed)
        end = next((i for i, _ in turn_inputs if i > start), total)
        current_indexed = [(i, s) for i, s in indexed if start <= i < end]
        current = [s for _, s in current_indexed]
        second_read = _read_cascade_steps(read, start=start, total=total) if len(current) <= 512 else None
        if (
            second_read is None
            or [s for _, s in second_read[0]] != [s for _, s in indexed]
            or before != read("GetCascadeTrajectory")
        ):
            return None
        user, terminal = current[0], current[-1]
        effective_terminal = _trailing_effective_step(current_indexed)
        cleared_answer = (
            end < total
            and sum(step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT" for step in current) == 1
            and terminal.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
            and all(step.get("status") == "CORTEX_STEP_STATUS_CLEARED" for step in current)
        )
        if not cleared_answer and (
            effective_terminal is None
            or effective_terminal[1].get("type") != "CORTEX_STEP_TYPE_ERROR_MESSAGE"
            or effective_terminal[1].get("status") != "CORTEX_STEP_STATUS_DONE"
        ):
            return None
        verified = _verify_anchored_user_step(
            user,
            cascade_id=cascade_id,
            start=start,
            message=message,
            request_ref=request_ref,
            started_at=started_at,
            completed_at=completed_at,
            input_anchor=input_anchor,
            end_created_at=_opt_dict(terminal["metadata"])["createdAt"],
            manager_input_matches_fn=manager_input_matches_fn,
        )
        if verified is None:
            return None
        execution, created_at, digest = verified
        results: list[JsonDict] = []
        if cleared_answer:
            cleared_payloads = {
                "CORTEX_STEP_TYPE_USER_INPUT": "userInput",
                "CORTEX_STEP_TYPE_PLANNER_RESPONSE": "plannerResponse",
                "CORTEX_STEP_TYPE_GENERIC": "generic",
                "CORTEX_STEP_TYPE_CHECKPOINT": "checkpoint",
                "CORTEX_STEP_TYPE_SYSTEM_MESSAGE": "systemMessage",
            }
            for step in current:
                step_execution = _subdict(step, "metadata").get("executionId")
                kind = step.get("type")
                if (
                    step.get("status") != "CORTEX_STEP_STATUS_CLEARED"
                    or step_execution != execution
                    or not isinstance(kind, str)
                ):
                    return None
                payload = cleared_payloads.get(kind)
                if payload is None or set(step) - {
                    "type", "status", "metadata", payload, *_INTERRUPTED_ALLOWED_EXTRA_KEYS,
                }:
                    return None
                if step is terminal:
                    planner = _subdict(step, "plannerResponse")
                    text = planner.get("modifiedResponse") or planner.get("response")
                    if planner.get("toolCalls") or not isinstance(text, str) or not text.strip():
                        return None
                    results.append({"visible_response": text})
        else:
            segments = _split_turn_segments(current_indexed)
            if segments is None or not segments:
                return None
            payloads = {
                "CORTEX_STEP_TYPE_USER_INPUT": "userInput",
                "CORTEX_STEP_TYPE_PLANNER_RESPONSE": "plannerResponse",
                "CORTEX_STEP_TYPE_RUN_COMMAND": "runCommand",
                "CORTEX_STEP_TYPE_VIEW_FILE": "viewFile",
                "CORTEX_STEP_TYPE_ERROR_MESSAGE": "errorMessage",
                "CORTEX_STEP_TYPE_GENERIC": "generic",
                "CORTEX_STEP_TYPE_CHECKPOINT": "checkpoint",
                "CORTEX_STEP_TYPE_SYSTEM_MESSAGE": "systemMessage",
            }
            for seg_idx, seg in enumerate(segments):
                seg_user = seg[0][1]
                if seg_idx == 0:
                    seg_exec = execution
                else:
                    raw_exec = _subdict(seg_user, "metadata").get("executionId")
                    if not isinstance(raw_exec, str) or not raw_exec:
                        return None
                    seg_exec = raw_exec
                if seg_user.get("status") != "CORTEX_STEP_STATUS_DONE" or (
                    set(seg_user) - {
                        "type", "status", "metadata", "userInput", *_INTERRUPTED_ALLOWED_EXTRA_KEYS,
                    }
                ):
                    return None
                seg_last_error_idx = max(
                    (i for i, s in seg if s.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"),
                    default=seg[-1][0],
                )
                next_seg_exec: str | None = None
                if seg_idx < len(segments) - 1:
                    raw_next = _subdict(segments[seg_idx + 1][0][1], "metadata").get("executionId")
                    if isinstance(raw_next, str) and raw_next:
                        next_seg_exec = raw_next
                for idx, step in seg:
                    kind = step.get("type")
                    if not isinstance(kind, str):
                        return None
                    payload = payloads.get(kind)
                    if payload is None or set(step) - {
                        "type", "status", "metadata", payload, "error", *_INTERRUPTED_ALLOWED_EXTRA_KEYS,
                    }:
                        return None
                    if (
                        seg_idx < len(segments) - 1
                        and idx > seg_last_error_idx
                        and not _is_continuation_boundary_system_step(step)
                    ):
                        return None
                    st = step.get("status")
                    if step is seg_user or step is terminal or kind == "CORTEX_STEP_TYPE_USER_INPUT":
                        if st != "CORTEX_STEP_STATUS_DONE":
                            return None
                    elif st not in _SETTLED_STEP_STATUSES and not (
                        idx < seg_last_error_idx
                        and st == "CORTEX_STEP_STATUS_PENDING"
                        and kind != "CORTEX_STEP_TYPE_USER_INPUT"
                    ):
                        return None
                    step_execution = _subdict(step, "metadata").get("executionId")
                    allow_none_exec = kind in {
                        "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                        "CORTEX_STEP_TYPE_SYSTEM_MESSAGE",
                        "CORTEX_STEP_TYPE_CHECKPOINT",
                    }
                    allow_next_exec = (
                        seg_idx < len(segments) - 1
                        and idx > seg_last_error_idx
                        and _is_continuation_boundary_system_step(step)
                        and next_seg_exec is not None
                        and step_execution == next_seg_exec
                    )
                    if (
                        step_execution != seg_exec
                        and not (allow_none_exec and step_execution is None)
                        and not allow_next_exec
                    ):
                        return None
                    if kind == "CORTEX_STEP_TYPE_RUN_COMMAND":
                        command = _opt_dict(step.get("runCommand") or {})
                        if (
                            st not in {"CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_ERROR"}
                            or command.get("blocking") is not True
                            or not _is_strict_int(command.get("exitCode"))
                        ):
                            return None
                        results.append({
                            key: command[key]
                            for key in ("commandLine", "cwd", "exitCode", "combinedOutput")
                            if key in command
                        })
                    elif kind == "CORTEX_STEP_TYPE_VIEW_FILE":
                        if st not in {"CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_ERROR"}:
                            return None
                        view = _opt_dict(step.get("viewFile") or {})
                        uri, content = view.get("absolutePathUri"), view.get("content")
                        if not isinstance(uri, str) or (
                            st == "CORTEX_STEP_STATUS_DONE" and not isinstance(content, str)
                        ):
                            return None
                        parsed = urlsplit(uri)
                        if (
                            parsed.scheme != "file"
                            or parsed.netloc
                            or not parsed.path.startswith("/")
                            or parsed.query
                            or parsed.fragment
                        ):
                            return None
                        if isinstance(content, str):
                            results.append({"file_uri": uri, "content": content})
                    elif kind == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
                        planner = _subdict(step, "plannerResponse")
                        if planner.get("response") or planner.get("modifiedResponse"):
                            return None
        if (
            not results
            or len(results) > 128
            or len(json.dumps(results, ensure_ascii=False).encode()) > 256 * 1024
        ):
            return None
        return as_interrupted_answer({
            "thread_id": cascade_id,
            "request_ref": request_ref,
            "execution_id": execution,
            "start_step_index": start,
            "end_step_index": end,
            "total_steps": total,
            "input_sha256": digest,
            "input_created_at": created_at,
            "read_only_review": True,
            "no_final_answer": True,
            "effects_observed": True,
            "visible_results": results,
        })
    except (KeyError, TypeError, ValueError, AttributeError, CodexChatAgentError):
        return None


def _quota_failure(error: JsonMap) -> tuple[JsonDict, object] | None:
    """One typed provider classification for terminal notices and native proof."""
    raw = error.get("rpcErrorDetails")
    if not _is_strict_int(error.get("errorCode")) or error.get("errorCode") != 429 or not isinstance(raw, list):
        return None
    try:
        details = [json.loads(item) for item in raw]
    except (TypeError, ValueError, RecursionError):
        return None
    if any(not _is_dict(item) for item in details):
        return None
    errors = [item for item in details if _is_dict(item)
              and item.get("@type") == "type.googleapis.com/google.rpc.ErrorInfo"]
    if len(errors) != 1:
        return None
    reason, domain = errors[0].get("reason"), errors[0].get("domain")
    if reason == "INSUFFICIENT_G1_CREDITS_BALANCE" and domain in (None, "cloudcode-pa.googleapis.com"):
        return {"quota_scope": "account_credits"}, None
    info = errors[0].get("metadata")
    if reason != "QUOTA_EXHAUSTED" or domain != "cloudcode-pa.googleapis.com" or not _is_dict(info):
        return None
    model = info.get("model")
    if not isinstance(model, str) or not model:
        return None
    return {"model_id": model}, info.get("quotaResetTimeStamp")


def terminal_quota_notice(error: object) -> JsonDict | None:
    """Only a bounded display hint. It cannot establish no effects or capacity."""
    quota = _quota_failure(error) if _is_dict(error) else None
    if quota is None:
        return None
    fields, reset = quota
    notice: JsonDict = {"method": "native/quota", "label": "原生助手额度已用尽",
                        "scope": fields.get("quota_scope", "model")}
    if isinstance(reset, str) and len(reset) <= 40:
        try:
            instant = datetime.fromisoformat(reset)
            if instant.tzinfo is not None:
                notice["reset_at"] = instant.isoformat()
        except ValueError:
            pass
    return notice


def _is_transient_network_step_error(error_message: JsonMap) -> bool:
    """Return True only for transient upstream stream/network drops, never quota or auth."""
    if not _is_dict(error_message) or error_message.get("shouldShowUser") is False:
        return False
    error = error_message.get("error")
    if not _is_dict(error):
        return False
    code = error.get("errorCode")
    if _is_strict_int(code) and (400 <= code < 500 or code in _NON_TRANSIENT_GRPC_CODES):
        return False
    user_msg = str(error.get("userErrorMessage") or "")
    model_msg = str(error.get("modelErrorMessage") or "")
    short_msg = str(error.get("shortError") or "")
    raw_details = error.get("rpcErrorDetails")
    detail_text = (
        "\n".join(item for item in raw_details if isinstance(item, str))
        if isinstance(raw_details, list)
        else ""
    )
    combined_lower = "\n".join((user_msg, model_msg, short_msg, detail_text)).lower()
    if any(marker in combined_lower for marker in _NON_TRANSIENT_ERROR_MARKERS):
        return False
    if user_msg.strip() in _TRANSIENT_NETWORK_ERROR_USER_MESSAGES:
        return True
    if _is_strict_int(code) and code in _TRANSIENT_HTTP_CODES:
        return True
    msg_lower = "\n".join((user_msg, model_msg, short_msg)).lower()
    return any(marker in msg_lower for marker in _TRANSIENT_NETWORK_ERROR_MARKERS)


def _awaiting_transient_continuation(
    retry_state: dict[str, int | None],
    *,
    status: str,
    total_steps: int,
    final_read_deadline: float | None,
) -> bool:
    await_total = retry_state.get("await_total")
    if await_total is None:
        return False
    if status == "CASCADE_RUN_STATUS_RUNNING" or total_steps > await_total:
        retry_state["await_total"] = None
        retry_state["idle_polls"] = 0
        return False
    if final_read_deadline is not None:
        retry_state["await_total"] = None
        return False
    polls = (retry_state.get("idle_polls") or 0) + 1
    retry_state["idle_polls"] = polls
    if polls <= 2:
        return True
    retry_state["await_total"] = None
    return False


def _try_continue_transient_step_error(
    current_steps: Sequence[IndexedStep],
    *,
    cascade_id: str,
    total_steps: int,
    full_prompt: str,
    read_only_review: bool,
    raw_prompt: bool,
    idle_expired: bool,
    deadline: float | None,
    retry_state: dict[str, int | None],
    send_lock: threading.Lock,
    post_fn: Callable[..., AntigravityRpcResponseDict],
    cascade_config_fn: Callable[[], JsonDict],
    wait_fn: Callable[[float], object],
    check_interrupted_fn: Callable[[], None],
    monotonic_fn: Callable[[], float],
    timeout_fn: Callable[[str], None],
    event_sink: EventSink | None,
) -> bool:
    """Send a bounded same-cascade continuation when IDLE ends on a transient stream drop."""
    attempts = retry_state.get("count") or 0
    segments = _split_turn_segments(current_steps) if len(current_steps) >= 2 else None
    if (
        read_only_review
        or raw_prompt
        or idle_expired
        or attempts >= ANTIGRAVITY_MAX_TOTAL_TRANSIENT_STEP_RETRIES
        or segments is None
        or not segments
        or _transient_continuation_budget_exhausted(segments)
    ):
        return False
    first_step = current_steps[0][1]
    effective = _trailing_effective_step(current_steps)
    if effective is None:
        return False
    final_idx, final_step = effective
    if (
        first_step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
        or first_step.get("status") != "CORTEX_STEP_STATUS_DONE"
        or _native_user_input_text(first_step) != full_prompt
        or final_idx == retry_state.get("last_error_idx")
        or final_step.get("type") != "CORTEX_STEP_TYPE_ERROR_MESSAGE"
        or final_step.get("status") != "CORTEX_STEP_STATUS_DONE"
        or not all(
            step.get("status") in _SETTLED_STEP_STATUSES
            or (
                idx < final_idx
                and (
                    _is_detached_background_task_step(step)
                    or (
                        step.get("status") == "CORTEX_STEP_STATUS_PENDING"
                        and step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
                    )
                )
            )
            for idx, step in current_steps
        )
        or not _is_transient_network_step_error(_subdict(final_step, "errorMessage"))
    ):
        return False
    check_interrupted_fn()
    delay = _cascade.ANTIGRAVITY_TRANSIENT_STEP_RETRY_DELAY_SEC
    if delay > 0:
        if deadline is not None:
            rem = deadline - monotonic_fn()
            if rem <= 0:
                timeout_fn("hard")
            delay = min(delay, rem)
        wait_fn(delay)
    check_interrupted_fn()
    if deadline is not None and monotonic_fn() >= deadline:
        timeout_fn("hard")
    with send_lock:
        check_interrupted_fn()
        recheck = post_fn("GetCascadeTrajectory", {"cascadeId": cascade_id}, timeout=10.0)
        if (
            recheck.get("status") != "CASCADE_RUN_STATUS_IDLE"
            or _as_int(recheck.get("numTotalSteps")) != total_steps
        ):
            return False
        attempt = attempts + 1
        retry_state["count"] = attempt
        retry_state["last_error_idx"] = final_idx
        retry_state["await_total"] = total_steps
        retry_state["idle_polls"] = 0
        if event_sink is not None:
            event_sink(
                "agent.phase",
                {
                    "method": "native/retry",
                    "attempt": attempt,
                    "label": "原生助手网络中断，正在原会话自动续跑",
                },
            )
        post_fn(
            "SendUserCascadeMessage",
            {
                "cascadeId": cascade_id,
                "items": [{"text": ANTIGRAVITY_TRANSIENT_CONTINUE_PROMPT}],
                "cascadeConfig": cascade_config_fn(),
            },
            timeout=15.0,
        )
    return True


def observe_quota_failure(
    *,
    cascade_id: str,
    request_ref: str,
    message: str,
    started_at: str,
    completed_at: str,
    input_anchor: JsonMap,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
    now_epoch_fn: Callable[[], float] = time.time,
    manager_input_matches_fn: ManagerInputMatcher = manager_input_matches,
) -> JsonDict | None:
    """Prove one native input ended at quota before any model/tool output."""
    try:
        start = input_anchor.get("start_step_index")
        if input_anchor.get("thread_id") != cascade_id or not _is_strict_int(start) or start < 0:
            return None
        opened = _open_idle_cascade(
            cascade_id,
            timeout=5.0,
            discover_fn=discover_fn,
            rpc_post_fn=rpc_post_fn,
        )
        if opened is None:
            return None
        _, _, read, before, total = opened
        if total != start + 2:
            return None
        raw = read("GetCascadeTrajectorySteps", stepOffset=start, startIndex=start, endIndex=total)["steps"]
        if not isinstance(raw, list):
            return None
        indexed, covered = _observed_turn_steps(raw, start, total)
        again = read("GetCascadeTrajectorySteps", stepOffset=start, startIndex=start, endIndex=total)["steps"]
        if covered != total or raw != again or before != read("GetCascadeTrajectory") or len(indexed) != 2:
            return None
        user, terminal = indexed[0][1], indexed[1][1]
        if (
            terminal.get("type") != "CORTEX_STEP_TYPE_ERROR_MESSAGE"
            or any(step.get("status") != "CORTEX_STEP_STATUS_DONE" for step in (user, terminal))
            or set(user) - {"type", "status", "metadata", "userInput"}
            or set(terminal) - {"type", "status", "metadata", "errorMessage"}
        ):
            return None
        term_meta = _opt_dict(terminal["metadata"])
        verified = _verify_anchored_user_step(
            user,
            cascade_id=cascade_id,
            start=start,
            message=message,
            request_ref=request_ref,
            started_at=started_at,
            completed_at=completed_at,
            input_anchor=input_anchor,
            end_created_at=term_meta["createdAt"],
            manager_input_matches_fn=manager_input_matches_fn,
        )
        if verified is None or term_meta.get("executionId") not in (None, verified[0]):
            return None
        execution, created_at, digest = verified
        error = _opt_dict(_opt_dict(terminal["errorMessage"])["error"])
        quota = _quota_failure(error)
        if quota is None:
            return None
        return {
            "thread_id": cascade_id,
            "request_ref": request_ref,
            "execution_id": execution,
            "input_created_at": created_at,
            "start_step_index": start,
            "total_steps": total,
            "input_sha256": digest,
            **quota[0],
            "pre_execution_quota_failure": True,
            "only_original_user_item": True,
            "latest_input_verified": True,
            "observed_at": now_epoch_fn(),
        }
    except (KeyError, TypeError, ValueError, AttributeError, CodexChatAgentError):
        return None


def observe_metadata_review_capacity(
    *,
    cascade_id: str,
    model_id: str,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
    now_epoch_fn: Callable[[], float] = time.time,
) -> JsonDict | None:
    """Observe the existing model's quota; never probe it with generation."""
    try:
        canonical_model_id, _ = resolve_antigravity_model_placeholder(model_id)
        opened = _open_idle_cascade(
            cascade_id,
            timeout=5.0,
            discover_fn=discover_fn,
            rpc_post_fn=rpc_post_fn,
        )
        if opened is None:
            return None
        url, token, read, _, total = opened
        if total < 2:
            return None
        steps: list[IndexedStep] = []
        covered = 0
        inputs: list[int] = []
        for scan_start in (max(0, total - 128), 0):
            loaded = _read_cascade_steps(read, start=scan_start, total=total)
            if loaded is None:
                return None
            steps, covered = loaded
            inputs = [i for i, _ in _turn_opening_inputs(steps)]
            if inputs or not scan_start:
                break
        if not inputs or covered != total:
            return None
        latest_indexed = [(i, step) for i, step in steps if i >= inputs[-1]]
        latest = [step for _, step in latest_indexed]
        errors = [_subdict(_subdict(step, "errorMessage"), "error") for step in latest
                  if step.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"]
        exhausted = any(_quota_failure(error) is not None
                        or str(error.get("userErrorMessage") or "").startswith("Individual quota reached.")
                        for error in errors)
        planner = _subdict(latest[-1], "plannerResponse")
        execution = _subdict(latest[0], "metadata").get("executionId") if latest else None
        normal = (
            bool(latest)
            and latest[-1].get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
            and planner.get("stopReason") == "STOP_REASON_STOP_PATTERN"
            and not planner.get("toolCalls")
            and isinstance(execution, str)
            and bool(execution)
            and _turn_steps_allow_completion(latest_indexed, final=latest[-1], require_execution_id=execution)
        )
        if not normal and not exhausted:
            return None
        status = rpc_post_fn(url, token, "GetUserStatus", {}, timeout=5.0)
        extracted = _extract_user_model_quota(status.get("userStatus"), canonical_model_id)
        if extracted is None or _idle_total(read("GetCascadeTrajectory"), cascade_id) != total:
            return None
        account_ref, fraction, reset = extracted
        return {
            "model_id": canonical_model_id,
            "account_ref": account_ref,
            "remaining_fraction": fraction,
            "reset_time": reset,
            "execution_id": execution,
            "observed_at": now_epoch_fn(),
            "quota_exhausted": exhausted,
            "normal_completion": normal,
        }
    except (KeyError, TypeError, ValueError, AttributeError, CodexChatAgentError):
        return None


def observe_endpoint_model_capacity(
    *,
    model_id: str,
    reasoning_effort: str | None = None,
    env: Mapping[str, str] | None = None,
    discovered: JsonMap | None = None,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
    now_epoch_fn: Callable[[], float] = time.time,
) -> JsonDict | None:
    """Observe the live LS account's quota for one offered model without opening a cascade."""
    try:
        canonical_model_id, _ = resolve_antigravity_model_placeholder(model_id, reasoning_effort)
        found = discovered or discover_fn(env=env, include_model_config=True)
        if found is None:
            return None
        status = rpc_post_fn(str(found["url"]), str(found["csrf_token"]), "GetUserStatus", {}, timeout=5.0)
        fallback_rows = _subdict(found, "model_config_data").get("clientModelConfigs") or []
        extracted = _extract_user_model_quota(
            status.get("userStatus"),
            canonical_model_id,
            fallback_rows=fallback_rows if isinstance(fallback_rows, list) else [],
        )
        if extracted is None:
            return None
        account_ref, fraction, reset = extracted
        exhausted = fraction <= 0
        return {
            "model_id": canonical_model_id,
            "account_ref": account_ref,
            "remaining_fraction": fraction,
            "reset_time": reset,
            "execution_id": f"endpoint-probe:{uuid.uuid4().hex}",
            "observed_at": now_epoch_fn(),
            "quota_exhausted": exhausted,
            "normal_completion": not exhausted,
        }
    except (KeyError, TypeError, ValueError, AttributeError, CodexChatAgentError):
        return None


def observe_failed_report(
    *,
    cascade_id: str,
    turn_id: str,
    native_timeout: bool,
    model_id: str | None = None,
    reasoning_effort: str | None = None,
    env: Mapping[str, str] | None = None,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
    monotonic_fn: Callable[[], float] = time.monotonic,
    now_epoch_fn: Callable[[], float] = time.time,
    endpoint_capacity_fn: Callable[..., JsonDict | None] | None = None,
) -> JsonDict | None:
    """Read an idle Antigravity cascade and capacity without starting or mutating work."""
    found = discover_fn(env=env, include_model_config=True, deadline=monotonic_fn() + 3.0)
    if found is None:
        return None
    try:
        traj = rpc_post_fn(
            str(found["url"]),
            str(found["csrf_token"]),
            "GetCascadeTrajectory",
            {"cascadeId": cascade_id},
            timeout=2.5,
        )
    except CodexChatAgentError:
        return None
    if traj.get("status") != "CASCADE_RUN_STATUS_IDLE":
        return None
    cap_fn = endpoint_capacity_fn or observe_endpoint_model_capacity
    cap = cap_fn(
        model_id=str(model_id or ANTIGRAVITY_DEFAULT_MODEL),
        reasoning_effort=reasoning_effort,
        env=env,
        discovered=found,
    )
    return {
        "adapter_kind": "antigravity_ls",
        "turn_id": turn_id,
        "thread_id": cascade_id,
        "cascade_idle": True,
        "no_final_response": True,
        "native_timeout": native_timeout,
        "quota_available": bool(cap and cap.get("normal_completion") is True),
        "quota_observed_at": now_epoch_fn(),
    }


def observe_completed_result(
    *,
    cascade_id: str,
    request_ref: str,
    message: str,
    started_at: str,
    completed_at: str,
    work_dir: Path,
    input_anchor: JsonMap | None = None,
    include_raw_response: bool = False,
    retained_result: JsonMap | None = None,
    include_retained_result: bool = False,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
    parse_response_fn: Callable[..., JsonDict] = parse_agent_response,
    manager_input_matches_fn: ManagerInputMatcher = manager_input_matches,
) -> AntigravityCompletedResultDict | None:
    """Read an existing result; never start, send to or cancel a cascade."""
    try:
        anchored = input_anchor.get("start_step_index") if input_anchor is not None else None
        if retained_result is not None:
            if (
                input_anchor is None
                or retained_result.get("thread_id") != cascade_id
                or retained_result.get("start_step_index") != anchored
            ):
                return None
            total = retained_result.get("total_steps")
            raw_steps = retained_result["steps"]
            if (
                not _is_strict_int(total)
                or total < 2
                or not isinstance(raw_steps, list)
                or not _is_strict_int(anchored)
            ):
                return None
            indexed, covered = _observed_turn_steps(raw_steps, anchored, total)
            if covered != total:
                return None
        else:
            opened = _open_idle_cascade(
                cascade_id,
                timeout=10.0,
                discover_fn=discover_fn,
                rpc_post_fn=rpc_post_fn,
            )
            if opened is None:
                return None
            _, _, read, _, total = opened
            if total < 2:
                return None
            scan_start = 0
            if input_anchor is not None:
                if not _is_strict_int(anchored) or anchored < 0 or anchored >= total:
                    return None
                scan_start = anchored
            loaded = _read_cascade_steps(read, start=scan_start, total=total)
            if loaded is None:
                return None
            indexed, covered = loaded
            if covered != total or _idle_total(read("GetCascadeTrajectory"), cascade_id) != total:
                return None
        inputs = _turn_opening_inputs(indexed)
        if not inputs:
            return None
        if input_anchor is not None:
            matching = [item for item in inputs if item[0] == anchored]
            if len(matching) != 1:
                return None
            start, user = matching[0]
        else:
            start, user = inputs[-1]
        end = next((index for index, _ in inputs if index > start), total)
        verified = _verify_anchored_user_step(
            user,
            cascade_id=cascade_id,
            start=start,
            message=message,
            request_ref=request_ref,
            started_at=started_at,
            completed_at=completed_at,
            input_anchor=input_anchor,
            manager_input_matches_fn=manager_input_matches_fn,
        )
        if verified is None:
            return None
        execution, created_at, prompt_hash = verified
        current = [(index, step) for index, step in indexed if start <= index < end]
        if not current:
            return None
        final = current[-1][1]
        if not _turn_steps_allow_completion(current, final=final, require_execution_id=execution):
            return None
        planner = _subdict(final, "plannerResponse")
        answer = planner.get("modifiedResponse") or planner.get("response")
        if (
            final.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
            or planner.get("toolCalls")
            or planner.get("stopReason") != "STOP_REASON_STOP_PATTERN"
            or not isinstance(answer, str)
            or not answer.strip()
        ):
            return None
        response = _parse_native_final_response(
            answer,
            work_dir=work_dir,
            parse_response_fn=parse_response_fn,
        )
        if not response.get("message"):
            return None
        return as_completed_result({
            "thread_id": cascade_id,
            "request_ref": request_ref,
            "execution_id": execution,
            "input_created_at": created_at,
            "start_step_index": start,
            "total_steps": total,
            "input_sha256": prompt_hash,
            "answer_sha256": hashlib.sha256(answer.encode()).hexdigest(),
            "latest_input_verified": start == inputs[-1][0],
            **({"observation_source": "retained_turn_result"} if retained_result is not None else {}),
            **({"end_step_index": end} if start != inputs[-1][0] else {}),
            "normal_terminal_verified": True,
            "response": response,
            **({"retained_result": _native_completion_facts(cascade_id, current)} if include_retained_result else {}),
            **({"raw_response": answer} if include_raw_response else {}),
        })
    except (KeyError, TypeError, ValueError, AttributeError, CodexChatAgentError):
        return None
