"""Project observed native steps through the shared, redacted activity owner."""
from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from ...presentation.codex_activity import CodexActivitySteps
from .antigravity_contracts import INTERRUPTED_PLANNER_STATUSES, planner_tool_declarations_allowed

_BOILERPLATE_THINKING_PREFIXES = (
    "i'm thinking through how to approach this.",
    "thinking through how to approach this.",
)


def _clean_thinking_summary(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    while lines and lines[0].lower() in _BOILERPLATE_THINKING_PREFIXES:
        lines.pop(0)
    return "\n\n".join(lines).strip()


def _code_action_call_id(native: dict[str, Any]) -> str | None:
    metadata = native.get("metadata")
    call = metadata.get("toolCall") if isinstance(metadata, dict) else None
    call_id = call.get("id") if isinstance(call, dict) else None
    return call_id if isinstance(call_id, str) and call_id else None


class AntigravityActivity:
    def __init__(self, work_dir: Path) -> None:
        self.steps = CodexActivitySteps(protected_paths=[work_dir])
        self.started: set[str] = set()
        self.completed: set[str] = set()
        self.thinking_digests: dict[int, str] = {}
        self.reasoning_steps: dict[str, dict[str, Any]] = {}
        self.output_digests: dict[str, str] = {}
        self.tool_calls: dict[str, dict[str, Any] | None] = {}
        self.tool_row_slots: dict[int, dict[tuple[str | None, str | int], int]] = {}
        self.code_actions: dict[int, tuple[str | None, dict[str, Any]]] = {}
        self.code_action_indices: dict[str, int | None] = {}
        self.canceled_code_actions: set[int] = set()

    def observe_code_action_ids(self, steps: Iterable[tuple[int, dict[str, Any]]]) -> None:
        """Record exact call IDs before planner declarations are projected."""
        for index, step in steps:
            status = step.get("status")
            if (
                step.get("type") == "CORTEX_STEP_TYPE_CODE_ACTION"
                and status != "CORTEX_STEP_STATUS_WAITING"
                and index not in self.canceled_code_actions
                and (status != "CORTEX_STEP_STATUS_CANCELED" or index not in self.code_actions)
                and isinstance(step.get("codeAction"), dict)
            ):
                self._record_code_action_id(index, _code_action_call_id(step))

    def _record_code_action_id(self, index: int, call_id: str | None) -> None:
        if call_id is None:
            return
        observed = self.code_actions.get(index)
        if observed is not None:
            first_id, item = observed
            if first_id is None:
                self.code_actions[index] = (call_id, item)
            elif first_id != call_id:
                self.code_action_indices[first_id] = None
                self.code_action_indices[call_id] = None
                return
        if self.code_action_indices.setdefault(call_id, index) != index:
            self.code_action_indices[call_id] = None

    def observe(
        self, index: int, native: dict[str, Any], *, terminal_status: str | None = None,
    ) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []

        def emit(method: str, step: dict[str, Any] | None) -> None:
            if step:
                if step["kind"] == "reasoning" and step["state"] == "running":
                    self.reasoning_steps[step["id"]] = step.copy()
                label = ({"reasoning": "Agent 正在思考", "command": "Agent 正在执行命令",
                          "tool": "Agent 正在调用工具"}[step["kind"]]
                         if method != "item/completed" else "Agent 返回了处理状态")
                events.append({"method": method, "label": label, "step": step})

        def start(item: dict[str, Any]) -> None:
            if item["id"] not in self.started:
                self.started.add(item["id"])
                emit("item/started", self.steps.started(item))

        def finish(item: dict[str, Any], *, previous_step: dict[str, Any] | None = None) -> None:
            if item["id"] not in self.completed:
                self.completed.add(item["id"])
                step = self.steps.completed(item)
                if step is not None and previous_step is not None:
                    step = {**previous_step, **step, "title": previous_step["title"]}
                self.reasoning_steps.pop(item["id"], None)
                emit("item/completed", step)

        kind = native.get("type")
        status = native.get("status")
        if kind == "CORTEX_STEP_TYPE_PLANNER_RESPONSE":
            item_id = f"agy_think_{index}"
            planner = native.get("plannerResponse")
            thinking = planner.get("thinking") if isinstance(planner, dict) else None
            interrupted = status in INTERRUPTED_PLANNER_STATUSES
            summary = (
                _clean_thinking_summary(thinking)
                if not interrupted and item_id not in self.completed
                else ""
            )
            if interrupted or (status == "CORTEX_STEP_STATUS_DONE" and not summary):
                previous_step = self.reasoning_steps.get(item_id)
                if previous_step is None:
                    self.completed.add(item_id)
                else:
                    # Keep the published summary even if the terminal payload was dropped or rewritten.
                    final_status = "failed" if status == "CORTEX_STEP_STATUS_ERROR" else "completed"
                    finish({"id": item_id, "type": "reasoning", "status": final_status}, previous_step=previous_step)
            if interrupted or not isinstance(planner, dict):
                return events
            if item_id not in self.completed and isinstance(thinking, str) and thinking:
                # Project only the native thinking summary (`thinking`), never
                # `rawThinking`, through the shared path/secret redacting owner.
                item: dict[str, Any] = {
                    "id": item_id,
                    "type": "reasoning",
                    **({"summary": [summary]} if summary else {}),
                }
                digest = hashlib.sha256(summary.encode("utf-8")).hexdigest() if summary else ""
                if item_id not in self.started:
                    if digest:
                        self.thinking_digests[index] = digest
                    start(item)
                elif digest and self.thinking_digests.get(index) != digest:
                    self.thinking_digests[index] = digest
                    emit(
                        "item/reasoning/summaryTextDelta",
                        self.steps._reasoning_step(item_id, "running", [summary]),
                    )
                if status == "CORTEX_STEP_STATUS_DONE":
                    finish(item)
            if not planner_tool_declarations_allowed(status, terminal_status):
                return events
            calls = planner.get("toolCalls")
            if not isinstance(calls, list):
                return events
            declaration_counts = Counter(
                call["id"] for call in calls
                if isinstance(call, dict) and isinstance(call.get("name"), str)
                and isinstance(call.get("id"), str) and call["id"]
            )
            for offset, call in enumerate(calls):
                if not isinstance(call, dict) or not isinstance(call.get("name"), str):
                    continue
                call_id, name = call.get("id"), call["name"]
                if not isinstance(call_id, str) or not call_id:
                    call_id = None
                # First-observed slots stay reserved when a later snapshot reorders or grows.
                slots = self.tool_row_slots.setdefault(index, {})
                key = (None, offset) if call_id is None else (call_id, name)
                slot = slots.setdefault(key, len(slots))
                item = {"id": f"agy_call_{index}_{slot}", "type": "dynamicToolCall", "tool": name}
                if call_id is not None:
                    previous = self.tool_calls.setdefault(call_id, item)
                    if previous != item or declaration_counts[call_id] > 1:
                        self.tool_calls[call_id] = None  # Ambiguous IDs cannot close another call.
                    else:
                        action_index = self.code_action_indices.get(call_id)
                        observed_action = self.code_actions.get(action_index) if action_index is not None else None
                        if (
                            observed_action is not None
                            and observed_action[1]["id"] == f"agy_edit_{action_index}"
                        ):
                            # The observed execution already owns a published row.
                            continue
                start(item)
            # A finished planner has only requested the tool.
        elif kind == "CORTEX_STEP_TYPE_CODE_ACTION":
            if index in self.canceled_code_actions:
                return events
            call_id = _code_action_call_id(native)
            if status == "CORTEX_STEP_STATUS_CANCELED":
                self.canceled_code_actions.add(index)
                observed = self.code_actions.get(index)
                canceled_item: dict[str, Any] | None = None
                if observed is not None:
                    canceled_item = observed[1]
                elif call_id is not None and self.code_action_indices.get(call_id, index) == index:
                    canceled_item = self.tool_calls.get(call_id)
                if canceled_item is not None and canceled_item["id"] in self.started:
                    finish(canceled_item)
                return events
            if not isinstance(native.get("codeAction"), dict):
                return events
            self._record_code_action_id(index, call_id)
            observed = self.code_actions.get(index)
            action_call_id = observed[0] if observed is not None else call_id
            requested = (
                self.tool_calls.get(action_call_id)
                if action_call_id is not None and self.code_action_indices.get(action_call_id) == index
                else None
            )
            if observed is None:
                item = dict(requested) if requested else {
                    "id": f"agy_edit_{index}", "type": "dynamicToolCall", "tool": "native.codeAction"}
                self.code_actions[index] = (call_id, item)
            else:
                _, item = observed
            start(item)
            if status in {"CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_ERROR"}:
                final_status = "failed" if status == "CORTEX_STEP_STATUS_ERROR" else "completed"
                if requested is not None and requested["id"] != item["id"] and requested["id"] in self.started:
                    # A late exact ID can settle a declaration while keeping the execution row stable.
                    finish({**requested, "status": final_status})
                finish({**item, "status": final_status})
        elif kind in {"CORTEX_STEP_TYPE_VIEW_FILE", "CORTEX_STEP_TYPE_RUN_COMMAND"}:
            is_view = kind == "CORTEX_STEP_TYPE_VIEW_FILE"
            item_id = f"agy_{'read' if is_view else 'cmd'}_{index}"
            if item_id in self.completed:
                return events
            if status == "CORTEX_STEP_STATUS_CANCELED":
                self.completed.add(item_id)
                emit("item/completed", self.steps.complete_observed(item_id))
                return events

            body = native.get("viewFile" if is_view else "runCommand")
            if not isinstance(body, dict):
                return events
            if is_view:
                uri = body.get("absolutePathUri")
                name = unquote(uri[7:]) if isinstance(uri, str) and uri.startswith("file:///") else "[local-path]"
                item = {"id": item_id, "type": "commandExecution", "command": "",
                        "commandActions": [{"type": "read", "name": name}]}
            else:
                item = {"id": item_id, "type": "commandExecution",
                        "command": body.get("commandLine") or body.get("command") or "command"}
            start(item)
            output = body.get("combinedOutput") if not is_view else None
            if isinstance(output, str) and output:
                digest = hashlib.sha256(output.encode()).hexdigest()
                if self.output_digests.get(item_id) != digest:
                    self.output_digests[item_id] = digest
                    # Only the observation travels, never stdout/stderr.
                    emit("item/commandExecution/outputDelta", self.steps.activity_delta(
                        item_id, "observed", kind="command"))
            if status in {"CORTEX_STEP_STATUS_DONE", "CORTEX_STEP_STATUS_ERROR"}:
                exit_code = body.get("exitCode") if not is_view else None
                if type(exit_code) is int:
                    item["exitCode"] = exit_code
                item["status"] = "failed" if status == "CORTEX_STEP_STATUS_ERROR" else "completed"
                finish(item)
        return events
