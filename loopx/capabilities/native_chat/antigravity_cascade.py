"""Antigravity trajectory reading, turn progress, and idle observation helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Protocol
from collections.abc import Callable, Mapping, Sequence

from ...chat import (
    CHAT_REVIEW_CLOSE_TAG,
    CHAT_REVIEW_OPEN_TAG,
    VisibleResponseStreamFilter,
    _review_openings,
    parse_agent_response,
)
from ...hosts.errors import CodexChatAgentError
from .antigravity_activity import AntigravityActivity
from .antigravity_contracts import (
    AntigravityRpcResponseDict,
    IndexedStep,
    JsonDict,
    JsonMap,
)
from .antigravity_discovery import (
    DiscoverFn,
    EventSink,
    RpcPostFn,
    _is_dict,
    _is_strict_int,
    _observed_turn_steps as _observed_turn_steps,
    _opt_dict,
    _read_trajectory_steps as _read_trajectory_steps,
    _rpc_post,
    _start_cascade as _start_cascade,
    _subdict,
    discover_antigravity_language_server,
    resolve_initial_cascade as resolve_initial_cascade,
)
from .manager_input import manager_input_matches

ANTIGRAVITY_IDLE_TIMEOUT_SEC = 300.0
ANTIGRAVITY_LARGE_CASCADE_POLL_THRESHOLD = 200
ANTIGRAVITY_MAX_CASCADE_STEPS = 500
ANTIGRAVITY_MAX_TRANSIENT_STEP_RETRIES = 2
ANTIGRAVITY_MAX_TOTAL_TRANSIENT_STEP_RETRIES = 6
ANTIGRAVITY_TRANSIENT_STEP_RETRY_DELAY_SEC = 1.0
ANTIGRAVITY_TRANSIENT_CONTINUE_PROMPT = (
    "[LoopX internal transient-network continuation] "
    "The previous model response stream disconnected due to a transient network error "
    "before completing the final response. Continue from the current workspace and "
    "conversation state without repeating already-completed actions, and finish with "
    "any required response envelope."
)
_SETTLED_STEP_STATUSES = {
    "CORTEX_STEP_STATUS_DONE",
    "CORTEX_STEP_STATUS_ERROR",
    "CORTEX_STEP_STATUS_CANCELED",
    "CORTEX_STEP_STATUS_CLEARED",
}

_MISSING_STEPS = object()

_RUNNING_STEP_BODIES = {
    "CORTEX_STEP_TYPE_PLANNER_RESPONSE": "plannerResponse",
    "CORTEX_STEP_TYPE_RUN_COMMAND": "runCommand",
    "CORTEX_STEP_TYPE_VIEW_FILE": "viewFile",
    "CORTEX_STEP_TYPE_CODE_ACTION": "codeAction",
    "CORTEX_STEP_TYPE_ERROR_MESSAGE": "errorMessage",
}

_NON_TOOL_STEP_TYPES = frozenset({
    "CORTEX_STEP_TYPE_USER_INPUT",
    "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
    "CORTEX_STEP_TYPE_ERROR_MESSAGE",
    "CORTEX_STEP_TYPE_CHECKPOINT",
    "CORTEX_STEP_TYPE_SYSTEM_MESSAGE",
})
_CONTINUATION_BOUNDARY_SYSTEM_STEPS = frozenset({
    "CORTEX_STEP_TYPE_SYSTEM_MESSAGE",
    "CORTEX_STEP_TYPE_CHECKPOINT",
})


@dataclass
class CascadePollWindow:
    """Per-turn deadlines and transport recovery for cascade reads only."""

    deadline: float | None
    hard_timeout: float | None
    idle_timeout: float | None
    event_sink: EventSink | None
    monotonic: Callable[[], float]
    native_errors: set[int] = field(default_factory=set)
    reconnected_at: float | None = None
    _transport_error_since: float | None = None

    _read_limit = 10.0

    @property
    def idle_grace(self) -> float:
        return self.idle_timeout if self.idle_timeout is not None else ANTIGRAVITY_IDLE_TIMEOUT_SEC

    def timeout(self, kind: str) -> None:
        limit = self.hard_timeout if kind == "hard" else self.idle_grace
        detail: JsonDict = {
            "kind": kind,
            "limit_seconds": limit,
            "native_error_count": len(self.native_errors),
        }
        if self.event_sink is not None:
            self.event_sink("agent.phase", {
                "method": "native/timeout", "timeout": detail,
                "label": "原生助手达到执行时限" if kind == "hard" else "等待原生助手进展超时",
            })
        error = CodexChatAgentError(
            f"Antigravity did not finish before the turn deadline ({kind} timeout).",
            gate=None, error_code="response_timeout",
        )
        error.native_error_info = {"timeout": detail}
        raise error

    def check_deadline(self, now: float) -> None:
        if self.deadline is not None and now >= self.deadline:
            self.timeout("hard")

    def idle_due(self, now: float, progress: float, idle_since: float | None) -> bool:
        return (self.idle_timeout is not None and now - progress >= self.idle_timeout) or (
            idle_since is not None and now - idle_since >= self.idle_grace
        )

    def final_deadline(self, now: float) -> float:
        end = now + self._read_limit
        return end if self.deadline is None else min(end, self.deadline)

    def budget(self, final_deadline: float | None) -> float:
        now = self.monotonic()
        self.check_deadline(now)
        budget = self._read_limit if self.deadline is None else min(self._read_limit, self.deadline - now)
        if final_deadline is not None:
            budget = min(budget, final_deadline - now)
            if budget <= 0:
                self.timeout("idle")
        return budget

    def recovered(self, *, refreshed: bool = False) -> None:
        if refreshed or self._transport_error_since is not None:
            self.reconnected_at = self.monotonic()
        self._transport_error_since = None
        if self.deadline is not None:
            self.check_deadline(self.monotonic())

    def retry_delay(self, failure: CodexChatAgentError) -> float:
        now = self.monotonic()
        if self._transport_error_since is None:
            self._transport_error_since = now
        elif now - self._transport_error_since >= (self.idle_timeout if self.idle_timeout is not None else 60.0):
            raise failure
        return 1.0 if self.deadline is None else min(1.0, max(0.0, self.deadline - now))


class CascadeReader(Protocol):
    def __call__(self, method: str, **payload: object) -> AntigravityRpcResponseDict: ...


class ManagerInputMatcher(Protocol):
    def __call__(self, prompt: str, *, message: str, request_ref: str) -> bool: ...


def _max_cascade_steps(env: Mapping[str, str] | None = None) -> int:
    raw = (env if env is not None else os.environ).get("LOOPX_ANTIGRAVITY_MAX_CASCADE_STEPS")
    if raw is None or not str(raw).strip():
        return ANTIGRAVITY_MAX_CASCADE_STEPS
    try:
        parsed = int(str(raw).strip())
    except ValueError:
        return ANTIGRAVITY_MAX_CASCADE_STEPS
    return parsed if parsed >= 0 else ANTIGRAVITY_MAX_CASCADE_STEPS


def _is_transient_continue_input(step: JsonMap) -> bool:
    return (
        step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
        and _native_user_input_text(step) == ANTIGRAVITY_TRANSIENT_CONTINUE_PROMPT
    )


def _is_same_execution_steering_input(
    step: JsonMap, *, segment_open_step: JsonMap, trailing_effective: IndexedStep | None,
) -> bool:
    """Return True for an explicit in-flight steering USER_INPUT in the same execution."""
    seg_meta, step_meta = _subdict(segment_open_step, "metadata"), _subdict(step, "metadata")
    seg_exec, prompt = seg_meta.get("executionId"), _native_user_input_text(step)
    return (
        segment_open_step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
        and step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
        and not _is_transient_continue_input(step)
        and trailing_effective is not None
        and trailing_effective[1].get("type") != "CORTEX_STEP_TYPE_ERROR_MESSAGE"
        and step_meta.get("source") == "CORTEX_STEP_SOURCE_USER_EXPLICIT"
        and seg_meta.get("source") in (None, "CORTEX_STEP_SOURCE_USER_EXPLICIT")
        and isinstance(seg_exec, str) and bool(seg_exec.strip())
        and step_meta.get("executionId") == seg_exec
        and isinstance(prompt, str) and bool(prompt.strip())
        and step.get("status") in {
            "CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_RUNNING", "CORTEX_STEP_STATUS_PENDING",
        }
    )


def _is_continuation_boundary_system_step(step: JsonMap) -> bool:
    """Return True for a settled host-injected system/checkpoint step at retry boundaries."""
    source = _subdict(step, "metadata").get("source")
    return (
        step.get("type") in _CONTINUATION_BOUNDARY_SYSTEM_STEPS
        and step.get("status") in _SETTLED_STEP_STATUSES
        and source in (None, "CORTEX_STEP_SOURCE_SYSTEM")
    )


def _is_detached_background_task_step(step: JsonMap) -> bool:
    """Return True for a tool/generic task step Antigravity explicitly moved to background."""
    if step.get("status") != "CORTEX_STEP_STATUS_RUNNING" or step.get("type") in _NON_TOOL_STEP_TYPES:
        return False
    task_details = _subdict(step, "taskDetails")
    task_id, moved_at = task_details.get("id"), task_details.get("movedToBackgroundAt")
    return isinstance(task_id, str) and bool(task_id.strip()) and isinstance(moved_at, str) and bool(moved_at.strip())


def _trailing_effective_step(steps: Sequence[IndexedStep]) -> IndexedStep | None:
    """Return the last step ignoring settled host-injected boundary system steps."""
    for idx, step in reversed(steps):
        if not _is_continuation_boundary_system_step(step):
            return idx, step
    return None


def _segment_has_tool_progress(seg: Sequence[IndexedStep]) -> bool:
    """Return True when a continuation segment executed at least one tool step or tool call."""
    for _, step in seg[1:]:
        step_type = step.get("type")
        if step_type not in _NON_TOOL_STEP_TYPES and (
            step.get("status") in {"CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_ERROR"}
            or _is_detached_background_task_step(step)
        ):
            return True
        if step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and _subdict(step, "plannerResponse").get(
            "toolCalls"
        ):
            return True
    return False


def _transient_continuation_budget_exhausted(segments: Sequence[Sequence[IndexedStep]]) -> bool:
    """Bound both consecutive zero-progress retries and total continuations per turn."""
    total_continuations = max(0, len(segments) - 1)
    if total_continuations >= ANTIGRAVITY_MAX_TOTAL_TRANSIENT_STEP_RETRIES:
        return True
    consecutive_no_progress = 0
    for seg in segments[1:]:
        if _segment_has_tool_progress(seg):
            consecutive_no_progress = 0
        else:
            consecutive_no_progress += 1
    return consecutive_no_progress >= ANTIGRAVITY_MAX_TRANSIENT_STEP_RETRIES


def _split_turn_segments(current_steps: Sequence[IndexedStep]) -> list[list[IndexedStep]] | None:
    """Split a turn across bounded transient-continuation USER_INPUT boundaries."""
    if not current_steps:
        return []
    segments: list[list[IndexedStep]] = [[]]
    for pos, (idx, step) in enumerate(current_steps):
        if pos > 0 and step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT":
            effective = _trailing_effective_step(segments[-1])
            if segments[-1] and _is_same_execution_steering_input(
                step, segment_open_step=segments[-1][0][1], trailing_effective=effective,
            ):
                segments[-1].append((idx, step))
                continue
            if (
                not _is_transient_continue_input(step)
                or _transient_continuation_budget_exhausted(segments)
                or effective is None
                or effective[1].get("type") != "CORTEX_STEP_TYPE_ERROR_MESSAGE"
            ):
                return None
            segments.append([(idx, step)])
        else:
            segments[-1].append((idx, step))
    return segments


def _step_allows_completed_turn(step: JsonMap, *, final: JsonMap) -> bool:
    """Only a settled intermediate step or detached background task may precede a final answer."""
    error = step.get("errorMessage") or {}
    settled = step.get("status") in _SETTLED_STEP_STATUSES or (
        step is not final and _is_detached_background_task_step(step)
    )
    return (
        settled
        and not ((step is final or step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT") and step.get("status") != "CORTEX_STEP_STATUS_DONE")
        and not (
            step.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"
            and (step is final or (_is_dict(error) and error.get("shouldShowUser") is True))
        )
    )


def _turn_steps_allow_completion(
    current_steps: Sequence[IndexedStep],
    *,
    final: JsonMap,
    require_execution_id: str | None = None,
) -> bool:
    """Verify settled steps across bounded transient continuations."""
    segments = _split_turn_segments(current_steps)
    if segments is None or not segments:
        return False
    for seg_idx, seg in enumerate(segments):
        is_final_seg = seg_idx == len(segments) - 1
        seg_exec: str | None = None
        if require_execution_id is not None:
            if seg_idx == 0:
                seg_exec = require_execution_id
            else:
                cont_user = seg[0][1]
                raw_exec = _subdict(cont_user, "metadata").get("executionId")
                if (
                    cont_user.get("status") != "CORTEX_STEP_STATUS_DONE"
                    or not isinstance(raw_exec, str)
                    or not raw_exec
                ):
                    return False
                seg_exec = raw_exec
        last_error_idx = max(
            (idx for idx, step in seg if step.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"),
            default=None,
        )
        next_seg_exec: str | None = None
        if not is_final_seg:
            raw_next = _subdict(segments[seg_idx + 1][0][1], "metadata").get("executionId")
            if isinstance(raw_next, str) and raw_next:
                next_seg_exec = raw_next
        for idx, step in seg:
            if (
                step is not final
                and last_error_idx is not None
                and idx < last_error_idx
                and step.get("status") == "CORTEX_STEP_STATUS_PENDING"
                and step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
            ):
                continue
            if (
                not is_final_seg
                and last_error_idx is not None
                and idx > last_error_idx
                and not _is_continuation_boundary_system_step(step)
            ):
                return False
            if is_final_seg:
                if not _step_allows_completed_turn(step, final=final):
                    return False
            elif not (
                step.get("status") in _SETTLED_STEP_STATUSES
                or (step is not seg[0][1] and _is_detached_background_task_step(step))
            ) or (
                (step is seg[0][1] or step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT")
                and step.get("status") != "CORTEX_STEP_STATUS_DONE"
            ):
                return False
            if seg_exec is not None:
                step_exec = _subdict(step, "metadata").get("executionId")
                allow_none = not is_final_seg and step.get("type") in {
                    "CORTEX_STEP_TYPE_ERROR_MESSAGE",
                    "CORTEX_STEP_TYPE_SYSTEM_MESSAGE",
                    "CORTEX_STEP_TYPE_CHECKPOINT",
                }
                allow_next_exec = (
                    not is_final_seg
                    and last_error_idx is not None
                    and idx > last_error_idx
                    and _is_continuation_boundary_system_step(step)
                    and next_seg_exec is not None
                    and step_exec == next_seg_exec
                )
                if (
                    step_exec != seg_exec
                    and not (allow_none and step_exec is None)
                    and not allow_next_exec
                ):
                    return False
    return True


def _native_user_input_text(step: JsonMap) -> str | None:
    """Read the one native text item; any redundant response must agree."""
    content = step.get("userInput")
    if not _is_dict(content):
        return None
    items = content.get("items")
    prompt = (
        items[0].get("text")
        if isinstance(items, list) and len(items) == 1 and _is_dict(items[0])
        else None
    )
    if (
        not isinstance(prompt, str)
        or items != [{"text": prompt}]
        or ("userResponse" in content and content["userResponse"] != prompt)
    ):
        return None
    return prompt


def _running_snapshot_steps(
    snapshot: JsonMap,
    *,
    cascade_id: str,
    start: int,
    total: int,
    sent_prompt: str,
) -> list[IndexedStep] | None:
    """Reuse a complete running snapshot only for the input this adapter sent."""
    trajectory = snapshot.get("trajectory")
    if (
        snapshot.get("status") != "CASCADE_RUN_STATUS_RUNNING"
        or not _is_dict(trajectory)
        or trajectory.get("cascadeId") != cascade_id
    ):
        return None
    raw = trajectory.get("steps")
    if not isinstance(raw, list) or len(raw) != total:
        return None
    try:
        indexed, covered = _observed_turn_steps(raw, start, total)
        if covered != total or not indexed:
            return None
        first = indexed[0][1]
        if (
            first.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
            or _native_user_input_text(first) != sent_prompt
            or _split_turn_segments(indexed) is None
        ):
            return None
        for _, step in indexed:
            kind = step.get("type")
            if not isinstance(kind, str) or not isinstance(step.get("status"), str):
                return None
            body = _RUNNING_STEP_BODIES.get(kind)
            if body and (not _is_dict(step.get(body)) or not step[body]):
                return None
    except (AttributeError, TypeError, ValueError):
        return None
    return indexed


def _check_positive_timeout(value: float | None, label: str = "hard") -> None:
    if value is not None and (
        type(value) not in (int, float) or not math.isfinite(value) or value <= 0
    ):
        raise ValueError(f"Antigravity {label} timeout must be finite and positive")


def _check_hard_timeout(value: float | None) -> None:
    _check_positive_timeout(value, "hard")


def _turn_progress_snapshot(
    current_steps: Sequence[tuple[int, JsonMap]],
) -> list[tuple[object, ...]]:
    """Project turn progress while bounding repeated error -> thinking-only retry loops."""
    progress: list[tuple[object, ...]] = []
    error_fence_active, settled_thinking_only_retries = False, 0
    for index, step in current_steps:
        step_type, step_status = str(step.get("type") or ""), str(step.get("status") or "")
        if step_type == "CORTEX_STEP_TYPE_ERROR_MESSAGE":
            if step_status != "CORTEX_STEP_STATUS_CLEARED":
                error_fence_active = True
            continue
        planner = step.get("plannerResponse")
        planner_dict = planner if _is_dict(planner) else {}
        response_text = planner_dict.get("modifiedResponse") or planner_dict.get("response")
        if step_type == "CORTEX_STEP_TYPE_USER_INPUT":
            error_fence_active, settled_thinking_only_retries = False, 0
        elif step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            if (isinstance(response_text, str) and response_text.strip()) or planner_dict.get("toolCalls"):
                error_fence_active, settled_thinking_only_retries = False, 0
            elif error_fence_active:
                if settled_thinking_only_retries >= 1:
                    continue
                if step_status not in {"CORTEX_STEP_STATUS_GENERATING", "CORTEX_STEP_STATUS_RUNNING"}:
                    settled_thinking_only_retries += 1
        elif step_type not in _NON_TOOL_STEP_TYPES:
            error_fence_active, settled_thinking_only_retries = False, 0
        elif error_fence_active and settled_thinking_only_retries >= 1:
            continue
        run_cmd = step.get("runCommand")
        cmd_dict = run_cmd if _is_dict(run_cmd) else {}
        progress.append((
            index, step.get("status"), response_text, planner_dict.get("thinking"),
            cmd_dict.get("combinedOutput"), cmd_dict.get("exitCode"),
        ))
    return progress


def _native_completion_facts(cascade_id: str, current: Sequence[IndexedStep]) -> JsonDict:
    """One private completion projection, without tool outputs or reasoning."""
    facts: list[JsonDict] = []
    for index, step in current:
        metadata = _subdict(step, "metadata")
        fact: JsonDict = {
            "type": step.get("type"), "status": step.get("status"),
            "metadata": {
                "createdAt": metadata.get("createdAt"), "executionId": metadata.get("executionId"),
                "sourceTrajectoryStepInfo": {"stepIndex": index},
            },
        }
        if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT":
            fact["userInput"] = step.get("userInput")
        if step.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE":
            fact["errorMessage"] = {"shouldShowUser": _subdict(step, "errorMessage").get("shouldShowUser")}
        if _is_detached_background_task_step(step):
            task_details = _subdict(step, "taskDetails")
            fact["taskDetails"] = {"id": task_details["id"], "movedToBackgroundAt": task_details["movedToBackgroundAt"]}
        if index == current[-1][0]:
            planner = _subdict(step, "plannerResponse")
            fact["plannerResponse"] = {
                key: planner[key] for key in ("response", "modifiedResponse", "stopReason", "toolCalls") if key in planner
            }
        facts.append(fact)
    return {"thread_id": cascade_id, "start_step_index": current[0][0], "total_steps": current[-1][0] + 1, "steps": facts}


def _parse_native_final_response(
    raw: str, *, work_dir: Path, team_plan_context: JsonMap | None = None,
    parse_response_fn: Callable[..., JsonDict] = parse_agent_response,
) -> JsonDict:
    """Parse only after the caller verifies this input's normal native final."""
    parsed = parse_response_fn(raw, protected_paths=[work_dir], team_plan_context=team_plan_context)
    if not parsed.get("message") and not any(
        parsed.get(key) for key in ("proposals", "context_handoff", "protected_action", "gate", "goal_draft", "unfinished_work")
    ):
        # Unlike a generic prefix, this is the verified final planner's prose.
        # Salvage text only: missing message never opts into compact metadata.
        openings, _, _ = _review_openings(raw)
        visible = raw[: openings[0]] if openings else ""
        if visible.strip():
            return parse_response_fn(visible, protected_paths=[work_dir], team_plan_context=team_plan_context)
    return parsed


