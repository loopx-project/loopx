"""Isolated legacy ``codex exec`` compatibility fallback and failure parser.

Production Codex CLI turns run through LoopX's persistent ``OarSessionHost``
(``codex_cli._run_codex_via_oar``). This module retains only the compatibility
execution path for ``LOOPX_EXECUTION_ENGINE=legacy`` rollback, Python test
shims, and historical rollout/checkpoint error-code classification.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from ..goals.first_party_host_admission import FirstPartyHostGoalAdmission
from .codex_input_trace import capture_codex_input_source
from .codex_sessions import _valid_session_id
from .host_failure import BuiltInHostError
from .host_process_transport import (
    HostOutputLines,
    HostProcessInterruptionUnconfirmed,
    run_host_process,
)

OUTPUT_DRAIN_TIMEOUT_SECONDS = 2.0
SESSION_INVALIDATING_FAILURE_CATEGORIES = frozenset(
    {
        "model_requires_newer_codex",
        "output_schema_rejected",
        "session_missing",
    }
)
_FAILURE_KINDS = {
    "auth_failed": "auth_failed",
    "model_requires_newer_codex": "contract_rejected",
    "output_schema_rejected": "contract_rejected",
    "provider_capacity": "provider_capacity",
    "provider_overloaded": "provider_overloaded",
    "quota_exhausted": "quota_exhausted",
    "rate_limited": "rate_limited",
    "session_missing": "session_missing",
    "unknown": "unknown",
}
_SESSION_RESUMABLE_FAILURE_CATEGORIES = frozenset(
    {"provider_capacity", "provider_overloaded", "rate_limited"}
)
_STRUCTURED_FAILURE_CATEGORIES = {
    "-32001": "provider_overloaded",
    "authentication_failed": "auth_failed",
    "insufficient_quota": "quota_exhausted",
    "invalid_api_key": "auth_failed",
    "invalid_json_schema": "output_schema_rejected",
    "model_at_capacity": "provider_capacity",
    "output_schema_rejected": "output_schema_rejected",
    "quota_exceeded": "quota_exhausted",
    "rate_limit_exceeded": "rate_limited",
    "rate_limited": "rate_limited",
    "server_is_overloaded": "provider_overloaded",
    "server_overloaded": "provider_overloaded",
    "serveroverloaded": "provider_overloaded",
    "session_not_found": "session_missing",
    "slow_down": "provider_overloaded",
    "thread_not_found": "session_missing",
    "too_many_requests": "rate_limited",
    "unauthorized": "auth_failed",
    "usage_not_included": "quota_exhausted",
    "usagelimitexceeded": "quota_exhausted",
}
_STRUCTURED_HTTP_STATUS_CATEGORIES = {
    401: "auth_failed",
    429: "rate_limited",
    503: "provider_overloaded",
}
_FAILURE_CATEGORY_PRIORITY = {
    "unknown": 0,
    "session_missing": 1,
    "model_requires_newer_codex": 1,
    "output_schema_rejected": 1,
    "auth_failed": 1,
    "quota_exhausted": 1,
    "rate_limited": 2,
    "provider_capacity": 3,
    "provider_overloaded": 3,
}


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def codex_cli_event_session_id(event: Mapping[str, Any]) -> str | None:
    if event.get("type") not in {"thread.started", "thread_started"}:
        return None
    for candidate in (
        event.get("thread_id"),
        event.get("threadId"),
        event.get("session_id"),
        _mapping(event.get("thread")).get("id"),
    ):
        session_id = _valid_session_id(candidate)
        if session_id:
            return session_id
    return None


def codex_cli_session_id_from_jsonl(value: str) -> str | None:
    """Return the first opaque Codex thread id from an exec JSONL stream."""
    for line in value.splitlines():
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, Mapping):
            if session_id := codex_cli_event_session_id(event):
                return session_id
    return None


def _diagnostic_failure_category(line: str) -> str | None:
    text = line.lower().replace("\u2019", "'")
    if any(
        marker in text
        for marker in (
            "selected model is at capacity",
            "model is at capacity",
            "provider is at capacity",
        )
    ):
        return "provider_capacity"
    if any(
        marker in text
        for marker in (
            "server overloaded",
            "server is overloaded",
            "service overloaded",
            "service is overloaded",
        )
    ):
        return "provider_overloaded"
    if "requires a newer version of codex" in text:
        return "model_requires_newer_codex"
    if "invalid_json_schema" in text or ("output schema" in text and "invalid" in text):
        return "output_schema_rejected"
    if any(
        marker in text
        for marker in ("unauthorized", "authentication failed", "login required")
    ):
        return "auth_failed"
    if any(
        marker in text
        for marker in (
            "quota exceeded",
            "exceeded your current quota",
            "check your plan and billing",
            "usage is not included",
            "you've hit your usage limit",
            "upgrade to plus",
        )
    ):
        return "quota_exhausted"
    if any(marker in text for marker in ("rate limit", "too many requests")):
        return "rate_limited"
    if "session" in text and "not found" in text:
        return "session_missing"
    return None


def _structured_failure_category(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return _STRUCTURED_FAILURE_CATEGORIES.get(str(value).strip().lower())


def _meaningful_structured_value(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return False
    return bool(str(value).strip())


def _structured_http_status_category(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return _STRUCTURED_HTTP_STATUS_CATEGORIES.get(status)


def _codex_error_info_values(container: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(
        container.get(field)
        for field in ("codex_error_info", "codexErrorInfo")
        if container.get(field) is not None
    )


def _codex_error_info_category(value: Any) -> tuple[str | None, bool]:
    if _meaningful_structured_value(value):
        return _structured_failure_category(value), True
    if not isinstance(value, Mapping) or not value:
        return None, False
    if len(value) != 1:
        return None, True
    variant, details = next(iter(value.items()))
    category = _structured_failure_category(variant)
    if category is not None:
        return category, True
    detail = _mapping(details)
    for field in ("httpStatusCode", "http_status_code", "statusCode", "status_code"):
        if field in detail:
            return _structured_http_status_category(detail.get(field)), True
    return None, True


def _event_error_containers(event: Mapping[str, Any]) -> tuple[dict[str, Any], ...]:
    error = _mapping(event.get("error"))
    response_error = _mapping(_mapping(event.get("response")).get("error"))
    params = _mapping(event.get("params"))
    params_error = _mapping(params.get("error"))
    turn_error = _mapping(_mapping(params.get("turn")).get("error"))
    return tuple(
        container
        for container in (error, response_error, params_error, turn_error)
        if container
    )


def _is_failure_event(
    event: Mapping[str, Any],
    error_containers: tuple[dict[str, Any], ...],
) -> bool:
    event_type = str(event.get("type") or "")
    method = str(event.get("method") or "")
    if event_type in {"error", "response.failed", "turn.failed", "turn_failed"} or method == "error":
        return True
    if method == "turn/completed":
        turn = _mapping(_mapping(event.get("params")).get("turn"))
        return str(turn.get("status") or "").lower() == "failed" and bool(error_containers)
    return (
        not event_type
        and not method
        and "id" in event
        and isinstance(event.get("error"), Mapping)
    )


def _select_failure_category(categories: list[str]) -> str | None:
    if not categories:
        return None
    return min(
        categories,
        key=lambda category: (_FAILURE_CATEGORY_PRIORITY.get(category, 99), category),
    )


def _event_failure_categories(event: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return exact structured and fallback diagnostic classes separately."""
    error_containers = _event_error_containers(event)
    if not _is_failure_event(event, error_containers):
        return None, None

    code_categories: list[str] = []
    for container in (event, *error_containers):
        for field in ("code", "error_code", "errorCode"):
            candidate = container.get(field)
            if _meaningful_structured_value(candidate):
                code_categories.append(_structured_failure_category(candidate) or "unknown")
    if code_categories:
        return _select_failure_category(code_categories), None

    info_present = False
    info_categories: list[str] = []
    for container in (event, *error_containers):
        for candidate in _codex_error_info_values(container):
            category, present = _codex_error_info_category(candidate)
            info_present = info_present or present
            if category is not None:
                info_categories.append(category)
    if info_categories:
        return _select_failure_category(info_categories), None
    if info_present:
        return "unknown", None

    type_categories = [
        category
        for container in error_containers
        if _meaningful_structured_value(container.get("type"))
        and (category := _structured_failure_category(container.get("type"))) is not None
    ]
    if type_categories:
        return _select_failure_category(type_categories), None

    status_categories = [
        category
        for container in (event, *error_containers)
        for field in ("httpStatusCode", "http_status_code", "statusCode", "status_code")
        if field in container
        and (category := _structured_http_status_category(container.get(field))) is not None
    ]
    if status_categories:
        return _select_failure_category(status_categories), None

    for container in (event, *error_containers):
        for field in ("message", "detail"):
            candidate = container.get(field)
            if isinstance(candidate, str):
                category = _diagnostic_failure_category(candidate)
                if category is not None:
                    return None, category
    return None, None


