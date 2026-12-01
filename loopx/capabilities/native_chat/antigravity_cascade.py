"""Antigravity trajectory reading, turn progress, and idle observation helpers."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Callable, Mapping, NamedTuple, Protocol, Sequence

from ...chat import (
    CHAT_REVIEW_CLOSE_TAG,
    CHAT_REVIEW_OPEN_TAG,
    VisibleResponseStreamFilter,
    _review_openings,
    parse_agent_response,
)
from ...chat_agent import CodexChatAgentError
from .antigravity_activity import AntigravityActivity
from .antigravity_contracts import (
    INTERRUPTED_PLANNER_STATUSES,
    AntigravityRpcResponseDict,
    IndexedStep,
    JsonDict,
    JsonMap,
    JsonSeq,
    planner_tool_declarations_allowed,
)
from .antigravity_discovery import (
    DiscoverFn,
    EventSink,
    RpcPostFn,
    _is_dict,
    _is_strict_int,
    _opt_dict,
    _rpc_post,
    _subdict,
    _trajectory_has_required_identity,
    _trajectory_identity_matches,
    discover_antigravity_language_server,
)
from .manager_input import manager_input_matches

ANTIGRAVITY_IDLE_TIMEOUT_SEC = 300.0
ANTIGRAVITY_LARGE_CASCADE_POLL_THRESHOLD = 200
ANTIGRAVITY_MAX_CASCADE_STEPS = 500
ANTIGRAVITY_ROLLOVER_MAX_MESSAGES = 24
ANTIGRAVITY_ROLLOVER_MAX_ITEM_CHARS = 4_000
ANTIGRAVITY_ROLLOVER_MAX_TOTAL_CHARS = 48_000

_SETTLED_STEP_STATUSES = {
    "CORTEX_STEP_STATUS_DONE",
    "CORTEX_STEP_STATUS_ERROR",
    "CORTEX_STEP_STATUS_CANCELED",
    "CORTEX_STEP_STATUS_CLEARED",
}

_NATIVE_PROGRESS_STEP_TYPES = {
    "CORTEX_STEP_TYPE_PLANNER_RESPONSE",
    "CORTEX_STEP_TYPE_RUN_COMMAND",
    "CORTEX_STEP_TYPE_VIEW_FILE",
    "CORTEX_STEP_TYPE_CODE_ACTION",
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


def _rollover_history(messages: Sequence[JsonMap]) -> list[dict[str, str]]:
    """Keep bounded recent visible messages when rolling over an overfull cascade."""
    kept: list[dict[str, str]] = []
    used = 0
    for item in reversed(list(messages)[-ANTIGRAVITY_ROLLOVER_MAX_MESSAGES:]):
        content = str(item.get("content") or "")
        if len(content) > ANTIGRAVITY_ROLLOVER_MAX_ITEM_CHARS:
            content = content[: ANTIGRAVITY_ROLLOVER_MAX_ITEM_CHARS - 3].rstrip() + "..."
        if kept and used + len(content) > ANTIGRAVITY_ROLLOVER_MAX_TOTAL_CHARS:
            break
        if len(content) > ANTIGRAVITY_ROLLOVER_MAX_TOTAL_CHARS:
            content = content[: ANTIGRAVITY_ROLLOVER_MAX_TOTAL_CHARS - 3].rstrip() + "..."
        kept.append({"role": str(item.get("role") or "user"), "content": content})
        used += len(content)
    kept.reverse()
    return kept


def _start_cascade(
    ls_url: str,
    csrf_token: str,
    work_dir: Path,
    *,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> str:
    started = rpc_post_fn(
        ls_url,
        csrf_token,
        "StartCascade",
        {
            "source": "CORTEX_TRAJECTORY_SOURCE_CASCADE_CLIENT",
            "workspaceUris": [work_dir.resolve().as_uri()],
        },
        timeout=10.0,
    )
    cascade_id = str(started.get("cascadeId") or "").strip()
    if not cascade_id:
        raise CodexChatAgentError(
            f"StartCascade did not return a cascadeId: {started}",
            gate=None,
            error_code="antigravity_start_failed",
        )
    return cascade_id


def _antigravity_has_running_step(steps: Sequence[object]) -> bool:
    return any(
        isinstance(step, Mapping) and step.get("status") == "CORTEX_STEP_STATUS_RUNNING" for step in steps
    )


def _antigravity_has_final_response(steps: Sequence[object]) -> bool:
    for step in steps:
        if not isinstance(step, Mapping) or step.get("type") != "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            continue
        planner = step.get("plannerResponse")
        if not isinstance(planner, Mapping) or planner.get("toolCalls"):
            continue
        status = step.get("status")
        if (
            status in ("CORTEX_STEP_STATUS_CANCELED", "CORTEX_STEP_STATUS_ERROR")
            or (status == "CORTEX_STEP_STATUS_DONE"
                and planner.get("stopReason") == "STOP_REASON_CLIENT_STREAM_ERROR")
        ):
            continue
        for answer in (planner.get("response"), planner.get("modifiedResponse")):
            if isinstance(answer, str) and answer.strip():
                return True
    return False


def _step_allows_completed_turn(step: JsonMap, *, final: JsonMap) -> bool:
    """Only a settled intermediate step may precede a final planner answer."""
    error = step.get("errorMessage") or {}
    return (
        step.get("status") in _SETTLED_STEP_STATUSES
        and not (step is final and step.get("status") != "CORTEX_STEP_STATUS_DONE")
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
    """Verify settled steps, tolerating pre-error aborted PENDING placeholders."""
    last_error_idx = max(
        (idx for idx, step in current_steps if step.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"),
        default=None,
    )
    for idx, step in current_steps:
        if (
            step is not final
            and last_error_idx is not None
            and idx < last_error_idx
            and step.get("status") == "CORTEX_STEP_STATUS_PENDING"
            and step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT"
        ):
            continue
        if not _step_allows_completed_turn(step, final=final):
            return False
        if (
            require_execution_id is not None
            and _subdict(step, "metadata").get("executionId") != require_execution_id
        ):
            return False
    return True


def _index_step_batch(
    steps: JsonSeq,
    requested_start: int,
    total: int,
) -> tuple[int, list[IndexedStep], int]:
    """Decode absolute step indices for one LS trajectory step page."""
    if requested_start < 0 or total < requested_start:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    bases: set[int] = set()
    validated: list[JsonDict] = []
    for offset, step in enumerate(steps):
        if not _is_dict(step):
            raise ValueError("Antigravity returned an invalid trajectory step")
        metadata = step.get("metadata")
        if metadata is not None and not _is_dict(metadata):
            raise ValueError("Antigravity returned invalid trajectory step metadata")
        source = metadata.get("sourceTrajectoryStepInfo") if metadata else None
        if source is not None and not _is_dict(source):
            raise ValueError("Antigravity returned invalid trajectory step source metadata")
        index = source.get("stepIndex") if source else None
        if index is not None:
            if not _is_strict_int(index) or index < 0:
                raise ValueError("Antigravity returned an invalid trajectory index")
            bases.add(index - offset)
        validated.append(step)
    if not validated and requested_start < total:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    if len(bases) == 1:
        base = bases.pop()
    elif not bases and len(validated) == total - requested_start:
        base = requested_start  # Older servers honor the requested range without metadata.
    elif not bases and len(validated) == total:
        base = 0
    else:
        raise ValueError("Antigravity trajectory coverage is unknown")
    if base < 0:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    indexed = [(base + offset, step) for offset, step in enumerate(validated)]
    return base, indexed, base + len(validated)


def _observed_turn_steps(
    steps: JsonSeq,
    start: int,
    total: int,
) -> tuple[list[IndexedStep], int]:
    """Read absolute native indices; some LS versions ignore range arguments."""
    _, indexed, covered = _index_step_batch(steps, start, total)
    current = [(index, step) for index, step in indexed if start <= index < total]
    if [index for index, _ in current] != list(range(start, total)):
        raise ValueError("Antigravity trajectory coverage is incomplete")
    return current, covered


def _require_step_page_identity(response: JsonMap, cascade_id: str) -> None:
    if not _trajectory_identity_matches(response, cascade_id):
        raise CodexChatAgentError(
            "Antigravity returned a step page with an incompatible conversation identity.",
            gate=None, error_code="antigravity_transport_error",
        )


def _read_trajectory_steps(
    fetch_page: Callable[[int, int], object],
    *,
    start: int,
    total: int,
) -> tuple[list[IndexedStep], int] | None:
    """Fetch complete trajectory coverage across stepOffset-bounded LS pages."""
    if start < 0 or total < start:
        raise ValueError("Antigravity trajectory coverage is incomplete")
    if start == total:
        raw = fetch_page(start, total)
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise ValueError("Antigravity returned no trajectory coverage")
        return _observed_turn_steps(raw, start, total)
    cursor = start
    collected: list[IndexedStep] = []
    max_covered = total
    while cursor < total:
        raw = fetch_page(cursor, total)
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise ValueError("Antigravity returned no trajectory coverage")
        base, indexed, batch_end = _index_step_batch(raw, cursor, total)
        if base > cursor or batch_end <= cursor:
            raise ValueError("Antigravity trajectory coverage is incomplete")
        collected.extend((index, step) for index, step in indexed if cursor <= index < total)
        max_covered = max(max_covered, batch_end)
        cursor = min(batch_end, total)
    if [index for index, _ in collected] != list(range(start, total)):
        raise ValueError("Antigravity trajectory coverage is incomplete")
    return collected, max_covered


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
    try:
        invalid = value is not None and (
            type(value) not in (int, float) or value <= 0 or not math.isfinite(value)
        )
    except OverflowError:
        invalid = True
    if invalid:
        raise ValueError(f"Antigravity {label} timeout must be finite and positive")


def _check_hard_timeout(value: float | None) -> None:
    _check_positive_timeout(value, "hard")


def _planned_tool_call_steps(
    current_steps: Sequence[tuple[int, JsonMap]],
    native_step_progress: Mapping[tuple[int, str], _NativeStepProgress],
) -> dict[str, int]:
    call_steps: dict[str, int] = {}
    for index, step in current_steps:
        step_type = step.get("type")
        if step_type != "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            continue
        observed = native_step_progress.get((index, step_type))
        if not planner_tool_declarations_allowed(step.get("status"), observed.terminal_status if observed else None):
            continue
        planner = step.get("plannerResponse")
        calls = planner.get("toolCalls") if _is_dict(planner) else None
        if not isinstance(calls, list):
            continue
        for call in calls:
            if not _is_dict(call):
                continue
            call_id, name = call.get("id"), call.get("name")
            if (
                isinstance(call_id, str) and call_id and call_id == call_id.strip()
                and isinstance(name, str) and name.strip()
            ):
                call_steps.setdefault(call_id, index)
    return call_steps


class _NativeStepProgress(NamedTuple):
    output: str | None = None
    exit_code: int | None = None
    terminal_status: str | None = None
    output_final: bool = False
    exit_code_final: bool = False


def _observed_native_step_progress(
    current_steps: Sequence[tuple[int, JsonMap]],
    previous: Mapping[tuple[int, str], _NativeStepProgress],
) -> dict[tuple[int, str], _NativeStepProgress]:
    observations: dict[tuple[int, str], _NativeStepProgress] = {}
    for index, step in current_steps:
        step_type = str(step.get("type") or "")
        status = step.get("status")
        canceled = status == "CORTEX_STEP_STATUS_CANCELED"
        if step_type not in _NATIVE_PROGRESS_STEP_TYPES or (
            canceled and step_type not in {"CORTEX_STEP_TYPE_RUN_COMMAND", "CORTEX_STEP_TYPE_PLANNER_RESPONSE"}
        ):
            continue
        settled = (
            canceled or status in ("CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_ERROR")
            or (step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and status == "CORTEX_STEP_STATUS_CLEARED")
        )
        key = (index, step_type)
        prior = previous.get(key, _NativeStepProgress())
        if prior.terminal_status is not None and not settled:
            continue
        output, exit_code = prior.output, prior.exit_code
        output_final, exit_code_final = prior.output_final, prior.exit_code_final
        # An incomplete terminal reply can still supply each field once.
        command = (
            step.get("runCommand")
            if step_type == "CORTEX_STEP_TYPE_RUN_COMMAND"
            and "CORTEX_STEP_STATUS_CANCELED" not in (status, prior.terminal_status)
            else None
        )
        if _is_dict(command):
            reported_output, reported_exit_code = command.get("combinedOutput"), command.get("exitCode")
            if not output_final and isinstance(reported_output, str) and reported_output:
                output, output_final = reported_output, settled
            if not exit_code_final and _is_strict_int(reported_exit_code):
                exit_code, exit_code_final = reported_exit_code, settled
        terminal_status = prior.terminal_status or (str(status) if settled else None)
        if (step_type, status, prior.terminal_status) == (
            "CORTEX_STEP_TYPE_PLANNER_RESPONSE", "CORTEX_STEP_STATUS_CLEARED", "CORTEX_STEP_STATUS_DONE",
        ):
            # Clearing a completed plan retires its tool declarations across later replays.
            terminal_status = "CORTEX_STEP_STATUS_CLEARED"
        if terminal_status is not None or output is not None or exit_code is not None:
            observations[key] = _NativeStepProgress(output, exit_code, terminal_status, output_final, exit_code_final)
    return observations


def _turn_progress_snapshot(
    current_steps: Sequence[tuple[int, JsonMap]],
    *,
    answer_text_by_step: Mapping[int, str],
    thinking_digests: Mapping[int, str],
    tool_plan_steps: set[int] | None = None,
    native_step_progress: Mapping[tuple[int, str], _NativeStepProgress] | None = None,
) -> list[tuple[object, ...]]:
    """Project turn progress while bounding repeated error -> thinking-only retry loops."""
    if native_step_progress is None:
        native_step_progress = _observed_native_step_progress(current_steps, {})
    if tool_plan_steps is None:
        tool_plan_steps = set(_planned_tool_call_steps(current_steps, native_step_progress).values())
    progress: list[tuple[object, ...]] = []
    error_fence_active, settled_thinking_only_retries = False, 0
    for index, step in current_steps:
        step_type = str(step.get("type") or "")
        key = (index, step_type)
        observed = native_step_progress.get(key)
        terminal_status = observed.terminal_status if observed else None
        status = terminal_status or step.get("status")
        step_status = str(status or "")
        if step_type == "CORTEX_STEP_TYPE_ERROR_MESSAGE":
            if step_status != "CORTEX_STEP_STATUS_CLEARED":
                error_fence_active = True
            continue
        response_text = None
        if step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            if step_status != "CORTEX_STEP_STATUS_CANCELED":
                response_text = answer_text_by_step.get(index)
            # Keep previously admitted IDs for deduplication without reopening retries on a failed plan.
            has_tool_plan = step_status not in INTERRUPTED_PLANNER_STATUSES and index in tool_plan_steps
            if (response_text and response_text.strip()) or has_tool_plan:
                error_fence_active, settled_thinking_only_retries = False, 0
            elif error_fence_active:
                if settled_thinking_only_retries >= 1:
                    continue
                if step_status not in {"CORTEX_STEP_STATUS_GENERATING", "CORTEX_STEP_STATUS_RUNNING"}:
                    settled_thinking_only_retries += 1
        elif step_type not in _NON_TOOL_STEP_TYPES:
            error_fence_active, settled_thinking_only_retries = False, 0
        elif (
            error_fence_active
            and settled_thinking_only_retries >= 1
            and step_type != "CORTEX_STEP_TYPE_USER_INPUT"
        ):
            continue
        progress.append((
            key if step_type in _NATIVE_PROGRESS_STEP_TYPES else index,
            status,
            response_text,
            thinking_digests.get(index) if step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" else None,
            observed.output if observed else None,
            observed.exit_code if observed else None,
        ))
    return progress


def _discard_canceled_command_replays(
    current_steps: list[IndexedStep],
    native_step_progress: Mapping[tuple[int, str], _NativeStepProgress],
) -> list[IndexedStep]:
    verified_steps: list[IndexedStep] = []
    for index, step in current_steps:
        if step.get("type") == "CORTEX_STEP_TYPE_RUN_COMMAND" and step.get("status") == "CORTEX_STEP_STATUS_RUNNING":
            observed = native_step_progress.get((index, "CORTEX_STEP_TYPE_RUN_COMMAND"))
            if observed is not None and observed.terminal_status == "CORTEX_STEP_STATUS_CANCELED":
                step = {
                    "type": "CORTEX_STEP_TYPE_RUN_COMMAND",
                    "status": observed.terminal_status,
                    "metadata": step.get("metadata"),
                }
        verified_steps.append((index, step))
    return verified_steps


def _native_completion_facts(cascade_id: str, current: Sequence[IndexedStep]) -> JsonDict:
    """One private completion projection, without tool outputs or reasoning."""
    facts: list[JsonDict] = []
    for index, step in current:
        metadata = _subdict(step, "metadata")
        fact: JsonDict = {
            "type": step.get("type"),
            "status": step.get("status"),
            "metadata": {
                "createdAt": metadata.get("createdAt"),
                "executionId": metadata.get("executionId"),
                "sourceTrajectoryStepInfo": {"stepIndex": index},
            },
        }
        if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT":
            fact["userInput"] = step.get("userInput")
        if step.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE":
            fact["errorMessage"] = {
                "shouldShowUser": _subdict(step, "errorMessage").get("shouldShowUser"),
            }
        if index == current[-1][0]:
            planner = _subdict(step, "plannerResponse")
            fact["plannerResponse"] = {
                key: planner[key]
                for key in ("response", "modifiedResponse", "stopReason", "toolCalls")
                if key in planner
            }
        facts.append(fact)
    return {
        "thread_id": cascade_id,
        "start_step_index": current[0][0],
        "total_steps": current[-1][0] + 1,
        "steps": facts,
    }


def _parse_native_final_response(
    raw: str,
    *,
    work_dir: Path,
    team_plan_context: JsonMap | None = None,
    parse_response_fn: Callable[..., JsonDict] = parse_agent_response,
) -> JsonDict:
    """Parse only after the caller verifies this input's normal native final."""
    parsed = parse_response_fn(raw, protected_paths=[work_dir], team_plan_context=team_plan_context)
    if not parsed.get("message") and not any(
        parsed.get(key)
        for key in (
            "proposals",
            "context_handoff",
            "protected_action",
            "gate",
            "goal_draft",
            "unfinished_work",
        )
    ):
        # Unlike a generic prefix, this is the verified final planner's prose.
        # Salvage text only: missing message never opts into compact metadata.
        openings, _, _ = _review_openings(raw)
        visible = raw[: openings[0]] if openings else ""
        if visible.strip():
            return parse_response_fn(
                visible,
                protected_paths=[work_dir],
                team_plan_context=team_plan_context,
            )
    return parsed