def _idle_total(snapshot: JsonMap, cascade_id: str) -> int | None:
    total = snapshot.get("numTotalSteps")
    if (
        snapshot.get("status") == "CASCADE_RUN_STATUS_IDLE"
        and _is_strict_int(total)
        and _subdict(snapshot, "trajectory").get("cascadeId") == cascade_id
    ):
        return total
    return None


def _open_idle_cascade(
    cascade_id: str, *, timeout: float,
    discover_fn: DiscoverFn = discover_antigravity_language_server, rpc_post_fn: RpcPostFn = _rpc_post,
) -> tuple[str, str, CascadeReader, AntigravityRpcResponseDict, int] | None:
    found = discover_fn()
    if found is None:
        return None
    url, token = str(found["url"]), str(found["csrf_token"])

    def read(method: str, **payload: object) -> AntigravityRpcResponseDict:
        return rpc_post_fn(url, token, method, {"cascadeId": cascade_id, **payload}, timeout=timeout)

    before = read("GetCascadeTrajectory")
    total = _idle_total(before, cascade_id)
    return (url, token, read, before, total) if total is not None else None


def _read_cascade_steps(
    read: CascadeReader,
    *,
    start: int,
    total: int,
) -> tuple[list[IndexedStep], int] | None:
    return _read_trajectory_steps(
        lambda offset, end: read(
            "GetCascadeTrajectorySteps",
            stepOffset=offset,
            startIndex=offset,
            endIndex=end,
        ).get("steps"),
        start=start,
        total=total,
    )