def _event_failure_category(event: Mapping[str, Any]) -> str | None:
    """Classify one error event without retaining its provider prose."""
    structured, diagnostic = _event_failure_categories(event)
    return structured or diagnostic


class CodexFailureObservation:
    """Reduce native error frames without retaining provider text or tool output."""

    def __init__(self) -> None:
        self.structured: set[str] = set()
        self.diagnostics: set[str] = set()

    def observe_event(self, event: Mapping[str, Any]) -> None:
        structured, diagnostic = _event_failure_categories(event)
        if structured:
            self.structured.add(structured)
        if diagnostic:
            self.diagnostics.add(diagnostic)

    def observe_stdout(self, line: str) -> bool:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return False
        if not isinstance(event, Mapping):
            return False
        self.observe_event(event)
        return True

    def observe_stderr(self, line: str) -> None:
        if category := _diagnostic_failure_category(line):
            self.diagnostics.add(category)

    def category(self, *, complete: bool = True) -> str:
        if not complete:
            return "unknown"
        return (
            _select_failure_category(list(self.structured))
            or _select_failure_category(list(self.diagnostics))
            or "exit_nonzero"
        )

    def failure_kind(self, *, complete: bool = True) -> str:
        return _FAILURE_KINDS.get(self.category(complete=complete), "unknown")


