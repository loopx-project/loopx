"""Owner-visible work steps projected from Codex app-server items.

A step names what the executor is doing (a command, a tool, a search, a file
change, a thinking span) so the owner can follow a Turn without reading the
host transcript. Steps ride on the replay-only ``agent.phase`` event next to
its legacy ``label``:

``{"id", "kind", "state", "title", "verb"?, "detail"?, "duration_ms"?,
"exit_code"?, "count"?}``

Compacted terminal events retain only item IDs, kinds, verified outcomes and
optional exit codes. Steps never carry command output, tool arguments or
results, file diffs, or raw item payloads. A step's ``completed`` state means the host item finished,
not that a check passed or a Goal advanced.
"""

from __future__ import annotations

import hashlib
import re
import shlex
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from ..public_safe_text import PROVIDER_TOKEN_SHAPE_PATTERN_SOURCE

STEP_KINDS = ("reasoning", "command", "tool", "search", "file_change")
STEP_STATES = ("running", "completed", "failed")
COMMAND_VERBS = ("read", "search", "list", "run")

TITLE_LIMIT = 160
DETAIL_LIMIT = 4000
REASONING_UPDATE_INTERVAL_SEC = 1.5
ACTIVITY_UPDATE_INTERVAL_SEC = 5.0

_ITEM_KINDS = {
    "reasoning": "reasoning",
    "commandExecution": "command",
    "mcpToolCall": "tool",
    "dynamicToolCall": "tool",
    "webSearch": "search",
    "fileChange": "file_change",
}
_FAILED_STATUSES = {"failed", "declined"}
_STEP_ID = re.compile(r"^[A-Za-z0-9._:-]{1,120}$")
_SHELL_WRAPPER = re.compile(r"^(?:/\S*/)?(?:ba|z|)sh\s+-l?c\s+(.+)$", re.DOTALL)
# Commands are shown to their owner, but a pasted credential should still not
# be replayed into the page. Masking is deliberately broad: hiding a harmless
# value costs nothing, while a missed secret would be stored for replay.
# A shell value may concatenate quoted, escaped and plain fragments. Consume
# the whole value, including an unfinished quote, before truncating display text.
_SHELL_VALUE = r"""(?:'[^']*(?:'|$)|"(?:\\.|[^"\\])*(?:"|$)|\\.|[^\s'"\\;&|])+"""
_HEADER_VALUE = r"""(?:'[^']*(?:'|$)|"(?:\\.|[^"\\])*(?:"|$)|[^\s'";&|]+)"""
_SECRET_PATTERNS = (
    re.compile(r"(?i)(\bauthorization\s*:\s*)(?:bearer\s+|basic\s+)?" + _HEADER_VALUE),
    re.compile(r"(?i)(\bbearer\s+)" + _HEADER_VALUE),
    re.compile(r"(?i)(--?[a-z0-9-]*(?:token|secret|password|passwd|api-?key)[a-z0-9-]*(?:\s*=\s*|\s+))" + _SHELL_VALUE),
    re.compile(r"(?i)(\b[a-z0-9_]*(?:token|secret|password|passwd|api_?key)[a-z0-9_]*\s*=\s*)" + _SHELL_VALUE),
    re.compile(r"()\b(?:sk|ghp|gho|ghs|github_pat|xox[abp])[-_][A-Za-z0-9_-]{12,}"),
    # An issuer-prefixed token needs no label, so the label arms above cannot
    # see it. Take the shapes from the canonical public-safety owner instead of
    # keeping a second issuer list here: this list once recognized only some
    # issuers and stored the rest for replay (Refs #5136, #7635, #7636). The
    # narrower arm above still covers the generic `sk-` form the owner omits.
    re.compile(r"()(?:" + PROVIDER_TOKEN_SHAPE_PATTERN_SOURCE + r")", re.I),
)
# Network URLs and relative paths must survive. A complete path token, rather
# than a directory-name denylist, determines whether it belongs to this project.
_STEP_PATH = re.compile(
    r"(?P<url>\b[A-Za-z][A-Za-z0-9+.-]*://[^\s`'\"<>]+)"
    r"|(?P<quote>['\"])(?P<quoted_path>(?:/|[A-Za-z]:[\\/]).*?)(?P=quote)"
    r"|(?P<path>(?<![A-Za-z0-9_./\\])(?:/|[A-Za-z]:[\\/])[^\s`'\"<>;&|]*)"
)


