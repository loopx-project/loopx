"""Antigravity IO for the existing LoopX heartbeat and native Stop hook.

Quota and scheduler policy remain in Core. This provider translates native
events and reserves continuation decisions before replying to the host.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any, NamedTuple
import urllib.error
import urllib.request
from uuid import uuid4

from ...capabilities.native_chat.antigravity_contracts import (
    AntigravityEndpointDict,
    as_endpoint_dict,
)
from ...capabilities.native_chat.antigravity_discovery import (
    _NO_PROXY_OPENER,
    _default_run_command,
    _default_uid,
    _index_step_batch,
    _local_url,
    _read_trajectory_steps,
    _rpc_post,
    CommandRunner,
    RpcPostFn,
    discover_antigravity_language_server,
)
from ...command_invocation import loopx_cli_argv
from ...control_plane.runtime.document_io import fsync_state_directory
from ...entrypoint import pin_utf8_stdio
from ...file_lock import exclusive_file_lock
from ...public_safe_text import HOST_DIAGNOSTIC_CREDENTIAL_PATTERN
from ..errors import CodexChatAgentError
from . import AGY_HOST_CAPABILITIES as AGY_HOST_CAPABILITIES
from . import AGY_STOP_HOOK_TIMEOUT_SECONDS, DEFAULT_AGY_HOME
from .launchd_watchdog import (
    DEFAULT_LAUNCHD_INTERVAL_SECONDS,
    DEFAULT_LONG_IDLE_SECONDS,
    MIN_STALL_COOLDOWN_SECONDS,
    build_antigravity_launchd_plist as build_antigravity_launchd_plist,
    install_launchd as install_launchd,
)
from .thread_activity import (
    _TRANSCRIPT_TAIL_BYTES,
    _is_non_symlink_file,
    _read_tail_lines,
    _safe_conversation_dir,
)

DEFAULT_AGY_OAR_MAX_TRANSCRIPT_BYTES = 12 * 1024 * 1024
_AGY_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_AGY_STREAM_TIMEOUT_MARKERS = ("stream idle timeout", "context deadline exceeded")


def _agy_oar_max_transcript_bytes() -> int:
    raw = os.environ.get("LOOPX_AGY_MAX_TRANSCRIPT_BYTES")
    if raw is not None and raw.strip():
        try:
            return int(raw.strip())
        except ValueError:
            return DEFAULT_AGY_OAR_MAX_TRANSCRIPT_BYTES
    return DEFAULT_AGY_OAR_MAX_TRANSCRIPT_BYTES


def agy_transcript(thread_id: str) -> tuple[Path, int, int] | None:
    """Use the CLI brain only. A desktop conversation is not OAR session evidence."""
    max_bytes = _agy_oar_max_transcript_bytes()
    if max_bytes <= 0:
        return None
    brain_root_raw = os.environ.get("LOOPX_AGY_BRAIN_ROOT")
    brain_root = (
        Path(brain_root_raw).expanduser()
        if brain_root_raw and brain_root_raw.strip()
        else Path.home() / ".gemini" / "antigravity-cli" / "brain"
    )
    directory = _safe_conversation_dir(brain_root, thread_id)
    if directory is None or not _AGY_THREAD_ID_RE.fullmatch(thread_id):
        return None
    transcript = directory / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        if not _is_non_symlink_file(transcript) or not transcript.resolve().is_relative_to(directory):
            return None
        size = transcript.stat().st_size
    except (OSError, RuntimeError):
        return None
    if not size:
        return None
    return transcript, size, max_bytes


def terminal_stream_error(transcript: Path) -> tuple[bool, tuple[datetime, ...]]:
    """Keep provider events local. A later reply, tool, new input or torn tail supersedes an error."""
    _, lines = _read_tail_lines(transcript, root=transcript.parents[2], max_bytes=_TRANSCRIPT_TAIL_BYTES)
    times: list[datetime] = []
    try:
        # A recovered retry is not a failed request. Inspect only the terminal
        # pair of each prompt, never user text or command output.
        records = (json.loads(line) for line in reversed(lines))
        for index in range(2):
            for _ in range(2):
                event = next(records)
                if not isinstance(event, dict):
                    return False, ()
                error = event.get("error")
                if not times and isinstance(error, str) and any(m in error.lower() for m in _AGY_STREAM_TIMEOUT_MARKERS):
                    return True, ()
                if (event.get("type") != "ERROR_MESSAGE" or event.get("source") != "SYSTEM"
                        or event.get("status") != "DONE" or not isinstance(error, str)
                        or not error.endswith(": EOF") or not error.startswith("API error (attempt ")):
                    return False, ()
                at = datetime.fromisoformat(str(event.get("created_at")).replace("Z", "+00:00"))
                if at.tzinfo is None or (times and times[-1] <= at):
                    return False, ()
                times.append(at)
            if not index:
                next(e for e in records if isinstance(e, dict) and e.get("type") == "USER_INPUT"
                     and e.get("source") == "USER_EXPLICIT")
    except (ValueError, RecursionError, StopIteration):
        return False, ()
    return False, tuple(times)


DEFAULT_STALL_COOLDOWN_SECONDS = MIN_STALL_COOLDOWN_SECONDS
MIN_INBOX_WAKE_COOLDOWN_SECONDS = 60
LS_RESTART_SKEW_SECONDS = 5.0
_ADMISSION_PROBE_TIMEOUT_SECONDS = 30
_NATIVE_INPUT_RPC_TIMEOUT_SECONDS = 8.0
_STOP_REPLY_MARGIN_SECONDS = 2.0
_RETRY_STATE_LOCK_TIMEOUT_SECONDS = 2.0
_CONVERSATION_SERVICE_TIMEOUT_SECONDS = 2.5
_CASCADE_SUMMARY_TIMEOUT_SECONDS = 5.0
_MAX_STOP_ERROR_LOG_ENTRIES = 50
_STOP_ERROR_SUMMARY_MAX_CHARS = 300
_WAKE_BLOCKER_TAIL_WINDOW = 16
_ERROR_TAIL_COOLDOWN_SECONDS = 300
_RUNNING_STEP_STATUSES = frozenset({"CORTEX_STEP_STATUS_RUNNING", "RUNNING"})
_ERROR_STEP_TYPES = frozenset({"CORTEX_STEP_TYPE_ERROR_MESSAGE", "ERROR_MESSAGE", "ERROR"})
_ERROR_STEP_STATUSES = frozenset({"CORTEX_STEP_STATUS_ERROR", "ERROR"})
_NOISE_TAIL_STEP_TYPES = frozenset({
    "CORTEX_STEP_TYPE_SYSTEM_MESSAGE",
    "SYSTEM_MESSAGE",
    "CORTEX_STEP_TYPE_EPHEMERAL_MESSAGE",
    "EPHEMERAL_MESSAGE",
})
_USER_INPUT_STEP_TYPES = frozenset({"CORTEX_STEP_TYPE_USER_INPUT", "USER_INPUT"})
_TIMER_WAIT_STEP_TYPES = frozenset({
    "CORTEX_STEP_TYPE_SCHEDULE",
    "SCHEDULE",
    "CORTEX_STEP_TYPE_SWARM_WAIT",
    "SWARM_WAIT",
})
_LOOPX_WAKE_PREFIX = "LoopX managed heartbeat bootstrap"
_LOCAL_HOME_PATH_RE = re.compile(r"(?:/Users/[^/\s\"']+|/home/[^/\s\"']+|[A-Za-z]:\\Users\\[^\\\s\"']+)")
_CONVERSATION_RUN_STATE_TO_CASCADE_STATUS: dict[str, str] = {
    "RUN_STATE_IDLE": "CASCADE_RUN_STATUS_IDLE",
    "RUN_STATE_RUNNING": "CASCADE_RUN_STATUS_RUNNING",
    "RUN_STATE_CANCELLING": "CASCADE_RUN_STATUS_CANCELLING",
}


def retryable_native_error(error: Any) -> bool:
    """Conservative mapping of the native provider's unstructured error field.

    Only known Google model transport errors qualify. User/model prose, quota,
    auth, cancellation and permission errors do not establish retry authority.
    """
    if isinstance(error, dict):
        error = error.get("shortError")
    if not isinstance(error, str):
        return False
    return error.startswith("agent executor error: generating and executing:") and (
        error.endswith("stream reading error: unexpected EOF")
        or (
            'request failed: Post "https://' in error
            and ':streamGenerateContent?alt=sse": EOF' in error
        )
    )


def _core_args(args: argparse.Namespace, command: list[str]) -> list[str]:
    result = [*loopx_cli_argv(args.cli_bin), "--format", "json"]
    for flag, value in (
        ("--registry", args.registry),
        ("--runtime-root", args.runtime_root),
    ):
        if value:
            result.extend([flag, value])
    return (
        result
        + command
        + [
            "--goal-id",
            args.goal_id,
            "--agent-id",
            args.agent_id,
            "--runtime-profile",
            "antigravity_app",
        ]
    )


def _remaining_timeout(deadline: float | None, limit: float) -> float:
    if deadline is None:
        return limit
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Antigravity Stop deadline expired")
    return min(limit, remaining)


def _admitted(args: argparse.Namespace, *, deadline: float | None = None) -> bool:
    # The retry gate observes Core. The resumed heartbeat reads its own work.
    read = subprocess.run(
        _core_args(args, ["quota", "should-run", "--scheduler-observation"]),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=_remaining_timeout(deadline, _ADMISSION_PROBE_TIMEOUT_SECONDS),
        check=True,
        env={key: value for key, value in os.environ.items() if key != "PYTHONPATH"},
    )
    observation = json.loads(read.stdout)
    should_run = observation.get("should_run") if isinstance(observation, dict) else None
    if not isinstance(should_run, bool):
        raise ValueError("scheduler observation requires a boolean admission decision")
    return should_run


class _WatchdogRoute(NamedTuple):
    registry: Path
    runtime_root: Path
    goal_instance_id: str | None


def _watchdog_route(args: argparse.Namespace) -> _WatchdogRoute | None:
    from ...agent_registry import registered_agent_ids_for_goal
    from ...cli_runtime import resolve_cli_registry
    from ...control_plane.collaboration.goal_instance_scope import goal_accepts_collaboration
    from ...control_plane.projects.registry_codec import load_project_registry
    from ...paths import default_registry_path, resolve_runtime_root
    from ...registry import find_registry_goal
    from ...thread_agent_binding import resolve_registry_thread_agent_binding

    configured_registry = getattr(args, "registry", None)
    runtime_override = getattr(args, "runtime_root", None)
    try:
        registry_path, _ = resolve_cli_registry(
            argparse.Namespace(
                command="quota", quota_command="should-run",
                registry=configured_registry or str(default_registry_path()), runtime_root=runtime_override,
            ),
            ["--registry", configured_registry] if configured_registry else [],
        )
        registry_path = registry_path.resolve()
        snapshot = load_project_registry(registry_path)
        goal = find_registry_goal(snapshot, args.goal_id)
        if (
            goal is None or not goal_accepts_collaboration(goal)
            or args.agent_id not in registered_agent_ids_for_goal(goal)
        ):
            return None
        binding = resolve_registry_thread_agent_binding(
            registry_path=registry_path, registry_snapshot=snapshot,
            host_surface="agy", thread_id=str(args.conversation_id),
        )
        if (
            binding.get("status") != "bound"
            or binding.get("goal_id") != args.goal_id
            or binding.get("agent_id") != args.agent_id
        ):
            return None
        runtime_root = resolve_runtime_root(snapshot, runtime_override, registry_path=registry_path).resolve()
        return _WatchdogRoute(registry_path, runtime_root, goal.get("goal_instance_id"))
    except (OSError, ValueError, TypeError, SystemExit):
        return None


def _probe_pending_inbox_attention(args: argparse.Namespace, route: _WatchdogRoute | None) -> Any:
    from .thread_activity import PendingInboxAttentionProbe, probe_pending_inbox_attention

    if route is None:
        return PendingInboxAttentionProbe(status="unavailable", digest=None)
    return probe_pending_inbox_attention(
        runtime_root=route.runtime_root,
        registry_path=route.registry,
        goal_id=str(args.goal_id),
        agent_id=str(args.agent_id),
    )


def bootstrap_prompt(args: argparse.Namespace) -> str:
    import shlex

    return (
        "LoopX managed heartbeat bootstrap v2\n"
        "Run this command and read its complete fresh JSON result:\n"
        + shlex.join(_core_args(args, ["heartbeat-prompt", "--thin"]))
        + "\nFollow task_body only when ok=true, including current scope, stop, "
        "settlement and scheduler backoff. After quota should-run, run "
        "first_read_command (or select /interaction_contract/agent_channel/required_reads) "
        "and execute every before_work required_read — including manager-inbox read "
        "--attention-only (record adopt/defer/reject via manager-inbox acknowledge "
        "and return conclusions via manager-inbox report) — before Todo work. "
        "Do not replay the failed user request, "
        "create another Goal/Agent, or reuse an old Turn receipt. When "
        "user_channel is DONT_NOTIFY, never echo bare DONT_NOTIFY: stay silent "
        "if supported, else post 1-3 concise progress lines (or 1 idle line), "
        "no user ask. Before ending the "
        "recovered turn (unless stopped), re-arm in-session "
        "schedule(DurationSeconds>=180, TimerCondition='any', Prompt=...) with "
        "the current backoff cadence instead of starting a new conversation."
    )


def _state_path(args: argparse.Namespace) -> Path:
    # Native conversation ids never become path components.
    key = hashlib.sha256(str(args.conversation_id).encode("utf-8")).hexdigest()
    return Path(str(args.state_dir)).expanduser().resolve() / f"{key}.json"


def _stop_error_log_path(args: argparse.Namespace) -> Path:
    key = hashlib.sha256(str(args.conversation_id).encode("utf-8")).hexdigest()
    return Path(str(args.state_dir)).expanduser().resolve() / f"{key}.stop-errors.jsonl"


def _sanitize_stop_error_summary(error: Any, *, max_chars: int = _STOP_ERROR_SUMMARY_MAX_CHARS) -> tuple[str, str]:
    """Extract a bounded, redacted single-line diagnostic summary from a Stop hook error."""
    error_type = type(error).__name__
    raw = ""
    if isinstance(error, Mapping):
        for field in ("shortError", "modelErrorMessage", "userErrorMessage", "message", "error"):
            candidate = error.get(field)
            if isinstance(candidate, str) and candidate.strip():
                raw = candidate
                break
            if isinstance(candidate, Mapping):
                for nested in ("shortError", "modelErrorMessage", "userErrorMessage", "message"):
                    nested_val = candidate.get(nested)
                    if isinstance(nested_val, str) and nested_val.strip():
                        raw = nested_val
                        break
                if raw:
                    break
        if not raw:
            shallow = {
                str(k): v
                for k, v in error.items()
                if str(k) != "fullError" and isinstance(v, (str, int, float, bool, type(None)))
            }
            raw = json.dumps(shallow, ensure_ascii=False, sort_keys=True) if shallow else "{}"
    elif isinstance(error, str):
        raw = error
    elif error is not None:
        raw = str(error)
    compact = " ".join(raw.split())
    redacted = _LOCAL_HOME_PATH_RE.sub("~", HOST_DIAGNOSTIC_CREDENTIAL_PATTERN.sub("[REDACTED]", compact))
    if len(redacted) > max_chars:
        redacted = redacted[: max_chars - 3].rstrip() + "..."
    return error_type, redacted


def _record_unmatched_stop_error(
    args: argparse.Namespace,
    event: Mapping[str, Any],
    *,
    skip_reason: str,
) -> None:
    """Persist a bounded private diagnostic record for unmatched ERROR Stop hooks."""
    try:
        path = _stop_error_log_path(args)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        error_type, error_summary = _sanitize_stop_error_summary(event.get("error"))
        record = {
            "recorded_at": datetime.fromtimestamp(time.time(), tz=timezone.utc).isoformat().replace("+00:00", "Z"),
            "goal_id": str(getattr(args, "goal_id", "")),
            "agent_id": str(getattr(args, "agent_id", "")),
            "termination_reason": str(event.get("terminationReason") or ""),
            "fully_idle": event.get("fullyIdle"),
            "retryable_matched": retryable_native_error(event.get("error")),
            "skip_reason": skip_reason,
            "error_type": error_type,
            "error_summary": error_summary,
        }
        with exclusive_file_lock(path, timeout_seconds=1.0):
            existing: list[str] = []
            if path.exists():
                existing = [
                    line for line in path.read_text(encoding="utf-8", errors="replace").splitlines() if line.strip()
                ]
            existing.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
            bounded = existing[-_MAX_STOP_ERROR_LOG_ENTRIES:]
            temporary = path.with_suffix(".tmp")
            with temporary.open("w", encoding="utf-8") as stream:
                temporary.chmod(0o600)
                stream.write("\n".join(bounded) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            temporary.replace(path)
            fsync_state_directory(path)
    except (OSError, TimeoutError, ValueError):
        return


def _read_state(args: argparse.Namespace) -> dict[str, Any]:
    path = _state_path(args)
    if not path.exists():
        return {}
    raw: object = json.loads(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


@contextmanager
def _state(
    args: argparse.Namespace, *, timeout_seconds: float = _RETRY_STATE_LOCK_TIMEOUT_SECONDS,
) -> Iterator[dict[str, Any]]:
    path = _state_path(args)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path, timeout_seconds=timeout_seconds):
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        yield data
        temporary = path.with_suffix(".tmp")
        with temporary.open("w", encoding="utf-8") as stream:
            temporary.chmod(0o600)
            stream.write(json.dumps(data))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        fsync_state_directory(path)


def _reserve_retry(state: dict[str, Any], input_key: str) -> bool:
    if state.get("input_key") != input_key:
        state.update(input_key=input_key, retries=0)
    if state.get("retries", 0) >= 2 or time.time() - state.get("retry_at", 0) < 60:
        return False
    state.update(retries=state.get("retries", 0) + 1, retry_at=time.time())
    return True


def _native_input(
    args: argparse.Namespace, text: str, *, deadline: float | None = None,
) -> tuple[str, str, int] | None:
    """Freeze the native input identity, including repeated identical messages."""
    address = os.environ.get("ANTIGRAVITY_LS_ADDRESS") or os.environ.get("ANTIGRAVITY_LS_URL")
    token = os.environ.get("ANTIGRAVITY_CSRF_TOKEN")
    if not address and not token:
        endpoint = discover_antigravity_language_server(deadline=deadline)
        if endpoint is None:
            conv_id = getattr(args, "conversation_id", None)
            if isinstance(conv_id, str) and conv_id.strip():
                endpoint = discover_antigravity_cli_endpoint(conv_id, deadline=deadline)
        if endpoint is None:
            return None
        address, token = endpoint["url"], endpoint["csrf_token"]
    elif not address or not token:
        return None
    try:
        url = _local_url(address if "://" in address else "http://" + address)
        payload = {"cascadeId": args.conversation_id}
        before = _rpc_post(
            url,
            token,
            "GetCascadeTrajectory",
            payload,
            timeout=_remaining_timeout(deadline, _NATIVE_INPUT_RPC_TIMEOUT_SECONDS),
        )
        total = before.get("numTotalSteps")
        status = before.get("status")
        trajectory = before.get("trajectory")
        if (
            type(total) is not int
            or total < 1
            or not isinstance(status, str)
            or status not in {"CASCADE_RUN_STATUS_IDLE", "CASCADE_RUN_STATUS_RUNNING"}
            or not isinstance(trajectory, dict)
            or trajectory.get("cascadeId") != args.conversation_id
        ):
            return None

        def fetch_steps(offset: int, end: int) -> Any:
            return _rpc_post(
                url,
                token,
                "GetCascadeTrajectorySteps",
                {**payload, "stepOffset": offset, "startIndex": offset, "endIndex": end},
                timeout=_remaining_timeout(deadline, _NATIVE_INPUT_RPC_TIMEOUT_SECONDS),
            ).get("steps")

        start = max(0, total - 128)
        loaded = _read_trajectory_steps(fetch_steps, start=start, total=total)
        if loaded is None:
            return None
        indexed, covered = loaded
        inputs = [
            (index, step)
            for index, step in indexed
            if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
        ]
        if not inputs and start:
            loaded_full = _read_trajectory_steps(fetch_steps, start=0, total=total)
            if loaded_full is None:
                return None
            indexed, covered = loaded_full
            inputs = [
                (index, step)
                for index, step in indexed
                if step.get("type") == "CORTEX_STEP_TYPE_USER_INPUT"
            ]
        after = _rpc_post(
            url,
            token,
            "GetCascadeTrajectory",
            payload,
            timeout=_remaining_timeout(deadline, _NATIVE_INPUT_RPC_TIMEOUT_SECONDS),
        )
    except (ValueError, CodexChatAgentError, OSError):
        return None
    trajectory = after.get("trajectory")
    if (
        not inputs
        or covered != total
        or after.get("status") != status
        or after.get("numTotalSteps") != total
        or not isinstance(trajectory, dict)
        or trajectory.get("cascadeId") != args.conversation_id
    ):
        return None
    index, user = inputs[-1]
    metadata = user.get("metadata")
    created = metadata.get("createdAt") if isinstance(metadata, dict) else None
    user_input = user.get("userInput")
    if (
        not isinstance(created, str)
        or not created
        or not isinstance(user_input, dict)
        or user_input.get("userResponse") != text
    ):
        return None
    anchor = json.dumps([args.conversation_id, index, created, text])
    return hashlib.sha256(anchor.encode()).hexdigest(), status, total


def stop_hook(args: argparse.Namespace, event: dict[str, Any]) -> dict[str, Any]:
    if (
        event.get("conversationId") != args.conversation_id
        or event.get("terminationReason") != "ERROR"
    ):
        return {}
    if event.get("fullyIdle") is not True:
        _record_unmatched_stop_error(args, event, skip_reason="not_fully_idle")
        return {}
    if not retryable_native_error(event.get("error")):
        _record_unmatched_stop_error(args, event, skip_reason="non_retryable_error")
        return {}
    text = event.get("lastUserInput")
    if not isinstance(text, str) or not text:
        _record_unmatched_stop_error(args, event, skip_reason="missing_last_user_input")
        return {}
    deadline = time.monotonic() + AGY_STOP_HOOK_TIMEOUT_SECONDS - _STOP_REPLY_MARGIN_SECONDS
    recheck_deadline = deadline - _RETRY_STATE_LOCK_TIMEOUT_SECONDS
    # Keep time for both Core observation and a fresh native snapshot before writing a retry.
    admission_deadline = recheck_deadline - _NATIVE_INPUT_RPC_TIMEOUT_SECONDS
    initial_deadline = admission_deadline - _NATIVE_INPUT_RPC_TIMEOUT_SECONDS
    try:
        native = _native_input(args, text, deadline=initial_deadline)
        if native is None or not _admitted(args, deadline=admission_deadline):
            return {}
        if _native_input(args, text, deadline=recheck_deadline) != native:
            return {}
        prompt = bootstrap_prompt(args)
        with _state(args, timeout_seconds=_remaining_timeout(deadline, _RETRY_STATE_LOCK_TIMEOUT_SECONDS)) as state:
            _remaining_timeout(deadline, _RETRY_STATE_LOCK_TIMEOUT_SECONDS)
            if not _reserve_retry(state, native[0]):
                return {}
    except (TimeoutError, subprocess.TimeoutExpired):
        return {}
    # Reservation is durable before returning the native continuation decision.
    return {"decision": "continue", "reason": prompt}


def _parse_iso_epoch(raw: object) -> float | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    normalized = raw.strip()
    if normalized.endswith(("Z", "z")):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _process_start_epoch(pid: int) -> float | None:
    if pid <= 0:
        return None
    try:
        completed = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=2,
            env={**os.environ, "LC_ALL": "C", "LANG": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    normalized = " ".join(completed.stdout.strip().split())
    if not normalized:
        return None
    try:
        return datetime.strptime(normalized, "%a %b %d %H:%M:%S %Y").timestamp()
    except ValueError:
        return None


def discover_antigravity_cli_endpoint(
    conversation_id: str,
    env: Mapping[str, str] | None = None,
    *,
    deadline: float | None = None,
    rpc_post_fn: RpcPostFn = _rpc_post,
    run_command_fn: CommandRunner = _default_run_command,
    getuid_fn: Callable[[], int | None] = _default_uid,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> AntigravityEndpointDict | None:
    """Discover the live ``agy`` CLI daemon owning ``conversation_id``.

    Antigravity CLI processes share on-disk conversation state and all answer
    ``ConversationService/GetConversation`` (returning ``RUN_STATE_IDLE`` for
    conversations loaded in a sibling process), so ownership must be verified
    against ``GetAllCascadeTrajectories.trajectorySummaries``. Kept local to
    ``loopx.hosts.agy`` so desktop/Steward discovery never picks up CLI TUIs.
    """
    conv_id = str(conversation_id or "").strip()
    if not conv_id:
        return None
    source_env = os.environ if env is None else env
    explicit_token = str(source_env.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    explicit_ls_url = str(source_env.get("ANTIGRAVITY_LS_URL") or "").strip()
    inherited_ls_address = str(
        (source_env.get("ANTIGRAVITY_LS_ADDRESS") if explicit_token else "") or ""
    ).strip()
    if explicit_ls_url or (explicit_token and not inherited_ls_address):
        return None
    if inherited_ls_address:
        raw_url = (
            f"http://{inherited_ls_address}"
            if "://" not in inherited_ls_address
            else inherited_ls_address
        )
        try:
            _local_url(raw_url)
        except ValueError:
            return None

    raw_cli_home = str(source_env.get("AGY_CLI_HOME") or "").strip()
    if raw_cli_home:
        cli_home = Path(raw_cli_home).expanduser()
    else:
        raw_home = str(source_env.get("HOME") or "").strip()
        cli_home = (Path(raw_home).expanduser() if raw_home else Path.home()) / DEFAULT_AGY_HOME
    daemon_dir = cli_home / "daemon"
    if daemon_dir.is_symlink() or not daemon_dir.is_dir():
        return None
    meta_files: list[tuple[float, Path]] = []
    for file_path in daemon_dir.glob("cli_*.json"):
        try:
            if not file_path.is_symlink() and file_path.is_file():
                meta_files.append((file_path.stat().st_mtime, file_path))
        except OSError:
            continue
    if not meta_files:
        return None

    process_timeout = 3.0 if deadline is None else min(3.0, deadline - monotonic_fn())
    if process_timeout <= 0:
        return None
    try:
        uid = getuid_fn()
        if uid is None:
            return None
        ps_out = run_command_fn(
            ["ps", "-u", str(uid), "-o", "pid=,command="],
            timeout=process_timeout,
        )
    except Exception:
        return None

    cli_pids: dict[int, bool] = {}
    for line in ps_out.splitlines():
        match = re.match(r"^\s*(\d+)\s+(\S+)(.*)$", line)
        if not match:
            continue
        pid, exe, rest = int(match.group(1)), match.group(2), match.group(3)
        if pid <= 0 or Path(exe).name != "agy":
            continue
        cli_pids[pid] = bool(re.search(r"(?:^|\s)server\s+run(?:\s|$)", rest))
    if not cli_pids:
        return None

    seen: set[tuple[int, int]] = set()
    candidates: list[tuple[bool, float, int, int, str]] = []
    for mtime, file_path in sorted(meta_files, key=lambda item: item[0], reverse=True):
        try:
            data: object = json.loads(file_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not isinstance(data, dict):
            continue
        pid_raw, port_raw, token_raw = data.get("pid"), data.get("httpPort"), data.get("csrfToken")
        if (
            type(pid_raw) is not int
            or pid_raw <= 0
            or pid_raw not in cli_pids
            or data.get("subclientType") not in (None, "cli")
            or type(port_raw) is not int
            or not (1 <= port_raw <= 65535)
            or not isinstance(token_raw, str)
            or not token_raw.strip()
            or (pid_raw, port_raw) in seen
        ):
            continue
        seen.add((pid_raw, port_raw))
        candidates.append((cli_pids[pid_raw], mtime, pid_raw, port_raw, token_raw.strip()))
    # Probe shared `agy ... server run` daemons before individual TUI sessions.
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)

    discovery_deadline = monotonic_fn() + 4.0
    probe_deadline = min(discovery_deadline, deadline) if deadline is not None else discovery_deadline
    for _, _, pid_val, port_val, token_val in candidates:
        remaining = probe_deadline - monotonic_fn()
        if remaining <= 0:
            break
        url = f"http://127.0.0.1:{port_val}"
        try:
            resp = rpc_post_fn(
                url,
                token_val,
                "GetAllCascadeTrajectories",
                {},
                timeout=min(1.5, remaining),
            )
        except CodexChatAgentError:
            continue
        summaries = resp.get("trajectorySummaries")
        if isinstance(summaries, dict) and isinstance(summaries.get(conv_id), dict):
            return as_endpoint_dict({
                "url": url,
                "csrf_token": token_val,
                "pid": pid_val,
                "source": "cli_daemon_discovery",
            })
    return None


def _endpoint_tuple(endpoint: Mapping[str, object] | None) -> tuple[str, str, int | None] | None:
    if endpoint is None:
        return None
    url, token = endpoint.get("url"), endpoint.get("csrf_token")
    if not isinstance(url, str) or not isinstance(token, str):
        return None
    raw_pid = endpoint.get("pid")
    pid = raw_pid if type(raw_pid) is int and raw_pid > 0 else None
    return url, token, pid


def _discover_endpoint() -> tuple[str, str, int | None] | None:
    return _endpoint_tuple(discover_antigravity_language_server())


def _probe_conversation_service(
    url: str,
    csrf_token: str,
    conversation_id: str,
    *,
    timeout: float = _CONVERSATION_SERVICE_TIMEOUT_SECONDS,
) -> tuple[str, float | None] | None:
    """Query the lightweight ``ConversationService/GetConversation`` endpoint first.

    Returns ``(cascade_status, update_epoch)`` in O(1) without transferring
    trajectory summaries or steps, or ``None`` so callers can fall back to
    ``GetAllCascadeTrajectories`` on older Language Server builds.
    """
    try:
        endpoint = f"{_local_url(url)}/product.v1.ConversationService/GetConversation"
        req = urllib.request.Request(
            endpoint,
            data=json.dumps({"conversationId": conversation_id}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": csrf_token,
            },
            method="POST",
        )
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data: object = json.loads(raw) if raw.strip() else {}
    except (
        ValueError,
        OSError,
        urllib.error.URLError,
        TimeoutError,
        json.JSONDecodeError,
        UnicodeDecodeError,
    ):
        return None
    if not isinstance(data, dict):
        return None
    resp_id = data.get("id")
    if resp_id is not None and resp_id != conversation_id:
        return None
    state_obj = data.get("state")
    if not isinstance(state_obj, dict):
        return None
    run_state = state_obj.get("runState")
    if not isinstance(run_state, str):
        return None
    status = _CONVERSATION_RUN_STATE_TO_CASCADE_STATUS.get(run_state)
    if status is None:
        return None
    update_epoch = _parse_iso_epoch(state_obj.get("updateTime"))
    if status == "CASCADE_RUN_STATUS_IDLE" and update_epoch is None:
        return None
    return status, update_epoch


def _probe_cascade_summary(
    url: str, csrf_token: str, conversation_id: str
) -> tuple[str, float | None] | None:
    fast = _probe_conversation_service(url, csrf_token, conversation_id)
    if fast is not None:
        return fast

    try:
        resp = _rpc_post(
            _local_url(url),
            csrf_token,
            "GetAllCascadeTrajectories",
            {},
            timeout=_CASCADE_SUMMARY_TIMEOUT_SECONDS,
        )
    except (ValueError, CodexChatAgentError, OSError):
        return None
    summaries = resp.get("trajectorySummaries")
    if not isinstance(summaries, dict):
        return None
    entry = summaries.get(conversation_id)
    if not isinstance(entry, dict):
        return None
    status = entry.get("status")
    if not isinstance(status, str) or not status:
        return None
    return status, _parse_iso_epoch(entry.get("lastModifiedTime"))


def _send_wake_message(
    url: str, csrf_token: str, conversation_id: str, prompt: str
) -> None:
    _rpc_post(
        _local_url(url),
        csrf_token,
        "SendUserCascadeMessage",
        {"cascadeId": conversation_id, "items": [{"text": prompt}]},
        timeout=15.0,
    )


_MAX_CONFIRMED_DELIVERIES = 8
_INFLIGHT_CONCURRENT_HOLD_SECONDS = 60.0
_WAKE_RECEIPT_PAGE_SIZE = 128


def _is_confirmed_unsent_error(exc: BaseException) -> bool:
    """Return True only when the wake RPC demonstrably failed before server execution."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, ConnectionRefusedError):
            return True
        if isinstance(cur, urllib.error.URLError):
            return isinstance(cur.reason, ConnectionRefusedError)
        cur = cur.__cause__
    return False


