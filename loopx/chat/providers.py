"""Private runtime adapters for Claude Code and direct model providers."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from typing import Any, Callable
from urllib import request
import uuid

from ..chat import VisibleResponseStreamFilter, _turn_prompt, parse_agent_response
from ..chat_agent import CodexChatAgentError, _host_tool_gate
from ..hosts.oar_client import (
    OAR_TERMINAL_SESSION_REJECTIONS,
    OarHostError, OarSessionClient, default_oar_client, is_oar_root_event, oar_execution_engine_selected,
)


from .oar_turn import OarChatTurn, OarChatTurns

EventSink = Callable[[str, dict[str, Any]], None]

DIRECT_ANTHROPIC_MAX_TOKENS = 8192

_PRIVATE_PARTS = {".git", ".env", ".ssh", ".aws", ".config", "node_modules"}


def codex_model_options(codex_bin: str, *, codex_home: Path | None = None) -> dict[str, Any] | None:
    """Read the selected account's catalog without exposing its instructions."""
    executable = codex_bin if Path(codex_bin).is_absolute() else shutil.which(codex_bin)
    if not executable:
        return None
    try:
        result = subprocess.run(
            [str(executable), "debug", "models"],
            env={**os.environ, **({"CODEX_HOME": str(codex_home)} if codex_home is not None else {})},
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
        payload = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    rows = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None
    options = [
        {"value": slug, "label": " ".join(str(row.get("display_name") or slug).split())[:100],
         **({"reasoning_efforts": efforts} if (efforts := [
             entry["effort"] for entry in (row["supported_reasoning_levels"] if isinstance(row.get("supported_reasoning_levels"), list) else [])
             if isinstance(entry, dict) and isinstance(entry.get("effort"), str)
             and entry["effort"].strip() and len(entry["effort"]) <= 160
             and not any(ord(character) < 32 for character in entry["effort"])
         ]) else {})}
        for row in rows
        if isinstance(row, dict)
        and isinstance((slug := str(row.get("slug") or "").strip()), str)
        and slug and len(slug) <= 160
        and str(row.get("visibility") or "list") == "list"
    ]
    # Catalog order is neither the effective workspace default nor the model
    # resolved for an existing conversation. Only native Session readback is current.
    return {"id": "model", "label": "Model", "selected": "", "options": options} if options else None


def _read_only_tools(provider: str) -> list[dict[str, Any]]:
    definitions = [
        ("list_files", "List public project files matching a bounded glob.", {
            "type": "object", "properties": {"pattern": {"type": "string"}}, "required": ["pattern"], "additionalProperties": False,
        }),
        ("search_text", "Search public project text files for a literal string.", {
            "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False,
        }),
        ("read_file", "Read a bounded public project text file by relative path.", {
            "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"], "additionalProperties": False,
        }),
    ]
    if provider == "anthropic":
        return [{"name": name, "description": description, "input_schema": schema} for name, description, schema in definitions]
    return [{"type": "function", "name": name, "description": description, "parameters": schema, "strict": True} for name, description, schema in definitions]


def _safe_project_path(root: Path, value: Any) -> Path:
    relative = Path(str(value or "").strip())
    if not str(relative) or relative.is_absolute() or ".." in relative.parts:
        raise ValueError("tool path must be project-relative")
    if any(part in _PRIVATE_PARTS or part.startswith(".env") for part in relative.parts):
        raise ValueError("tool path is outside the public project boundary")
    selected = (root / relative).resolve()
    try:
        selected.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("tool path escaped the project root") from exc
    return selected