def _step_id(value: Any) -> str:
    raw = str(value or "")
    if _STEP_ID.fullmatch(raw):
        return raw
    return "step_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _mask_secrets(text: str) -> str:
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(lambda match: f"{match.group(1)}***", text)
    return text


def _unwrap_shell(command: str) -> str:
    match = _SHELL_WRAPPER.match(command.strip())
    if not match:
        return command.strip()
    try:
        parts = shlex.split(match.group(1))
    except ValueError:
        return match.group(1).strip()
    return parts[0] if len(parts) == 1 else match.group(1).strip()


def _limit(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def public_activity_event(event: dict[str, Any]) -> dict[str, Any]:
    """Preserve legacy event identity without replaying unqualified reasoning."""
    payload = event.get("payload")
    step = payload.get("step") if isinstance(payload, dict) else None
    if not isinstance(step, dict) or step.get("kind") != "reasoning" or step.get("reasoning_summary") is True:
        return event
    safe = {key: step[key] for key in ("id", "kind", "state", "duration_ms") if key in step}
    return {**event, "payload": {**payload, "step": {**safe, "title": ""}}}


def terminal_step_outcome(step: Any) -> dict[str, Any] | None:
    """Keep item identity and its observed terminal state after presentation text expires."""
    if not isinstance(step, dict) or step.get("kind") not in STEP_KINDS or step.get("state") not in ("completed", "failed"):
        return None
    item_id = step.get("id")
    if not isinstance(item_id, str) or not _STEP_ID.fullmatch(item_id) or _mask_secrets(item_id) != item_id:
        return None
    outcome = {key: step[key] for key in ("id", "kind", "state")}
    code = step.get("exit_code")
    if type(code) is int and -(2**31) <= code < 2**31:
        outcome["exit_code"] = code
    return outcome


class CodexActivitySteps:
    """Fold one Turn's host items into compact, redacted owner steps."""

    def __init__(
        self,
        *,
        protected_paths: Iterable[Path | str] = (),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._protected = sorted(
            (str(path).rstrip("/\\") for path in protected_paths if str(path).rstrip("/\\")),
            key=len, reverse=True,
        )
        self._clock = clock
        self._started: dict[str, float] = {}
        self._reasoning: dict[str, list[str]] = {}
        self._reasoning_emitted: dict[str, float] = {}
        self._active: dict[str, dict[str, Any]] = {}
        self._activity_emitted: dict[str, float] = {}

    def _clean(self, value: Any) -> str:
        def clean_path(match: re.Match[str]) -> str:
            url = match.group("url")
            if url:
                return "[local-path]" if url.lower().startswith("file://") else url
            quoted = match.group("quoted_path")
            raw = quoted if quoted is not None else match.group("path")
            candidate = raw if quoted is not None else raw.rstrip(".,;:!?)]}")
            suffix = raw[len(candidate):]
            replacement = "[local-path]"
            for root in self._protected:
                if candidate == root:
                    replacement = "."
                    break
                if candidate.startswith((root + "/", root + "\\")):
                    replacement = candidate[len(root) + 1:]
                    break
            quote = match.group("quote") or ""
            return f"{quote}{replacement}{suffix}{quote}"

        return _STEP_PATH.sub(clean_path, _mask_secrets(str(value or "")))

    def _title(self, value: Any) -> str:
        return _limit(" ".join(self._clean(value).split()), TITLE_LIMIT)

    def _detail(self, value: Any) -> str:
        return _limit(self._clean(value).strip(), DETAIL_LIMIT)

    def started(self, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict) or item.get("type") not in _ITEM_KINDS:
            return None
        step_id = _step_id(item.get("id"))
        now = self._clock()
        self._started.setdefault(step_id, now)
        if item.get("type") == "reasoning":
            # The first update waits one interval so it carries a phrase, not a token.
            self._reasoning_emitted.setdefault(step_id, now)
        step = self._step(item, step_id, "running")
        if step["kind"] in {"command", "tool"}:
            # Keep only the redacted presentation, never the host payload.
            self._active[step_id] = step
            self._activity_emitted.setdefault(step_id, now)
        return step

    def completed(self, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, dict) or item.get("type") not in _ITEM_KINDS:
            return None
        step_id = _step_id(item.get("id"))
        status = str(item.get("status") or "")
        exit_code = item.get("exitCode")
        failed = status in _FAILED_STATUSES or item.get("success") is False or (
            isinstance(exit_code, int) and exit_code != 0
        )
        step = self._step(item, step_id, "failed" if failed else "completed")
        started = self._started.pop(step_id, None)
        duration = item.get("durationMs")
        if isinstance(duration, int) and duration >= 0:
            step["duration_ms"] = duration
        elif started is not None:
            step["duration_ms"] = max(0, int((self._clock() - started) * 1000))
        self._reasoning.pop(step_id, None)
        self._reasoning_emitted.pop(step_id, None)
        self._active.pop(step_id, None)
        self._activity_emitted.pop(step_id, None)
        return step

    def activity_delta(self, item_id: Any, delta: Any, *, kind: str) -> dict[str, Any] | None:
        """Observe real output/progress without retaining or displaying its text."""
        if not isinstance(delta, str) or not delta:
            return None
        step_id = _step_id(item_id)
        step = self._active.get(step_id)
        if step is None or step["kind"] != kind:
            return None  # Unknown, wrong-kind and already-terminal items stay absent.
        now = self._clock()
        if now - self._activity_emitted[step_id] < ACTIVITY_UPDATE_INTERVAL_SEC:
            return None
        self._activity_emitted[step_id] = now
        return {**step, "duration_ms": max(0, int((now - self._started[step_id]) * 1000))}

    def reasoning_delta(
        self, item_id: Any, delta: Any, *, summary: bool, index: Any = 0
    ) -> dict[str, Any] | None:
        """Project explicit public summaries; never retain raw reasoning text."""

        if not summary or not isinstance(delta, str) or not delta:
            return None
        step_id = _step_id(item_id)
        bucket = self._reasoning.setdefault(step_id, [])
        position = index if isinstance(index, int) and 0 <= index < 64 else len(bucket) - 1
        while len(bucket) <= max(position, 0):
            bucket.append("")
        bucket[max(position, 0)] += delta
        now = self._clock()
        if now - self._reasoning_emitted.get(step_id, float("-inf")) < REASONING_UPDATE_INTERVAL_SEC:
            return None
        self._reasoning_emitted[step_id] = now
        self._started.setdefault(step_id, now)
        return self._reasoning_step(step_id, "running", bucket)

    def _reasoning_step(
        self, step_id: str, state: str, summary: list[str]
    ) -> dict[str, Any]:
        text = "\n\n".join(part.strip() for part in summary if part.strip())
        step: dict[str, Any] = {"id": step_id, "kind": "reasoning", "state": state, "title": ""}
        if text:
            step["reasoning_summary"] = True
            first = next(line for line in text.splitlines() if line.strip())
            step["title"] = self._title(first.strip().strip("*#").strip())
            step["detail"] = self._detail(text)
        return step

    def _step(self, item: dict[str, Any], step_id: str, state: str) -> dict[str, Any]:
        kind = _ITEM_KINDS[str(item.get("type"))]
        if kind == "reasoning":
            summary = [str(part) for part in item.get("summary") or [] if isinstance(part, str)]
            return self._reasoning_step(step_id, state, summary or self._reasoning.get(step_id, []))
        step: dict[str, Any] = {"id": step_id, "kind": kind, "state": state, "title": ""}
        if kind == "command":
            command = _unwrap_shell(str(item.get("command") or ""))
            verb, target = "run", command
            actions = [action for action in item.get("commandActions") or [] if isinstance(action, dict)]
            if len(actions) == 1:
                action = actions[0]
                action_type = action.get("type")
                if action_type == "read" and action.get("name"):
                    verb, target = "read", str(action.get("name"))
                elif action_type == "search" and action.get("query"):
                    verb, target = "search", str(action.get("query"))
                elif action_type == "listFiles":
                    verb, target = "list", str(action.get("path") or ".")
            step["verb"] = verb
            step["title"] = self._title(target)
            if command and (verb != "run" or len(command) > TITLE_LIMIT):
                step["detail"] = self._detail(command)
            exit_code = item.get("exitCode")
            if isinstance(exit_code, int):
                step["exit_code"] = exit_code
        elif kind == "tool":
            namespace = item.get("server") or item.get("namespace")
            name = str(item.get("tool") or "")
            step["title"] = self._title(f"{namespace} · {name}" if namespace else name)
        elif kind == "search":
            step["title"] = self._title(item.get("query"))
        elif kind == "file_change":
            paths = [
                self._title(change.get("path"))
                for change in item.get("changes") or []
                if isinstance(change, dict) and change.get("path")
            ]
            if paths:
                step["title"] = paths[0]
                step["count"] = len(paths)
                if len(paths) > 1:
                    step["detail"] = _limit("\n".join(paths), DETAIL_LIMIT)
        return step


_OAR_COMMAND_TOOLS = frozenset({
    "bash", "command", "exec", "exec_command", "execute_command",
    "run_command", "run_terminal_cmd", "shell", "terminal",
})
_OAR_READ_TOOLS = frozenset({"cat", "read", "read_file", "view", "view_file"})
_OAR_LIST_TOOLS = frozenset({"find", "find_by_name", "glob", "list_dir", "list_directory", "ls"})
_OAR_GREP_TOOLS = frozenset({"grep", "grep_search", "rg", "ripgrep", "search_code"})
_OAR_WEB_SEARCH_TOOLS = frozenset({"search_web", "web_search", "websearch"})
_OAR_EDIT_TOOLS = frozenset({
    "apply_patch", "create_file", "delete_file", "edit", "edit_file",
    "multi_edit", "notebook_edit", "replace", "str_replace_editor",
    "write", "write_file",
})
_OAR_OMITTED_INPUT_KEYS = frozenset({
    "content", "contents", "data", "data_url", "diff", "edits",
    "new_str", "new_string", "old_str", "old_string", "patch",
    "replacement", "script", "target",
})


def _oar_first_text(mapping: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _oar_classify_tool(server: str | None, name: str) -> str:
    if server:
        return "mcpToolCall"
    lower = name.strip().lower()
    if lower in _OAR_EDIT_TOOLS:
        return "fileChange"
    if lower in _OAR_WEB_SEARCH_TOOLS:
        return "webSearch"
    if lower in (_OAR_COMMAND_TOOLS | _OAR_READ_TOOLS | _OAR_LIST_TOOLS | _OAR_GREP_TOOLS):
        return "commandExecution"
    return "dynamicToolCall"


def _oar_safe_tool_detail(raw_input: Any) -> str:
    if not isinstance(raw_input, dict):
        return ""
    parts: list[str] = []
    for key, value in raw_input.items():
        key_str = str(key or "").strip()
        if not key_str or key_str.lower() in _OAR_OMITTED_INPUT_KEYS:
            continue
        if isinstance(value, (str, int, float, bool)):
            compact = " ".join(str(value).split())
            if compact:
                parts.append(f"{key_str}: {_limit(compact, 240)}")
        if len(parts) >= 6:
            break
    return "\n".join(parts)


class OarActivitySteps:
    """Project normalized OAR stream events onto redacted ``agent.phase`` steps.

    Reuses ``CodexActivitySteps`` path/secret redaction and pins each tool
    call's ``kind`` across ``tool_call_started`` -> ``tool_call_input`` ->
    ``tool_call_ended`` so live and replay folds update steps in place without
    exposing raw reasoning or tool outputs.
    """

    def __init__(
        self,
        *,
        protected_paths: Iterable[Path | str] = (),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._steps = CodexActivitySteps(protected_paths=protected_paths, clock=clock)
        self._clock = clock
        self._calls: dict[str, dict[str, Any]] = {}
        self._call_seq = 0
        self._active_reasoning_id: str | None = None
        self._reasoning_seq = 0
        self._reasoning_emitted_at = float("-inf")

    def _close_reasoning(self) -> dict[str, Any] | None:
        if self._active_reasoning_id is None:
            return None
        rid = self._active_reasoning_id
        self._active_reasoning_id = None
        return self._steps.completed({"id": rid, "type": "reasoning"})

    def _build_item(
        self,
        state: dict[str, Any],
        *,
        status: str = "inProgress",
        exit_code: int | None = None,
        file_changes: list[dict[str, str]] | None = None,
    ) -> dict[str, Any]:
        call_id = state["id"]
        item_type = state["item_type"]
        server = state.get("server")
        name = state.get("name") or "tool"
        lower = name.lower()
        raw_input = state.get("input")
        input_map = raw_input if isinstance(raw_input, dict) else {}

        if item_type == "fileChange":
            paths: list[str] = []
            for row in file_changes or []:
                path = row.get("path")
                if isinstance(path, str) and path.strip():
                    paths.append(path.strip())
            if not paths:
                single = _oar_first_text(
                    input_map, "Path", "path", "file_path", "filePath", "target_file", "filename",
                )
                if single:
                    paths.append(single)
            return {
                "id": call_id,
                "type": "fileChange",
                "status": status,
                "changes": [{"path": path} for path in (paths or [name])],
            }

        if item_type == "webSearch":
            query = _oar_first_text(input_map, "query", "Query", "q", "search_query", "pattern")
            return {
                "id": call_id,
                "type": "webSearch",
                "status": status,
                "query": query or name,
            }

        if item_type == "commandExecution":
            item: dict[str, Any] = {"id": call_id, "type": "commandExecution", "status": status}
            if isinstance(exit_code, int) and not isinstance(exit_code, bool):
                item["exitCode"] = exit_code
            if lower in _OAR_READ_TOOLS:
                target = _oar_first_text(
                    input_map, "Path", "path", "file_path", "filePath", "target_file",
                )
                item["command"] = f"{name} {target}".strip()
                if target:
                    item["commandActions"] = [{"type": "read", "name": target}]
                return item
            if lower in _OAR_LIST_TOOLS:
                target = _oar_first_text(
                    input_map, "DirectoryPath", "SearchDirectory", "Path", "path", "pattern",
                )
                item["command"] = f"{name} {target}".strip()
                item["commandActions"] = [{"type": "listFiles", "path": target or "."}]
                return item
            if lower in _OAR_GREP_TOOLS:
                query = _oar_first_text(input_map, "Query", "query", "pattern", "regex")
                scope = _oar_first_text(input_map, "SearchPath", "path", "Path")
                cmd = " ".join(part for part in (name, query, scope) if part)
                item["command"] = cmd or name
                if query:
                    item["commandActions"] = [{"type": "search", "query": query}]
                return item
            command = _oar_first_text(
                input_map, "CommandLine", "command", "cmd", "toolSummary", "description",
            )
            item["command"] = command or name
            return item

        return {
            "id": call_id,
            "type": item_type,
            "status": status,
            **({"server": server} if server else {}),
            "tool": name,
        }

    def _attach_tool_detail(self, step: dict[str, Any] | None, state: dict[str, Any]) -> dict[str, Any] | None:
        if step is None:
            return None
        if step.get("kind") == "tool" and not step.get("detail"):
            summary = _oar_safe_tool_detail(state.get("input"))
            if summary:
                cleaned = self._steps._detail(summary)
                if cleaned:
                    step = {**step, "detail": cleaned}
        return step

    def consume(self, event: Any) -> list[tuple[str, dict[str, Any]]]:
        """Consume one OAR stream event and return ``(phase_kind, step)`` pairs."""
        if not isinstance(event, dict):
            return []
        kind = str(event.get("kind") or "")
        emitted: list[tuple[str, dict[str, Any]]] = []

        if kind == "reasoning":
            now = self._clock()
            if self._active_reasoning_id is None:
                self._reasoning_seq += 1
                rid = _step_id(event.get("messageId") or f"oar-reasoning-{self._reasoning_seq}")
                self._active_reasoning_id = rid
                self._reasoning_emitted_at = now
                step = self._steps.started({"id": rid, "type": "reasoning"})
                if step is not None:
                    emitted.append(("reasoning", step))
            elif now - self._reasoning_emitted_at >= REASONING_UPDATE_INTERVAL_SEC:
                self._reasoning_emitted_at = now
                rid = self._active_reasoning_id
                started = self._steps._started.get(rid, now)
                emitted.append((
                    "reasoning",
                    {
                        "id": rid,
                        "kind": "reasoning",
                        "state": "running",
                        "title": "",
                        "duration_ms": max(0, int((now - started) * 1000)),
                    },
                ))
            return emitted

        if kind == "tool_call_started":
            closed = self._close_reasoning()
            if closed is not None:
                emitted.append(("reasoning", closed))
            self._call_seq += 1
            raw_call_id = event.get("callId") or f"oar-call-{self._call_seq}"
            call_id = _step_id(raw_call_id)
            server = str(event["server"]).strip() if isinstance(event.get("server"), str) and str(event["server"]).strip() else None
            tool_name = _oar_first_text(event, "toolName", "tool") or "tool"
            state: dict[str, Any] = {
                "id": call_id,
                "server": server,
                "name": tool_name,
                "item_type": _oar_classify_tool(server, tool_name),
                "input": event.get("input"),
            }
            self._calls[call_id] = state
            step = self._attach_tool_detail(self._steps.started(self._build_item(state)), state)
            if step is not None:
                emitted.append(("tool", step))
            return emitted

        if kind == "tool_call_input":
            raw_call_id = event.get("callId")
            if raw_call_id is None:
                return []
            call_id = _step_id(raw_call_id)
            state = self._calls.get(call_id)
            if state is None:
                return []
            new_input = event.get("input")
            if isinstance(new_input, dict) and isinstance(state.get("input"), dict):
                state["input"] = {**state["input"], **new_input}
            elif new_input is not None:
                state["input"] = new_input
            step = self._attach_tool_detail(self._steps.started(self._build_item(state)), state)
            if step is not None:
                emitted.append(("tool", step))
            return emitted

        if kind == "tool_call_ended":
            closed = self._close_reasoning()
            if closed is not None:
                emitted.append(("reasoning", closed))
            raw_call_id = event.get("callId")
            if raw_call_id is None:
                return emitted
            call_id = _step_id(raw_call_id)
            state = self._calls.pop(call_id, None)
            if state is None:
                tool_name = _oar_first_text(event, "toolName", "tool") or "tool"
                state = {
                    "id": call_id,
                    "server": None,
                    "name": tool_name,
                    "item_type": _oar_classify_tool(None, tool_name),
                    "input": None,
                }
            raw_exit = event.get("exitCode")
            exit_code = raw_exit if isinstance(raw_exit, int) and not isinstance(raw_exit, bool) else None
            failed = event.get("result") == "failed" or (exit_code is not None and exit_code != 0)
            raw_changes = event.get("fileChanges")
            file_changes = (
                [row for row in raw_changes if isinstance(row, dict)]
                if isinstance(raw_changes, list)
                else None
            )
            item = self._build_item(
                state,
                status="failed" if failed else "completed",
                exit_code=exit_code,
                file_changes=file_changes,
            )
            step = self._attach_tool_detail(self._steps.completed(item), state)
            if step is not None:
                emitted.append(("tool", step))
            return emitted

        if kind == "text_delta":
            closed = self._close_reasoning()
            if closed is not None:
                emitted.append(("reasoning", closed))
            return emitted

        return []

    def finish_turn(self, *, completed: bool) -> list[tuple[str, dict[str, Any]]]:
        """Close open reasoning; settle unended tool calls only on confirmed Turn completion."""
        emitted: list[tuple[str, dict[str, Any]]] = []
        closed = self._close_reasoning()
        if closed is not None:
            emitted.append(("reasoning", closed))
        if not completed:
            self._calls.clear()
            return emitted
        for call_id in list(self._calls):
            state = self._calls.pop(call_id)
            step = self._attach_tool_detail(
                self._steps.completed(self._build_item(state, status="completed")),
                state,
            )
            if step is not None:
                emitted.append(("tool", step))
        return emitted