def _wake_signal_keys(value: object) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        return ()
    return tuple(key for key in value if isinstance(key, str))


def _append_confirmed_delivery(
    state: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str,
    conversation_id: str,
    sent_at_epoch: float,
    delivered_at: str,
    prompt_sha256: str,
    signal_keys: tuple[str, ...] = (),
) -> None:
    entry: dict[str, Any] = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "conversation_id": conversation_id,
        "sent_at_epoch": sent_at_epoch,
        "delivered_at": delivered_at,
        "prompt_sha256": prompt_sha256,
    }
    if signal_keys:
        entry["inbox_signal_keys"] = list(signal_keys)
    raw_list = state.get("confirmed_deliveries")
    history = [item for item in raw_list if isinstance(item, dict)] if isinstance(raw_list, list) else []
    history.append(entry)
    state["confirmed_deliveries"] = history[-_MAX_CONFIRMED_DELIVERIES:]
    state["last_confirmed_delivery"] = entry


class _WakeReceiptObservation(NamedTuple):
    inflight: Mapping[str, Any]
    delivered_at: str | None
    next_step: int | None


def _wake_reserved_at(inflight: Mapping[str, Any]) -> float:
    reserved = inflight.get("reserved_at")
    return float(reserved) if isinstance(reserved, (int, float)) and not isinstance(reserved, bool) else 0.0


