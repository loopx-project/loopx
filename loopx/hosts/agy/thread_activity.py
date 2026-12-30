"""Read-only host thread observation and turn-bound Inbox recovery for Antigravity.

Bound ``agy`` and ``antigravity-app`` lanes store conversation transcripts under
``~/.gemini/antigravity/brain/<conversation-id>/.system_generated/logs/transcript.jsonl``
and, while Antigravity is running locally, expose run-state metadata through
``ConversationService/GetConversation`` (with ``GetAllCascadeTrajectories`` fallback).
This module reads those records without mutating host state, starting turns or
projecting private prompt/message text.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import plistlib
import stat
import sys
import time
from typing import Any, Literal, cast
import urllib.error
import urllib.request

from ...control_plane.agents.host_thread_activity import (
    HostDeliveryExpectation,
    HostDeliveryScope,
    HostThreadActivity,
    HostThreadObserver,
    HostThreadState,
    HostThreadUnknownReason,
)
from ...control_plane.runtime.file_paths import open_binary_read_sharing_delete
from ...thread_agent_binding import (
    ANTIGRAVITY_THREAD_HOST_SURFACES,
    normalize_thread_id,
)

from . import ANTIGRAVITY_CONVERSATION_ID_ENV

ANTIGRAVITY_BRAIN_ROOT_ENV = "LOOPX_ANTIGRAVITY_BRAIN_ROOT"
ANTIGRAVITY_APP_DATA_DIR_ENV = "ANTIGRAVITY_APP_DATA_DIR"
ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV = "LOOPX_ANTIGRAVITY_LAUNCH_AGENTS_DIR"

_TRANSCRIPT_TAIL_BYTES = 512 * 1024
_EVIDENCE_TAIL_BYTES = 2 * 1024 * 1024
_LS_PROBE_TIMEOUT_SECONDS = 1.5
_WATCHDOG_PER_PROBE_TIMEOUT_SECONDS = 2.0
_WATCHDOG_SCOPED_BUDGET_SECONDS = 2.0
_HEARTBEAT_BOOTSTRAP_MARKER = "LoopX managed heartbeat bootstrap"
_AGY_TURN_RECOVERY_FILENAME = "agy-inbox-turn.json"


def _real_passwd_home() -> Path | None:
    if os.name == "nt":
        return None
    try:
        import pwd

        return Path(pwd.getpwuid(os.getuid()).pw_dir).expanduser().resolve()
    except (ImportError, KeyError, OSError):
        return None


def _allow_live_ls_probe(
    *,
    brain_root: Path | None,
    env: Mapping[str, str],
    user_home: Path,
    discover_ls_fn: Callable[[], Mapping[str, Any] | None] | None,
) -> bool:
    if discover_ls_fn is not None:
        return True
    if brain_root is not None or env.get(ANTIGRAVITY_BRAIN_ROOT_ENV):
        return False
    passwd_home = _real_passwd_home()
    if passwd_home is not None:
        try:
            if user_home.expanduser().resolve() != passwd_home:
                return False
        except OSError:
            return False
    return True


def antigravity_brain_root(
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> Path:
    """Resolve the local Antigravity brain directory without creating it."""
    effective_env = os.environ if env is None else env
    explicit = effective_env.get(ANTIGRAVITY_BRAIN_ROOT_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    app_data_dir = effective_env.get(ANTIGRAVITY_APP_DATA_DIR_ENV, "").strip()
    if app_data_dir:
        candidate = Path(app_data_dir).expanduser() / "brain"
        if _is_non_symlink_dir(candidate):
            return candidate
    base_home = Path.home() if user_home is None else user_home
    default_brain = base_home.expanduser() / ".gemini" / "antigravity" / "brain"
    if _is_non_symlink_dir(default_brain):
        return default_brain
    cli_brain = base_home.expanduser() / ".gemini" / "antigravity-cli" / "brain"
    if _is_non_symlink_dir(cli_brain):
        return cli_brain
    return default_brain


def antigravity_launch_agents_dir(
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> Path | None:
    """Resolve the LaunchAgents directory carrying ``com.loopx.agy-watchdog.*`` plists."""
    effective_env = os.environ if env is None else env
    explicit = effective_env.get(ANTIGRAVITY_LAUNCH_AGENTS_DIR_ENV, "").strip()
    if explicit:
        return Path(explicit).expanduser()
    if sys.platform != "darwin":
        return None
    base_home = Path.home() if user_home is None else user_home
    return base_home.expanduser() / "Library" / "LaunchAgents"


def _normalize_iso_timestamp(raw: object) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _max_iso_timestamp(first: str | None, second: str | None) -> str | None:
    if first is None:
        return second
    if second is None:
        return first
    first_dt = datetime.fromisoformat(first.replace("Z", "+00:00"))
    second_dt = datetime.fromisoformat(second.replace("Z", "+00:00"))
    return first if first_dt >= second_dt else second


def _is_non_symlink_dir(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_dir()
    except OSError:
        return False


def _is_non_symlink_file(path: Path) -> bool:
    try:
        return not path.is_symlink() and path.is_file()
    except OSError:
        return False


def _safe_conversation_dir(brain_root: Path, thread_id: str) -> Path | None:
    try:
        normalized = normalize_thread_id(thread_id)
    except ValueError:
        return None
    if not normalized or normalized in {".", ".."} or ".." in normalized:
        return None
    try:
        resolved_root = Path(os.path.realpath(brain_root))
    except OSError:
        return None
    candidate = brain_root / normalized
    try:
        # Path predicates can hide permission errors. A missing transcript
        # still permits the live observation path, an unreadable one does not.
        try:
            if stat.S_ISLNK(candidate.lstat().st_mode):
                return None
        except FileNotFoundError:
            pass
        resolved_candidate = Path(os.path.realpath(candidate))
    except OSError:
        return None
    if not resolved_candidate.is_relative_to(resolved_root) or resolved_candidate == resolved_root:
        return None
    return resolved_candidate


def _read_tail_lines(path: Path, *, root: Path, max_bytes: int) -> tuple[str, list[str]]:
    """Read bounded JSONL tail lines safely without following symlinks."""
    try:
        if path.is_symlink():
            return "unrecognized", []
        resolved_root = Path(os.path.realpath(root))
        resolved_path = Path(os.path.realpath(path))
        if not resolved_path.is_relative_to(resolved_root):
            return "unrecognized", []
        if not path.exists():
            return "missing", []
        with open_binary_read_sharing_delete(path) as handle:
            stat_before = os.fstat(handle.fileno())
            if stat_before.st_size == 0:
                return "empty", []
            offset = max(0, stat_before.st_size - max_bytes)
            os.lseek(handle.fileno(), offset, os.SEEK_SET)
            chunks: list[bytes] = []
            remaining = max_bytes
            while remaining > 0:
                block = os.read(handle.fileno(), min(65536, remaining))
                if not block:
                    break
                chunks.append(block)
                remaining -= len(block)
            stat_after = os.fstat(handle.fileno())
            if stat_after.st_size < stat_before.st_size:
                return "unavailable", []
    except OSError:
        return "unavailable", []

    text = b"".join(chunks).decode("utf-8", errors="replace")
    lines = text.splitlines()
    if offset > 0 and lines:
        lines = lines[1:]
    return "ok", [line for line in lines if line.strip()]


def _inspect_transcript_tail(
    conv_dir: Path, *, brain_root: Path
) -> tuple[HostThreadActivity, str | None, str | None]:
    """Derive ``(activity, latest_model, current_turn_model)`` from ``transcript.jsonl`` tail."""
    transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
    status, lines = _read_tail_lines(
        transcript, root=brain_root, max_bytes=_TRANSCRIPT_TAIL_BYTES
    )
    if status == "missing" or status == "empty":
        return (
            HostThreadActivity.unknown(HostThreadUnknownReason.NO_TURN_MARKER),
            None,
            None,
        )
    if status == "unavailable":
        return (
            HostThreadActivity.unknown(HostThreadUnknownReason.STORE_UNAVAILABLE),
            None,
            None,
        )
    if status != "ok" or not lines:
        return (
            HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED),
            None,
            None,
        )

    parsed_any = False
    turn_open: bool | None = None
    turn_started_at: str | None = None
    last_turn_ended_at: str | None = None
    last_event_at: str | None = None
    latest_model: str | None = None
    current_turn_model: str | None = None

    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        source = record.get("source")
        rec_type = record.get("type")
        rec_status = record.get("status")
        created_at = _normalize_iso_timestamp(record.get("created_at"))
        if not isinstance(source, str) and not isinstance(rec_type, str):
            continue
        parsed_any = True
        if created_at is not None:
            last_event_at = _max_iso_timestamp(last_event_at, created_at)

        if source in {"USER_EXPLICIT", "USER"} or rec_type == "USER_INPUT":
            turn_open = True
            turn_started_at = created_at
            current_turn_model = None
        elif source == "SYSTEM":
            if turn_open is not True:
                turn_open = True
                turn_started_at = created_at
                current_turn_model = None
        elif source == "MODEL":
            raw_model = record.get("model")
            if isinstance(raw_model, str) and raw_model.strip():
                latest_model = raw_model.strip()
                current_turn_model = latest_model
            if rec_type == "PLANNER_RESPONSE":
                tool_calls = record.get("tool_calls")
                has_tools = isinstance(tool_calls, list) and len(tool_calls) > 0
                if rec_status == "DONE" and not has_tools:
                    turn_open = False
                    last_turn_ended_at = created_at or last_event_at
                    turn_started_at = None
                    current_turn_model = None
                else:
                    if turn_open is not True:
                        turn_started_at = created_at
                    turn_open = True
            elif rec_status == "RUNNING":
                if turn_open is not True:
                    turn_started_at = created_at
                turn_open = True
        elif rec_status == "RUNNING":
            if turn_open is not True:
                turn_started_at = created_at
            turn_open = True

    if not parsed_any:
        return (
            HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED),
            None,
            None,
        )
    if turn_open is None:
        return (
            HostThreadActivity.unknown(HostThreadUnknownReason.NO_TURN_MARKER),
            latest_model,
            None,
        )
    if turn_open:
        return (
            HostThreadActivity(
                state=HostThreadState.TURN_OPEN,
                turn_started_at=turn_started_at,
                last_turn_ended_at=last_turn_ended_at,
                last_event_at=last_event_at,
            ),
            latest_model,
            current_turn_model,
        )
    return (
        HostThreadActivity(
            state=HostThreadState.IDLE,
            last_turn_ended_at=last_turn_ended_at,
            last_event_at=last_event_at,
        ),
        latest_model,
        None,
    )


def _probe_ls_conversation(
    url: str, csrf_token: str, conversation_id: str
) -> dict[str, Any] | None:
    """Query ``ConversationService/GetConversation`` for live runState and archive flag."""
    from ...capabilities.native_chat.antigravity_discovery import (
        _NO_PROXY_OPENER,
        _local_url,
    )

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
    try:
        with _NO_PROXY_OPENER.open(req, timeout=_LS_PROBE_TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        payload = json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"status": "not_found"}
        return None
    except (OSError, ValueError, urllib.error.URLError, TimeoutError):
        return None

    if not isinstance(payload, dict):
        return None
    if payload.get("code") == "not_found":
        return {"status": "not_found"}
    resp_id = payload.get("id")
    if resp_id is not None and resp_id != conversation_id:
        return None
    annotations = payload.get("annotations")
    archived = isinstance(annotations, dict) and annotations.get("archived") is True
    state_obj = payload.get("state")
    run_state = state_obj.get("runState") if isinstance(state_obj, dict) else None
    update_time = (
        _normalize_iso_timestamp(state_obj.get("updateTime"))
        if isinstance(state_obj, dict)
        else None
    )
    if archived:
        return {"status": "archived", "update_time": update_time}
    if run_state in {"RUN_STATE_RUNNING", "RUN_STATE_CANCELLING"}:
        return {"status": "turn_open", "update_time": update_time}
    if run_state == "RUN_STATE_IDLE":
        return {"status": "idle", "update_time": update_time}
    return None


def _discover_ls(
    discover_ls_fn: Callable[[], Mapping[str, Any] | None] | None,
) -> tuple[str, str] | None:
    if discover_ls_fn is not None:
        discovered = discover_ls_fn()
    else:
        from ...capabilities.native_chat.antigravity_discovery import (
            discover_antigravity_language_server,
        )

        discovered = discover_antigravity_language_server()
    if not isinstance(discovered, Mapping):
        return None
    url = discovered.get("url")
    token = discovered.get("csrf_token")
    if isinstance(url, str) and url and isinstance(token, str) and token:
        return url, token
    return None


def observe_antigravity_threads(
    thread_ids: Iterable[str],
    *,
    brain_root: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    discover_ls_fn: Callable[[], Mapping[str, Any] | None] | None = None,
) -> dict[str, HostThreadActivity]:
    """Observe bound ``agy`` / ``antigravity-app`` conversations read-only."""
    wanted = sorted({str(item) for item in thread_ids if str(item)})
    if not wanted:
        return {}
    effective_env = os.environ if env is None else env
    effective_home = Path.home() if user_home is None else user_home
    resolved_brain = (
        antigravity_brain_root(env=effective_env, user_home=effective_home)
        if brain_root is None
        else brain_root
    )
    brain_exists = _is_non_symlink_dir(resolved_brain)

    ls_endpoint: tuple[str, str] | None = None
    if _allow_live_ls_probe(
        brain_root=brain_root,
        env=effective_env,
        user_home=effective_home,
        discover_ls_fn=discover_ls_fn,
    ):
        try:
            ls_endpoint = _discover_ls(discover_ls_fn)
        except Exception:  # noqa: BLE001 - optional live LS probe never aborts observation.
            ls_endpoint = None

    results: dict[str, HostThreadActivity] = {}
    for thread_id in wanted:
        conv_dir = _safe_conversation_dir(resolved_brain, thread_id) if brain_exists else None
        if brain_exists and conv_dir is None:
            results[thread_id] = HostThreadActivity.unknown(
                HostThreadUnknownReason.RECORD_UNRECOGNIZED
            )
            continue

        transcript_activity: HostThreadActivity | None = None
        if conv_dir is not None and conv_dir.is_dir():
            transcript_activity, _, _ = _inspect_transcript_tail(
                conv_dir, brain_root=resolved_brain
            )

        ls_fact = (
            _probe_ls_conversation(ls_endpoint[0], ls_endpoint[1], thread_id)
            if ls_endpoint is not None
            else None
        )

        if ls_fact is not None:
            ls_status = ls_fact["status"]
            ls_updated = ls_fact.get("update_time")
            t_started = (
                transcript_activity.turn_started_at
                if transcript_activity is not None
                else None
            )
            t_ended = (
                transcript_activity.last_turn_ended_at
                if transcript_activity is not None
                else None
            )
            t_last = (
                transcript_activity.last_event_at
                if transcript_activity is not None
                else None
            )
            merged_last = _max_iso_timestamp(ls_updated, t_last)
            if ls_status == "archived":
                results[thread_id] = HostThreadActivity(
                    state=HostThreadState.ARCHIVED,
                    last_turn_ended_at=t_ended,
                    last_event_at=merged_last,
                )
                continue
            if ls_status == "turn_open":
                results[thread_id] = HostThreadActivity(
                    state=HostThreadState.TURN_OPEN,
                    turn_started_at=t_started or ls_updated,
                    last_turn_ended_at=t_ended,
                    last_event_at=merged_last,
                )
                continue
            if ls_status == "idle":
                results[thread_id] = HostThreadActivity(
                    state=HostThreadState.IDLE,
                    last_turn_ended_at=t_ended or ls_updated,
                    last_event_at=merged_last,
                )
                continue
            if ls_status == "not_found" and transcript_activity is None:
                results[thread_id] = HostThreadActivity.unknown(
                    HostThreadUnknownReason.THREAD_NOT_FOUND
                )
                continue

        if transcript_activity is not None:
            results[thread_id] = transcript_activity
        elif brain_exists or ls_endpoint is not None:
            results[thread_id] = HostThreadActivity.unknown(
                HostThreadUnknownReason.THREAD_NOT_FOUND
            )
        else:
            results[thread_id] = HostThreadActivity.unknown(
                HostThreadUnknownReason.STORE_UNAVAILABLE
            )
    return results


def _antigravity_model_reasoning_effort(selected_model: str) -> str | None:
    from ...reasoning_effort import REASONING_EFFORTS

    lowered = selected_model.strip().casefold()
    for token in REASONING_EFFORTS:
        if lowered.endswith((f"-{token}", f"_{token}", f" {token}")):
            return token
    return None


def observe_antigravity_thread_execution_identity(
    thread_id: str,
    *,
    brain_root: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    activity: HostThreadActivity | None = None,
    allow_completed_turn: bool = True,
) -> dict[str, Any]:
    """Read the latest recorded model identity for a bound Antigravity conversation."""
    normalized = str(thread_id or "").strip()
    if not normalized:
        return {"status": "unavailable", "reason": "session_not_bound"}
    effective_env = os.environ if env is None else env
    effective_home = Path.home() if user_home is None else user_home
    resolved_brain = (
        antigravity_brain_root(env=effective_env, user_home=effective_home)
        if brain_root is None
        else brain_root
    )
    if not _is_non_symlink_dir(resolved_brain):
        return {"status": "unavailable", "reason": "host_store_unavailable"}
    conv_dir = _safe_conversation_dir(resolved_brain, normalized)
    if conv_dir is None or not _is_non_symlink_dir(conv_dir):
        return {"status": "unavailable", "reason": "session_not_found"}
    transcript_activity, latest_model, current_turn_model = _inspect_transcript_tail(
        conv_dir, brain_root=resolved_brain
    )
    effective_activity = activity if activity is not None else transcript_activity
    if effective_activity.state is HostThreadState.ARCHIVED:
        return {"status": "unavailable", "reason": "session_record_unavailable"}
    if not allow_completed_turn and effective_activity.state is not HostThreadState.TURN_OPEN:
        return {"status": "unavailable", "reason": "no_active_turn"}
    selected_model = (
        current_turn_model
        if effective_activity.state is HostThreadState.TURN_OPEN
        and current_turn_model is not None
        else latest_model
    )
    if not selected_model:
        return {"status": "unavailable", "reason": "session_record_unavailable"}
    active_verified = (
        effective_activity.state is HostThreadState.TURN_OPEN
        and transcript_activity.state is HostThreadState.TURN_OPEN
        and current_turn_model is not None
    )
    reasoning_effort = _antigravity_model_reasoning_effort(selected_model)
    observation_id = hashlib.sha256(
        json.dumps(
            [
                "antigravity",
                normalized,
                selected_model,
                reasoning_effort,
                active_verified,
            ],
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {
        "status": "runtime_reported",
        "model": selected_model,
        "provider": "Google",
        "reasoning_effort": reasoning_effort,
        "observation_id": observation_id,
        "active_turn_verified": active_verified,
    }


def current_antigravity_execution_identity(
    env: Mapping[str, str] | None = None,
    *,
    brain_root: Path | None = None,
    user_home: Path | None = None,
) -> dict[str, Any]:
    """Read metadata for the exact invoking Antigravity CLI/App conversation."""
    effective_env = os.environ if env is None else env
    conversation_id = str(effective_env.get(ANTIGRAVITY_CONVERSATION_ID_ENV) or "").strip()
    if not conversation_id:
        return {"status": "unavailable", "reason": "session_not_bound"}
    return observe_antigravity_thread_execution_identity(
        conversation_id,
        brain_root=brain_root,
        env=effective_env,
        user_home=user_home,
        allow_completed_turn=False,
    )


def antigravity_thread_observers(
    *,
    brain_root: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    discover_ls_fn: Callable[[], Mapping[str, Any] | None] | None = None,
) -> dict[str, HostThreadObserver]:
    def observe(thread_ids: Iterable[str]) -> dict[str, HostThreadActivity]:
        return observe_antigravity_threads(
            thread_ids,
            brain_root=brain_root,
            env=env,
            user_home=user_home,
            discover_ls_fn=discover_ls_fn,
        )

    return {surface: observe for surface in sorted(ANTIGRAVITY_THREAD_HOST_SURFACES)}


def _extract_flag(tokens: list[str], name: str) -> str | None:
    prefix = f"{name}="
    for index, token in enumerate(tokens):
        if token == name and index + 1 < len(tokens):
            value = tokens[index + 1].strip()
            return value or None
        if token.startswith(prefix):
            value = token[len(prefix) :].strip()
            return value or None
    return None


def _parse_positive_int(raw: object) -> int | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        parsed = int(raw.strip())
        return parsed if parsed > 0 else None
    return None


def installed_antigravity_watchdogs(
    *,
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Read installed ``com.loopx.agy-watchdog.*.plist`` cadences by ``(goal_id, agent_id, thread_id)``."""
    directory = (
        antigravity_launch_agents_dir(env=env, user_home=user_home)
        if launch_agents_dir is None
        else launch_agents_dir
    )
    if directory is None or not _is_non_symlink_dir(directory):
        return {}

    effective_home = Path.home() if user_home is None else user_home
    default_state_dir = str((effective_home.expanduser() / ".loopx/host-state/antigravity").resolve())

    placements: dict[tuple[str, str, str], dict[str, Any]] = {}
    try:
        plist_paths = sorted(directory.glob("com.loopx.agy-watchdog.*.plist"))
    except OSError:
        return {}
    for plist_path in plist_paths:
        if not _is_non_symlink_file(plist_path):
            continue
        try:
            if plist_path.stat().st_size > 256 * 1024:
                continue
            payload = plistlib.loads(plist_path.read_bytes())
        except Exception:  # noqa: BLE001 - unreadable plist never fails status/doctor.
            continue
        if not isinstance(payload, dict):
            continue
        program_args = payload.get("ProgramArguments")
        if not isinstance(program_args, list) or not all(
            isinstance(item, str) for item in program_args
        ):
            continue
        tokens = [str(item) for item in program_args]
        if "heartbeat-tick" not in tokens:
            continue
        goal_id = _extract_flag(tokens, "--goal-id")
        agent_id = _extract_flag(tokens, "--agent-id")
        conv_id = _extract_flag(tokens, "--conversation-id")
        if not goal_id or not agent_id or not conv_id:
            continue
        raw_state_dir = _extract_flag(tokens, "--state-dir")
        resolved_state_dir = (
            str(Path(raw_state_dir).expanduser().resolve())
            if raw_state_dir
            else default_state_dir
        )
        start_interval = _parse_positive_int(payload.get("StartInterval")) or 300
        long_idle = _parse_positive_int(_extract_flag(tokens, "--long-idle-seconds")) or 2400
        cadence_seconds = max(start_interval, long_idle)
        expected_minutes = max(1, math.ceil(cadence_seconds / 60))
        placements[(goal_id, agent_id, conv_id)] = {
            "expected_interval_minutes": expected_minutes,
            "label": str(payload.get("Label") or plist_path.stem),
            "state_dir": resolved_state_dir,
        }
    return placements