def _verify_anchored_user_step(
    user: JsonMap,
    *,
    cascade_id: str,
    start: int,
    message: str,
    request_ref: str,
    started_at: str,
    completed_at: str,
    input_anchor: JsonMap | None = None,
    end_created_at: object = None,
    manager_input_matches_fn: ManagerInputMatcher = manager_input_matches,
) -> tuple[str, str, str] | None:
    if user.get("type") != "CORTEX_STEP_TYPE_USER_INPUT":
        return None
    meta = _opt_dict(user["metadata"])
    execution, created_at, prompt = meta.get("executionId"), meta["createdAt"], _native_user_input_text(user)
    if (
        not isinstance(execution, str)
        or not execution
        or not isinstance(created_at, str)
        or prompt is None
        or not manager_input_matches_fn(prompt, message=message, request_ref=request_ref)
    ):
        return None
    created = datetime.fromisoformat(created_at)
    started, completed = datetime.fromisoformat(started_at), datetime.fromisoformat(completed_at)
    if end_created_at is not None:
        if (
            not isinstance(end_created_at, str)
            or not started <= created <= datetime.fromisoformat(end_created_at) <= completed
        ):
            return None
    elif not started <= created <= completed:
        return None
    digest = hashlib.sha256(prompt.encode()).hexdigest()
    if input_anchor is not None and (
        input_anchor.get("thread_id") != cascade_id
        or input_anchor.get("start_step_index") != start
        or input_anchor.get("input_sha256") != digest
    ):
        return None
    return execution, created_at, digest