def _read_wake_receipt(
    args: argparse.Namespace,
    *,
    url: str,
    csrf: str,
    inflight: Mapping[str, Any],
) -> tuple[str | None, int | None]:
    """Return exact send evidence or a position for the next bounded scan."""
    from .thread_activity import (
        _safe_conversation_dir,
        antigravity_brain_root,
        find_transcript_prompt_receipt,
    )

    prompt_sha256 = str(inflight.get("prompt_sha256") or "")
    min_epoch = _wake_reserved_at(inflight) - LS_RESTART_SKEW_SECONDS
    if not prompt_sha256:
        return None, None

    brain_root = antigravity_brain_root()
    if brain_root.is_dir() and not brain_root.is_symlink():
        conv_dir = _safe_conversation_dir(brain_root, str(args.conversation_id))
        if conv_dir is not None and conv_dir.is_dir():
            matched_iso = find_transcript_prompt_receipt(
                conv_dir=conv_dir,
                brain_root=brain_root,
                prompt_sha256=prompt_sha256,
                min_epoch=min_epoch,
            )
            if matched_iso is not None:
                return matched_iso, None

    try:
        local = _local_url(url)
        payload = {"cascadeId": args.conversation_id}
        resp = _rpc_post(
            local, csrf, "GetCascadeTrajectory", payload, timeout=_NATIVE_INPUT_RPC_TIMEOUT_SECONDS,
        )
    except (ValueError, CodexChatAgentError, OSError):
        return None, None
    total, trajectory = resp.get("numTotalSteps"), resp.get("trajectory")
    if type(total) is not int or total < 0 or not isinstance(trajectory, dict):
        return None, None
    if trajectory.get("cascadeId") != args.conversation_id:
        return None, None
    if total == 0:
        return None, 0

    def scan_page(start: int) -> tuple[str | None, int | None]:
        end = min(start + _WAKE_RECEIPT_PAGE_SIZE, total)
        try:
            steps = _rpc_post(
                local, csrf, "GetCascadeTrajectorySteps",
                {**payload, "stepOffset": start, "startIndex": start, "endIndex": end},
                timeout=_NATIVE_INPUT_RPC_TIMEOUT_SECONDS,
            ).get("steps")
            if not isinstance(steps, list):
                return None, None
            # Some older servers honor the requested range without emitting indices.
            coverage_end = end if len(steps) == end - start else total
            base, indexed, covered = _index_step_batch(steps, start, coverage_end)
        except (ValueError, CodexChatAgentError, OSError):
            return None, None
        if base > start or covered <= start:
            return None, None
        for index, step in indexed:
            if not start <= index < end or step.get("type") != "CORTEX_STEP_TYPE_USER_INPUT":
                continue
            user_input = step.get("userInput")
            value = user_input.get("userResponse") if isinstance(user_input, dict) else None
            if not isinstance(value, str) or hashlib.sha256(value.encode("utf-8")).hexdigest() != prompt_sha256:
                continue
            meta = step.get("metadata")
            created_epoch = _parse_iso_epoch(meta.get("createdAt") if isinstance(meta, dict) else None)
            if created_epoch is not None and created_epoch >= min_epoch:
                return datetime.fromtimestamp(created_epoch, tz=timezone.utc).isoformat().replace("+00:00", "Z"), None
        return None, min(covered, end)

    # Check recent steps first. Independently advance across older pages so a
    # growing tail cannot strand an earlier receipt behind its moving window.
    raw_offset = inflight.get("receipt_scan_offset")
    offset = raw_offset if type(raw_offset) is int and 0 <= raw_offset < total else 0
    tail = max(0, total - _WAKE_RECEIPT_PAGE_SIZE)
    receipt, covered = scan_page(tail)
    if receipt is not None:
        return receipt, None
    if covered is None or not tail <= offset < covered:
        if offset == tail:
            return None, None
        receipt, covered = scan_page(offset)
        if receipt is not None:
            return receipt, None
    # Empty coverage does not prove that the provider rejected the original send.
    return None, 0 if covered == total else covered