def _codex_command(
    *,
    codex_bin: str,
    project: Path,
    schema_path: Path | None,
    output_path: Path | None,
    sandbox: str,
    model: str | None,
    reasoning_effort: str | None,
    session_id: str | None,
    mcp_server: Mapping[str, Any] | None,
    mcp_turn_environment: Mapping[str, str],
    write_directory: Path | None = None,
    mcp_config_args_fn: Callable[..., list[str]] | None = None,
) -> list[str]:
    if mcp_config_args_fn is None:
        from .codex_cli import _codex_mcp_config_arguments

        mcp_config_args_fn = _codex_mcp_config_arguments
    if write_directory is not None:
        profile = f"loopx_{os.urandom(16).hex()}"
        rule = f'{{{json.dumps(str(write_directory), ensure_ascii=False)}="write"}}'
        sandbox_arguments = [
            "--strict-config", "--ignore-rules",
            "-c", f'permissions.{profile}={{extends=":read-only",filesystem={rule},network={{enabled=false}}}}',
            "-c", f'default_permissions="{profile}"',
            "-c", 'approval_policy="never"',
        ]
    elif session_id:
        sandbox_arguments = ["-c", f'sandbox_mode="{sandbox}"']
    else:
        sandbox_arguments = ["--sandbox", sandbox]
    if session_id:
        command = [
            codex_bin, "exec", "--skip-git-repo-check",
            "-C", str(project), "resume", *sandbox_arguments, "--json",
        ]
    else:
        command = [
            codex_bin, "exec", "--skip-git-repo-check",
            *sandbox_arguments, "-C", str(project), "--json",
        ]
    if schema_path is not None:
        command.extend(["--output-schema", str(schema_path)])
    if output_path is not None:
        command.extend(["--output-last-message", str(output_path)])
    if model:
        command.extend(["--model", model])
    if reasoning_effort:
        command.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning_effort)}"])
    command.extend(mcp_config_args_fn(mcp_server, turn_environment=mcp_turn_environment))
    if session_id:
        command.append(session_id)
    command.append("-")
    return command