def _stream_planner_step(
    *,
    step_idx: int,
    step_status: str,
    text: str,
    event_sink: EventSink | None,
    stream_filter: VisibleResponseStreamFilter,
    emitted_text_by_step: dict[int, str],
) -> bool:
    prev_text = emitted_text_by_step.get(step_idx, "")
    delta_chunk = text[len(prev_text) :] if text.startswith(prev_text) else text
    emitted = False
    if delta_chunk and event_sink is not None:
        if not prev_text:
            combined_marker = stream_filter.marker_pending + delta_chunk.lstrip()
            continues_control_tag = bool(
                combined_marker
                and (
                    combined_marker.startswith(CHAT_REVIEW_OPEN_TAG)
                    or CHAT_REVIEW_OPEN_TAG.startswith(combined_marker)
                )
            )
            if (
                continues_control_tag
                and not combined_marker.startswith(CHAT_REVIEW_OPEN_TAG)
                and step_status != "CORTEX_STEP_STATUS_DONE"
            ):
                return False
            prior_texts = [
                val for idx, val in sorted(emitted_text_by_step.items()) if idx != step_idx and val
            ]
            if prior_texts and not delta_chunk.startswith("\n") and not continues_control_tag:
                last_prior = prior_texts[-1]
                delta_chunk = (
                    "\n\n"
                    if not last_prior.endswith("\n")
                    else "\n"
                    if not last_prior.endswith("\n\n")
                    else ""
                ) + delta_chunk
        visible_delta = stream_filter.feed(delta_chunk)
        if visible_delta:
            emitted = True
            event_sink("answer.delta", {"text": visible_delta})
    emitted_text_by_step[step_idx] = text
    return emitted


