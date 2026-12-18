"""Managed LoopX Turn Host adapter for Ark Managed Agent sessions.

Executes one bounded LoopX-governed Turn against a remote Ark Managed Agent
session through a configured CLI transport (or an injected ``ArkMaClient`` for
offline qualification). LoopX Core remains the sole owner of admission, Todo
state, independent acceptance, quota settlement, and continuation policy; the
remote host owns stateful session execution and emits structured NDJSON events.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any
import uuid

from ...hosts.capabilities import NativeSessionFile
from ..goals.first_party_host_admission import (
    FirstPartyHostGoalAdmission,
    FirstPartyHostRuntimeRejected,
)
from ..quota.turn_envelope import turn_host_lineage
from .codex_sessions import (
    _select_codex_cli_session_snapshot,
    _store_codex_cli_session,
    codex_cli_session_binding,
)
from .host_candidate import (
    assert_turn_host_request_version,
    build_result as build_host_result,
    extract_turn_authority,
    parse_model_json,
    render_prompt,
)
from .host_failure import BuiltInHostError, bind_recovery_native_session
from .ark_ma_http_transport import (
    ArkMaClient,
    ArkMaClientError,
    ArkMaHttpClient,
    DEFAULT_ARK_MA_BETA_HEADER,
    DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV,
    DEFAULT_ARK_MA_MODEL_AUTH_HEADER,
    extract_created_session_id as _extract_created_session_id,
)

ARK_MA_HOST_KIND = "ark-managed-agent"
ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION = (
    "The remote managed sandbox cannot access control-plane host files or local LoopX CLI binaries; "
    "rely on the validated inline task_context supplied in this prompt for the admitted Turn and do not "
    "block solely because host-local capture paths are unreachable. "
)
DEFAULT_ARK_MA_CLI_ENV = "LOOPX_ARK_MA_CLI"
DEFAULT_ARK_MA_AGENT_ID_ENV = "LOOPX_ARK_MA_AGENT_ID"
DEFAULT_ARK_MA_ENVIRONMENT_ID_ENV = "LOOPX_ARK_MA_ENVIRONMENT_ID"
DEFAULT_ARK_MA_BASE_URL_ENV = "LOOPX_ARK_MA_BASE_URL"
DEFAULT_ARK_MA_API_KEY_ENV_VAR = "LOOPX_ARK_MA_API_KEY_ENV"
DEFAULT_ARK_MA_BETA_HEADER_ENV = "LOOPX_ARK_MA_BETA_HEADER"
DEFAULT_ARK_MA_MODEL_AUTH_HEADER_ENV = "LOOPX_ARK_MA_MODEL_AUTH_HEADER"
DEFAULT_ARK_MA_MODEL_AUTH_ENV_VAR = "LOOPX_ARK_MA_MODEL_AUTH_ENV"
DEFAULT_ARK_MA_MODEL_AUTH_PREFIX_ENV = "LOOPX_ARK_MA_MODEL_AUTH_PREFIX"
DEFAULT_ARK_MA_ENV_VAR = "LOOPX_ARK_MA_ENV"
DEFAULT_ARK_MA_PROFILE_VAR = "LOOPX_ARK_MA_PROFILE"
DEFAULT_ARK_MA_VAULT_IDS_VAR = "LOOPX_ARK_MA_VAULT_IDS"
_SAFE_ENV_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
_COMPACTION_EVENT_TYPES = frozenset({
    "session.context_compaction",
    "context_compaction",
    "contextCompaction",
    "session.compacted",
})


@dataclass(frozen=True)
class ArkMaSubprocessClient:
    """Subprocess managed-agent CLI client inheriting operator auth (no secrets on argv)."""

    cli_executable: str
    env: str | None = None
    profile: str | None = None
    base_url: str | None = None

    def _base_argv(self) -> list[str]:
        argv = [self.cli_executable]
        if self.env:
            argv.extend(["--env", self.env])
        if self.profile:
            argv.extend(["--profile", self.profile])
        if self.base_url:
            argv.extend(["--base-url", self.base_url])
        return argv

    def _run_subprocess(
        self,
        argv: list[str],
        *,
        timeout_seconds: float,
        launch_guard: Callable[[], AbstractContextManager[None]] | None,
        operation: str,
    ) -> tuple[int, bytes, bytes]:
        try:
            with (launch_guard() if launch_guard is not None else nullcontext()):
                proc = subprocess.Popen(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
        except OSError as exc:
            raise ArkMaClientError(
                f"managed-agent CLI {operation} failed: {exc}",
                failure_kind="contract_rejected",
            ) from exc
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                pass
            raise ArkMaClientError(
                f"managed-agent CLI {operation} timed out: {exc}",
                failure_kind="executor_timeout",
            ) from exc
        return int(proc.returncode or 0), stdout or b"", stderr or b""

    def create_session(
        self,
        *,
        agent_id: str,
        environment_id: str | None = None,
        title: str,
        vault_ids: Sequence[str] = (),
        timeout_seconds: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> dict[str, Any]:
        argv = [
            *self._base_argv(),
            "agent", "session", "create",
            "--agent-id", agent_id,
            "--title", title,
        ]
        if environment_id:
            argv.extend(["--environment-id", environment_id])
        for vault_id in vault_ids:
            if vault_id:
                argv.extend(["--vault-id", vault_id])
        proc_timeout = timeout_seconds if timeout_seconds is not None else 60.0
        if proc_timeout <= 0:
            raise ArkMaClientError(
                "managed-agent CLI session create exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        returncode, stdout, stderr = self._run_subprocess(
            argv,
            timeout_seconds=proc_timeout,
            launch_guard=launch_guard,
            operation="session create",
        )
        stderr_text = (stderr or b"").decode("utf-8", errors="replace")
        if returncode != 0:
            stdout_diag = (stdout or b"").decode("utf-8", errors="replace")
            detail = (stderr_text or stdout_diag).strip()[:400]
            raise ArkMaClientError(f"managed-agent CLI session create returned {returncode}: {detail}")
        try:
            stdout_text = (stdout or b"").decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ArkMaClientError(
                f"managed-agent CLI session create returned non-UTF-8 stdout: {exc}",
                failure_kind="contract_rejected",
            ) from exc
        try:
            payload = json.loads(stdout_text)
        except ValueError as exc:
            raise ArkMaClientError(f"managed-agent CLI session create returned invalid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ArkMaClientError("managed-agent CLI session create returned a non-object payload")
        return payload

    def send_turn_events(
        self,
        *,
        session_id: str,
        text: str,
        session_thread_id: str | None = None,
        timeout_seconds: float | None = None,
        launch_guard: Callable[[], AbstractContextManager[None]] | None = None,
    ) -> list[dict[str, Any]]:
        if timeout_seconds is not None and timeout_seconds <= 0:
            raise ArkMaClientError(
                "managed-agent CLI session events send exceeded timeout_seconds",
                failure_kind="executor_timeout",
            )
        wait_timeout = max(1, math.ceil(timeout_seconds)) if timeout_seconds is not None else 300
        proc_timeout = timeout_seconds if timeout_seconds is not None else float(wait_timeout + 30)
        argv = [
            *self._base_argv(),
            "agent", "session", "events", "send", session_id,
            "--text", text,
            "--stream",
            "--raw",
            "--wait-timeout", str(wait_timeout),
        ]
        if session_thread_id:
            argv.extend(["--session-thread-id", session_thread_id])
        returncode, stdout, stderr = self._run_subprocess(
            argv,
            timeout_seconds=proc_timeout,
            launch_guard=launch_guard,
            operation="session events send",
        )
        stderr_text = (stderr or b"").decode("utf-8", errors="replace")
        if returncode != 0:
            stdout_diag = (stdout or b"").decode("utf-8", errors="replace")
            detail = (stderr_text or stdout_diag).strip()[:400]
            raise ArkMaClientError(f"managed-agent CLI session events send returned {returncode}: {detail}")
        try:
            stdout_text = (stdout or b"").decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ArkMaClientError(
                f"managed-agent CLI session events send returned non-UTF-8 stdout: {exc}",
                failure_kind="contract_rejected",
            ) from exc
        events: list[dict[str, Any]] = []
        for raw_line in stdout_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                events.append(parsed)
        return events


def resolve_ark_ma_client_from_env(
    *,
    cli_executable: str | None = None,
    env: str | None = None,
    profile: str | None = None,
    base_url: str | None = None,
    use_model_auth: bool | None = None,
    environ: Mapping[str, str] | None = None,
) -> ArkMaClient | None:
    """Build the configured Ark MA transport client (HTTP BYOK or CLI subprocess).

    Prefers direct HTTP when ``base_url`` (or ``LOOPX_ARK_MA_BASE_URL``) and its
    platform API key env var are present and either no CLI executable is set or
    request-level BYOK model headers (``LOOPX_ARK_MA_MODEL_AUTH_ENV``) are used.
    When ``use_model_auth is False``, request-level BYOK model auth headers are
    suppressed so the agent uses its platform-native model configuration.
    """
    source = environ if environ is not None else os.environ
    resolved_base_url = (base_url or source.get(DEFAULT_ARK_MA_BASE_URL_ENV) or "").strip()
    api_key_env = (source.get(DEFAULT_ARK_MA_API_KEY_ENV_VAR) or DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV).strip()
    api_key_present = bool(source.get(api_key_env, "").strip())
    model_auth_env = (
        None
        if use_model_auth is False
        else ((source.get(DEFAULT_ARK_MA_MODEL_AUTH_ENV_VAR) or "").strip() or None)
    )
    model_auth_header = (
        DEFAULT_ARK_MA_MODEL_AUTH_HEADER
        if use_model_auth is False
        else (source.get(DEFAULT_ARK_MA_MODEL_AUTH_HEADER_ENV) or DEFAULT_ARK_MA_MODEL_AUTH_HEADER).strip()
    )
    model_auth_prefix = None if use_model_auth is False else source.get(DEFAULT_ARK_MA_MODEL_AUTH_PREFIX_ENV)
    if model_auth_prefix is None:
        model_auth_prefix = "Bearer "
    beta_header = source.get(DEFAULT_ARK_MA_BETA_HEADER_ENV)
    if beta_header is None:
        beta_header = DEFAULT_ARK_MA_BETA_HEADER
    resolved_cli = (cli_executable or source.get(DEFAULT_ARK_MA_CLI_ENV) or "").strip()
    prefer_http = bool(resolved_base_url and api_key_present and (not resolved_cli or model_auth_env))
    if prefer_http:
        return ArkMaHttpClient(
            base_url=resolved_base_url,
            api_key_env=api_key_env,
            beta_header=beta_header,
            model_auth_header=model_auth_header,
            model_auth_env=model_auth_env,
            model_auth_prefix=model_auth_prefix,
            environ=source,
        )
    if resolved_cli:
        return ArkMaSubprocessClient(
            cli_executable=resolved_cli,
            env=_normalize_optional_env(env or source.get(DEFAULT_ARK_MA_ENV_VAR)),
            profile=(profile or source.get(DEFAULT_ARK_MA_PROFILE_VAR) or "").strip() or None,
            base_url=resolved_base_url or None,
        )
    return None


@dataclass(frozen=True)
class ArkMaTurnEventSummary:
    """Reduced outcome, usage, thread lineage, and compaction signal from MA NDJSON events."""

    session_thread_id: str | None = None
    upstream_turn_id: str | None = None
    assistant_text: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    model_calls: int = 0
    providers: tuple[str, ...] = ()
    model_id: str | None = None
    compaction_observed: bool = False
    terminal_error_type: str | None = None
    terminal_error_message: str | None = None
    stop_reason: str | None = None
    event_types: tuple[str, ...] = field(default_factory=tuple)

    def usage_payload(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_input_tokens": self.cache_read_input_tokens,
            "cache_creation_input_tokens": self.cache_creation_input_tokens,
            "model_calls": self.model_calls,
            "providers": list(self.providers),
            **({"model_id": self.model_id} if self.model_id else {}),
        }

    def host_attempt_usage_measurement(self) -> dict[str, Any] | None:
        if not (self.input_tokens or self.output_tokens):
            return None
        model = (self.model_id or "unknown").strip() or "unknown"
        measurement: dict[str, Any] = {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "provider": ARK_MA_HOST_KIND,
            "model": model,
        }
        if 0 <= self.cache_read_input_tokens <= self.input_tokens:
            measurement["cache_tokens"] = self.cache_read_input_tokens
        return measurement


def _extract_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, Sequence):
        return ""
    chunks: list[str] = []
    for block in content:
        if isinstance(block, str):
            chunks.append(block)
        elif isinstance(block, Mapping):
            text = block.get("text")
            if isinstance(text, str) and text:
                chunks.append(text)
    return "".join(chunks)


def reduce_ark_ma_turn_events(events: Sequence[Mapping[str, Any]]) -> ArkMaTurnEventSummary:
    """Reduce raw MA NDJSON stream events into assistant text, span usage, and error/compaction state."""
    session_thread_id: str | None = None
    upstream_turn_id: str | None = None
    assistant_parts: list[str] = []
    reset_assistant_on_next_message = False
    input_tokens = 0
    output_tokens = 0
    cache_read_tokens = 0
    cache_creation_tokens = 0
    model_calls = 0
    providers: list[str] = []
    model_id: str | None = None
    compaction_observed = False
    terminal_error_type: str | None = None
    terminal_error_message: str | None = None
    stop_reason: str | None = None
    seen_types: list[str] = []

    for event in events:
        ev_type = str(event.get("type") or "").strip()
        if ev_type:
            seen_types.append(ev_type)
            if ev_type in _COMPACTION_EVENT_TYPES:
                compaction_observed = True
        thread = event.get("session_thread_id")
        if isinstance(thread, str) and thread.strip():
            session_thread_id = thread.strip()
        turn_id = event.get("turn_id")
        if isinstance(turn_id, str) and turn_id.strip():
            upstream_turn_id = turn_id.strip()
        if ev_type == "user.message":
            # A mid-turn steered user.message injected after an earlier
            # agent.message triggers a fresh model pass in the same turn;
            # supersede the pre-steer assistant text once post-steer output
            # arrives while preserving total span usage across all passes.
            if assistant_parts:
                reset_assistant_on_next_message = True
        elif ev_type in {"agent.message", "assistant.message", "agent.message.delta"}:
            text = _extract_content_text(event.get("content"))
            if not text and isinstance(event.get("text"), str):
                text = str(event["text"])
            if text:
                if reset_assistant_on_next_message:
                    assistant_parts.clear()
                    reset_assistant_on_next_message = False
                assistant_parts.append(text)
        elif ev_type == "span.model_request_end":
            model_calls += 1
            provider = event.get("provider")
            if isinstance(provider, str) and provider.strip() and provider.strip() not in providers:
                providers.append(provider.strip())
            ev_model = event.get("model_id") or event.get("model")
            if isinstance(ev_model, str) and ev_model.strip():
                model_id = ev_model.strip()
            usage = event.get("model_usage")
            if isinstance(usage, Mapping):
                input_tokens += int(usage.get("input_tokens") or 0)
                output_tokens += int(usage.get("output_tokens") or 0)
                cache_read_tokens += int(usage.get("cache_read_input_tokens") or 0)
                cache_creation_tokens += int(usage.get("cache_creation_input_tokens") or 0)
        elif ev_type == "session.error":
            err = event.get("error")
            if isinstance(err, Mapping):
                terminal_error_type = str(err.get("type") or "session_error")
                terminal_error_message = str(err.get("message") or "")
            else:
                terminal_error_type = "session_error"
                terminal_error_message = str(err or "Ark Managed Agent session error")
        elif ev_type in {"session.thread_status_idle", "session.status_idle"}:
            reason = event.get("stop_reason")
            if isinstance(reason, Mapping) and isinstance(reason.get("type"), str):
                stop_reason = str(reason["type"])
            elif isinstance(reason, str) and reason:
                stop_reason = reason

    return ArkMaTurnEventSummary(
        session_thread_id=session_thread_id,
        upstream_turn_id=upstream_turn_id,
        assistant_text="\n".join(assistant_parts).strip(),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=cache_read_tokens,
        cache_creation_input_tokens=cache_creation_tokens,
        model_calls=model_calls,
        providers=tuple(providers),
        model_id=model_id,
        compaction_observed=compaction_observed,
        terminal_error_type=terminal_error_type,
        terminal_error_message=terminal_error_message,
        stop_reason=stop_reason,
        event_types=tuple(seen_types),
    )


def _normalize_optional_env(env: str | None) -> str | None:
    if env is None or not env.strip():
        return None
    cleaned = env.strip()
    if not _SAFE_ENV_TOKEN_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid --ark-ma-env token: {env!r}")
    return cleaned


def ark_ma_turn_session_file(env: str | None, ark_agent_id: str) -> NativeSessionFile:
    """Return the per-environment/agent session binding filename under runtime_root."""
    clean_env = _normalize_optional_env(env) or "default"
    digest = hashlib.sha256(f"{clean_env}:{ark_agent_id.strip()}".encode("utf-8")).hexdigest()[:12]
    return NativeSessionFile(f".ark-ma-{digest}.json", profile_host=ARK_MA_HOST_KIND)


def ark_ma_turn_session_binding(
    runtime_root: Path,
    *,
    env: str | None,
    ark_agent_id: str,
    work_contract: Mapping[str, Any],
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    session_scope: str = "todo",
    read_only: bool = False,
) -> dict[str, str] | None:
    """Read Ark MA session binding through the existing identity and Goal lifetime owner."""
    return codex_cli_session_binding(
        runtime_root,
        goal_admission=goal_admission,
        host=ARK_MA_HOST_KIND,
        session_scope=session_scope,
        session_file=ark_ma_turn_session_file(env, ark_agent_id),
        include_native_session_digest=True,
        read_only=read_only,
        work_contract=work_contract,
    )


def _epoch_state_path(runtime_root: Path, session_id: str) -> Path:
    digest = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:24]
    return runtime_root / "context-delivery" / "ark-ma-epochs" / f"{digest}.json"


def _read_session_epoch(runtime_root: Path, session_id: str) -> str:
    path = _epoch_state_path(runtime_root, session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("epoch"), str) and data["epoch"]:
            return str(data["epoch"])
    except (OSError, ValueError):
        pass
    return f"init:{session_id}"


def _rotate_session_epoch(runtime_root: Path, session_id: str) -> str:
    path = _epoch_state_path(runtime_root, session_id)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    next_epoch = uuid.uuid4().hex
    path.write_text(json.dumps({"session_id": session_id, "epoch": next_epoch}), encoding="utf-8")
    path.chmod(0o600)
    return next_epoch


def run_ark_ma_turn_host(
    request: Mapping[str, Any],
    *,
    ark_agent_id: str,
    runtime_root: Path,
    environment_id: str | None = None,
    env: str | None = None,
    profile: str | None = None,
    vault_ids: Sequence[str] = (),
    base_url: str | None = None,
    use_model_auth: bool | None = None,
    cli_executable: str | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    client: ArkMaClient | None = None,
    timeout_seconds: float | None = None,
    on_event_summary: Callable[[ArkMaTurnEventSummary], None] | None = None,
) -> dict[str, Any]:
    """Execute one LoopX-governed Turn on an Ark Managed Agent session."""
    assert_turn_host_request_version(request)
    clean_agent_id = ark_agent_id.strip()
    if not clean_agent_id:
        raise ValueError("--ark-ma-agent-id is required when --host ark-managed-agent is selected")
    clean_env = _normalize_optional_env(env)
    clean_environment_id = environment_id.strip() if isinstance(environment_id, str) and environment_id.strip() else None
    if timeout_seconds is not None and (not math.isfinite(timeout_seconds) or timeout_seconds <= 0):
        raise ValueError("Ark MA Turn execution deadline must be finite and positive")
    deadline = time.monotonic() + timeout_seconds if timeout_seconds is not None else None

    def remaining_timeout(*, active_session_id: str | None = None) -> float | None:
        if deadline is None:
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BuiltInHostError(
                "Ark Managed Agent Turn exceeded --timeout-seconds deadline",
                failure_kind="executor_timeout",
                native_session_id=active_session_id,
            )
        return remaining

    authority = extract_turn_authority(request, allow_local_capture_reader=False)
    lineage = turn_host_lineage(request)
    plan = request.get("session") or {}
    context_policy = plan.get("context_policy") or {}
    session_scope = str(context_policy.get("binding_scope") or "todo")
    required_lineage_keys = ("goal_id", "agent_id") if session_scope == "agent" else ("goal_id", "agent_id", "todo_id")
    if not all(lineage.get(key) for key in required_lineage_keys):
        raise ValueError("Ark MA Turn request has incomplete session lineage")

    session_action = str(plan.get("action") or "start_new")
    fresh = context_policy.get("mode") == "fresh"
    if session_action not in {"start_new", "resume"}:
        raise ValueError("Ark MA Turn requires an admitted start_new or resume session")

    session_file = ark_ma_turn_session_file(clean_env, clean_agent_id)
    original, binding = _select_codex_cli_session_snapshot(
        runtime_root,
        lineage=lineage,
        session_scope=session_scope,
        host=ARK_MA_HOST_KIND,
        session_file=session_file,
        goal_admission=goal_admission,
        fresh=fresh,
    )
    if session_action == "start_new" and binding is not None:
        raise BuiltInHostError("Ark MA session binding changed after planning", failure_kind="contract_rejected")

    normalized_vaults = tuple(v.strip() for v in vault_ids if isinstance(v, str) and v.strip())
    profile_payload = {
        "env": clean_env or "",
        "ark_agent_id": clean_agent_id,
        "environment_id": clean_environment_id or "",
        "profile": profile or "",
        "base_url": base_url or "",
        "vault_ids": list(normalized_vaults),
    }
    if use_model_auth is not None:
        profile_payload["use_model_auth"] = use_model_auth
    profile_digest = hashlib.sha256(json.dumps(profile_payload, sort_keys=True).encode("utf-8")).hexdigest()
    if session_action == "resume" and (
        binding is None or binding.get("session_profile_digest") != profile_digest
    ):
        raise BuiltInHostError(
            "Ark MA session binding is missing or its profile changed; select a fresh iteration",
            failure_kind="session_missing" if binding is None else "contract_rejected",
        )

    resume_id = str(binding["session_id"]) if binding is not None else None
    request = bind_recovery_native_session(request, resume_id)
    if client is not None:
        ma_client: ArkMaClient = client
    else:
        resolved_client = resolve_ark_ma_client_from_env(
            cli_executable=cli_executable,
            env=clean_env,
            profile=profile,
            base_url=base_url,
            use_model_auth=use_model_auth,
        )
        if resolved_client is None:
            raise ValueError(
                f"--ark-ma-cli (or {DEFAULT_ARK_MA_CLI_ENV}) or {DEFAULT_ARK_MA_BASE_URL_ENV}+{DEFAULT_ARK_MA_DEFAULT_API_KEY_ENV} "
                "is required when --host ark-managed-agent is selected"
            )
        ma_client = resolved_client

    if goal_admission is not None:
        goal_admission.require_running(operation="ark_ma_turn_open")

    launch_ctx = (
        (lambda: goal_admission.launch_lifetime(operation="ark_ma_turn_launch"))
        if goal_admission is not None
        else nullcontext
    )

    session_id = resume_id or ""
    if not session_id:
        title = f"loopx-{lineage.get('goal_id')}-{lineage.get('agent_id')}"
        create_timeout = remaining_timeout()
        try:
            create_kwargs: dict[str, Any] = {
                "agent_id": clean_agent_id,
                "environment_id": clean_environment_id,
                "title": title[:120],
                "vault_ids": normalized_vaults,
            }
            if create_timeout is not None:
                create_kwargs["timeout_seconds"] = create_timeout
            if isinstance(ma_client, (ArkMaHttpClient, ArkMaSubprocessClient)):
                created = ma_client.create_session(
                    **create_kwargs,
                    launch_guard=launch_ctx if goal_admission is not None else None,
                )
            else:
                with launch_ctx():
                    created = ma_client.create_session(**create_kwargs)
        except FirstPartyHostRuntimeRejected:
            raise
        except ArkMaClientError as exc:
            raise BuiltInHostError(str(exc), failure_kind=exc.failure_kind) from exc
        session_id = _extract_created_session_id(created)

    def store_session(bound_session_id: str) -> None:
        nonlocal original
        if not bound_session_id:
            return

        def commit() -> None:
            nonlocal original
            original = _store_codex_cli_session(
                runtime_root,
                lineage=lineage,
                session_scope=session_scope,
                host=ARK_MA_HOST_KIND,
                session_id=bound_session_id,
                goal_ref=request.get("goal_ref"),
                session_profile_digest=profile_digest,
                session_file=session_file,
                expected_document=original,
            )

        if goal_admission is None:
            commit()
        else:
            goal_admission.accept_result(commit)

    store_session(session_id)

    deliver_model_input = None
    if isinstance(authority.get("_work_identity"), Mapping):
        from .session_context import managed_session_model_delivery

        epoch = _read_session_epoch(runtime_root, session_id)
        deliver_model_input = managed_session_model_delivery(
            root=runtime_root / "context-delivery",
            host=f"{ARK_MA_HOST_KIND}:{clean_env or 'default'}",
            native_session=session_id,
            session_id=session_scope,
            identity=authority["_work_identity"],
            policy=profile_payload,
            capture_id=str(request["turn_key"]),
            epoch=epoch,
            remote_sandbox=True,
        )

    prompt_text = render_prompt(
        authority,
        deliver_model_input=deliver_model_input,
        inline_provenance_note=True,
        detail_read_instruction=ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION,
    )

    send_timeout = remaining_timeout(active_session_id=session_id)
    try:
        if isinstance(ma_client, (ArkMaHttpClient, ArkMaSubprocessClient)):
            events = ma_client.send_turn_events(
                session_id=session_id,
                text=prompt_text,
                timeout_seconds=send_timeout,
                launch_guard=launch_ctx if goal_admission is not None else None,
            )
        else:
            events = ma_client.send_turn_events(
                session_id=session_id,
                text=prompt_text,
                timeout_seconds=send_timeout,
            )
    except FirstPartyHostRuntimeRejected:
        raise
    except ArkMaClientError as exc:
        raise BuiltInHostError(
            str(exc),
            failure_kind=exc.failure_kind,
            native_session_id=session_id if exc.failure_kind == "executor_timeout" else None,
        ) from exc

    if goal_admission is not None:
        goal_admission.require_running(operation="ark_ma_turn_complete")

    summary = reduce_ark_ma_turn_events(events)
    if summary.compaction_observed:
        _rotate_session_epoch(runtime_root, session_id)
    if on_event_summary is not None:
        on_event_summary(summary)

    if summary.terminal_error_type is not None or summary.stop_reason in {"retries_exhausted", "error"}:
        detail = summary.terminal_error_message or summary.stop_reason or "Ark Managed Agent turn failed"
        raise BuiltInHostError(
            f"Ark Managed Agent turn failed ({summary.terminal_error_type or summary.stop_reason}): {detail[:300]}",
            failure_kind="contract_rejected",
            native_session_id=session_id,
        )

    parsed = parse_model_json(summary.assistant_text)
    if parsed is not None:
        from .session_context import requires_remote_context_recovery

        if requires_remote_context_recovery(parsed):
            _rotate_session_epoch(runtime_root, session_id)
    return build_host_result(
        request,
        parsed,
        fallback_reason=(
            "Ark Managed Agent returned no typed JSON result; rerun or inspect the MA session."
            if parsed is None
            else ""
        ),
        host_name=f"Ark Managed Agent ({clean_env or 'default'})",
    )


def build_ark_ma_turn_host_runner(
    args: Any,
    *,
    runtime_root: Path,
    registry_path: Path,
    goal_ref: Mapping[str, Any] | None = None,
    goal_admission: FirstPartyHostGoalAdmission | None = None,
    current_launch_decision: Callable[[Path], Mapping[str, Any]] | None = None,
    on_event_summary: Callable[[ArkMaTurnEventSummary], None] | None = None,
) -> Callable[[Mapping[str, Any]], dict[str, Any]]:
    """Create a ``host_runner`` callable for ``loopx turn run-once --host ark-managed-agent``."""
    from .ark_ma_machine_config import resolve_ark_ma_agent_binding

    explicit_vault_ids = getattr(args, "ark_ma_vault_id", None)
    binding = resolve_ark_ma_agent_binding(
        runtime_root,
        managed_agent_id=getattr(args, "agent_id", None),
        ark_agent_id=getattr(args, "ark_ma_agent_id", None),
        environment_id=getattr(args, "ark_ma_environment_id", None),
        vault_ids=tuple(explicit_vault_ids) if explicit_vault_ids else None,
    )
    ark_agent_id = str(binding.ark_agent_id or "").strip()
    if not ark_agent_id:
        raise ValueError("--ark-ma-agent-id is required when --host ark-managed-agent is selected")
    environment_id = binding.environment_id
    env = getattr(args, "ark_ma_env", None)
    profile = getattr(args, "ark_ma_profile", None)
    base_url = getattr(args, "ark_ma_base_url", None)
    vault_ids = binding.vault_ids
    use_model_auth = binding.use_model_auth
    cli_executable = getattr(args, "ark_ma_cli", None)
    timeout_seconds = getattr(args, "timeout_seconds", None)

    admission = goal_admission
    if admission is None and getattr(args, "goal_id", None):
        admission = FirstPartyHostGoalAdmission.for_plan(
            registry_path=registry_path,
            goal_id=str(args.goal_id),
            planned_goal_ref=goal_ref,
            agent_id=getattr(args, "agent_id", None),
        )
    if admission is not None and current_launch_decision is not None:
        admission = admission.with_launch_decision(current_launch_decision)

    def _run(request: Mapping[str, Any]) -> dict[str, Any]:
        return run_ark_ma_turn_host(
            request,
            ark_agent_id=ark_agent_id,
            runtime_root=runtime_root,
            environment_id=environment_id,
            env=env,
            profile=profile,
            base_url=base_url,
            vault_ids=vault_ids,
            use_model_auth=use_model_auth,
            cli_executable=cli_executable,
            goal_admission=admission,
            timeout_seconds=timeout_seconds,
            on_event_summary=on_event_summary,
        )

    return _run