def _run_codex_exec(
    command: list[str],
    *,
    project: Path,
    input_text: str,
    timeout_seconds: float | None,
    on_stdout: Callable[[str], None],
    on_stderr: Callable[[str], None],
    launch_guard: Callable[[], AbstractContextManager[None]],
    check_running: Callable[[], None] | None,
    run_host_process_fn: Callable[..., dict[str, Any]] | None = None,
    drain_timeout_seconds: float | None = None,
) -> dict[str, Any]:
    runner = run_host_process if run_host_process_fn is None else run_host_process_fn
    drain = OUTPUT_DRAIN_TIMEOUT_SECONDS if drain_timeout_seconds is None else drain_timeout_seconds
    try:
        observation = runner(
            command,
            project=project,
            input_text=input_text,
            timeout_seconds=timeout_seconds,
            drain_timeout_seconds=drain,
            on_stdout=on_stdout,
            on_stderr=on_stderr,
            launch_guard=launch_guard,
            check_running=check_running,
            interrupt_before_terminate=check_running is not None,
        )
    except HostProcessInterruptionUnconfirmed as exc:
        raise BuiltInHostError("codex_cli_stop_unconfirmed") from exc
    if check_running is not None:
        check_running()
    return observation


def run_codex_via_legacy_exec(
    request: Mapping[str, Any],
    *,
    project: Path,
    resolved: str,
    sandbox: str,
    model: str | None,
    reasoning_effort: str | None,
    session_id: str | None,
    session_scope: str,
    mcp_server: Mapping[str, Any] | None,
    write_directory: Path | None,
    write_context: Mapping[str, Any],
    lineage: Mapping[str, str],
    timeout_seconds: float | None,
    launch_guard: Callable[[], AbstractContextManager[None]],
    check_running: Callable[[], None] | None,
    store_session: Callable[[str], None],
    discard_session: Callable[[], None],
    child_observer: Any,
    invocation_id: str,
    goal_admission: FirstPartyHostGoalAdmission | None,
    prepare_input_fn: Callable[..., tuple[str, dict[str, Any]]],
    collaboration_env_fn: Callable[..., dict[str, str]],
    normalize_result_fn: Callable[[Mapping[str, Any], Mapping[str, Any]], dict[str, Any]],
    build_command_fn: Callable[..., list[str]] = _codex_command,
    run_exec_fn: Callable[..., dict[str, Any]] = _run_codex_exec,
    run_host_process_fn: Callable[..., dict[str, Any]] | None = None,
    drain_timeout_seconds: float | None = None,
) -> dict[str, Any]:
    """Compatibility fallback driving ``codex exec`` for legacy/test shims."""
    with tempfile.TemporaryDirectory(prefix="loopx-turn-codex-") as directory:
        temporary = Path(directory)
        schema_path = temporary / "result-schema.json"
        output_path = temporary / "last-message.json"
        input_text, result_schema = prepare_input_fn(request, **write_context)
        schema_path.write_text(
            json.dumps(result_schema, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        command = build_command_fn(
            codex_bin=resolved,
            project=project,
            schema_path=schema_path,
            output_path=output_path,
            sandbox=sandbox,
            model=model,
            reasoning_effort=reasoning_effort,
            session_id=session_id,
            mcp_server=mcp_server,
            write_directory=write_directory,
            mcp_turn_environment=collaboration_env_fn(
                mcp_server, turn_key=request["turn_key"], lineage=lineage, project=project,
            ),
        )
        observed_session: list[str] = []
        failures = CodexFailureObservation()

        def observe_event(line: str) -> None:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                return
            if not isinstance(event, dict):
                return
            candidate = codex_cli_event_session_id(event)
            if candidate and candidate not in observed_session:
                observed_session.append(candidate)
            item = event.get("item")
            if (
                child_observer is not None
                and observed_session
                and event.get("type") == "item.completed"
                and isinstance(item, Mapping)
            ):
                def record_child() -> None:
                    child_observer.observe(item, session_id=observed_session[0], invocation_id=invocation_id)

                if goal_admission is None:
                    record_child()
                else:
                    goal_admission.accept_result(record_child)
            failures.observe_event(event)

        events = HostOutputLines(observe_event)
        diagnostics = HostOutputLines(failures.observe_stderr)

        with capture_codex_input_source(project, input_text, lineage["goal_id"], observed_session):
            exec_kwargs: dict[str, Any] = {
                "project": project,
                "input_text": input_text,
                "timeout_seconds": timeout_seconds,
                "on_stdout": events.feed,
                "on_stderr": diagnostics.feed,
                "launch_guard": launch_guard,
                "check_running": check_running,
            }
            if run_exec_fn is _run_codex_exec:
                if run_host_process_fn is not None:
                    exec_kwargs["run_host_process_fn"] = run_host_process_fn
                if drain_timeout_seconds is not None:
                    exec_kwargs["drain_timeout_seconds"] = drain_timeout_seconds
            observed = run_exec_fn(command, **exec_kwargs)
            events.finish()
            diagnostics.finish()

        returncode = observed["returncode"]
        timed_out = observed["outcome"] == "timeout"
        output_observation_incomplete = not (
            observed["output_complete"] and events.complete and diagnostics.complete
        )
        if observed["outcome"] not in {"exited", "timeout"}:
            raise BuiltInHostError("codex_cli_process_" + observed["outcome"])
        if session_scope == "agent" and (
            len(observed_session) > 1 or (returncode == 0 and not observed_session)
        ):
            raise BuiltInHostError("codex_cli_session_identity_unconfirmed")
        if session_id and any(candidate != session_id for candidate in observed_session):
            raise BuiltInHostError("codex_cli_resume_session_identity_changed")
        if timed_out:
            if observed_session:
                store_session(observed_session[0])
            raise BuiltInHostError(
                "codex_cli_timeout",
                failure_kind="executor_timeout",
                recovery_kind=("resume_session" if observed_session else None),
            )
        category = failures.category(complete=not output_observation_incomplete)
        if session_scope == "todo" and returncode != 0 and category in SESSION_INVALIDATING_FAILURE_CATEGORIES:
            discard_session()
        if observed_session and (
            returncode == 0 or category not in SESSION_INVALIDATING_FAILURE_CATEGORIES
        ):
            store_session(observed_session[0])
        if returncode != 0:
            raise BuiltInHostError(
                f"codex_cli_{category}",
                failure_kind=_FAILURE_KINDS.get(category, "unknown"),
                recovery_kind=(
                    "resume_session"
                    if observed_session and category in _SESSION_RESUMABLE_FAILURE_CATEGORIES
                    else None
                ),
            )
        try:
            result = json.loads(output_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise BuiltInHostError("codex_cli_final_result_missing") from exc
        if not isinstance(result, dict):
            raise BuiltInHostError("codex_cli_final_result_not_object")
        return normalize_result_fn(request, result)