def _validate_review_envelope(latest_response_text: str) -> None:
    allowed = {
        "schema_version",
        "message",
        "context_handoff",
        "proposals",
        "gate",
        "goal_draft",
        "protected_action",
        "unfinished_work",
    }
    try:
        start = latest_response_text.rfind(CHAT_REVIEW_OPEN_TAG)
        end = latest_response_text.rfind(CHAT_REVIEW_CLOSE_TAG)
        if start < 0 or end <= start:
            raise ValueError("missing format review envelope")
        payload: object = json.loads(latest_response_text[start + len(CHAT_REVIEW_OPEN_TAG) : end])
        if (
            not _is_dict(payload)
            or set(payload) - allowed
            or payload.get("proposals") not in (None, [])
            or any(
                payload.get(key) is not None
                for key in ("gate", "goal_draft", "protected_action", "unfinished_work")
            )
        ):
            raise ValueError("format review contains other or unresolved actions")
    except (TypeError, ValueError) as exc:
        raise CodexChatAgentError(
            "The format review is incomplete or contains other actions; no actions were admitted.",
            gate=None,
            error_code="host_gate",
        ) from exc


def _matches_steering_prefix(segments: Sequence[Sequence[IndexedStep]], sent: Sequence[str]) -> bool:
    """Each observed extra input must match the next accepted send, including repeats."""
    expected = iter(sent)
    return all(
        _native_user_input_text(step) == next(expected, False)
        for segment in segments for _, step in segment[1:]
        if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
    )