def antigravity_resident_bind_flags(
    host_surface: str | None,
    *,
    platform: str | None = None,
) -> str:
    """Return ``bind-agent-thread`` persistence flags for an Antigravity resident session."""
    if host_surface not in ANTIGRAVITY_THREAD_HOST_SURFACES:
        return ""
    effective_platform = sys.platform if platform is None else platform
    if effective_platform == "darwin":
        return " --with-agy-hooks --with-agy-watchdog"
    return " --with-agy-hooks"


def inspect_antigravity_watchdog_states(
    *,
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    platform: str | None = None,
    target_keys: Collection[tuple[str, str, str]] | None = None,
    per_probe_timeout_seconds: float = _WATCHDOG_PER_PROBE_TIMEOUT_SECONDS,
    total_timeout_seconds: float | None = None,
) -> dict[tuple[str, str, str], dict[str, Any]]:
    """Project written ``com.loopx.agy-watchdog.*.plist`` files with bounded ``launchd`` load readback.

    When ``target_keys`` is supplied, only matching ``(goal_id, agent_id, thread_id)`` plists are
    probed via ``launchctl`` in the caller's target order so Goal-scoped start/heartbeat paths
    never block on unrelated LaunchAgents. When ``total_timeout_seconds`` is supplied, probes share
    one monotonic deadline and any remaining matched entries stay ``readback_unknown`` once the
    budget expires.
    """
    from .launchd_watchdog import probe_launchd_agent_load_state

    if target_keys is not None and len(target_keys) == 0:
        return {}
    effective_platform = sys.platform if platform is None else platform
    watchdogs = installed_antigravity_watchdogs(
        launch_agents_dir=launch_agents_dir,
        env=env,
        user_home=user_home,
    )
    if target_keys is None:
        ordered_items = list(watchdogs.items())
    else:
        seen_targets: set[tuple[str, str, str]] = set()
        ordered_items = []
        for key in target_keys:
            if key in seen_targets:
                continue
            seen_targets.add(key)
            meta = watchdogs.get(key)
            if meta is not None:
                ordered_items.append((key, meta))

    deadline = (
        time.monotonic() + max(0.0, float(total_timeout_seconds))
        if total_timeout_seconds is not None
        else None
    )
    per_probe_cap = max(0.0, float(per_probe_timeout_seconds))
    states: dict[tuple[str, str, str], dict[str, Any]] = {}
    for key, meta in ordered_items:
        probe_timeout = per_probe_cap
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                states[key] = {
                    **meta,
                    "written": True,
                    "loaded": None,
                    "load_state": "readback_unknown",
                    "error_kind": "launchctl_timeout",
                }
                continue
            probe_timeout = min(probe_timeout, remaining)
        load_state, error_kind = probe_launchd_agent_load_state(
            str(meta["label"]),
            timeout_seconds=probe_timeout,
            platform=effective_platform,
            env=env,
        )
        loaded: bool | None = (
            True
            if load_state == "loaded"
            else (False if load_state == "unloaded" else None)
        )
        states[key] = {
            **meta,
            "written": True,
            "loaded": loaded,
            "load_state": load_state,
            "error_kind": error_kind,
        }
    return states