def _idle_total(snapshot: JsonMap, cascade_id: str) -> int | None:
    total = snapshot.get("numTotalSteps")
    if (
        snapshot.get("status") == "CASCADE_RUN_STATUS_IDLE"
        and _is_strict_int(total)
        and _trajectory_has_required_identity(snapshot, cascade_id)
    ):
        return total
    return None


def _open_idle_cascade(
    cascade_id: str,
    *,
    timeout: float,
    discover_fn: DiscoverFn = discover_antigravity_language_server,
    rpc_post_fn: RpcPostFn = _rpc_post,
) -> tuple[str, str, CascadeReader, AntigravityRpcResponseDict, int] | None:
    found = discover_fn()
    if found is None:
        return None
    url, token = str(found["url"]), str(found["csrf_token"])

    def read(method: str, **payload: object) -> AntigravityRpcResponseDict:
        response = rpc_post_fn(
            url,
            token,
            method,
            {"cascadeId": cascade_id, **payload},
            timeout=timeout,
        )
        if method == "GetCascadeTrajectorySteps":
            _require_step_page_identity(response, cascade_id)
        return response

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


def _planner_visible_text(planner: object) -> str:
    if planner is None:
        return ""
    if _is_dict(planner):
        original = planner.get("response")
        modified = planner.get("modifiedResponse")
        if (
            (original is None or isinstance(original, str))
            and (modified is None or isinstance(modified, str))
        ):
            return modified or original or ""
    raise CodexChatAgentError(
        "Antigravity returned malformed planner answer data.",
        gate=None,
        error_code="antigravity_transport_error",
    )