def _reconcile_state_in_memory(
    args: argparse.Namespace,
    working: dict[str, Any],
    *,
    inbox_probe: Any,
    observation: _WakeReceiptObservation | None,
) -> bool:
    """Apply readback only while the original reservation is still current."""
    changed = False
    probe_status = getattr(inbox_probe, "status", "unavailable")
    inflight = working.get("inflight_inbox_wake")
    if observation is not None and isinstance(inflight, dict) and inflight == observation.inflight:
        if observation.delivered_at is not None:
            reserved_at = _wake_reserved_at(inflight)
            digest = inflight.get("digest")
            if isinstance(digest, str) and digest:
                working["last_woken_inbox_digest"] = digest
                working["last_inbox_woken_at"] = reserved_at
            # Old reservations can be resolved without attributing them to the current scope.
            goal_id, agent_id = inflight.get("goal_id"), inflight.get("agent_id")
            if isinstance(goal_id, str) and goal_id and isinstance(agent_id, str) and agent_id:
                _append_confirmed_delivery(
                    working,
                    goal_id=goal_id,
                    agent_id=agent_id,
                    conversation_id=str(args.conversation_id),
                    sent_at_epoch=reserved_at,
                    delivered_at=observation.delivered_at,
                    prompt_sha256=str(inflight.get("prompt_sha256") or ""),
                    signal_keys=_wake_signal_keys(inflight.get("signal_keys")),
                )
            working.pop("inflight_inbox_wake", None)
            changed = True
        else:
            if inflight.get("state") != "ambiguous":
                inflight["state"] = "ambiguous"
                changed = True
            if observation.next_step is not None and inflight.get("receipt_scan_offset", 0) != observation.next_step:
                inflight["receipt_scan_offset"] = observation.next_step
                changed = True

    if probe_status == "empty":
        if "last_woken_inbox_digest" in working:
            working.pop("last_woken_inbox_digest", None)
            changed = True
        receipts = working.get("confirmed_deliveries")
        if isinstance(receipts, list):
            for receipt in (*receipts, working.get("last_confirmed_delivery")):
                if (isinstance(receipt, dict) and receipt.get("goal_id") == str(args.goal_id)
                        and receipt.get("agent_id") == str(args.agent_id)
                        and "inbox_signal_keys" in receipt):
                    # The provider receipt remains evidence after the Inbox empties.
                    receipt.pop("inbox_signal_keys")
                    changed = True

    return changed