def _execute_read_only_tool(root: Path, name: str, arguments: Any) -> str:
    if not isinstance(arguments, dict):
        return json.dumps({"ok": False, "error": "tool arguments must be an object"})
    try:
        if name == "list_files":
            pattern = str(arguments.get("pattern") or "").strip()
            if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
                raise ValueError("glob must stay inside the project")
            rows = []
            for path in root.glob(pattern):
                try:
                    relative = path.resolve().relative_to(root.resolve())
                except ValueError:
                    continue
                if path.is_file() and not any(part in _PRIVATE_PARTS or part.startswith(".env") for part in relative.parts):
                    rows.append(relative.as_posix())
                if len(rows) >= 80:
                    break
            return json.dumps({"ok": True, "files": sorted(rows)}, ensure_ascii=False)
        if name == "read_file":
            path = _safe_project_path(root, arguments.get("path"))
            if not path.is_file() or path.stat().st_size > 256_000:
                raise ValueError("file is unavailable or exceeds the read limit")
            return json.dumps({"ok": True, "text": path.read_text(encoding="utf-8", errors="replace")[:64_000]}, ensure_ascii=False)
        if name == "search_text":
            query = str(arguments.get("query") or "").strip()
            if not query or len(query) > 240:
                raise ValueError("search query must be 1 to 240 characters")
            matches: list[dict[str, Any]] = []
            for path in root.rglob("*"):
                if not path.is_file() or path.stat().st_size > 256_000:
                    continue
                try:
                    relative = path.resolve().relative_to(root.resolve())
                except ValueError:
                    continue
                if any(part in _PRIVATE_PARTS or part.startswith(".env") for part in relative.parts):
                    continue
                try:
                    for line_number, line in enumerate(path.read_text(encoding="utf-8", errors="strict").splitlines(), 1):
                        if query in line:
                            matches.append({"file": relative.as_posix(), "line": line_number, "text": line[:500]})
                            if len(matches) >= 40:
                                return json.dumps({"ok": True, "matches": matches}, ensure_ascii=False)
                except (OSError, UnicodeError):
                    continue
            return json.dumps({"ok": True, "matches": matches}, ensure_ascii=False)
        raise ValueError("unknown read-only tool")
    except (OSError, ValueError) as exc:
        return json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False)


def _provider_error(label: str, next_action: str) -> CodexChatAgentError:
    return CodexChatAgentError(
        f"{label} is unavailable for LoopX Chat.",
        error_code="provider_unavailable",
        gate=_host_tool_gate(f"{label} is unavailable for LoopX Chat.", next_action),
    )