def _process_turn_steps(
    current_steps: list[IndexedStep],
    *,
    runtime_profile: str,
    read_only_review: bool,
    event_sink: EventSink | None,
    activity: AntigravityActivity,
    stream_filter: VisibleResponseStreamFilter,
    emitted_text_by_step: dict[int, str],
    observed_native_errors: set[int],
    on_retire_active_turn: Callable[[], None],
    steered_inputs: Sequence[str] = (),
    steered_reset_steps: set[int] | None = None,
) -> tuple[str, bool]:
    """Validate observed steps and emit bounded activity/delta events."""
    # Read-only review checks its entire suffix and verifies one input at completion.
    segments = [] if read_only_review else _split_turn_segments(current_steps)
    if segments is None or (
        runtime_profile == "restricted"
        and not _matches_steering_prefix(segments, steered_inputs)
    ):
        on_retire_active_turn()
        raise CodexChatAgentError(
            "The native Antigravity input changed; no result was adopted or invocation cancelled.",
            gate=None, error_code="upstream_transport_failure",
        )
    active_segment_start = segments[-1][0][0] if segments and segments[-1] else 0
    opening_step_idx = current_steps[0][0] if current_steps else 0
    latest_response_text = ""
    emitted_visible_delta = False
    for step_idx, step in current_steps:
        step_type, step_status = str(step.get("type") or ""), str(step.get("status") or "")
        if (
            step_idx > opening_step_idx
            and step_type == "CORTEX_STEP_TYPE_USER_INPUT"
            and not _is_transient_continue_input(step)
            and steered_reset_steps is not None
            and step_idx not in steered_reset_steps
        ):
            steered_reset_steps.add(step_idx)
            stream_filter.envelope_started = False
            stream_filter.marker_pending = ""
            stream_filter._code_ticks = 0
        if read_only_review and step_type not in {
            "CORTEX_STEP_TYPE_USER_INPUT",
            "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
            "CORTEX_STEP_TYPE_CHECKPOINT",
        }:
            raise CodexChatAgentError(
                "The format review produced a native tool step; no actions were admitted.",
                gate=None,
                error_code="unsupported_configuration",
            )
        if step_status == "CORTEX_STEP_STATUS_WAITING":
            raise CodexChatAgentError(
                "Antigravity requested native permission; this invocation was cancelled. "
                "Review its permissions, then retry.",
                gate={
                    "kind": "host_tool_gate",
                    "summary": "Antigravity requires native permission.",
                    "next_action": "Review permissions in Antigravity, then resend this request in LoopX.",
                },
                error_code="host_tool_gate",
            )
        pr = step.get("plannerResponse") or {}
        if (
            step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
            and _is_dict(pr)
            and pr.get("toolCalls")
            and (runtime_profile == "restricted" or read_only_review)
        ):
            raise CodexChatAgentError(
                "Antigravity did not honor text-only Chat.",
                gate=None,
                error_code="unsupported_configuration",
            )
        if event_sink is not None:
            raw_phases: object = activity.observe(step_idx, step)
            if isinstance(raw_phases, list):
                for phase in raw_phases:
                    if _is_dict(phase):
                        event_sink("agent.phase", phase)
        if step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            if not _is_dict(pr) or step_idx < active_segment_start:
                continue
            text = str(pr.get("modifiedResponse") or pr.get("response") or "")
            if text:
                latest_response_text = text
                if _stream_planner_step(
                    step_idx=step_idx,
                    step_status=step_status,
                    text=text,
                    event_sink=event_sink,
                    stream_filter=stream_filter,
                    emitted_text_by_step=emitted_text_by_step,
                ):
                    emitted_visible_delta = True
        elif step_type == "CORTEX_STEP_TYPE_ERROR_MESSAGE":
            if (
                step_status != "CORTEX_STEP_STATUS_CLEARED"
                and step_idx not in observed_native_errors
            ):
                observed_native_errors.add(step_idx)
                if event_sink is not None:
                    event_sink(
                        "agent.phase",
                        {"method": "native/error", "label": "原生助手记录了调用错误"},
                    )
    return latest_response_text, emitted_visible_delta