class _AntigravityAnswerStream:
    def __init__(self) -> None:
        self.filter = VisibleResponseStreamFilter()
        self.text_by_step: dict[int, str] = {}
        self.paused = False


def _stream_planner_step(
    *,
    step_idx: int,
    step_status: str,
    text: str,
    event_sink: EventSink | None,
    answer_stream: _AntigravityAnswerStream,
) -> bool:
    if answer_stream.paused:
        return False
    prev_text = answer_stream.text_by_step.get(step_idx, "")
    if not text.startswith(prev_text):
        # The terminal response replaces the append-only preview.
        answer_stream.paused = True
        return False
    delta_chunk = text[len(prev_text) :]
    emitted = False
    if delta_chunk:
        if not prev_text:
            combined_marker = answer_stream.filter.marker_pending + delta_chunk.lstrip()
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
                val for idx, val in sorted(answer_stream.text_by_step.items()) if idx != step_idx and val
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
        visible_delta = answer_stream.filter.feed(delta_chunk)
        if visible_delta and event_sink is not None:
            emitted = True
            event_sink("answer.delta", {"text": visible_delta})
    answer_stream.text_by_step[step_idx] = text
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


def _process_turn_steps(
    current_steps: list[IndexedStep],
    *,
    runtime_profile: str,
    read_only_review: bool,
    event_sink: EventSink | None,
    activity: AntigravityActivity,
    native_step_progress: Mapping[tuple[int, str], _NativeStepProgress],
    answer_stream: _AntigravityAnswerStream,
    observed_native_errors: set[int],
    on_retire_active_turn: Callable[[], None],
) -> bool:
    """Validate observed steps and emit bounded activity/delta events."""
    if sum(step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT" for _, step in current_steps) > 1:
        on_retire_active_turn()
        raise CodexChatAgentError(
            "The native Antigravity input changed; no result was adopted or invocation cancelled.",
            gate=None,
            error_code="upstream_transport_failure",
        )
    emitted_visible_delta = False
    if event_sink is not None and not read_only_review:
        activity.observe_code_action_ids(current_steps)
    for step_idx, step in current_steps:
        step_type, step_status = str(step.get("type") or ""), str(step.get("status") or "")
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
        pr = step.get("plannerResponse")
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
        observed = native_step_progress.get((step_idx, step_type))
        terminal_status = observed.terminal_status if observed else None
        can_preview = step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE" and (
            "CORTEX_STEP_STATUS_CANCELED" not in (step_status, terminal_status)
        )
        text = _planner_visible_text(pr) if can_preview else ""
        # Accepted reasoning drives idle timing even when there is no event subscriber.
        if event_sink is not None or step_type == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            raw_phases: object = activity.observe(step_idx, step, terminal_status=terminal_status)
            if event_sink is not None and isinstance(raw_phases, list):
                for phase in raw_phases:
                    if _is_dict(phase):
                        event_sink("agent.phase", phase)
        if can_preview:
            cleared = (
                step_idx in answer_stream.text_by_step and _is_dict(pr)
                and "" in (pr.get("response"), pr.get("modifiedResponse"))
            )
            if (text or cleared) and _stream_planner_step(
                step_idx=step_idx,
                step_status=step_status,
                text=text,
                event_sink=event_sink,
                answer_stream=answer_stream,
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
    return emitted_visible_delta


def _verify_idle_terminal(
    current_steps: list[IndexedStep],
    *,
    full_prompt: str,
    read_only_review: bool,
    idle_expired: bool,
    timeout_fn: Callable[[str], None],
    on_retire_active_turn: Callable[[], None],
) -> str | None:
    """Read the verified final response, allowing cleared retries to settle."""
    final = current_steps[-1][1] if current_steps else {}
    final_is_error = final.get("type") == "CORTEX_STEP_TYPE_ERROR_MESSAGE"
    error_message = _subdict(final, "errorMessage") if final_is_error else {}
    cleared_retry = (
        final_is_error
        and final.get("status") == "CORTEX_STEP_STATUS_CLEARED"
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
            final.get("status") == "CORTEX_STEP_STATUS_DONE"
            and all(step.get("status") in _SETTLED_STEP_STATUSES for _, step in current_steps)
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
        on_retire_active_turn()
        raise CodexChatAgentError(
            "Antigravity ended with a cancelled step; execution may have occurred.",
            gate=None,
            error_code="upstream_transport_failure",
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
                for _, step in current_steps
            )
        )
    ):
        if idle_expired:
            timeout_fn("idle")
        return None
    if read_only_review:
        inputs = [
            step for _, step in current_steps if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
        ]
        execution = _subdict(inputs[0], "metadata").get("executionId") if len(inputs) == 1 else None
        if (
            not execution
            or _native_user_input_text(inputs[0]) != full_prompt
            or planner.get("stopReason") != "STOP_REASON_STOP_PATTERN"
            or any(
                step.get("status") != "CORTEX_STEP_STATUS_DONE"
                or _subdict(step, "metadata").get("executionId") != execution
                for _, step in current_steps
            )
        ):
            raise CodexChatAgentError(
                "The format review lacks exact normal text-only completion; no actions were admitted.",
                gate=None,
                error_code="upstream_transport_failure",
            )
    final_text = (
        _planner_visible_text(planner)
        if final.get("type") == "CORTEX_STEP_TYPE_PLANNER_RESPONSE"
        and final.get("status") == "CORTEX_STEP_STATUS_DONE"
        and not planner.get("toolCalls")
        and _turn_steps_allow_completion(current_steps, final=final)
        else ""
    )
    if not final_text.strip() or planner.get("stopReason") != "STOP_REASON_STOP_PATTERN":
        raise CodexChatAgentError(
            "Antigravity ended without a verified final response; execution may have occurred.",
            gate=None,
            error_code="upstream_transport_failure",
        )
    return final_text