@dataclass
class ClaudeCodeAdapter:
    """Read-only Claude Code Chat adapter backed by persistent ``OarSessionHost``."""

    claude_bin: str
    work_dir: Path
    session_id: str
    tool_scope: str = "read_only"
    context_summary: str = ""
    model: str | None = None
    resumed: bool = False
    current_process: subprocess.Popen[str] | None = field(default=None, repr=False)
    oar_client: OarSessionClient | None = None
    oar_runtime_id: str = "claude"
    _oar_session_key: str | None = field(default=None, init=False, repr=False)
    _oar_unhealthy: bool = field(default=False, init=False, repr=False)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    _turns: OarChatTurns = field(default_factory=OarChatTurns, init=False, repr=False)

    @property
    def upstream_thread_id(self) -> str:
        return self.session_id

    @classmethod
    def start(
        cls,
        *,
        claude_bin: str,
        work_dir: Path,
        resume_thread_id: str | None = None,
        tool_scope: str = "read_only",
        context_summary: str = "",
        model: str | None = None,
        oar_client: OarSessionClient | None = None,
    ) -> "ClaudeCodeAdapter":
        resolved = claude_bin if Path(claude_bin).is_absolute() and Path(claude_bin).exists() else shutil.which(claude_bin)
        if not resolved:
            raise _provider_error(
                "Claude Code",
                "Install Claude Code or select another healthy Agent endpoint.",
            )
        if tool_scope not in {"read_only", "disabled"}:
            raise ValueError("Claude Code tool_scope must be read_only or disabled")
        return cls(
            claude_bin=str(resolved),
            work_dir=work_dir.resolve(),
            session_id=resume_thread_id or str(uuid.uuid4()),
            tool_scope=tool_scope,
            context_summary=context_summary,
            model=model,
            resumed=bool(resume_thread_id),
            oar_client=oar_client,
        )

    def capabilities(self) -> dict[str, Any]:
        return {
            "adapter_kind": "claude_code_cli",
            "streaming": True,
            "resume": True,
            "interrupt": True,
            "tool_calls": self.tool_scope != "disabled",
            "tool_scope": self.tool_scope,
        }

    def _invalidate_oar_session(self, expected_key: str | None = None, *, mark_unhealthy: bool = True) -> None:
        with self.lock:
            if expected_key is None or self._oar_session_key == expected_key:
                self._oar_session_key = None
            if mark_unhealthy:
                self._oar_unhealthy = True

    def _ensure_oar_session(self) -> tuple[OarSessionClient, str]:
        client = self.oar_client or default_oar_client()
        with self.lock:
            if self._oar_session_key is not None:
                return client, self._oar_session_key
            params: dict[str, object] = {
                "runtimeId": self.oar_runtime_id,
                "cwd": str(self.work_dir),
                "permissionMode": "read_only",
                "toolScope": self.tool_scope,
                "executablePath": self.claude_bin,
            }
            if self.model:
                params["model"] = self.model
            if self.resumed and self.session_id:
                params["resume"] = self.session_id
            try:
                opened = client.open_session(params)
            except OarHostError as exc:
                self._oar_unhealthy = True
                if exc.failure_kind == "auth_failed":
                    raise _provider_error(
                        "Claude Code",
                        "Sign in to Claude Code and retry this session.",
                    ) from exc
                raise _provider_error(
                    "Claude Code",
                    f"Claude Code OAR session failed to open ({exc.code}); retry this session.",
                ) from exc
            self._oar_session_key = str(opened["session_key"])
            self._oar_unhealthy = False
            native_id = str(opened.get("native_session_id") or "")
            if native_id:
                self.session_id = native_id
            return client, self._oar_session_key

    def _start_turn_legacy(self, message: str, event_sink: EventSink) -> dict[str, Any]:
        command = [
            self.claude_bin,
            "--print",
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-partial-messages",
            "--permission-mode",
            "plan",
            "--tools",
            "Read,Glob,Grep" if self.tool_scope == "read_only" else "",
            "--disable-slash-commands",
        ]
        if self.resumed:
            command.extend(["--resume", self.session_id])
        else:
            command.extend(["--session-id", self.session_id])
        if self.model:
            command.extend(["--model", self.model])
        command.append(_turn_prompt(message, context_summary=self.context_summary))
        event_sink("turn.started", {"upstream_turn_id": self.session_id})
        event_sink("agent.phase", {"label": "正在连接 Claude Code"})
        try:
            process = subprocess.Popen(
                command,
                cwd=str(self.work_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise _provider_error("Claude Code", "Check the local Claude Code installation.") from exc
        with self.lock:
            self.current_process = process
        parts: list[str] = []
        result_text = ""
        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir])
        visible_delta_count = 0
        try:
            assert process.stdout is not None
            for raw_line in process.stdout:
                try:
                    payload = json.loads(raw_line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                session_id = payload.get("session_id")
                if isinstance(session_id, str) and session_id:
                    self.session_id = session_id
                if payload.get("type") == "stream_event":
                    event = payload.get("event")
                    if not isinstance(event, dict):
                        continue
                    if event.get("type") == "content_block_start":
                        block = event.get("content_block")
                        if isinstance(block, dict) and block.get("type") == "tool_use":
                            event_sink("agent.phase", {"label": "Claude Code 正在检查上下文"})
                    if event.get("type") == "content_block_delta":
                        delta = event.get("delta")
                        if isinstance(delta, dict) and delta.get("type") == "text_delta":
                            chunk = str(delta.get("text") or "")
                            parts.append(chunk)
                            visible = display_filter.feed(chunk)
                            if visible:
                                visible_delta_count += 1
                                event_sink("answer.delta", {"text": visible})
                elif payload.get("type") == "result":
                    result_text = str(payload.get("result") or "")
            return_code = process.wait()
            if return_code != 0:
                raise _provider_error("Claude Code", "Sign in to Claude Code and retry this session.")
        finally:
            with self.lock:
                self.current_process = None
        return self._finalize_turn(parts, result_text, display_filter, visible_delta_count, event_sink)

    def start_turn(self, message: str, event_sink: EventSink) -> dict[str, Any]:
        if self.oar_client is None and not oar_execution_engine_selected():
            return self._start_turn_legacy(message, event_sink)
        with self._turns.start() as turn:
            return self._start_turn_oar(message, event_sink, turn)

    def _start_turn_oar(self, message: str, event_sink: EventSink, turn: OarChatTurn) -> dict[str, Any]:
        client, session_key = self._ensure_oar_session()
        event_sink("turn.started", {"upstream_turn_id": turn.id})
        event_sink("agent.phase", {"label": "正在连接 Claude Code"})
        parts: list[str] = []
        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir])
        visible_delta_count = 0

        stream_started = False

        def on_stream_event(event: dict[str, object]) -> None:
            nonlocal visible_delta_count, stream_started
            stream_started = True
            if not is_oar_root_event(event, self.session_id):
                return
            kind = str(event.get("kind") or "")
            if kind == "tool_call_started":
                event_sink("agent.phase", {"label": "Claude Code 正在检查上下文"})
            elif kind == "text_delta":
                chunk = str(event.get("text") or "")
                parts.append(chunk)
                visible = display_filter.feed(chunk)
                if visible:
                    visible_delta_count += 1
                    event_sink("answer.delta", {"text": visible})

        prompt_text = _turn_prompt(message, context_summary=self.context_summary)
        prompt_result: dict[str, Any] | None = None
        # The host checks the session key before dispatch. A broken connection or
        # an exited process may have already run tools without producing any text.
        missing_session = {"session_not_found", "oar_session_not_found", "session_released", "disposed", "oar_session_archived"}
        for attempt in range(2):
            try:
                prompt_result = turn.prompt(
                    client, session_key, lambda: {"sessionKey": session_key, "input": prompt_text},
                    on_event=on_stream_event,
                    timeout=600.0,
                )
            except OarHostError as exc:
                terminal = (
                    exc.code in OAR_TERMINAL_SESSION_REJECTIONS
                    or exc.failure_kind == "transport_lost"
                )
                if terminal:
                    self._invalidate_oar_session(session_key, mark_unhealthy=False)
                    if attempt == 0 and not stream_started and exc.code in missing_session and exc.failure_kind != "transport_lost":
                        client, session_key = self._ensure_oar_session()
                        continue
                    self._oar_unhealthy = True
                    raise _provider_error(
                        "Claude Code",
                        f"Claude Code session was lost ({exc.code}); check the saved conversation before retrying.",
                    ) from exc
                if exc.failure_kind == "auth_failed":
                    raise _provider_error(
                        "Claude Code", "Sign in to Claude Code and retry this session.",
                    ) from exc
                raise _provider_error(
                    "Claude Code", f"Claude Code turn failed ({exc.code}); retry this session.",
                ) from exc

            if (
                prompt_result.get("kind") == "rejected"
                and str(prompt_result.get("code") or "") in OAR_TERMINAL_SESSION_REJECTIONS
            ):
                rej_code = str(prompt_result.get("code") or "session_lost")
                self._invalidate_oar_session(session_key, mark_unhealthy=False)
                if attempt == 0 and not stream_started and rej_code in missing_session:
                    client, session_key = self._ensure_oar_session()
                    continue
                self._oar_unhealthy = True
                raise _provider_error(
                    "Claude Code",
                    f"Claude Code session was lost ({rej_code}); retry to resume the saved conversation.",
                )
            break

        assert prompt_result is not None
        native_id = str(prompt_result.get("native_session_id") or "")
        if native_id:
            self.session_id = native_id
        raw_outcome = prompt_result.get("outcome")
        outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
        if (prompt_result.get("kind") in {"rejected", "handled", "interrupted"}
                or outcome.get("kind") != "completed"):
            if outcome.get("failure") == "runtime_exited":
                self._invalidate_oar_session(session_key, mark_unhealthy=True)
            if outcome.get("failure") == "auth":
                raise _provider_error(
                    "Claude Code", "Sign in to Claude Code and retry this session.",
                )
            reason = str(outcome.get("reason") or prompt_result.get("reason") or "turn did not complete")
            raise _provider_error("Claude Code", f"Claude Code turn failed: {reason}")
        result_text = str(prompt_result.get("text") or "")
        return self._finalize_turn(parts, result_text, display_filter, visible_delta_count, event_sink)

    def _finalize_turn(
        self, parts: list[str], result_text: str, display_filter: VisibleResponseStreamFilter,
        visible_delta_count: int, event_sink: EventSink,
    ) -> dict[str, Any]:
        streamed_response = "".join(parts)
        raw_response = streamed_response if streamed_response.strip() else result_text
        if not raw_response.strip():
            summary = "Claude Code completed without returning an answer."
            raise CodexChatAgentError(
                summary,
                error_code="provider_empty_response",
                gate=_host_tool_gate(
                    summary,
                    "Retry this session or select another healthy Agent endpoint.",
                ),
            )
        if not parts and result_text:
            visible = display_filter.feed(result_text)
            if visible:
                visible_delta_count += 1
                event_sink("answer.delta", {"text": visible})
        visible_tail = display_filter.finish()
        if visible_tail:
            visible_delta_count += 1
            event_sink("answer.delta", {"text": visible_tail})
        response = parse_agent_response(
            raw_response,
            protected_paths=[self.work_dir],
            team_plan_context=getattr(self, "team_plan_context", None),
        )
        self.resumed = True
        event_sink("agent.phase", {"label": "正在整理回答"})
        if visible_delta_count == 0:
            event_sink("answer.delta", {"text": str(response.get("message") or "")})
        event_sink("answer.final", {"response": response})
        return response

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        with self.lock:
            process = self.current_process
        if process is not None and process.poll() is None:
            process.terminate()
        self._turns.interrupt(turn_id)

    def close_session(self) -> None:
        with self.lock:
            process = self.current_process
            session_key = self._oar_session_key
            self._oar_session_key = None
        if process is not None and process.poll() is None:
            process.terminate()
        if session_key is not None:
            try:
                (self.oar_client or default_oar_client()).close_session(session_key, existing_host_only=True)
            except Exception:
                pass

    def healthcheck(self) -> bool:
        if self._oar_unhealthy:
            return False
        return bool(shutil.which(self.claude_bin) or Path(self.claude_bin).exists())