def _verify_idle_terminal(
    current_steps: list[IndexedStep], *, full_prompt: str, read_only_review: bool,
    idle_expired: bool, timeout_fn: Callable[[str], None],
    on_retire_active_turn: Callable[[], None], cancel_grace_active: bool = False,
) -> bool:
    """Evaluate terminal idle status, tolerating cleared retries until answer settles."""
    final = current_steps[-1][1] if current_steps else {}
    effective = _trailing_effective_step(current_steps)
    error_step = (
        effective[1]
        if effective is not None and effective[1].get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"
        else {}
    )
    final_is_error = bool(error_step)
    error_message = _subdict(error_step, "errorMessage") if final_is_error else {}
    cleared_retry = (
        final_is_error
        and error_step.get("status") == "CORTEX_STEP_STATUS_CLEARED"
        and error_message.get("shouldShowUser") is not True
    )
    if final_is_error and not cleared_retry:
        detail: object = error_message.get("error") or {}
        summary = (
            detail.get("userErrorMessage") or detail.get("shortError")
            if _is_dict(detail)
            else str(detail)
        )
        error = CodexChatAgentError(
            str(summary or "Antigravity cascade step error"),
            gate=None,
            error_code="antigravity_step_error",
        )
        error.native_error_info = detail if _is_dict(detail) else str(detail)
        if (
            error_step.get("status") == "CORTEX_STEP_STATUS_DONE"
            and all(
                step.get("status") in _SETTLED_STEP_STATUSES
                or (step is not final and _is_detached_background_task_step(step))
                for _, step in current_steps
            )
        ):
            on_retire_active_turn()
        raise error
    if (
        final.get("status") == "CORTEX_STEP_STATUS_CANCELED"
        and all(
            step.get("status") in {"CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_CANCELED"}
            for _, step in current_steps
        )
    ):
        if cancel_grace_active and not idle_expired:
            return False
        on_retire_active_turn()
        raise CodexChatAgentError(
            "Antigravity ended with a cancelled step; execution may have occurred.",
            gate=None, error_code="upstream_transport_failure",
        )
    planner = _subdict(final, "plannerResponse")
    if cleared_retry or (
        planner.get("stopReason") in {None, "STOP_REASON_STOP_PATTERN"}
        and (
            final.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
            or planner.get("toolCalls")
            or (planner.get("stopReason") is None and not read_only_review)
            or any(
                step.get("status")
                in {"CORTEX_STEP_STATUS_GENERATING", "CORTEX_STEP_STATUS_RUNNING"}
                and not (step is not final and _is_detached_background_task_step(step))
                for _, step in current_steps
            )
        )
    ):
        if idle_expired:
            timeout_fn("idle")
        return False
    if read_only_review:
        inputs = [step for _, step in current_steps if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"]
        execution = _subdict(inputs[0], "metadata").get("executionId") if len(inputs) == 1 else None
        if (
            not execution or _native_user_input_text(inputs[0]) != full_prompt
            or planner.get("stopReason") != "STOP_REASON_STOP_PATTERN"
            or any(
                step.get("status") != "CORTEX_STEP_STATUS_DONE"
                or _subdict(step, "metadata").get("executionId") != execution
                for _, step in current_steps
            )
        ):
            raise CodexChatAgentError(
                "The format review lacks exact normal text-only completion; no actions were admitted.",
                gate=None, error_code="upstream_transport_failure",
            )
    if (
        final.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
        or final.get("status") != "CORTEX_STEP_STATUS_DONE"
        or planner.get("toolCalls")
        or not _turn_steps_allow_completion(current_steps, final=final)
        or not str(planner.get("modifiedResponse") or planner.get("response") or "").strip()
        or planner.get("stopReason") != "STOP_REASON_STOP_PATTERN"
    ):
        raise CodexChatAgentError(
            "Antigravity ended without a verified final response; execution may have occurred.",
            gate=None,
            error_code="upstream_transport_failure",
        )
    return True


def build_cascade_config(model_placeholder: str, *, restricted: bool) -> JsonDict:
    """Construct the Antigravity plannerConfig payload for one turn."""
    return {
        "plannerConfig": {
            "planModel": model_placeholder,
            "requestedModel": {"model": model_placeholder},
            "conversational": {
                "plannerMode": (
                    "CONVERSATIONAL_PLANNER_MODE_READ_ONLY"
                    if restricted
                    else "CONVERSATIONAL_PLANNER_MODE_DEFAULT"
                ),
                "agenticMode": not restricted,
            },
            **(
                {
                    "toolConfig": {"forceDisableToolCalling": True},
                    "customizationDiscoveryConfig": {"hooks": {"inheritUser": False}},
                }
                if restricted
                else {}
            ),
        }
    }