def _has_new_inbox_attention(state: Mapping[str, object], digest: str | None, keys: tuple[str, ...]) -> bool:
    if not digest:
        return False
    receipts = state.get("confirmed_deliveries")
    if keys and isinstance(receipts, list):
        confirmed = {
            key
            for receipt in receipts if isinstance(receipt, dict)
            for key in _wake_signal_keys(receipt.get("inbox_signal_keys"))
        }
        if confirmed:
            return not confirmed.issuperset(keys)
    return state.get("last_woken_inbox_digest") != digest


def _wake_reason(
    *,
    state: Mapping[str, object],
    now: float,
    last_modified_epoch: float,
    ls_pid: int | None,
    ls_start_epoch: float | None,
    long_idle_seconds: int,
    cooldown_seconds: int,
    pending_inbox_digest: str | None = None,
    pending_inbox_signal_keys: tuple[str, ...] = (),
) -> str | None:
    # The inbox digest can change while the same conversation's wake is in flight.
    if isinstance(state.get("inflight_inbox_wake"), Mapping):
        return None

    # A newly started Language Server older turns never saw proves an OS reboot
    # or LS restart; active swarm_wait / schedule sleeps keep the same LS PID.
    if (
        ls_pid is not None
        and ls_start_epoch is not None
        and ls_start_epoch > last_modified_epoch + LS_RESTART_SKEW_SECONDS
    ):
        prior_pid = state.get("last_woken_ls_pid")
        prior_start = state.get("last_woken_ls_start_epoch")
        same_ls_instance = prior_pid == ls_pid and (
            not isinstance(prior_start, (int, float))
            or isinstance(prior_start, bool)
            or abs(float(prior_start) - ls_start_epoch) <= 2.0
        )
        if not same_ls_instance:
            return "ls_restarted_since_last_turn"

    if _has_new_inbox_attention(state, pending_inbox_digest, pending_inbox_signal_keys):
        prior_inbox_wake = state.get("last_inbox_woken_at")
        since_inbox_wake = (
            now - float(prior_inbox_wake)
            if isinstance(prior_inbox_wake, (int, float))
            and not isinstance(prior_inbox_wake, bool)
            else float("inf")
        )
        if since_inbox_wake >= MIN_INBOX_WAKE_COOLDOWN_SECONDS:
            return "pending_inbox_attention"

    effective_long_idle = max(60, int(long_idle_seconds))
    effective_cooldown = max(MIN_STALL_COOLDOWN_SECONDS, int(cooldown_seconds))
    prior_wake = state.get("last_woken_at")
    since_wake = (
        now - float(prior_wake)
        if isinstance(prior_wake, (int, float)) and not isinstance(prior_wake, bool)
        else float("inf")
    )
    if (now - last_modified_epoch) >= effective_long_idle and since_wake >= effective_cooldown:
        return "long_idle_fallback"
    return None