@dataclass
class DirectModelAdapter:
    provider: str
    model: str
    api_key: str = field(repr=False)
    work_dir: Path
    session_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    history: list[dict[str, Any]] = field(default_factory=list)
    timeout_sec: float = 180.0

    @property
    def upstream_thread_id(self) -> str:
        return self.session_id

    def capabilities(self) -> dict[str, Any]:
        return {
            "adapter_kind": f"{self.provider}_messages_api",
            "streaming": False,
            "resume": True,
            "interrupt": False,
            "tool_calls": True,
            "tool_scope": "read_only",
        }

    def _post(self, url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        encoded = json.dumps(body).encode("utf-8")
        req = request.Request(url, data=encoded, headers=headers, method="POST")
        try:
            with request.urlopen(req, timeout=self.timeout_sec) as response:  # noqa: S310 - fixed provider URL.
                payload = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise _provider_error(
                self.provider.title(),
                "Check the local credential reference, network, and selected model.",
            ) from exc
        if not isinstance(payload, dict):
            raise _provider_error(self.provider.title(), "Select another healthy Agent endpoint.")
        return payload

    def start_turn(self, message: str, event_sink: EventSink) -> dict[str, Any]:
        event_sink("turn.started", {"upstream_turn_id": self.session_id})
        event_sink("agent.phase", {"label": f"正在连接 {self.provider.title()}"})
        prompt = _turn_prompt(message)
        messages: list[dict[str, Any]] = [*self.history, {"role": "user", "content": prompt}]
        raw_response = ""
        for _round in range(5):
            if self.provider == "anthropic":
                payload = self._post(
                    "https://api.anthropic.com/v1/messages",
                    {"model": self.model, "max_tokens": DIRECT_ANTHROPIC_MAX_TOKENS, "messages": messages, "tools": _read_only_tools("anthropic")},
                    {
                        "content-type": "application/json",
                        "x-api-key": self.api_key,
                        "anthropic-version": "2023-06-01",
                    },
                )
                content = payload.get("content")
                blocks = content if isinstance(content, list) else []
                raw_response = "".join(str(block.get("text") or "") for block in blocks if isinstance(block, dict) and block.get("type") == "text")
                if payload.get("stop_reason") == "max_tokens":
                    raise _provider_error(
                        "Anthropic",
                        "The response hit the output limit; retry, shorten the request, or select another model.",
                    )
                calls = [block for block in blocks if isinstance(block, dict) and block.get("type") == "tool_use"]
                if not calls:
                    break
                event_sink("agent.phase", {"label": f"{self.provider.title()} 正在检查项目上下文"})
                messages.append({"role": "assistant", "content": blocks})
                messages.append({"role": "user", "content": [{
                    "type": "tool_result",
                    "tool_use_id": str(call.get("id") or ""),
                    "content": _execute_read_only_tool(self.work_dir, str(call.get("name") or ""), call.get("input")),
                } for call in calls]})
            elif self.provider == "openai":
                payload = self._post(
                    "https://api.openai.com/v1/responses",
                    {"model": self.model, "input": messages, "tools": _read_only_tools("openai"), "tool_choice": "auto"},
                    {"content-type": "application/json", "authorization": f"Bearer {self.api_key}"},
                )
                output = payload.get("output")
                rows = output if isinstance(output, list) else []
                calls = [item for item in rows if isinstance(item, dict) and item.get("type") == "function_call"]
                raw_response = str(payload.get("output_text") or "") or "".join(
                    str(part.get("text") or "") for item in rows if isinstance(item, dict)
                    for part in item.get("content", []) if isinstance(part, dict) and part.get("type") == "output_text"
                )
                if not calls:
                    break
                event_sink("agent.phase", {"label": f"{self.provider.title()} 正在检查项目上下文"})
                messages.extend(rows)
                for call in calls:
                    try:
                        arguments = json.loads(str(call.get("arguments") or "{}"))
                    except json.JSONDecodeError:
                        arguments = {}
                    messages.append({
                        "type": "function_call_output",
                        "call_id": str(call.get("call_id") or ""),
                        "output": _execute_read_only_tool(self.work_dir, str(call.get("name") or ""), arguments),
                    })
            else:
                raise ValueError(f"unsupported direct model provider: {self.provider}")
        else:
            raise _provider_error(self.provider.title(), "The model exceeded the bounded read-only tool-call limit.")
        response = parse_agent_response(
            raw_response,
            protected_paths=[self.work_dir],
            team_plan_context=getattr(self, "team_plan_context", None),
        )
        self.history.extend([
            {"role": "user", "content": prompt},
            {"role": "assistant", "content": raw_response},
        ])
        event_sink("agent.phase", {"label": "正在整理回答"})
        event_sink("answer.delta", {"text": str(response.get("message") or "")})
        event_sink("answer.final", {"response": response})
        return response

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        del turn_id

    def close_session(self) -> None:
        return None

    def healthcheck(self) -> bool:
        return bool(self.api_key)


def direct_model_from_environment(
    *,
    provider: str,
    work_dir: Path,
    session_id: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> DirectModelAdapter:
    if provider == "anthropic":
        key_name = "ANTHROPIC_API_KEY"
        model = os.environ.get("LOOPX_ANTHROPIC_MODEL", "claude-sonnet-5-5")
    elif provider == "openai":
        key_name = "OPENAI_API_KEY"
        model = os.environ.get("LOOPX_OPENAI_MODEL", "gpt-6.1-sol")
    else:
        raise ValueError(f"unsupported direct model provider: {provider}")
    api_key = os.environ.get(key_name, "").strip()
    if not api_key:
        raise _provider_error(provider.title(), f"Set {key_name} in the LoopX Chat process environment.")
    return DirectModelAdapter(
        provider=provider,
        model=model,
        api_key=api_key,
        work_dir=work_dir.resolve(),
        session_id=session_id or uuid.uuid4().hex,
        history=list(history or []),
    )