def antigravity_thread_missing_launchd_watchdog(
    *,
    goal_id: str,
    agent_id: str,
    thread_id: str | None,
    host_surface: str | None,
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    platform: str | None = None,
    per_probe_timeout_seconds: float = _WATCHDOG_PER_PROBE_TIMEOUT_SECONDS,
    total_timeout_seconds: float | None = _WATCHDOG_SCOPED_BUDGET_SECONDS,
) -> bool:
    """Return True when a bound macOS Antigravity thread lacks its plist or is confirmed unloaded in launchd."""
    effective_platform = sys.platform if platform is None else platform
    if effective_platform != "darwin" or host_surface not in ANTIGRAVITY_THREAD_HOST_SURFACES:
        return False
    normalized_thread = normalize_thread_id(thread_id)
    if not goal_id.strip() or not agent_id.strip() or not normalized_thread:
        return False
    target_key = (goal_id.strip(), agent_id.strip(), normalized_thread)
    states = inspect_antigravity_watchdog_states(
        launch_agents_dir=launch_agents_dir,
        env=env,
        user_home=user_home,
        platform=effective_platform,
        target_keys=(target_key,),
        per_probe_timeout_seconds=per_probe_timeout_seconds,
        total_timeout_seconds=total_timeout_seconds,
    )
    entry = states.get(target_key)
    if entry is None:
        return True
    return entry.get("load_state") == "unloaded"