def _is_timer_wait_step(step: Mapping[str, Any]) -> bool:
    """Return True for Antigravity schedule/swarm_wait timer steps that must not block wakes."""
    step_type = str(step.get("type") or "")
    if step_type in _TIMER_WAIT_STEP_TYPES:
        return True
    generic = step.get("generic")
    if isinstance(generic, Mapping):
        tool_name = str(generic.get("toolName") or generic.get("name") or "").strip().lower()
        if tool_name in {"schedule", "swarm_wait"}:
            return True
        args_val = generic.get("args")
        if isinstance(args_val, Mapping) and any(
            key in args_val for key in ("DurationSeconds", "CronExpression", "TimerCondition")
        ):
            return True
        if isinstance(args_val, str) and any(
            token in args_val for token in ('"DurationSeconds"', '"CronExpression"', '"TimerCondition"')
        ):
            return True
    task_details = step.get("taskDetails")
    if isinstance(task_details, Mapping):
        description = str(task_details.get("description") or "").lstrip()
        title = str(task_details.get("title") or "").strip().lower()
        if (
            description.startswith(("Timer:", "Cron:"))
            or title.endswith((" timer", " cron"))
            or title in {"timer", "cron"}
        ):
            return True
    return False


def _step_user_input_text(step: Mapping[str, Any]) -> str | None:
    user_input = step.get("userInput")
    if isinstance(user_input, Mapping):
        response = user_input.get("userResponse")
        if isinstance(response, str) and response:
            return response
        items = user_input.get("items")
        if isinstance(items, list):
            for entry in items:
                item_text = entry.get("text") if isinstance(entry, Mapping) else None
                if isinstance(item_text, str) and item_text:
                    return item_text
    text = step.get("text")
    return text if isinstance(text, str) and text else None


def _is_cleared_non_user_visible_error_step(step: Mapping[str, Any]) -> bool:
    """Match Antigravity's native cleared-retry error steps that need no user recovery."""
    if step.get("status") != "CORTEX_STEP_STATUS_CLEARED":
        return False
    error_msg = step.get("errorMessage")
    return not (isinstance(error_msg, Mapping) and error_msg.get("shouldShowUser") is True)


def _step_error_anchor(index: int, step: Mapping[str, Any]) -> tuple[str, float | None]:
    meta = step.get("metadata")
    created_at = meta.get("createdAt") if isinstance(meta, Mapping) else step.get("created_at")
    error_id = None
    error_msg = step.get("errorMessage")
    if isinstance(error_msg, Mapping):
        nested = error_msg.get("error")
        if isinstance(nested, Mapping) and isinstance(nested.get("errorId"), str):
            error_id = nested["errorId"]
    anchor = f"{index}:{error_id or created_at or ''}:{step.get('type') or ''}"
    return anchor, _parse_iso_epoch(created_at)


