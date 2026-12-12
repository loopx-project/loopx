"""Native Codex exec arguments and raw event decoding, independent of Turn policy."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


def codex_exec_command(
    *, codex_bin: str, project: Path, sandbox: str | None,
    model: str | None = None, reasoning_effort: str | None = None,
    session_id: str | None = None, schema_path: Path | None = None,
    output_path: Path | None = None, permission_profile: Sequence[str] = (),
    extra_arguments: Sequence[str] = (),
) -> list[str]:
    """Build a stdin-driven invocation using exactly one permissions source."""
    if sandbox is None:
        if not permission_profile:
            raise ValueError("Codex CLI requires an isolated native permissions profile")
        permissions = permission_profile
    elif permission_profile:
        raise ValueError("Codex CLI cannot combine a sandbox with a permissions profile")
    elif session_id:
        permissions = ["-c", f'sandbox_mode="{sandbox}"']
    else:
        permissions = ["--sandbox", sandbox]

    # --cd belongs to exec. On resume the permission overrides belong to the
    # subcommand and the retained thread id is the first positional argument.
    cwd = ["-C", str(project)]
    command = [codex_bin, "exec", "--skip-git-repo-check"]
    command.extend([*cwd, "resume", *permissions] if session_id else [*permissions, *cwd])
    command.append("--json")
    if schema_path is not None:
        command.extend(["--output-schema", str(schema_path)])
    if output_path is not None:
        command.extend(["--output-last-message", str(output_path)])
    if model:
        command.extend(["--model", model])
    if reasoning_effort:
        command.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning_effort)}"])
    if session_id:
        command.append(session_id)
    return [*command, *extra_arguments, "-"]


_STRUCTURED_FAILURE_CATEGORIES = {
    "-32001": "provider_overloaded",
    "authentication_failed": "auth_failed",
    "bad_gateway": "provider_overloaded",
    "badgateway": "provider_overloaded",
    "insufficient_quota": "quota_exhausted",
    "internal_server_error": "provider_overloaded",
    "internalservererror": "provider_overloaded",
    "invalid_api_key": "auth_failed",
    "invalid_json_schema": "output_schema_rejected",
    "model_at_capacity": "provider_capacity",
    "output_schema_rejected": "output_schema_rejected",
    "quota_exceeded": "quota_exhausted",
    "rate_limit_exceeded": "rate_limited",
    "rate_limited": "rate_limited",
    "response_stream_disconnected": "transport_lost",
    "responsestreamdisconnected": "transport_lost",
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
    500: "provider_overloaded",
    502: "provider_overloaded",
    503: "provider_overloaded",
    504: "provider_overloaded",
}
# Prefer an unrecognized structured error to a speculative retry. For a tie
# use the stable category name, irrespective of frame order.
_FAILURES = {
    "unknown": (0, "unknown"),
    "session_missing": (1, "session_missing"),
    "model_requires_newer_codex": (1, "contract_rejected"),
    "output_schema_rejected": (1, "contract_rejected"),
    "auth_failed": (1, "auth_failed"),
    "quota_exhausted": (1, "quota_exhausted"),
    "rate_limited": (2, "rate_limited"),
    "provider_capacity": (3, "provider_capacity"),
    "provider_overloaded": (3, "provider_overloaded"),
    "transport_lost": (3, "transport_lost"),
}


def _mapping(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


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


def _meaningful_structured_value(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, str)) and bool(str(value).strip())


def _structured_failure_category(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    return _STRUCTURED_FAILURE_CATEGORIES.get(str(value).strip().lower())


def _structured_http_status_category(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    try:
        status = int(value)
    except (TypeError, ValueError):
        return None
    return _STRUCTURED_HTTP_STATUS_CATEGORIES.get(status)


def codex_error_info_category(value: Any) -> tuple[str | None, bool]:
    """Classify a structured Codex ``codexErrorInfo`` field for rollout recovery."""
    if _meaningful_structured_value(value):
        return _structured_failure_category(value), True
    if not isinstance(value, Mapping) or not value:
        return None, False
    if len(value) != 1:
        return None, True
    variant, details = next(iter(value.items()))
    detail = _mapping(details)
    for field in ("httpStatusCode", "http_status_code", "statusCode", "status_code"):
        if field in detail and detail.get(field) is not None:
            return _structured_http_status_category(detail.get(field)), True
    category = _structured_failure_category(variant)
    if category is not None:
        return category, True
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
        key=lambda category: (_FAILURES[category][0], category),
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
        for field in ("codex_error_info", "codexErrorInfo"):
            candidate = container.get(field)
            if candidate is None:
                continue
            category, present = codex_error_info_category(candidate)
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


class CodexFailureObservation:
    """Reduce native Codex error frames without retaining provider prose or tool output."""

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
        return _FAILURES.get(self.category(complete=complete), _FAILURES["unknown"])[1]
