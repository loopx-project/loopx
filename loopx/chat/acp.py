"""ACP v1 Chat adapter with native OAR promotion for built-in ACP runtimes.

Known OAR ACP runtimes (``kimi``, ``opencode``, ``agy``/``antigravity``,
``qwen``, ``devin``, ``codebuddy``, ``qoder``, ``factory``/``droid``) run
directly on LoopX's persistent Node 24 ``OarSessionHost`` with live
``oar.prompt_stream`` streaming and native ``oar.abort``. Arbitrary
owner-configured ACP v1 stdio executables (such as ``kiro-cli acp``) use the
compact ACP v1 stdio fallback below.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
from typing import Any, Callable

from ..chat import (
    CHAT_REVIEW_CLOSE_TAG,
    CHAT_REVIEW_OPEN_TAG,
    VisibleResponseStreamFilter,
    _turn_prompt,
    parse_agent_response,
    redact_local_paths,
)
from ..chat_agent import (
    CodexChatAgentError,
    CodexChatTimeoutError,
    _host_tool_gate,
    _reader,
)
from ..hosts.oar_deadline import oar_timeout_ms
from ..hosts.oar_client import (
    OarHostError,
    OarSessionClient,
    default_oar_client,
    is_oar_root_event,
    oar_execution_engine_selected,
)

EventSink = Callable[[str, dict[str, Any]], None]
ACP_PROTOCOL_VERSION = 1
ACP_INITIALIZE_TIMEOUT_DEFAULT_SEC = 30.0
ACP_SESSION_STARTUP_TIMEOUT_DEFAULT_SEC = 45.0

_OAR_NATIVE_ACP_BINARIES: dict[str, str] = {
    "kimi": "kimi",
    "opencode": "opencode",
    "agy": "antigravity",
    "antigravity": "antigravity",
    "qwen": "qwen",
    "devin": "devin",
    "codebuddy": "codebuddy",
    "qoder": "qoder",
    "factory": "factory",
    "droid": "factory",
}


def _compact_label(value: Any, *, fallback: str) -> str:
    return " ".join(str(value or "").split())[:100].strip() or fallback


def resolve_oar_acp_runtime(command: tuple[str, ...]) -> str | None:
    if not command or command[1:] not in {("acp",), ("--acp",)}:
        # OAR owns protocol launch arguments. Preserve configured extra flags,
        # wrappers and subcommands through the original stdio command instead
        # of selecting a different invocation by executable basename alone.
        return None
    base = Path(command[0]).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".sh"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return _OAR_NATIVE_ACP_BINARIES.get(base)


@dataclass
class ACPStdioAdapter:
    process: subprocess.Popen[str] | None
    messages: "queue.Queue[dict[str, Any] | Exception]"
    session_id: str
    work_dir: Path
    agent_work_dir: Path
    agent_capabilities: dict[str, Any]
    session_config_options: dict[str, dict[str, Any]] = field(default_factory=dict)
    execution_mode: bool = False
    startup_timeout_sec: float = 30.0
    idle_timeout_sec: float | None = None
    hard_timeout_sec: float | None = None
    _graceful_exit_timeout_sec: float = 5.0
    next_request_id: int = 3
    current_request_id: int | None = None
    _oar_client: OarSessionClient | None = field(default=None, repr=False)
    _oar_session_key: str | None = field(default=None, repr=False)
    _oar_runtime_id: str | None = field(default=None, repr=False)
    _oar_unhealthy: bool = field(default=False, repr=False)
    _write_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _request_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _pending: list[dict[str, Any]] = field(default_factory=list, repr=False)

    @property
    def upstream_thread_id(self) -> str:
        return self.session_id

    @classmethod
    def _oar_session_config_options(cls, opened: dict[str, Any]) -> dict[str, dict[str, Any]]:
        """Project real OAR-observed ACP configuration and model/effort readbacks.

        Never echoes requested configuration values; only confirmed facts returned
        by the OAR session owner (`config_options`, `models`, `model`, `effort`)
        populate `session_config_options`.
        """
        options: dict[str, dict[str, Any]] = {}
        raw_config_options = opened.get("config_options")
        if isinstance(raw_config_options, list):
            options = cls._session_config_options({"configOptions": raw_config_options})

        raw_models = opened.get("models")
        if isinstance(raw_models, dict) and not any(
            opt.get("category") == "model" for opt in options.values()
        ) and "model" not in options:
            choices: list[dict[str, str]] = []
            raw_available = raw_models.get("availableModels")
            if isinstance(raw_available, list):
                for entry in raw_available:
                    if not isinstance(entry, dict):
                        continue
                    model_id = entry.get("modelId") or entry.get("id") or entry.get("value")
                    if isinstance(model_id, str) and model_id.strip() and len(model_id) <= 160:
                        val = model_id.strip()
                        choices.append({
                            "value": val,
                            "label": _compact_label(entry.get("name") or entry.get("label") or val, fallback=val),
                        })
            raw_current = raw_models.get("currentModelId")
            selected_model = raw_current.strip() if isinstance(raw_current, str) and len(raw_current.strip()) <= 160 else ""
            if choices or selected_model:
                options["model"] = {
                    "label": "Model",
                    "category": "model",
                    "selected": selected_model,
                    "options": choices,
                }

        cls._merge_oar_observed_values(
            options,
            observed_model=opened.get("model"),
            observed_effort=opened.get("effort"),
        )
        return options

    @staticmethod
    def _merge_oar_observed_values(
        options: dict[str, dict[str, Any]],
        *,
        observed_model: object = None,
        observed_effort: object = None,
    ) -> bool:
        changed = False
        if isinstance(observed_model, str) and observed_model.strip():
            clean_model = observed_model.strip()[:160]
            model_key = next(
                (key for key, opt in options.items() if opt.get("category") == "model"),
                "model" if "model" in options else None,
            )
            if model_key is not None:
                if options[model_key].get("selected") != clean_model:
                    options[model_key] = {**options[model_key], "selected": clean_model}
                    changed = True
            else:
                options["model"] = {
                    "label": "Model",
                    "category": "model",
                    "selected": clean_model,
                    "options": [{"value": clean_model, "label": clean_model}],
                }
                changed = True

        if isinstance(observed_effort, str) and observed_effort.strip():
            clean_effort = observed_effort.strip()[:160]
            effort_key = next(
                (key for key, opt in options.items() if opt.get("category") == "thought_level"),
                None,
            )
            if effort_key is not None:
                if options[effort_key].get("selected") != clean_effort:
                    options[effort_key] = {**options[effort_key], "selected": clean_effort}
                    changed = True
            else:
                options["reasoning_effort"] = {
                    "label": "Reasoning Effort",
                    "category": "thought_level",
                    "selected": clean_effort,
                    "options": [{"value": clean_effort, "label": clean_effort}],
                }
                changed = True
        return changed

    @classmethod
    def _start_via_oar(
        cls,
        *,
        runtime_id: str,
        resolved_executable: str,
        work_dir: Path,
        agent_work_dir: Path,
        resume_thread_id: str | None,
        startup_timeout_sec: float | None,
        idle_timeout_sec: float | None,
        hard_timeout_sec: float | None,
        execution_mode: bool,
        config_values: dict[str, str] | None,
        oar_client: OarSessionClient | None,
    ) -> "ACPStdioAdapter":
        client = oar_client or default_oar_client()
        params: dict[str, object] = {
            "runtimeId": runtime_id,
            "cwd": str(agent_work_dir),
            "permissionMode": "workspace_write" if execution_mode else "read_only",
            "executablePath": resolved_executable,
        }
        if resume_thread_id:
            params["resume"] = resume_thread_id
        if config_values:
            if config_values.get("model"):
                params["model"] = config_values["model"]
            if config_values.get("reasoning_effort"):
                params["effort"] = config_values["reasoning_effort"]
        try:
            opened = client.open_session(
                params,
                timeout=startup_timeout_sec or ACP_SESSION_STARTUP_TIMEOUT_DEFAULT_SEC,
            )
        except OarHostError as exc:
            if exc.code in {"oar_unsupported_session_option", "oar_model_confirmation_failed"}:
                summary = f"OAR ACP runtime '{runtime_id}' rejected the requested configuration: {exc}"
                raise CodexChatAgentError(
                    summary,
                    error_code="unsupported_configuration",
                    gate=_host_tool_gate(summary, "Choose a supported model and reasoning effort, then retry."),
                ) from exc
            raise cls._provider_error(
                f"OAR ACP runtime '{runtime_id}' could not start: {exc}",
                "Check the local agent binary and authentication, then retry.",
            ) from exc
        raw_agent_caps = opened.get("agent_capabilities")
        agent_caps: dict[str, Any] = dict(raw_agent_caps) if isinstance(raw_agent_caps, dict) else {}
        agent_caps.setdefault("loadSession", True)
        agent_caps["oar_runtime_id"] = runtime_id
        return cls(
            process=None,
            messages=queue.Queue(),
            session_id=str(opened.get("native_session_id") or opened["session_key"]),
            work_dir=work_dir,
            agent_work_dir=agent_work_dir,
            agent_capabilities=agent_caps,
            session_config_options=cls._oar_session_config_options(opened),
            execution_mode=execution_mode,
            startup_timeout_sec=startup_timeout_sec or ACP_INITIALIZE_TIMEOUT_DEFAULT_SEC,
            idle_timeout_sec=idle_timeout_sec,
            hard_timeout_sec=hard_timeout_sec,
            _oar_client=client,
            _oar_session_key=str(opened["session_key"]),
            _oar_runtime_id=runtime_id,
        )

    @classmethod
    def start(
        cls,
        *,
        command: tuple[str, ...],
        work_dir: Path,
        agent_work_dir: Path | None = None,
        resume_thread_id: str | None = None,
        startup_timeout_sec: float | None = None,
        idle_timeout_sec: float | None = None,
        hard_timeout_sec: float | None = None,
        execution_mode: bool = False,
        config_values: dict[str, str] | None = None,
        oar_client: OarSessionClient | None = None,
        allow_oar: bool = True,
    ) -> "ACPStdioAdapter":
        if not command:
            raise ValueError("ACP command is required")
        executable = command[0]
        resolved = executable if Path(executable).is_absolute() else shutil.which(executable)
        if not resolved:
            raise cls._provider_error(
                "ACP Agent executable is unavailable.",
                "Check the owner-local Agent endpoint command, then retry.",
            )
        resolved_work = work_dir.expanduser().resolve()
        resolved_agent_work = agent_work_dir or resolved_work

        oar_runtime = resolve_oar_acp_runtime(command) if allow_oar else None
        if oar_runtime is not None and (oar_client is not None or oar_execution_engine_selected()):
            return cls._start_via_oar(
                runtime_id=oar_runtime,
                resolved_executable=str(resolved),
                work_dir=resolved_work,
                agent_work_dir=resolved_agent_work,
                resume_thread_id=resume_thread_id,
                startup_timeout_sec=startup_timeout_sec,
                idle_timeout_sec=idle_timeout_sec,
                hard_timeout_sec=hard_timeout_sec,
                execution_mode=execution_mode,
                config_values=config_values,
                oar_client=oar_client,
            )

        argv = (str(resolved), *command[1:])
        try:
            process = subprocess.Popen(
                argv,
                cwd=str(resolved_work),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise cls._provider_error(
                "ACP Agent could not start.",
                "Check the owner-local endpoint and its authentication, then retry.",
            ) from exc
        messages: "queue.Queue[dict[str, Any] | Exception]" = queue.Queue()
        assert process.stdout is not None
        threading.Thread(
            target=_reader,
            args=(process.stdout, messages),
            kwargs={"eof_message": "ACP stdio stream closed"},
            daemon=True,
        ).start()
        init_timeout = ACP_INITIALIZE_TIMEOUT_DEFAULT_SEC if startup_timeout_sec is None else startup_timeout_sec
        adapter = cls(
            process=process,
            messages=messages,
            session_id="",
            work_dir=resolved_work,
            agent_work_dir=resolved_agent_work,
            agent_capabilities={},
            execution_mode=execution_mode,
            startup_timeout_sec=init_timeout,
            idle_timeout_sec=idle_timeout_sec,
            hard_timeout_sec=hard_timeout_sec,
        )
        try:
            initialized = adapter._request(
                "initialize",
                {
                    "protocolVersion": ACP_PROTOCOL_VERSION,
                    "clientCapabilities": {
                        "fs": {"readTextFile": False, "writeTextFile": False},
                        "terminal": False,
                    },
                    "clientInfo": {"name": "loopx-chat", "title": "LoopX Chat", "version": "0.1.0"},
                },
                request_id=1,
                timeout_sec=init_timeout,
            )
            if int(initialized.get("protocolVersion") or 0) != ACP_PROTOCOL_VERSION:
                raise adapter._runtime_error("ACP Agent selected an unsupported protocol version.")
            caps = initialized.get("agentCapabilities")
            adapter.agent_capabilities = caps if isinstance(caps, dict) else {}
            adapter._notify("initialized", {})
            sess_timeout = ACP_SESSION_STARTUP_TIMEOUT_DEFAULT_SEC if startup_timeout_sec is None else startup_timeout_sec
            session_params = {"cwd": str(adapter.agent_work_dir), "mcpServers": []}
            if resume_thread_id:
                scaps = adapter.agent_capabilities.get("sessionCapabilities")
                scaps = scaps if isinstance(scaps, dict) else {}
                if isinstance(scaps.get("resume"), dict):
                    result = adapter._request("session/resume", {**session_params, "sessionId": resume_thread_id}, request_id=2, timeout_sec=sess_timeout)
                elif bool(adapter.agent_capabilities.get("loadSession")):
                    result = adapter._request("session/load", {**session_params, "sessionId": resume_thread_id}, request_id=2, timeout_sec=sess_timeout)
                else:
                    raise adapter._runtime_error("ACP Agent does not support session recovery.")
                selected = str(result.get("sessionId") or resume_thread_id)
                if selected != resume_thread_id:
                    raise adapter._runtime_error("ACP Agent resumed an unexpected session.")
                adapter.session_id = selected
            else:
                result = adapter._request("session/new", session_params, request_id=2, timeout_sec=sess_timeout)
                adapter.session_id = str(result.get("sessionId") or "")
                if not adapter.session_id:
                    raise adapter._runtime_error("ACP Agent did not return a session id.")
            adapter.session_config_options = adapter._session_config_options(result)
            if config_values and not resume_thread_id:
                adapter.set_config_values(config_values)
            return adapter
        except Exception:
            adapter._terminate()
            raise

    @staticmethod
    def _provider_error(summary: str, next_action: str) -> CodexChatAgentError:
        return CodexChatAgentError(
            summary, error_code="provider_unavailable", gate=_host_tool_gate(summary, next_action),
        )

    def _runtime_error(self, summary: str, *, error_code: str = "transport_disconnected") -> CodexChatAgentError:
        return CodexChatAgentError(
            summary,
            error_code=error_code,
            gate=_host_tool_gate(summary, "Check the owner-local ACP endpoint, then retry or start a new session."),
        )

    def capabilities(self) -> dict[str, Any]:
        scaps = self.agent_capabilities.get("sessionCapabilities")
        scaps = scaps if isinstance(scaps, dict) else {}
        return {
            "adapter_kind": "acp",
            "protocol_version": ACP_PROTOCOL_VERSION,
            "streaming": True,
            "resume": bool(self.agent_capabilities.get("loadSession")) or isinstance(scaps.get("resume"), dict),
            "interrupt": True,
            "tool_calls": True,
            **({"oar_runtime_id": self._oar_runtime_id} if self._oar_runtime_id else {}),
        }

    @staticmethod
    def _session_config_options(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
        raw = result.get("configOptions")
        if not isinstance(raw, list):
            return {}
        options: dict[str, dict[str, Any]] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            config_id = str(item.get("id") or "")
            if not config_id.strip() or len(config_id) > 80 or item.get("type", "select") != "select":
                continue
            choices: list[dict[str, str]] = []
            raw_options = item.get("options")
            for entry in (raw_options if isinstance(raw_options, list) else []):
                nested = entry.get("options") if isinstance(entry, dict) else None
                candidates = nested if isinstance(nested, list) else [entry]
                for choice in candidates:
                    if not isinstance(choice, dict):
                        continue
                    value = choice.get("value")
                    if isinstance(value, str) and value and len(value) <= 160:
                        choices.append({"value": value, "label": _compact_label(choice.get("name") or choice.get("label") or value, fallback=value)})
            selected = str(item.get("currentValue") or item.get("value") or "")
            options[config_id] = {
                "label": _compact_label(item.get("name") or item.get("label") or config_id, fallback=config_id),
                "category": str(item.get("category") or ""),
                "selected": selected if len(selected) <= 160 else "",
                "options": choices,
            }
        return options

    def model_options(self) -> dict[str, Any] | None:
        return self._categorized_option("model", fallback_id="model")

    def reasoning_options(self) -> dict[str, Any] | None:
        return self._categorized_option("thought_level")

    def _categorized_option(self, category: str, *, fallback_id: str | None = None) -> dict[str, Any] | None:
        for config_id, option in self.session_config_options.items():
            if option["category"] == category:
                return {"id": config_id, "label": option["label"], "selected": option["selected"], "options": option["options"]}
        if fallback_id in self.session_config_options:
            option = self.session_config_options[fallback_id]
            return {"id": fallback_id, "label": option["label"], "selected": option["selected"], "options": option["options"]}
        return None

    @property
    def model_settings(self) -> dict[str, str | None]:
        reasoning = self.reasoning_options()
        return {"agent_reasoning_effort": reasoning["selected"] or None if reasoning else None}

    @property
    def current_model_id(self) -> str | None:
        model = self.model_options()
        return (str(model["selected"]) or None) if model else None

    def set_config_values(self, values: dict[str, str]) -> None:
        for config_id, value in values.items():
            if config_id == "model":
                model = self.model_options()
                config_id = str(model["id"]) if model else config_id
            elif config_id == "reasoning_effort":
                reasoning = self.reasoning_options()
                if reasoning is None:
                    raise self._runtime_error("ACP Agent does not offer reasoning choices.", error_code="unsupported_configuration")
                config_id = str(reasoning["id"])
            known = self.session_config_options.get(config_id)
            if known is None:
                raise self._runtime_error("ACP Agent does not offer the selected configuration.", error_code="unsupported_configuration")
            if value not in {str(item["value"]) for item in known["options"]}:
                raise self._runtime_error("ACP Agent rejected an unavailable configuration value.", error_code="unsupported_configuration")
            result = self._request(
                "session/set_config_option",
                {"sessionId": self.session_id, "configId": config_id, "type": "id", "value": value},
                timeout_sec=self.startup_timeout_sec,
            )
            self.session_config_options = self._session_config_options(result)
            if self.session_config_options.get(config_id, {}).get("selected") != value:
                raise self._runtime_error("ACP Agent did not confirm the requested configuration.", error_code="unsupported_configuration")

    def _write(self, payload: dict[str, Any]) -> None:
        if self.process is None or self.process.stdin is None:
            raise self._runtime_error("ACP Agent input stream is closed.")
        try:
            with self._write_lock:
                self.process.stdin.write(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
                self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise self._runtime_error("ACP Agent input stream closed unexpectedly.") from exc

    def _notify(self, method: str, params: dict[str, Any]) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params})

    def _respond_to_agent_request(self, message: dict[str, Any]) -> None:
        request_id, method = message.get("id"), str(message.get("method") or "")
        if request_id is None or not method:
            return
        if method == "session/request_permission":
            self._write({"jsonrpc": "2.0", "id": request_id, "result": {"outcome": {"outcome": "cancelled"}}})
            return
        self._write({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "LoopX Chat does not expose client host tools."}})

    def _next_message(self, timeout_sec: float) -> dict[str, Any]:
        try:
            message = self.messages.get(timeout=max(0.01, timeout_sec))
        except queue.Empty as exc:
            raise TimeoutError("ACP Agent response wait expired") from exc
        if isinstance(message, EOFError):
            raise self._runtime_error("ACP Agent closed its stdio stream.")
        if isinstance(message, Exception):
            raise self._runtime_error("ACP Agent returned an unreadable stdio message.")
        return message

    def _request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        request_id: int | None = None,
        timeout_sec: float | None,
        on_notification: Callable[[dict[str, Any]], None] | None = None,
        on_activity: Callable[[], None] | None = None,
        idle_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        with self._request_lock:
            selected_id = request_id if request_id is not None else self.next_request_id
            if request_id is None:
                self.next_request_id += 1
            self.current_request_id = selected_id
            self._write({"jsonrpc": "2.0", "id": selected_id, "method": method, "params": params})
            deadline = time.monotonic() + timeout_sec if timeout_sec is not None else float("inf")
            idle_deadline = time.monotonic() + idle_timeout_sec if idle_timeout_sec is not None else deadline
            pending, self._pending = self._pending, []
            try:
                while True:
                    remaining = min(deadline, idle_deadline) - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"ACP Agent timed out during {method}")
                    if pending:
                        message = pending.pop(0)
                    else:
                        try:
                            message = self._next_message(min(0.5, remaining))
                        except TimeoutError:
                            continue
                    if on_activity is not None:
                        on_activity()
                    if idle_timeout_sec is not None:
                        idle_deadline = time.monotonic() + idle_timeout_sec
                    if message.get("id") == selected_id and not message.get("method"):
                        if message.get("error"):
                            raise self._runtime_error(f"ACP Agent rejected {method}.", error_code="protocol_error")
                        result = message.get("result")
                        return result if isinstance(result, dict) else {}
                    if message.get("id") is not None and message.get("method"):
                        self._respond_to_agent_request(message)
                        continue
                    if on_notification is not None:
                        on_notification(message)
            finally:
                self.current_request_id = None

    def _raise_for_oar_outcome(self, res: dict[str, Any]) -> None:
        run_kind = str(res.get("kind") or "")
        raw_outcome = res.get("outcome")
        outcome: dict[str, Any] = raw_outcome if isinstance(raw_outcome, dict) else {}
        raw_failure = res.get("loopx_failure")
        loopx_failure: dict[str, Any] = raw_failure if isinstance(raw_failure, dict) else {}

        if run_kind == "rejected":
            reason = str(res.get("reason") or res.get("code") or "prompt rejected").strip()
            raise self._runtime_error(f"ACP Agent rejected prompt: {reason}", error_code="protocol_error")

        if outcome.get("kind") == "failed":
            failure_class = str(outcome.get("failure") or loopx_failure.get("failure_class") or "")
            failure_kind = str(loopx_failure.get("failure_kind") or "")
            reason = str(outcome.get("reason") or loopx_failure.get("reason") or "").strip()
            label = failure_class or failure_kind or "error"
            detail = f"ACP Agent turn failed ({label}): {reason}" if reason else f"ACP Agent turn failed ({label})."
            if (
                failure_class == "runtime_exited"
                or failure_kind == "transport_lost"
                or loopx_failure.get("session_invalidated") is True
            ):
                self._oar_unhealthy = True
                raise self._runtime_error(detail, error_code="transport_disconnected")
            if failure_class == "auth" or failure_kind == "auth_failed":
                raise self._provider_error(detail, "Check the owner-local ACP agent authentication, then retry.")
            if failure_class == "rate_limited" or failure_kind == "rate_limited":
                raise CodexChatAgentError(
                    detail,
                    error_code="rate_limited",
                    gate=_host_tool_gate(detail, "Wait briefly and retry in the same session."),
                )
            if failure_class in {"quota", "billing"} or failure_kind == "quota_exhausted":
                raise CodexChatAgentError(
                    detail,
                    error_code="quota_exhausted",
                    gate=_host_tool_gate(detail, "Check account quota or select another healthy Agent endpoint."),
                )
            if failure_class in {"overloaded", "provider"} or failure_kind == "provider_overloaded":
                raise self._provider_error(detail, "Retry in the same session or select another healthy Agent endpoint.")
            if failure_class in {
                "model_unavailable",
                "input_too_large",
                "model_refused",
                "invalid_request",
                "output_schema",
            } or failure_kind == "contract_rejected":
                raise self._runtime_error(detail, error_code="protocol_error")
            raise self._runtime_error(detail, error_code="provider_unavailable")

        if run_kind == "interrupted" or outcome.get("kind") in {"aborted", "interrupted"}:
            raise self._runtime_error("ACP Agent turn was interrupted.", error_code="interrupted")
        if run_kind == "handled" or outcome.get("kind") != "completed":
            raise self._runtime_error("ACP Agent did not complete a model turn.", error_code="protocol_error")

    def _start_turn_via_oar(self, message: str, event_sink: EventSink) -> dict[str, Any]:
        assert self._oar_client is not None and self._oar_session_key is not None
        event_sink("turn.started", {"upstream_turn_id": self.session_id})
        event_sink("agent.phase", {"label": f"正在连接 {self._oar_runtime_id or 'ACP'} Agent"})
        parts: list[str] = []
        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir, self.agent_work_dir])
        visible_delta_count = 0

        def on_event(event: dict[str, object]) -> None:
            nonlocal visible_delta_count
            if not is_oar_root_event(event, self.session_id):
                return
            kind = str(event.get("kind") or "")
            if kind == "model":
                if self._merge_oar_observed_values(self.session_config_options, observed_model=event.get("model")):
                    event_sink("agent.model_config", {"model_id": self.current_model_id, **self.model_settings})
            elif kind == "effort":
                if self._merge_oar_observed_values(self.session_config_options, observed_effort=event.get("effort")):
                    event_sink("agent.model_config", {"model_id": self.current_model_id, **self.model_settings})
            elif kind == "text_delta":
                chunk = str(event.get("text") or "")
                parts.append(chunk)
                visible = display_filter.feed(chunk)
                if visible:
                    visible_delta_count += 1
                    event_sink("answer.delta", {"text": visible})
            elif kind == "reasoning":
                event_sink("agent.phase", {"label": "ACP Agent 正在分析"})
            elif kind == "tool_call_started":
                title = _compact_label(
                    redact_local_paths(str(event.get("name") or ""), protected_paths=[self.work_dir, self.agent_work_dir]),
                    fallback="正在使用工具",
                )
                event_sink("agent.phase", {"label": title})

        prompt_payload: dict[str, object] = {
            "sessionKey": self._oar_session_key,
            "input": _turn_prompt(message, execution_mode=self.execution_mode),
        }
        if self.hard_timeout_sec is not None:
            prompt_payload["timeoutMs"] = oar_timeout_ms(self.hard_timeout_sec)
        started_at = time.monotonic()
        stream_timeout = self.hard_timeout_sec + 15.0 if self.hard_timeout_sec is not None else None
        try:
            res = self._oar_client.prompt_stream(
                prompt_payload,
                on_event=on_event,
                timeout=stream_timeout,
                idle_timeout=self.idle_timeout_sec,
            )
        except OarHostError as exc:
            if exc.code == "oar_prompt_timeout" or exc.failure_kind == "executor_timeout":
                # The streaming client has already handled cancellation for this turn.
                hard_expired = self.hard_timeout_sec is not None and time.monotonic() - started_at >= self.hard_timeout_sec
                error_code = "hard_timeout" if hard_expired else "idle_timeout"
                summary = "ACP Chat turn reached its hard time limit." if hard_expired else "ACP Chat turn stopped producing activity."
                raise CodexChatTimeoutError(
                    summary, error_code=error_code,
                    gate=_host_tool_gate(summary, "Interrupt the turn or retry in the same session."),
                ) from exc
            if exc.code in {"oar_session_not_found", "oar_session_unavailable", "oar_session_archived"} or exc.failure_kind == "transport_lost":
                self._oar_unhealthy = True
            raise self._runtime_error(f"ACP Agent failed: {exc}") from exc

        if self._merge_oar_observed_values(
            self.session_config_options,
            observed_model=res.get("model"),
            observed_effort=res.get("effort"),
        ):
            event_sink("agent.model_config", {"model_id": self.current_model_id, **self.model_settings})

        if res.get("kind") == "interrupted" and res.get("interrupted_by") == "timeout":
            summary = "ACP Chat turn reached its hard time limit."
            raise CodexChatTimeoutError(
                summary, error_code="hard_timeout",
                gate=_host_tool_gate(summary, "Interrupt the turn or retry in the same session."),
            )
        self._raise_for_oar_outcome(res)

        raw_response = "".join(parts) or str(res.get("text") or "")
        if not parts and raw_response:
            visible = display_filter.feed(raw_response)
            if visible:
                visible_delta_count += 1
                event_sink("answer.delta", {"text": visible})
        return self._finalize_turn(raw_response, display_filter, visible_delta_count, event_sink)

    def _finalize_turn(
        self,
        raw_response: str,
        display_filter: VisibleResponseStreamFilter,
        visible_delta_count: int,
        event_sink: EventSink,
    ) -> dict[str, Any]:
        visible_tail = display_filter.finish()
        if visible_tail:
            visible_delta_count += 1
            event_sink("answer.delta", {"text": visible_tail})
        response = parse_agent_response(
            raw_response,
            protected_paths=[self.work_dir, self.agent_work_dir],
            team_plan_context=getattr(self, "team_plan_context", None),
        )
        if CHAT_REVIEW_OPEN_TAG not in raw_response or CHAT_REVIEW_CLOSE_TAG not in raw_response:
            event_sink("protocol.warning", {"error_code": "missing_review_envelope"})
        if visible_delta_count == 0:
            event_sink("answer.delta", {"text": str(response.get("message") or "")})
        event_sink("answer.final", {"response": response})
        return response

    def start_turn(self, message: str, event_sink: EventSink) -> dict[str, Any]:
        if self._oar_session_key is not None:
            return self._start_turn_via_oar(message, event_sink)
        event_sink("turn.started", {"upstream_turn_id": self.session_id})
        event_sink("agent.phase", {"label": "正在连接 ACP Agent"})
        parts: list[str] = []
        display_filter = VisibleResponseStreamFilter(protected_paths=[self.work_dir, self.agent_work_dir])
        visible_delta_count = 0
        started_at = time.monotonic()

        def on_notification(payload: dict[str, Any]) -> None:
            nonlocal visible_delta_count
            if payload.get("method") != "session/update":
                return
            params = payload.get("params")
            if not isinstance(params, dict) or str(params.get("sessionId") or "") != self.session_id:
                return
            update = params.get("update")
            if not isinstance(update, dict):
                return
            kind = str(update.get("sessionUpdate") or "")
            if kind == "config_option_update":
                self.session_config_options = self._session_config_options(update)
                event_sink("agent.model_config", {"model_id": self.current_model_id, **self.model_settings})
            elif kind == "agent_message_chunk":
                content = update.get("content")
                if isinstance(content, dict) and content.get("type") == "text":
                    chunk = str(content.get("text") or "")
                    parts.append(chunk)
                    visible = display_filter.feed(chunk)
                    if visible:
                        visible_delta_count += 1
                        event_sink("answer.delta", {"text": visible})
            elif kind == "agent_thought_chunk":
                event_sink("agent.phase", {"label": "ACP Agent 正在分析"})
            elif kind in {"tool_call", "tool_call_update"}:
                title = _compact_label(
                    redact_local_paths(str(update.get("title") or ""), protected_paths=[self.work_dir, self.agent_work_dir]),
                    fallback="正在使用工具",
                )
                event_sink("agent.phase", {"label": title})
            elif kind == "plan":
                event_sink("agent.phase", {"label": "ACP Agent 已更新计划"})

        request_id = self.next_request_id
        self.next_request_id += 1
        try:
            self._request(
                "session/prompt",
                {"sessionId": self.session_id, "prompt": [{"type": "text", "text": _turn_prompt(message, execution_mode=self.execution_mode)}]},
                request_id=request_id,
                timeout_sec=self.hard_timeout_sec,
                idle_timeout_sec=self.idle_timeout_sec,
                on_notification=on_notification,
            )
        except TimeoutError as exc:
            elapsed = time.monotonic() - started_at
            error_code = "hard_timeout" if self.hard_timeout_sec is not None and elapsed >= self.hard_timeout_sec else "idle_timeout"
            summary = "ACP Chat turn reached its hard time limit." if error_code == "hard_timeout" else "ACP Chat turn stopped producing activity."
            raise CodexChatTimeoutError(
                summary, error_code=error_code,
                gate=_host_tool_gate(summary, "Interrupt the turn or retry in the same session."),
            ) from exc
        return self._finalize_turn("".join(parts), display_filter, visible_delta_count, event_sink)

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        del turn_id
        if self._oar_client is not None and self._oar_session_key is not None:
            try:
                self._oar_client.abort(self._oar_session_key)
            except Exception:
                pass
            return
        if self.session_id and self.process is not None and self.process.poll() is None:
            self._notify("session/cancel", {"sessionId": self.session_id})

    def close_session(self) -> None:
        if self._oar_client is not None and self._oar_session_key is not None:
            key = self._oar_session_key
            self._oar_session_key = None
            try:
                self._oar_client.close_session(key, existing_host_only=True)
            except Exception:
                pass
            return
        if self.current_request_id is not None:
            try:
                self.interrupt_turn()
            except Exception:
                pass
            self._terminate()
            return
        scaps = self.agent_capabilities.get("sessionCapabilities")
        scaps = scaps if isinstance(scaps, dict) else {}
        if self.session_id and isinstance(scaps.get("close"), dict) and self.process is not None and self.process.poll() is None:
            try:
                self._request("session/close", {"sessionId": self.session_id}, timeout_sec=min(2.0, self.startup_timeout_sec))
            except Exception:
                pass
        self._terminate()

    def _terminate(self) -> None:
        if self.process is None or self.process.poll() is not None:
            return
        try:
            if self.process.stdin is not None and not self.process.stdin.closed:
                self.process.stdin.close()
        except Exception:
            pass
        try:
            self.process.wait(timeout=self._graceful_exit_timeout_sec)
            return
        except subprocess.TimeoutExpired:
            pass
        self.process.terminate()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=2)

    def healthcheck(self) -> bool:
        if self._oar_session_key is not None:
            return not self._oar_unhealthy
        return self.process is not None and self.process.poll() is None