def _probe_wake_blockers(
    args: argparse.Namespace,
    *,
    url: str,
    csrf: str,
    state: Mapping[str, Any],
    now: float,
) -> tuple[dict[str, Any] | None, str | None]:
    """Inspect trajectory tail before waking to prevent Send-all stacking or active-task disruption."""
    try:
        local = _local_url(url)
        payload = {"cascadeId": args.conversation_id}
        resp = _rpc_post(
            local, csrf, "GetCascadeTrajectory", payload, timeout=_CASCADE_SUMMARY_TIMEOUT_SECONDS,
        )
    except (ValueError, CodexChatAgentError, OSError):
        return None, None
    total, trajectory = resp.get("numTotalSteps"), resp.get("trajectory")
    if (
        type(total) is not int
        or total <= 0
        or not isinstance(trajectory, dict)
        or trajectory.get("cascadeId") != args.conversation_id
    ):
        return None, None
    start = max(0, total - _WAKE_BLOCKER_TAIL_WINDOW)
    try:
        steps = _rpc_post(
            local,
            csrf,
            "GetCascadeTrajectorySteps",
            {**payload, "stepOffset": start, "startIndex": start, "endIndex": total},
            timeout=_CASCADE_SUMMARY_TIMEOUT_SECONDS,
        ).get("steps")
        if not isinstance(steps, list) or not steps:
            return None, None
        coverage_end = total if len(steps) == total - start else total
        _, indexed, _ = _index_step_batch(steps, start, coverage_end)
    except (ValueError, CodexChatAgentError, OSError):
        return None, None
    if not indexed:
        return None, None

    for idx, step in indexed:
        step_type = step.get("type")
        if (
            step.get("status") in _RUNNING_STEP_STATUSES
            and step_type not in _NOISE_TAIL_STEP_TYPES
            and step_type not in _USER_INPUT_STEP_TYPES
            and not _is_timer_wait_step(step)
        ):
            return {
                "reason": "active_background_task",
                "step_index": idx,
                "step_type": str(step_type or ""),
            }, None

    tail_entry: tuple[int, Mapping[str, Any]] | None = None
    for idx, step in reversed(indexed):
        if step.get("type") in _NOISE_TAIL_STEP_TYPES:
            continue
        tail_entry = (idx, step)
        break
    if tail_entry is None:
        return None, None

    tail_idx, tail_step = tail_entry
    tail_type = tail_step.get("type")
    if tail_type in _USER_INPUT_STEP_TYPES:
        text = _step_user_input_text(tail_step)
        known_hashes: set[str] = set()
        for candidate in (
            state.get("last_woken_prompt_sha256"),
            state.get("inflight_inbox_wake", {}).get("prompt_sha256")
            if isinstance(state.get("inflight_inbox_wake"), Mapping)
            else None,
            state.get("last_confirmed_delivery", {}).get("prompt_sha256")
            if isinstance(state.get("last_confirmed_delivery"), Mapping)
            else None,
        ):
            if isinstance(candidate, str) and candidate:
                known_hashes.add(candidate)
        if isinstance(text, str) and (
            text.lstrip().startswith(_LOOPX_WAKE_PREFIX)
            or hashlib.sha256(text.encode("utf-8")).hexdigest() in known_hashes
        ):
            return {"reason": "queued_wake_pending", "step_index": tail_idx}, None

    if (
        (tail_type in _ERROR_STEP_TYPES or tail_step.get("status") in _ERROR_STEP_STATUSES)
        and not _is_cleared_non_user_visible_error_step(tail_step)
    ):
        anchor, created_epoch = _step_error_anchor(tail_idx, tail_step)
        if state.get("last_woken_error_anchor") == anchor:
            return {
                "reason": "error_tail_unrecovered",
                "step_index": tail_idx,
                "error_anchor": anchor,
            }, anchor
        if created_epoch is not None and 0.0 <= (now - created_epoch) < _ERROR_TAIL_COOLDOWN_SECONDS:
            return {
                "reason": "recent_error_cooldown",
                "step_index": tail_idx,
                "error_anchor": anchor,
            }, anchor
        return None, anchor

    return None, None