def render_goal_start_bind_thread_command(
    *,
    cli_bin: str,
    identity_runtime_root: str | None,
    goal_id: str,
    thread_id: str | None,
    host_surface: str | None,
    agent_id: object,
    binding_status: object,
) -> str | None:
    """Render ``goal_start_bind_thread`` when unbound or missing a macOS ``agy-watchdog`` plist."""
    from ...project_prompt import render_cli_command_prefix, shell_arg_for_host

    if not thread_id or not agent_id or not host_surface:
        return None
    agent_text = str(agent_id)
    needs_bind = binding_status == "missing" or (
        binding_status == "bound"
        and antigravity_thread_missing_launchd_watchdog(
            goal_id=goal_id,
            agent_id=agent_text,
            thread_id=thread_id,
            host_surface=host_surface,
        )
    )
    if not needs_bind:
        return None
    flags = antigravity_resident_bind_flags(host_surface)
    return (
        f"{render_cli_command_prefix(cli_bin=cli_bin, runtime_root=identity_runtime_root)} "
        f"bind-agent-thread --goal-id {shell_arg_for_host(goal_id)} "
        f"--thread-id {shell_arg_for_host(thread_id)} --host-surface {shell_arg_for_host(host_surface)} "
        f"--agent-id {shell_arg_for_host(agent_text)}{flags} --execute"
    )


def build_goal_start_bind_thread_steps(bind_command: object) -> list[dict[str, Any]]:
    """Build the ``bind_thread_identity`` ordered step and its required readback contract."""
    if not isinstance(bind_command, str) or not bind_command:
        return []
    required_result: dict[str, Any] = {
        "ok": True,
        "global_sync": {"ok": True},
        "registration_readback": {"verified": True},
    }
    if "--with-agy-watchdog" in bind_command:
        required_result["antigravity_watchdog"] = {"ok": True}
    return [
        {
            "id": "bind_thread_identity",
            "kind": "identity_mutation",
            "command": bind_command,
            "purpose": "bind thread; verify readback before Todo writeback",
            "must_stop_on_failure": True,
            "result_contract": {
                "schema_version": "loopx_thread_agent_binding_continuation_v0",
                "required_result": required_result,
            },
        }
    ]


def _build_missing_watchdog_record(
    *,
    goal_id: str,
    agent_id: str,
    conversation_id: str,
    host_surface: str = "agy",
    cli_bin: str = "loopx",
    runtime_root: str | None = None,
    written: bool = False,
    loaded: bool | None = False,
    load_state: str = "missing",
    error_kind: str | None = None,
    expected_label: str | None = None,
) -> dict[str, Any]:
    import shlex

    from .launchd_watchdog import default_launchd_label

    resolved_label = expected_label or default_launchd_label(goal_id, agent_id, conversation_id)
    prefix_parts = [shlex.quote(cli_bin or "loopx")]
    if runtime_root:
        prefix_parts.extend(["--runtime-root", shlex.quote(runtime_root)])
    prefix = " ".join(prefix_parts)
    repair_cmd = (
        f"{prefix} bind-agent-thread"
        f" --goal-id {shlex.quote(goal_id)}"
        f" --thread-id {shlex.quote(conversation_id)}"
        f" --host-surface {shlex.quote(host_surface)}"
        f" --agent-id {shlex.quote(agent_id)}"
        " --with-agy-hooks --with-agy-watchdog --execute"
    )
    record: dict[str, Any] = {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "conversation_id": conversation_id,
        "host_surface": host_surface,
        "expected_label": resolved_label,
        "written": written,
        "loaded": loaded,
        "load_state": load_state,
        "repair_command": repair_cmd,
    }
    if error_kind:
        record["error_kind"] = error_kind
    return record


def inspect_goal_antigravity_watchdog_health(
    registry_goal: Mapping[str, Any] | None,
    *,
    goal_id: str,
    agent_id: str | None = None,
    preferred_thread_id: str | None = None,
    cli_bin: str = "loopx",
    runtime_root: str | None = None,
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    platform: str | None = None,
    per_probe_timeout_seconds: float = _WATCHDOG_PER_PROBE_TIMEOUT_SECONDS,
    total_timeout_seconds: float | None = _WATCHDOG_SCOPED_BUDGET_SECONDS,
) -> dict[str, list[dict[str, Any]]]:
    """Classify bound macOS Antigravity sessions into missing/unloaded vs readback_unknown."""
    effective_platform = sys.platform if platform is None else platform
    if effective_platform != "darwin" or not isinstance(registry_goal, Mapping):
        return {"missing": [], "unknown": []}
    coordination = registry_goal.get("coordination")
    if not isinstance(coordination, Mapping):
        return {"missing": [], "unknown": []}
    raw_bindings = coordination.get("thread_agent_bindings")
    if not isinstance(raw_bindings, list):
        return {"missing": [], "unknown": []}

    normalized_preferred = normalize_thread_id(preferred_thread_id)
    matched_bindings: list[tuple[tuple[str, str, str], str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in raw_bindings:
        if not isinstance(raw, Mapping):
            continue
        surface = str(raw.get("host_surface") or "").strip()
        if surface not in ANTIGRAVITY_THREAD_HOST_SURFACES:
            continue
        bound_agent = str(raw.get("agent_id") or "").strip()
        bound_thread = normalize_thread_id(raw.get("thread_id"))
        if not bound_agent or not bound_thread:
            continue
        if agent_id is not None and bound_agent != agent_id:
            continue
        key = (goal_id, bound_agent, bound_thread)
        if key in seen:
            continue
        seen.add(key)
        matched_bindings.append((key, bound_agent, bound_thread, surface))

    if not matched_bindings:
        return {"missing": [], "unknown": []}

    ordered_target_keys = sorted(
        (item[0] for item in matched_bindings),
        key=lambda k: 0 if normalized_preferred and k[2] == normalized_preferred else 1,
    )
    states = inspect_antigravity_watchdog_states(
        launch_agents_dir=launch_agents_dir,
        env=env,
        user_home=user_home,
        platform=effective_platform,
        target_keys=ordered_target_keys,
        per_probe_timeout_seconds=per_probe_timeout_seconds,
        total_timeout_seconds=total_timeout_seconds,
    )
    missing: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    for key, bound_agent, bound_thread, surface in matched_bindings:
        entry = states.get(key)
        if entry is None:
            missing.append(
                _build_missing_watchdog_record(
                    goal_id=goal_id,
                    agent_id=bound_agent,
                    conversation_id=bound_thread,
                    host_surface=surface,
                    cli_bin=cli_bin,
                    runtime_root=runtime_root,
                    written=False,
                    loaded=False,
                    load_state="missing",
                )
            )
        elif entry.get("load_state") == "unloaded":
            missing.append(
                _build_missing_watchdog_record(
                    goal_id=goal_id,
                    agent_id=bound_agent,
                    conversation_id=bound_thread,
                    host_surface=surface,
                    cli_bin=cli_bin,
                    runtime_root=runtime_root,
                    written=True,
                    loaded=False,
                    load_state="unloaded",
                    error_kind=cast(str | None, entry.get("error_kind")),
                    expected_label=str(entry.get("label") or ""),
                )
            )
        elif entry.get("load_state") == "readback_unknown":
            unknown.append(
                _build_missing_watchdog_record(
                    goal_id=goal_id,
                    agent_id=bound_agent,
                    conversation_id=bound_thread,
                    host_surface=surface,
                    cli_bin=cli_bin,
                    runtime_root=runtime_root,
                    written=True,
                    loaded=None,
                    load_state="readback_unknown",
                    error_kind=cast(str | None, entry.get("error_kind")),
                    expected_label=str(entry.get("label") or ""),
                )
            )
    if normalized_preferred:
        preferred_missing = [m for m in missing if m["conversation_id"] == normalized_preferred]
        preferred_unknown = [u for u in unknown if u["conversation_id"] == normalized_preferred]
        if preferred_missing or preferred_unknown:
            return {"missing": preferred_missing, "unknown": preferred_unknown}
    return {"missing": missing, "unknown": unknown}


def _inspect_hooks_antigravity_watchdogs(
    hooks_config_path: Path,
    *,
    cli_bin: str = "loopx",
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    platform: str | None = None,
    watchdog_states: Mapping[tuple[str, str, str], Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    import shlex

    from .hooks_sync import _PLACEHOLDER_CONVERSATION_ID, is_loopx_managed_hooks_entry

    effective_platform = sys.platform if platform is None else platform
    if effective_platform != "darwin" or not _is_non_symlink_file(hooks_config_path):
        return [], []
    try:
        raw = json.loads(hooks_config_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return [], []
    if not isinstance(raw, Mapping):
        return [], []
    loopx_entry = raw.get("loopx")
    if not is_loopx_managed_hooks_entry(loopx_entry):
        return [], []

    hook_entries: list[tuple[tuple[str, str, str], str, str, str, str, str | None]] = []
    seen: set[tuple[str, str, str]] = set()
    for hook in cast(dict[str, Any], loopx_entry).get("Stop", []):
        if not isinstance(hook, Mapping):
            continue
        command = str(hook.get("command") or "").strip()
        if not command:
            continue
        try:
            tokens = shlex.split(command)
        except ValueError:
            continue
        goal_id = _extract_flag(tokens, "--goal-id")
        agent_id = _extract_flag(tokens, "--agent-id")
        conv_id = _extract_flag(tokens, "--conversation-id")
        if (
            not goal_id
            or not agent_id
            or not conv_id
            or conv_id == _PLACEHOLDER_CONVERSATION_ID
        ):
            continue
        key = (goal_id, agent_id, conv_id)
        if key in seen:
            continue
        seen.add(key)
        hook_cli_bin = _extract_flag(tokens, "--cli-bin") or cli_bin
        hook_runtime_root = _extract_flag(tokens, "--runtime-root")
        hook_entries.append((key, goal_id, agent_id, conv_id, hook_cli_bin, hook_runtime_root))

    if not hook_entries:
        return [], []

    states = (
        watchdog_states
        if watchdog_states is not None
        else inspect_antigravity_watchdog_states(
            launch_agents_dir=launch_agents_dir,
            env=env,
            user_home=user_home,
            platform=effective_platform,
            target_keys=[item[0] for item in hook_entries],
            total_timeout_seconds=_WATCHDOG_SCOPED_BUDGET_SECONDS,
        )
    )
    missing: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    for key, goal_id, agent_id, conv_id, hook_cli_bin, hook_runtime_root in hook_entries:
        entry = states.get(key)
        if entry is None:
            missing.append(
                _build_missing_watchdog_record(
                    goal_id=goal_id,
                    agent_id=agent_id,
                    conversation_id=conv_id,
                    host_surface="agy",
                    cli_bin=hook_cli_bin,
                    runtime_root=hook_runtime_root,
                    written=False,
                    loaded=False,
                    load_state="missing",
                )
            )
        elif entry.get("load_state") == "unloaded":
            missing.append(
                _build_missing_watchdog_record(
                    goal_id=goal_id,
                    agent_id=agent_id,
                    conversation_id=conv_id,
                    host_surface="agy",
                    cli_bin=hook_cli_bin,
                    runtime_root=hook_runtime_root,
                    written=True,
                    loaded=False,
                    load_state="unloaded",
                    error_kind=cast(str | None, entry.get("error_kind")),
                    expected_label=str(entry.get("label") or ""),
                )
            )
        elif entry.get("load_state") == "readback_unknown":
            unknown.append(
                _build_missing_watchdog_record(
                    goal_id=goal_id,
                    agent_id=agent_id,
                    conversation_id=conv_id,
                    host_surface="agy",
                    cli_bin=hook_cli_bin,
                    runtime_root=hook_runtime_root,
                    written=True,
                    loaded=None,
                    load_state="readback_unknown",
                    error_kind=cast(str | None, entry.get("error_kind")),
                    expected_label=str(entry.get("label") or ""),
                )
            )
    return missing, unknown


def inspect_hooks_missing_antigravity_watchdogs(
    hooks_config_path: Path,
    *,
    cli_bin: str = "loopx",
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    platform: str | None = None,
    watchdog_states: Mapping[tuple[str, str, str], Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Inspect ``hooks.json`` bound ``Stop`` entries for missing or confirmed-unloaded ``agy-watchdog`` services."""
    return _inspect_hooks_antigravity_watchdogs(
        hooks_config_path,
        cli_bin=cli_bin,
        launch_agents_dir=launch_agents_dir,
        env=env,
        user_home=user_home,
        platform=platform,
        watchdog_states=watchdog_states,
    )[0]


def inspect_hooks_unknown_antigravity_watchdogs(
    hooks_config_path: Path,
    *,
    cli_bin: str = "loopx",
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
    platform: str | None = None,
    watchdog_states: Mapping[tuple[str, str, str], Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Inspect ``hooks.json`` bound ``Stop`` entries whose ``launchctl`` load readback was inconclusive."""
    return _inspect_hooks_antigravity_watchdogs(
        hooks_config_path,
        cli_bin=cli_bin,
        launch_agents_dir=launch_agents_dir,
        env=env,
        user_home=user_home,
        platform=platform,
        watchdog_states=watchdog_states,
    )[1]


_WatchdogMap = Mapping[tuple[str, str, str], Mapping[str, Any]]


def antigravity_delivery_expectations(
    scopes: Iterable[HostDeliveryScope],
    *,
    watchdogs: _WatchdogMap | None = None,
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> dict[HostDeliveryScope, HostDeliveryExpectation]:
    """Resolve bound Antigravity watchdog cadences from installed LaunchAgents."""
    wanted = [
        scope
        for scope in scopes
        if scope.host_surface in ANTIGRAVITY_THREAD_HOST_SURFACES and scope.thread_id
    ]
    if not wanted:
        return {}
    if watchdogs is None:
        watchdogs = installed_antigravity_watchdogs(
            launch_agents_dir=launch_agents_dir, env=env, user_home=user_home
        )
    expectations: dict[HostDeliveryScope, HostDeliveryExpectation] = {}
    for scope in wanted:
        entry = watchdogs.get((scope.goal_id, scope.agent_id, scope.thread_id or ""))
        if entry is None:
            continue
        expectations[scope] = HostDeliveryExpectation(
            expected_interval_minutes=int(entry["expected_interval_minutes"]),
            source="antigravity_launchd_watchdog",
        )
    return expectations


def _iso_to_epoch(raw: str | None) -> float | None:
    if not raw:
        return None
    normalized = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _read_watchdog_confirmed_deliveries(
    state_dir: Path,
    *,
    goal_id: str,
    agent_id: str,
    conversation_id: str,
) -> list[tuple[float, str]]:
    """Read host-recorded watchdog sends bound to ``(goal_id, agent_id, conversation_id)``."""
    if not _is_non_symlink_dir(state_dir):
        return []
    key = hashlib.sha256(conversation_id.encode("utf-8")).hexdigest()
    state_file = state_dir / f"{key}.json"
    status, lines = _read_tail_lines(
        state_file, root=state_dir, max_bytes=256 * 1024
    )
    if status != "ok" or not lines:
        return []
    try:
        payload = json.loads("\n".join(lines))
    except ValueError:
        return []
    if not isinstance(payload, dict):
        return []

    raw_items: list[Any] = []
    if isinstance(payload.get("confirmed_deliveries"), list):
        raw_items.extend(payload["confirmed_deliveries"])
    if isinstance(payload.get("last_confirmed_delivery"), dict):
        raw_items.append(payload["last_confirmed_delivery"])

    deliveries: list[tuple[float, str]] = []
    seen: set[tuple[float, str]] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if (
            item.get("goal_id") != goal_id
            or item.get("agent_id") != agent_id
            or item.get("conversation_id") != conversation_id
        ):
            continue
        sent_epoch = item.get("sent_at_epoch")
        digest = item.get("prompt_sha256")
        if (
            isinstance(sent_epoch, (int, float))
            and not isinstance(sent_epoch, bool)
            and isinstance(digest, str)
            and len(digest) == 64
        ):
            try:
                epoch = float(sent_epoch)
            except OverflowError:
                continue
            if not math.isfinite(epoch):
                continue
            pair = (epoch, digest)
            if pair not in seen:
                seen.add(pair)
                deliveries.append(pair)
    return deliveries


def find_transcript_prompt_receipt(
    *,
    conv_dir: Path,
    brain_root: Path,
    prompt_sha256: str,
    min_epoch: float,
    max_epoch: float | None = None,
) -> str | None:
    """Return the latest transcript timestamp matching ``prompt_sha256`` within the send window."""
    if not prompt_sha256 or not math.isfinite(min_epoch):
        return None
    if max_epoch is not None and not math.isfinite(max_epoch):
        return None
    return _latest_prompt_receipt(
        conv_dir, brain_root, {prompt_sha256: [(min_epoch, max_epoch)]}
    )


def _latest_prompt_receipt(
    conv_dir: Path,
    brain_root: Path,
    windows: Mapping[str, list[tuple[float, float | None]]],
) -> str | None:
    """Match all sends against one bounded transcript tail, keeping gaps between sends."""
    if not windows or not conv_dir.is_dir():
        return None
    transcript = conv_dir / ".system_generated" / "logs" / "transcript.jsonl"
    status, lines = _read_tail_lines(
        transcript, root=brain_root, max_bytes=_EVIDENCE_TAIL_BYTES
    )
    if status != "ok":
        return None

    matched_ts: str | None = None
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        if record.get("source") not in ("USER_EXPLICIT", "USER", "SYSTEM"):
            continue
        content = record.get("content")
        if not isinstance(content, str) or not content.startswith(_HEARTBEAT_BOOTSTRAP_MARKER):
            continue
        try:
            matches = windows.get(hashlib.sha256(content.encode("utf-8")).hexdigest())
            if not matches:
                continue
            ts = _normalize_iso_timestamp(record.get("created_at"))
            ts_epoch = _iso_to_epoch(ts)
        except (ValueError, OverflowError, OSError):
            continue
        if ts is None or ts_epoch is None:
            continue
        if any(lo <= ts_epoch and (hi is None or ts_epoch <= hi) for lo, hi in matches):
            matched_ts = _max_iso_timestamp(matched_ts, ts)
    return matched_ts


def antigravity_delivery_evidence(
    scopes: Iterable[HostDeliveryScope],
    *,
    brain_root: Path | None = None,
    watchdogs: _WatchdogMap | None = None,
    launch_agents_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
    user_home: Path | None = None,
) -> dict[HostDeliveryScope, str | None]:
    """Resolve when each watchdog-backed Antigravity lane last received a confirmed watchdog wake.

    Text matching alone in ``transcript.jsonl`` is only an unverified hint (an
    ordinary user question quoting the bootstrap header must never count as a
    watchdog delivery). A delivery is confirmed only when the installed
    watchdog's host state record for ``(goal_id, agent_id, conversation_id)``
    records a send whose exact prompt digest and send window match the
    conversation transcript.
    """
    wanted = [
        scope
        for scope in scopes
        if scope.host_surface in ANTIGRAVITY_THREAD_HOST_SURFACES and scope.thread_id
    ]
    if not wanted:
        return {}
    if watchdogs is None:
        watchdogs = installed_antigravity_watchdogs(
            launch_agents_dir=launch_agents_dir, env=env, user_home=user_home
        )
    effective_env = os.environ if env is None else env
    effective_home = Path.home() if user_home is None else user_home
    resolved_brain = (
        antigravity_brain_root(env=effective_env, user_home=effective_home)
        if brain_root is None
        else brain_root
    )
    if not _is_non_symlink_dir(resolved_brain):
        return {}

    evidence: dict[HostDeliveryScope, str | None] = {}
    for scope in wanted:
        thread_id = scope.thread_id or ""
        entry = watchdogs.get((scope.goal_id, scope.agent_id, thread_id))
        if entry is None:
            continue
        conv_dir = _safe_conversation_dir(resolved_brain, thread_id)
        if conv_dir is None or not _is_non_symlink_dir(conv_dir):
            continue
        deliveries = _read_watchdog_confirmed_deliveries(
            Path(str(entry["state_dir"])),
            goal_id=scope.goal_id,
            agent_id=scope.agent_id,
            conversation_id=thread_id,
        )
        windows: dict[str, list[tuple[float, float | None]]] = {}
        for sent_epoch, digest in deliveries:
            windows.setdefault(digest, []).append((sent_epoch - 5.0, sent_epoch + 300.0))
        evidence[scope] = _latest_prompt_receipt(conv_dir, resolved_brain, windows)
    return evidence


def record_antigravity_turn_capture(
    payload: Mapping[str, Any],
    *,
    capture_path: str | Path,
    capture_sha256: str,
    runtime_root: Path,
    env: Mapping[str, str] | None = None,
) -> None:
    """Persist the live Antigravity session's capture pointer for turn-bound Inbox reads."""
    from ...control_plane.turn_driver.codex_context import (
        captured_file_context_directory,
    )
    from ...control_plane.turn_driver.native_context_profile import (
        private_capture_supported,
    )
    from ...control_plane.quota.execution_preparation import (
        native_preparation_workspace,
    )
    from ...control_plane.turn_driver.decision_capture import write_decision_capture
    from . import ANTIGRAVITY_APP_INSTALL_SURFACE, ANTIGRAVITY_CONVERSATION_ID_ENV

    effective_env = os.environ if env is None else env
    if (
        effective_env.get("LOOPX_CONTEXT_DELIVERY") == "off"
        or not private_capture_supported()
        or payload.get("ok") is not True
        or payload.get("normal_delivery_allowed") is not True
    ):
        return
    raw_session = effective_env.get(ANTIGRAVITY_CONVERSATION_ID_ENV)
    try:
        session = normalize_thread_id(raw_session)
    except ValueError:
        return
    if not session:
        return

    goal_id = payload.get("goal_id")
    ic = payload.get("interaction_contract")
    ac = ic.get("agent_channel") if isinstance(ic, Mapping) else None
    prep = (
        ac.get("execution_preparation")
        if isinstance(ac, Mapping)
        else payload.get("execution_preparation")
    )
    if not isinstance(prep, Mapping):
        prep = payload.get("execution_preparation")
    agent_id = prep.get("agent_id") if isinstance(prep, Mapping) else None
    receipt = payload.get("heartbeat_receipt")
    if (
        not isinstance(goal_id, str)
        or not goal_id
        or not isinstance(agent_id, str)
        or not agent_id
        or not isinstance(receipt, Mapping)
        or not isinstance(receipt.get("turn_instance_id"), str)
    ):
        return

    try:
        context_root = runtime_root.expanduser().resolve() / "context-delivery"
        context_root.mkdir(mode=0o700, exist_ok=True)
        directory = Path(
            captured_file_context_directory(
                context_root,
                host=ANTIGRAVITY_APP_INSTALL_SURFACE,
                session=session,
                goal_id=goal_id,
                agent_id=agent_id,
            )
        )
        write_decision_capture(
            directory / _AGY_TURN_RECOVERY_FILENAME,
            {
                "session_id": session,
                "goal_id": goal_id,
                "agent_id": agent_id,
                **({} if receipt.get("native_inbox_directory_bound") is True else {
                    "inbox_workspace": native_preparation_workspace(Path.cwd()),
                }),
                "recovery": {
                    "path": str(Path(capture_path).resolve()),
                    "sha256": capture_sha256,
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                },
            },
            publish=os.replace,
        )
    except (OSError, ValueError):
        return


def antigravity_inbox_read_turn(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    agent_id: str,
    requested_turn_id: str | None,
    context_root: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the live Antigravity work Turn for an ordinary ``manager-inbox read``."""
    from ...control_plane.quota.execution_preparation import (
        active_task_lease_matches_prepared_receipt,
        native_preparation_workspace,
        native_workspace_digest,
    )
    from ...control_plane.quota.settlement import read_heartbeat_settlement
    from ...control_plane.turn_driver.codex_context import (
        _private_root,
        _read,
    )
    from ...control_plane.turn_driver.native_context_profile import (
        private_capture_supported,
    )
    from ...control_plane.turn_driver.decision_capture import read_context_capture_file
    from ...thread_agent_binding import resolve_registry_thread_agent_binding
    from . import ANTIGRAVITY_APP_INSTALL_SURFACE, ANTIGRAVITY_CONVERSATION_ID_ENV

    effective_env = os.environ if env is None else env
    if effective_env.get("LOOPX_CONTEXT_DELIVERY") == "off" or not private_capture_supported():
        return None
    try:
        session = normalize_thread_id(effective_env.get(ANTIGRAVITY_CONVERSATION_ID_ENV))
    except ValueError:
        return None
    if not session:
        return None

    resolved_context_root = (
        Path(context_root)
        if context_root is not None
        else runtime_root.expanduser().resolve() / "context-delivery"
    )
    try:
        root_dir = _private_root(str(resolved_context_root))
        key = json.dumps(
            [ANTIGRAVITY_APP_INSTALL_SURFACE, session, goal_id, agent_id],
            separators=(",", ":"),
        )
        lane_dir = _private_root(
            str(root_dir / hashlib.sha256(key.encode("utf-8")).hexdigest())
        )
        state = _read(lane_dir / _AGY_TURN_RECOVERY_FILENAME)
        recovery = state.get("recovery")
        if (
            state.get("session_id") != session
            or state.get("goal_id") != goal_id
            or state.get("agent_id") != agent_id
            or not isinstance(recovery, dict)
            or recovery.get("goal_id") != goal_id
            or recovery.get("agent_id") != agent_id
        ):
            return None
        _, _, guard = read_context_capture_file(
            recovery["path"], recovery["sha256"], private=True
        )
        receipt = guard.get("heartbeat_receipt")
        ic = guard.get("interaction_contract")
        ac = ic.get("agent_channel") if isinstance(ic, dict) else None
        preparation = (
            guard.get("execution_preparation")
            if isinstance(guard.get("execution_preparation"), dict)
            else (ac.get("execution_preparation") if isinstance(ac, dict) else None)
        )
        resolved_registry_str = str(registry_path.expanduser().resolve())
        resolved_runtime_str = str(runtime_root.expanduser().resolve())
        guard_registry = str(Path(str(guard.get("registry") or "")).expanduser().resolve())
        guard_runtime = str(Path(str(guard.get("runtime_root") or "")).expanduser().resolve())
        if (
            guard_registry != resolved_registry_str
            or guard_runtime != resolved_runtime_str
            or guard.get("goal_id") != goal_id
            or guard.get("normal_delivery_allowed") is not True
            or not isinstance(receipt, dict)
            or not isinstance(preparation, dict)
            or preparation.get("agent_id") != agent_id
            or preparation.get("state") != "ready"
        ):
            return None
        turn_id = receipt.get("turn_instance_id")
        todo_id = preparation.get("todo_id")
        if (
            not isinstance(turn_id, str)
            or not turn_id
            or not isinstance(todo_id, str)
            or not todo_id
        ):
            return None
        if requested_turn_id is not None and requested_turn_id != turn_id:
            return None
        binding = resolve_registry_thread_agent_binding(
            registry_path=registry_path,
            host_surface=ANTIGRAVITY_APP_INSTALL_SURFACE,
            thread_id=session,
        )
        if (binding.get("status"), binding.get("goal_id"), binding.get("agent_id")) != (
            "bound",
            goal_id,
            agent_id,
        ):
            return None
        cwd = Path.cwd()
        directory_observation = native_preparation_workspace(cwd)
        readback = read_heartbeat_settlement(
            runtime_root,
            registry_path=registry_path,
            goal_id=goal_id,
            agent_id=agent_id,
            todo_id=todo_id,
            turn_instance_id=turn_id,
            include_record_bodies=False,
            inbox_observed_directory_sha256=native_workspace_digest(directory_observation),
        )
        if (
            readback is None
            or (readback.progress or {}).get("state") != "writeback_required"
            or (readback.heartbeat_receipt or {}).get("event_id") != receipt.get("event_id")
            or readback.native_inbox_directory_matches is False
            or (readback.native_inbox_directory_matches is None and state.get("inbox_workspace") != directory_observation)
        ):
            return None
        if (
            readback.prepared_lease_required or readback.prepared_lease is not None
        ) and not active_task_lease_matches_prepared_receipt(
            runtime_root=runtime_root,
            goal_id=goal_id,
            todo_id=todo_id,
            agent_id=agent_id,
            prepared_lease=readback.prepared_lease,
            workspace_path=cwd,
        ):
            return None
        return turn_id
    except (OSError, ValueError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class PendingInboxAttentionProbe:
    """Typed read-only inbox attention result distinguishing empty vs unavailable."""

    status: Literal["pending", "empty", "unavailable"]
    digest: str | None = None
    signal_keys: tuple[str, ...] = ()


_MAX_ATTENTION_PROBE_PAGES = 32


def probe_pending_inbox_attention(
    *,
    runtime_root: Path,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
) -> PendingInboxAttentionProbe:
    """Inspect unassessed delegations/returns across all attention pages without mutating receipts."""
    from ...control_plane.collaboration.goal_instance_scope import (
        collaboration_goal_scope,
    )
    from ...control_plane.collaboration.inbox import (
        _pending_result,
        read_inbox_transaction,
    )

    signals: list[str] = []
    truncated = False
    unavailable_inbox = 0
    unavailable_returns = 0
    unavailable_native = 0
    native_scan_complete = True

    def _collect_incoming(page_items: Any) -> None:
        if not isinstance(page_items, list):
            return
        for item in page_items:
            if not isinstance(item, dict):
                continue
            follow = item.get("receiver_followthrough")
            needs_assessment = (
                follow.get("assessment_required") is True
                if isinstance(follow, dict)
                else item.get("recorded_decision") is None
                and not item.get("receiver_decision_recorded")
            )
            if needs_assessment and isinstance(item.get("request_id"), str):
                rev = item.get("request_revision", 1)
                digest = item.get("request_revision_digest") or item.get("request_digest") or ""
                signals.append(f"in:{item['request_id']}:{rev}:{digest}")

    def _collect_peer_returns(view: Any) -> None:
        if not isinstance(view, dict):
            return
        for ret in view.get("items", []):
            if isinstance(ret, dict) and isinstance(ret.get("request_id"), str):
                result_key = ret.get("result_key") or "conclusion"
                signals.append(
                    f"ret:{ret['request_id']}:{result_key}:{ret.get('request_revision', 1)}"
                )

    def _collect_native_results(view: Any) -> None:
        if not isinstance(view, dict):
            return
        for child in view.get("items", []):
            if isinstance(child, dict) and isinstance(child.get("turn_instance_id"), str):
                signals.append(f"child:{child['turn_instance_id']}")

    def _collect_operation_handoffs(page: Mapping[str, Any]) -> None:
        for op in page.get("operation_handoffs", []):
            if isinstance(op, dict) and isinstance(op.get("operation_id"), str):
                signals.append(f"op:{op['operation_id']}")

    try:
        with collaboration_goal_scope(
            registry_path, goal_id=goal_id, agents=(agent_id,)
        ) as goal_scope:
            def _read_page(
                *, cursor: str | None = None, operation_cursor: str | None = None
            ) -> tuple[dict[str, Any], dict[str, Any]]:
                request_payload: dict[str, Any] = {
                    "operation": "turn_start",
                    "attention_only": True,
                    "goal_id": goal_id,
                    "agent_id": agent_id,
                    "read_command": "loopx manager-inbox read --attention-only",
                }
                if cursor is not None:
                    request_payload["cursor"] = cursor
                if operation_cursor is not None:
                    request_payload["operation_cursor"] = operation_cursor
                obs = read_inbox_transaction(
                    runtime_root, request_payload, scope=goal_scope
                )
                obs.update(goal_id=goal_id, agent_id=agent_id)
                page = cast(Callable[..., dict[str, Any]], _pending_result)(
                    runtime_root, obs, goal_scope, operation_cursor
                )
                return obs, page

            observed, inbox = _read_page()
            caller_goal_ref = goal_scope.caller_goal_ref

            _collect_incoming(inbox.get("items"))
            unavailable_inbox += int(inbox.get("unavailable_count") or 0)
            in_cursor = inbox.get("next_cursor")
            seen_in_cursors: set[str] = set()
            in_pages = 1
            while isinstance(in_cursor, str) and in_cursor and not in_cursor.endswith(":start"):
                if in_pages >= _MAX_ATTENTION_PROBE_PAGES or in_cursor in seen_in_cursors:
                    truncated = True
                    break
                seen_in_cursors.add(in_cursor)
                _, next_inbox = _read_page(cursor=in_cursor)
                in_pages += 1
                _collect_incoming(next_inbox.get("items"))
                unavailable_inbox += int(next_inbox.get("unavailable_count") or 0)
                in_cursor = next_inbox.get("next_cursor")

            raw_peer_returns = inbox.get("peer_returns")
            peer_returns: dict[str, Any] = raw_peer_returns if isinstance(raw_peer_returns, dict) else {}
            _collect_peer_returns(peer_returns)
            unavailable_returns += int(peer_returns.get("unavailable_count") or 0)
            pr_cursor = peer_returns.get("next_cursor")
            if peer_returns.get("has_more") is True and not (isinstance(pr_cursor, str) and pr_cursor):
                truncated = True
            seen_pr_cursors: set[str] = set()
            pr_pages = 1
            while isinstance(pr_cursor, str) and pr_cursor:
                if pr_pages >= _MAX_ATTENTION_PROBE_PAGES or pr_cursor in seen_pr_cursors:
                    truncated = True
                    break
                seen_pr_cursors.add(pr_cursor)
                _, next_page = _read_page(cursor=pr_cursor)
                pr_pages += 1
                raw_next_pr = next_page.get("peer_returns")
                next_pr: dict[str, Any] = raw_next_pr if isinstance(raw_next_pr, dict) else {}
                _collect_peer_returns(next_pr)
                unavailable_returns += int(next_pr.get("unavailable_count") or 0)
                pr_cursor = next_pr.get("next_cursor")
                if next_pr.get("has_more") is True and not (isinstance(pr_cursor, str) and pr_cursor):
                    truncated = True
                    break

            raw_native_results = inbox.get("native_child_results")
            native_results: dict[str, Any] = raw_native_results if isinstance(raw_native_results, dict) else {}
            _collect_native_results(native_results)
            unavailable_native += int(native_results.get("unavailable_count") or 0)
            if native_results.get("scan_complete") is False:
                native_scan_complete = False
            nr_cursor = native_results.get("next_cursor")
            if native_results.get("has_more") is True and not (isinstance(nr_cursor, str) and nr_cursor):
                truncated = True
            seen_nr_cursors: set[str] = set()
            nr_pages = 1
            while isinstance(nr_cursor, str) and nr_cursor:
                if nr_pages >= _MAX_ATTENTION_PROBE_PAGES or nr_cursor in seen_nr_cursors:
                    truncated = True
                    break
                seen_nr_cursors.add(nr_cursor)
                _, next_page = _read_page(cursor=nr_cursor)
                nr_pages += 1
                raw_next_nr = next_page.get("native_child_results")
                next_nr: dict[str, Any] = raw_next_nr if isinstance(raw_next_nr, dict) else {}
                _collect_native_results(next_nr)
                unavailable_native += int(next_nr.get("unavailable_count") or 0)
                if next_nr.get("scan_complete") is False:
                    native_scan_complete = False
                nr_cursor = next_nr.get("next_cursor")
                if next_nr.get("has_more") is True and not (isinstance(nr_cursor, str) and nr_cursor):
                    truncated = True
                    break

            _collect_operation_handoffs(inbox)
            op_cursor = inbox.get("operation_handoff_next_cursor")
            seen_op_cursors: set[str] = set()
            op_pages = 1
            while isinstance(op_cursor, str) and op_cursor:
                if op_pages >= _MAX_ATTENTION_PROBE_PAGES or op_cursor in seen_op_cursors:
                    truncated = True
                    break
                seen_op_cursors.add(op_cursor)
                _, next_page = _read_page(operation_cursor=op_cursor)
                op_pages += 1
                _collect_operation_handoffs(next_page)
                op_cursor = next_page.get("operation_handoff_next_cursor")
    except Exception:  # noqa: BLE001 - unreadable inbox is unavailable, never empty.
        return PendingInboxAttentionProbe(status="unavailable", digest=None)

    context_obj = observed.get("context")
    agenda = (
        context_obj.get("unfinished_delegations")
        if isinstance(context_obj, dict)
        else None
    )
    if isinstance(agenda, dict):
        for row in agenda.get("items", []):
            if (
                isinstance(row, dict)
                and row.get("direction") == "incoming"
                and row.get("step") == "assess_request"
                and isinstance(row.get("request_id"), str)
            ):
                rev = row.get("request_revision", 1)
                digest = row.get("request_digest") or row.get("request_revision_digest") or ""
                signals.append(f"in:{row['request_id']}:{rev}:{digest}")

    if truncated:
        return PendingInboxAttentionProbe(status="unavailable", digest=None)
    if not signals:
        complete = (
            isinstance(agenda, dict)
            and agenda.get("scan_complete") is True
            and not unavailable_inbox
            and not unavailable_returns
            and native_scan_complete
            and not unavailable_native
        )
        return PendingInboxAttentionProbe(status="empty" if complete else "unavailable")
    unique = sorted(set(signals))
    digest_hex = hashlib.sha256(json.dumps(unique, separators=(",", ":")).encode("utf-8")).hexdigest()
    scope = json.dumps(
        [str(runtime_root.resolve()), str(registry_path.resolve()), goal_id, agent_id, caller_goal_ref],
        sort_keys=True, separators=(",", ":"),
    )
    keys = tuple(hashlib.sha256(f"{scope}\0{signal}".encode("utf-8")).hexdigest() for signal in unique)
    return PendingInboxAttentionProbe(status="pending", digest=digest_hex, signal_keys=keys)


def pending_inbox_attention_digest(
    *,
    runtime_root: Path,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
) -> str | None:
    """Return a deterministic digest of unassessed delegations or unconsumed returns, or ``None``."""
    probe = probe_pending_inbox_attention(
        runtime_root=runtime_root,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
    )
    return probe.digest if probe.status == "pending" else None