def heartbeat_tick(args: argparse.Namespace) -> dict[str, object]:
    """Wake an idle Antigravity conversation on LS restart, new Inbox attention, or stall."""
    endpoint = _discover_endpoint()
    if endpoint is None:
        conv_id = getattr(args, "conversation_id", None)
        if isinstance(conv_id, str) and conv_id.strip():
            endpoint = _endpoint_tuple(discover_antigravity_cli_endpoint(conv_id))
    if endpoint is None:
        return {"ok": True, "action": "skipped", "reason": "language_server_unavailable"}
    url, token, ls_pid = endpoint
    summary = _probe_cascade_summary(url, token, args.conversation_id)
    if summary is None:
        return {"ok": True, "action": "skipped", "reason": "conversation_not_found"}
    status, last_modified_epoch = summary
    if status != "CASCADE_RUN_STATUS_IDLE":
        return {"ok": True, "action": "skipped", "reason": "not_idle", "status": status}
    if last_modified_epoch is None:
        return {"ok": True, "action": "skipped", "reason": "missing_last_modified_time", "status": status}

    ls_start_epoch = _process_start_epoch(ls_pid) if ls_pid is not None else None
    long_idle = int(getattr(args, "long_idle_seconds", DEFAULT_LONG_IDLE_SECONDS))
    cooldown = int(getattr(args, "cooldown_seconds", DEFAULT_STALL_COOLDOWN_SECONDS))
    is_dry_run = bool(getattr(args, "dry_run", False))

    now = time.time()
    route = _watchdog_route(args)
    inbox_probe = _probe_pending_inbox_attention(args, route)
    inbox_digest = (
        str(inbox_probe.digest)
        if getattr(inbox_probe, "status", None) == "pending" and inbox_probe.digest
        else None
    )
    prior_state: dict[str, Any] = json.loads(json.dumps(_read_state(args)))
    observation = None
    inflight = prior_state.get("inflight_inbox_wake")
    if isinstance(inflight, dict) and (inflight.get("state") == "ambiguous"
            or now - _wake_reserved_at(inflight) >= _INFLIGHT_CONCURRENT_HOLD_SECONDS):
        receipt, next_step = _read_wake_receipt(args, url=url, csrf=token, inflight=inflight)
        observation = _WakeReceiptObservation(dict(inflight), receipt, next_step)
    reconciled_changed = _reconcile_state_in_memory(
        args, prior_state, inbox_probe=inbox_probe, observation=observation,
    )
    if reconciled_changed and not is_dry_run:
        with _state(args) as state:
            locked_probe = _probe_pending_inbox_attention(args, _watchdog_route(args))
            _reconcile_state_in_memory(
                args, state, inbox_probe=locked_probe, observation=observation,
            )
            prior_state = json.loads(json.dumps(state))

    if _wake_reason(
        state=prior_state,
        now=now,
        last_modified_epoch=last_modified_epoch,
        ls_pid=ls_pid,
        ls_start_epoch=ls_start_epoch,
        long_idle_seconds=long_idle,
        cooldown_seconds=cooldown,
        pending_inbox_digest=inbox_digest,
        pending_inbox_signal_keys=_wake_signal_keys(getattr(inbox_probe, "signal_keys", None)),
    ) is None:
        inflight = prior_state.get("inflight_inbox_wake")
        held_ambiguous = (
            isinstance(inflight, Mapping)
            and inflight.get("state") == "ambiguous"
        )
        return {
            "ok": True,
            "action": "skipped",
            "reason": "ambiguous_wake_unverified" if held_ambiguous else "active_wait_or_cooldown",
            "status": status,
        }

    if route is None:
        return {"ok": True, "action": "skipped", "reason": "conversation_not_bound", "status": status}
    blocker, tail_error_anchor = _probe_wake_blockers(
        args, url=url, csrf=token, state=prior_state, now=now,
    )
    if blocker is not None:
        return {"ok": True, "action": "skipped", "status": status, **blocker}
    pinned_args = argparse.Namespace(
        **{**vars(args), "registry": str(route.registry), "runtime_root": str(route.runtime_root)},
    )
    try:
        admitted = _admitted(pinned_args)
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"ok": False, "action": "skipped", "reason": "scheduler_admission_unavailable", "status": status}
    if not admitted:
        return {"ok": True, "action": "skipped", "reason": "not_admitted", "status": status}
    if is_dry_run:
        if _watchdog_route(args) != route:
            return {"ok": True, "action": "skipped", "reason": "conversation_changed", "status": status}
        return {"ok": True, "action": "would_wake", "status": status, "ls_pid": ls_pid}

    latest = _probe_cascade_summary(url, token, args.conversation_id)
    if latest is None or latest[0] != "CASCADE_RUN_STATUS_IDLE" or latest[1] != last_modified_epoch:
        return {
            "ok": True, "action": "skipped", "reason": "conversation_changed",
            "status": latest[0] if latest is not None else None,
        }

    prompt_text = bootstrap_prompt(pinned_args)
    reserved_reason: str | None = None
    locked_now = 0.0
    locked_inbox_digest: str | None = None
    locked_signal_keys: tuple[str, ...] = ()
    prior_snapshot: dict[str, Any] = {}
    wake_fields = (
        "last_woken_at", "last_wake_reason", "last_woken_modified_at",
        "last_woken_ls_pid", "last_woken_ls_start_epoch",
        "last_woken_prompt_sha256", "last_woken_error_anchor",
        "last_wake_reservation_id",
    )
    wake_reservation_id = uuid4().hex
    with _state(args) as state:
        locked_now = time.time()
        # Mail can arrive while the scheduler admits an otherwise eligible restart wake.
        locked_probe = _probe_pending_inbox_attention(args, route)
        if locked_probe.status == "pending" and locked_probe.digest:
            locked_inbox_digest = locked_probe.digest
            locked_signal_keys = _wake_signal_keys(getattr(locked_probe, "signal_keys", None))
        if _watchdog_route(args) != route:
            return {"ok": True, "action": "skipped", "reason": "conversation_changed", "status": status}
        reserved_reason = _wake_reason(
            state=state,
            now=locked_now,
            last_modified_epoch=last_modified_epoch,
            ls_pid=ls_pid,
            ls_start_epoch=ls_start_epoch,
            long_idle_seconds=long_idle,
            cooldown_seconds=cooldown,
            pending_inbox_digest=locked_inbox_digest,
            pending_inbox_signal_keys=locked_signal_keys,
        )
        if reserved_reason is None:
            return {"ok": True, "action": "skipped", "reason": "cooldown_or_dedup_under_lock", "status": status}
        prior_snapshot = {key: state[key] for key in wake_fields if key in state}
        state["last_woken_at"] = locked_now
        state["last_wake_reason"] = reserved_reason
        state["last_woken_modified_at"] = last_modified_epoch
        state["last_wake_reservation_id"] = wake_reservation_id
        inbox_wake = locked_inbox_digest is not None
        if inbox_wake:
            # Exact transcript matching must distinguish consecutive bootstrap sends.
            prompt_text += f"\nHost wake attempt {uuid4().hex}\n"
        prompt_sha256 = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
        state["last_woken_prompt_sha256"] = prompt_sha256
        if tail_error_anchor is not None:
            state["last_woken_error_anchor"] = tail_error_anchor
        else:
            state.pop("last_woken_error_anchor", None)
        if inbox_wake:
            state["inflight_inbox_wake"] = {
                "digest": locked_inbox_digest,
                "goal_id": str(args.goal_id),
                "agent_id": str(args.agent_id),
                "reserved_at": locked_now,
                "prompt_sha256": prompt_sha256,
                "state": "inflight",
                "signal_keys": list(locked_signal_keys),
            }
        if reserved_reason == "ls_restarted_since_last_turn" and ls_pid is not None and ls_start_epoch is not None:
            state["last_woken_ls_pid"] = ls_pid
            state["last_woken_ls_start_epoch"] = ls_start_epoch

    try:
        _send_wake_message(url, token, args.conversation_id, prompt_text)
    except (ValueError, CodexChatAgentError, OSError) as exc:
        confirmed_unsent = _is_confirmed_unsent_error(exc)
        with _state(args) as state:
            current_inflight = state.get("inflight_inbox_wake")
            matching_wake = (
                current_inflight
                if isinstance(current_inflight, dict) and current_inflight.get("prompt_sha256") == prompt_sha256
                else None
            )
            if confirmed_unsent:
                if matching_wake is not None:
                    state.pop("inflight_inbox_wake", None)
                if state.get("last_wake_reservation_id") == wake_reservation_id:
                    for key in wake_fields:
                        if key in prior_snapshot:
                            state[key] = prior_snapshot[key]
                        else:
                            state.pop(key, None)
            elif matching_wake is not None:
                matching_wake["state"] = "ambiguous"
        return {
            "ok": False,
            "action": "send_failed",
            "reason": reserved_reason,
            "error_kind": type(exc).__name__,
            "ls_pid": ls_pid,
        }

    delivered_iso = (
        datetime.fromtimestamp(time.time(), tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    result = {"ok": True, "action": "woken", "reason": reserved_reason, "status": status, "ls_pid": ls_pid}
    with _state(args) as state:
        if inbox_wake:
            current_inflight = state.get("inflight_inbox_wake")
            if (
                not isinstance(current_inflight, Mapping)
                or current_inflight.get("prompt_sha256") != prompt_sha256
            ):
                # Readback already resolved this attempt while the sender was away.
                return result
            state.pop("inflight_inbox_wake", None)
            state["last_woken_inbox_digest"] = locked_inbox_digest
            state["last_inbox_woken_at"] = locked_now
        _append_confirmed_delivery(
            state,
            goal_id=str(args.goal_id),
            agent_id=str(args.agent_id),
            conversation_id=str(args.conversation_id),
            sent_at_epoch=locked_now,
            delivered_at=delivered_iso,
            prompt_sha256=prompt_sha256,
            signal_keys=locked_signal_keys,
        )
    return result


def main() -> int:
    pin_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "operation", choices=("stop-hook", "heartbeat-tick", "install-launchd")
    )
    parser.add_argument("--cli-bin", default="loopx")
    parser.add_argument("--registry")
    parser.add_argument("--runtime-root")
    parser.add_argument("--goal-id", required=True)
    parser.add_argument("--agent-id", required=True)
    parser.add_argument("--conversation-id", required=True)
    parser.add_argument(
        "--state-dir", default=str(Path.home() / ".loopx/host-state/antigravity")
    )
    parser.add_argument("--long-idle-seconds", type=int, default=DEFAULT_LONG_IDLE_SECONDS)
    parser.add_argument(
        "--cooldown-seconds", type=int, default=DEFAULT_STALL_COOLDOWN_SECONDS
    )
    parser.add_argument(
        "--interval-seconds", type=int, default=DEFAULT_LAUNCHD_INTERVAL_SECONDS
    )
    parser.add_argument("--label")
    parser.add_argument("--launch-agents-dir")
    parser.add_argument("--log-dir")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--no-load", action="store_true")
    args = parser.parse_args()
    exit_code = 0
    try:
        result: dict[str, object]
        if args.operation == "stop-hook":
            result = stop_hook(args, json.load(sys.stdin))
        elif args.operation == "heartbeat-tick":
            result = heartbeat_tick(args)
            exit_code = 0 if result.get("ok") is True else 1
        else:
            result = install_launchd(args)
            exit_code = 0 if result.get("ok") is True else 1
    except Exception as exc:
        # Hook stdout must remain valid native JSON. Provider detail may contain
        # credentials or private context; expose only the failure class.
        print(
            f"LoopX Antigravity {args.operation} unavailable ({type(exc).__name__})",
            file=sys.stderr,
        )
        if args.operation == "stop-hook":
            result = {}
        else:
            result = {"ok": False, "error": type(exc).__name__}
            exit_code = 1
    print(json.dumps(result))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
