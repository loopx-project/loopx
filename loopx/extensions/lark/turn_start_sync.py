"""Bounded incremental Lark history sync for the LoopX turn-start hook."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ...file_lock import (
    LockAcquireTimeoutError,
    LockAcquisitionPolicy,
    exclusive_file_lock,
)
from .event_collector import (
    _executable_prefix,
    load_lark_event_collector_config,
    route_supports_turn_start_sync,
)
from .event_collector_runtime import (
    _create_lark_event_received_reaction,
    _delete_lark_event_reaction,
    _profile_app_id,
    _sender_identity,
)
from .event_inbox import (
    MESSAGE_ID_PATTERN,
    ROUTE_KEY_PATTERN,
    _event_attention_kind,
    _event_from_file,
    _load_processed,
    load_lark_event_inbox_config,
)
from .goal_channel_contracts import LarkTopicEventDecisionReason
from .goal_topic_routing import decide_lark_topic_route_event
from .group_history import (
    _canonical_events,
    _page_digest,
    _provider_argv,
    _provider_failure,
    _provider_page,
    _verify_inbox_events,
)
from .group_history_cursor import group_history_source_fingerprint
from .inbox_reactions import (
    _load_turn_start_reads,
    ensure_lark_event_inbox_received_reaction,
    lark_inbox_pending_turn_start_read_message_ids,
    record_lark_inbox_turn_start_reads,
)
from .private_json import write_private_json_atomic
from .routed_inbox import ingest_routed_lark_event_inbox, lark_inbox_config_kind

CURSOR_SCHEMA_VERSION = "lark_turn_start_sync_cursor_v0"
DISPATCH_CURSOR_SCHEMA_VERSION = "lark_turn_start_dispatch_cursor_v0"
SYNC_SCHEMA_VERSION = "lark_turn_start_inbox_sync_v0"
Runner = Callable[..., subprocess.CompletedProcess[str]]
SOURCE_FINGERPRINT_PATTERN = re.compile(r"^sha256:([0-9a-f]{24})$")
TURN_START_REACTION_ATTEMPT_LIMIT = 3
TURN_START_PARALLEL_FETCH_WORKERS = 12
MAX_TURN_START_PARALLEL_FETCH_WORKERS = 16


def _resolve_parallel_fetch_workers(
    *,
    max_fetch_workers: int | None,
    policy: Mapping[str, Any],
    runner: Runner,
) -> int:
    raw = (
        max_fetch_workers
        if max_fetch_workers is not None
        else policy.get("max_fetch_workers")
    )
    if raw is None:
        return TURN_START_PARALLEL_FETCH_WORKERS if runner is subprocess.run else 1
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 1:
        raise ValueError("max_fetch_workers must be a positive integer")
    return min(raw, MAX_TURN_START_PARALLEL_FETCH_WORKERS)


class _ProfileAppIdCache:
    """Thread-safe per-sync-pass cache avoiding redundant `whoami --as bot` calls across routes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._resolved = False
        self._value: str | None = None

    def get(
        self,
        *,
        runner: Runner,
        command_prefix: Sequence[str],
        profile: str,
    ) -> str | None:
        with self._lock:
            if not self._resolved:
                self._value = _profile_app_id(
                    runner=runner,
                    command_prefix=command_prefix,
                    profile=profile,
                )
                self._resolved = True
            return self._value
DIRECT_INBOX_TURN_START_POLICY = {
    "enabled": True,
    "initial_lookback_seconds": 15 * 60,
    "overlap_seconds": 5,
    "page_size": 50,
}


@dataclass
class _ReactionAttemptBudget:
    remaining: int
    last_consuming_route_key: str | None = None

    def take(self, requested: int, *, route_key: str) -> int:
        granted = min(self.remaining, max(0, requested))
        self.remaining -= granted
        if granted:
            self.last_consuming_route_key = route_key
        return granted


def _timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _cursor_path(project: Path, *, route_key: str, source_fingerprint: str) -> Path:
    if not ROUTE_KEY_PATTERN.fullmatch(route_key):
        raise ValueError("Lark turn-start sync route key is invalid")
    match = SOURCE_FINGERPRINT_PATTERN.fullmatch(source_fingerprint)
    if match is None:
        raise ValueError("Lark turn-start sync source fingerprint is invalid")
    trusted_root = (project / ".loopx" / "inbox" / ".turn-start").resolve()
    cursor_path = (trusted_root / route_key / f"{match.group(1)}.json").resolve()
    if not cursor_path.is_relative_to(trusted_root):
        raise ValueError("Lark turn-start sync cursor path escapes its private root")
    return cursor_path


def _dispatch_source_fingerprint(config: Mapping[str, Any]) -> str:
    identity = json.dumps(
        {
            "config_path": str(Path(config["config_path"]).resolve()),
            "profile": str(config["profile"]),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
    return f"sha256:{digest}"


def _turn_start_config(
    *, project: str | Path, config_path: str | Path
) -> dict[str, Any]:
    """Normalize a collector or one-click direct Inbox into one sync topology."""

    kind = lark_inbox_config_kind(project=project, config_path=config_path)
    if kind == "collector":
        collector_config: Mapping[str, Any] = load_lark_event_collector_config(
            project=project,
            config_path=config_path,
        )
        return dict(collector_config)

    root = Path(project).expanduser().resolve()
    path = Path(config_path).expanduser()
    path = (path if path.is_absolute() else root / path).resolve()
    inbox = load_lark_event_inbox_config(project=root, config_path=path)
    if not inbox["enabled"]:
        return {
            "schema_version": "lark_turn_start_direct_inbox_v0",
            "enabled": False,
            "project": root,
            "config_path": path,
            "profile": "",
            "turn_start_sync": {**DIRECT_INBOX_TURN_START_POLICY, "enabled": False},
            "routes": [],
        }
    reply = inbox["reply"]
    if reply["enabled"] is not True:
        raise ValueError(
            "enabled direct Lark turn-start sync requires an explicit reply profile"
        )
    topic_root_message_id = str(inbox.get("topic_root_message_id") or "")
    if not MESSAGE_ID_PATTERN.fullmatch(topic_root_message_id):
        raise ValueError(
            "enabled direct Lark turn-start sync requires a Goal Topic root"
        )
    config_ref = path.relative_to(root).as_posix()
    return {
        "schema_version": "lark_turn_start_direct_inbox_v0",
        "enabled": True,
        "project": root,
        "config_path": path,
        "profile": str(reply["sender_profile"]),
        "turn_start_sync": dict(DIRECT_INBOX_TURN_START_POLICY),
        "routes": [
            {
                "route_key": "default",
                "chat_id": str(reply["chat_id"]),
                "topic_root_message_id": topic_root_message_id,
                "event_inbox_config_ref": config_ref,
                "inbox": inbox,
            }
        ],
    }


def _route_source_fingerprint(
    *, config: Mapping[str, Any], route: Mapping[str, Any]
) -> str:
    project_root = Path(config["project"])
    inbox_path_ref = Path(route["inbox"]["inbox_path"]).relative_to(
        project_root
    ).as_posix()
    return group_history_source_fingerprint(
        route_key=str(route["route_key"]),
        profile=str(config["profile"]),
        chat_id=str(route["chat_id"]),
        event_inbox_config_ref=str(route["event_inbox_config_ref"]),
        inbox_path_ref=inbox_path_ref,
        capture_scope=str(route["inbox"]["capture_scope"]),
        route_binding_ref=str(route.get("topic_root_message_id") or ""),
    )


def _events_for_route(
    events: list[dict[str, Any]], *, route: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Apply the Inbox's structural addressing boundary before persistence."""

    inbox = route["inbox"]
    if inbox["capture_scope"] == "configured_chat_all":
        return events
    return [
        event
        for event in events
        if decide_lark_topic_route_event(
            event=event,
            chat_id=str(route["chat_id"]),
            topic_root_message_id=str(route.get("topic_root_message_id") or ""),
            capture_scope=str(inbox["capture_scope"]),
            identity=inbox["reply"],
        )
        is LarkTopicEventDecisionReason.MATCHED
    ]


def _route_requires_attention_for_turn_start_read(
    *, config: Mapping[str, Any], route: Mapping[str, Any]
) -> bool:
    # Direct Goal Topic inboxes explicitly opt their single route into
    # turn-start sync (including chat-wide configured_chat_all context).
    # Multi-route collectors may mix material_review routes with reply-only
    # routes: on a collector route without material_review, only messages
    # addressed to this bot enter the Agent reply lane and receive Get.
    return (
        config.get("schema_version") != "lark_turn_start_direct_inbox_v0"
        and route["inbox"]["material_review"].get("enabled") is not True
    )


def _turn_start_read_candidate_ids(
    *,
    config: Mapping[str, Any],
    route: Mapping[str, Any],
    page_events: Sequence[Mapping[str, Any]],
    historical_context_only: bool,
    page_size: int,
    backlog_cursor_message_id: str | None,
) -> tuple[list[str], str | None]:
    if historical_context_only:
        return [str(event["message_id"]) for event in page_events], None
    inbox_config = route["inbox"]
    inbox_path = Path(inbox_config["inbox_path"])
    if not inbox_path.is_dir():
        return [], None
    processed = _load_processed(inbox_path / "processed.json")
    already_read = _load_turn_start_reads(inbox_path)
    require_attention = _route_requires_attention_for_turn_start_read(
        config=config,
        route=route,
    )
    bot_display_name = str(inbox_config["reply"].get("bot_display_name") or "")
    capture_scope = str(inbox_config["capture_scope"])

    def _eligible(event: Mapping[str, Any] | None) -> bool:
        if event is None or event.get("historical_context_only") is True:
            return False
        if (
            require_attention
            and _event_attention_kind(
                event,
                bot_display_name=bot_display_name,
                capture_scope=capture_scope,
            )
            is None
        ):
            return False
        return True

    candidates: list[str] = []
    seen_candidates: set[str] = set()
    page_event_ids: set[str] = set()
    decoded_count = 0

    for raw_event in page_events:
        mid = str(raw_event["message_id"])
        if mid in page_event_ids:
            continue
        page_event_ids.add(mid)
        if mid in processed or mid in already_read:
            continue
        direct = inbox_path / f"{mid}.json"
        if not direct.is_file():
            continue
        decoded_count += 1
        event = _event_from_file(direct)
        if _eligible(event) and mid not in seen_candidates:
            seen_candidates.add(mid)
            candidates.append(mid)

    remaining_budget = max(0, int(page_size) - decoded_count)
    next_backlog_cursor: str | None = None
    if remaining_budget > 0:
        backlog_entries: list[tuple[str, Path]] = []
        with os.scandir(inbox_path) as entries:
            for entry in entries:
                name = entry.name
                if not name.endswith(".json") or name == "processed.json":
                    continue
                if not entry.is_file():
                    continue
                stem = name[:-5]
                if MESSAGE_ID_PATTERN.fullmatch(stem) and (
                    stem in processed
                    or stem in already_read
                    or stem in page_event_ids
                ):
                    continue
                backlog_entries.append((stem, Path(entry.path)))
        if backlog_entries:
            backlog_entries.sort(key=lambda item: item[0])
            stems = [item[0] for item in backlog_entries]
            start = bisect_right(stems, backlog_cursor_message_id or "")
            ordered = backlog_entries[start:] + backlog_entries[:start]
            for stem, path in ordered[:remaining_budget]:
                event = _event_from_file(path)
                inspected_id = (
                    str(event["message_id"])
                    if event is not None
                    and MESSAGE_ID_PATTERN.fullmatch(str(event.get("message_id") or ""))
                    else (stem if MESSAGE_ID_PATTERN.fullmatch(stem) else None)
                )
                if inspected_id:
                    next_backlog_cursor = inspected_id
                if not _eligible(event):
                    continue
                assert event is not None
                mid = str(event["message_id"])
                if (
                    mid in processed
                    or mid in already_read
                    or mid in seen_candidates
                ):
                    continue
                seen_candidates.add(mid)
                candidates.append(mid)
    return candidates, next_backlog_cursor


def _dispatch_cursor_path(project: Path, *, source_fingerprint: str) -> Path:
    match = SOURCE_FINGERPRINT_PATTERN.fullmatch(source_fingerprint)
    if match is None:
        raise ValueError("Lark turn-start dispatch fingerprint is invalid")
    trusted_root = (
        project / ".loopx" / "inbox" / ".turn-start" / ".dispatch"
    ).resolve()
    cursor_path = (trusted_root / f"{match.group(1)}.json").resolve()
    if not cursor_path.is_relative_to(trusted_root):
        raise ValueError("Lark turn-start dispatch cursor escapes its private root")
    return cursor_path


def _load_dispatch_cursor(
    path: Path, *, source_fingerprint: str
) -> dict[str, str] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Lark turn-start dispatch cursor is unreadable") from exc
    last_route_key = (
        str(payload.get("last_route_key") or "")
        if isinstance(payload, Mapping)
        else ""
    )
    if (
        not isinstance(payload, Mapping)
        or payload.get("schema_version") != DISPATCH_CURSOR_SCHEMA_VERSION
        or payload.get("source_fingerprint") != source_fingerprint
        or not ROUTE_KEY_PATTERN.fullmatch(last_route_key)
    ):
        raise ValueError("Lark turn-start dispatch cursor schema is invalid")
    return {
        "schema_version": DISPATCH_CURSOR_SCHEMA_VERSION,
        "source_fingerprint": source_fingerprint,
        "last_route_key": last_route_key,
    }


def _rotate_routes_after(
    routes: list[Mapping[str, Any]], *, last_route_key: str | None
) -> list[Mapping[str, Any]]:
    if not last_route_key:
        return routes
    route_keys = [str(route["route_key"]) for route in routes]
    if last_route_key not in route_keys:
        return routes
    start = route_keys.index(last_route_key) + 1
    return routes[start:] + routes[:start]


def _load_cursor(
    path: Path, *, route_key: str, source_fingerprint: str
) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Lark turn-start sync cursor is unreadable") from exc
    if not isinstance(payload, Mapping) or payload.get("schema_version") != (
        CURSOR_SCHEMA_VERSION
    ):
        raise ValueError("Lark turn-start sync cursor schema is invalid")
    if payload.get("route_key") != route_key:
        raise ValueError("Lark turn-start sync cursor route binding changed")
    if payload.get("source_fingerprint") != source_fingerprint:
        raise ValueError("Lark turn-start sync cursor source binding changed")
    for field in ("window_start", "window_end"):
        value = payload.get(field)
        if not isinstance(value, str):
            raise TypeError("Lark turn-start sync cursor window is invalid")
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise ValueError("Lark turn-start sync cursor window is invalid") from exc
        if parsed.tzinfo is None:
            raise ValueError("Lark turn-start sync cursor window is invalid")
    next_page_token = payload.get("next_page_token")
    if next_page_token is not None and (
        not isinstance(next_page_token, str) or not next_page_token.strip()
    ):
        raise ValueError("Lark turn-start sync cursor page token is invalid")
    for cursor_field, label in (
        ("reaction_cursor_message_id", "reaction cursor"),
        ("backlog_cursor_message_id", "backlog cursor"),
    ):
        cursor_value = payload.get(cursor_field)
        if cursor_value is not None and (
            not isinstance(cursor_value, str)
            or not MESSAGE_ID_PATTERN.fullmatch(cursor_value)
        ):
            raise ValueError(f"Lark turn-start sync {label} is invalid")
    page_count = payload.get("page_count")
    message_count = payload.get("message_count")
    if (
        isinstance(page_count, bool)
        or not isinstance(page_count, int)
        or page_count < 1
        or isinstance(message_count, bool)
        or not isinstance(message_count, int)
        or message_count < 0
    ):
        raise ValueError("Lark turn-start sync cursor counters are invalid")
    return dict(payload)


def _write_cursor(path: Path, state: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    write_private_json_atomic(path, state)


def _window_state(
    existing: Mapping[str, Any] | None,
    *,
    route_key: str,
    source_fingerprint: str,
    now: datetime,
    initial_lookback_seconds: int,
    overlap_seconds: int,
) -> tuple[dict[str, Any], str]:
    if existing and existing.get("next_page_token"):
        return dict(existing), "page_resumed"
    end = now.astimezone(UTC)
    if existing:
        prior_end = datetime.fromisoformat(str(existing["window_end"])).astimezone(UTC)
        if end <= prior_end:
            end = prior_end + timedelta(microseconds=1)
        start = prior_end - timedelta(seconds=overlap_seconds)
        transition = "tail_advanced"
    else:
        start = end - timedelta(seconds=initial_lookback_seconds)
        transition = "initialized"
    state = {
        "schema_version": CURSOR_SCHEMA_VERSION,
        "route_key": route_key,
        "source_fingerprint": source_fingerprint,
        "window_start": _timestamp(start),
        "window_end": _timestamp(end),
        "next_page_token": None,
        "page_count": 0,
        "message_count": 0,
        "last_page_digest": "",
    }
    if existing:
        for cursor_field in ("reaction_cursor_message_id", "backlog_cursor_message_id"):
            if existing.get(cursor_field):
                state[cursor_field] = str(existing[cursor_field])
    return state, transition


def _bounded_reaction_message_ids(
    message_ids: list[str],
    *,
    route_key: str,
    cursor_message_id: str | None,
    budget: _ReactionAttemptBudget,
) -> tuple[list[str], int]:
    """Select a bounded round-robin slice without exposing private ids."""

    if not message_ids:
        return [], 0
    limit = budget.take(len(message_ids), route_key=route_key)
    if limit == 0:
        return [], len(message_ids)
    start = bisect_right(message_ids, cursor_message_id or "")
    ordered = message_ids[start:] + message_ids[:start]
    selected = ordered[:limit]
    return selected, len(message_ids) - len(selected)


def _read_provider_events(
    *,
    runner: Runner,
    argv: list[str],
    route_key: str,
    chat_id: str,
    command_prefix: list[str],
    profile: str,
    profile_app_id_cache: _ProfileAppIdCache | None = None,
) -> tuple[dict[str, Any] | None, tuple[list[dict[str, Any]], bool, str | None, int, int]]:
    """Read and canonicalize one provider page behind a compact failure contract."""

    try:
        provider = runner(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return (
            {
                "ok": False,
                "status": "provider_unavailable",
                "error_code": "provider_unavailable",
                "external_read_performed": False,
                "local_private_state_mutated": False,
            },
            ([], False, None, 0, 0),
        )
    if provider.returncode != 0:
        failed = _provider_failure(provider, route_key=route_key)
        return (
            {
                "ok": False,
                "status": str(failed["status"]),
                "error_code": str(failed["status"]),
                "external_read_performed": bool(failed["external_read_performed"]),
                "local_private_state_mutated": False,
            },
            ([], False, None, 0, 0),
        )
    try:
        payload = json.loads(provider.stdout)
        messages, has_more, next_page_token = _provider_page(payload)
        profile_app_id = (
            (
                profile_app_id_cache.get(
                    runner=runner,
                    command_prefix=command_prefix,
                    profile=profile,
                )
                if profile_app_id_cache is not None
                else _profile_app_id(
                    runner=runner,
                    command_prefix=command_prefix,
                    profile=profile,
                )
            )
            if any(_sender_identity(message)[0] == "app" for message in messages)
            else None
        )
        events, skipped_count, invalid_count, self_message_skipped_count = (
            _canonical_events(
                messages,
                chat_id=chat_id,
                profile_app_id=profile_app_id,
            )
        )
    except (json.JSONDecodeError, TypeError, ValueError):
        invalid_count = 1
        events, has_more, next_page_token = [], False, None
        skipped_count = self_message_skipped_count = 0
    if invalid_count:
        return (
            {
                "ok": False,
                "status": "provider_contract_error",
                "error_code": "provider_contract_error",
                "external_read_performed": True,
                "local_private_state_mutated": False,
            },
            ([], False, None, 0, 0),
        )
    return (
        None,
        (
            events,
            has_more,
            next_page_token,
            skipped_count,
            self_message_skipped_count,
        ),
    )


def _prefetch_route_pages(
    *,
    config: Mapping[str, Any],
    routes: Sequence[Mapping[str, Any]],
    now: datetime,
    initial_lookback_seconds: int,
    overlap_seconds: int,
    page_size: int,
    lark_cli_executable: str,
    runner: Runner,
    profile_app_id_cache: _ProfileAppIdCache,
    max_workers: int,
) -> dict[
    str,
    tuple[
        list[str],
        tuple[dict[str, Any] | None, tuple[list[dict[str, Any]], bool, str | None, int, int]],
    ],
]:
    """Concurrently prefetch read-only provider pages before sequential locked ingest."""
    if max_workers <= 1 or len(routes) <= 1:
        return {}
    from concurrent.futures import ThreadPoolExecutor

    command_prefix = _executable_prefix(lark_cli_executable)
    profile = str(config["profile"])
    project_path = Path(config["project"])
    plan: list[tuple[str, str, list[str]]] = []
    for route in routes:
        route_key = str(route["route_key"])
        source_fingerprint = _route_source_fingerprint(config=config, route=route)
        cursor_path = _cursor_path(
            project_path,
            route_key=route_key,
            source_fingerprint=source_fingerprint,
        )
        try:
            existing = _load_cursor(
                cursor_path,
                route_key=route_key,
                source_fingerprint=source_fingerprint,
            )
            state, _ = _window_state(
                existing,
                route_key=route_key,
                source_fingerprint=source_fingerprint,
                now=now,
                initial_lookback_seconds=initial_lookback_seconds,
                overlap_seconds=overlap_seconds,
            )
        except (OSError, TypeError, ValueError):
            continue
        argv = _provider_argv(
            command_prefix=command_prefix,
            profile=profile,
            chat_id=str(route["chat_id"]),
            state=state,
            page_size=page_size,
        )
        plan.append((route_key, str(route["chat_id"]), argv))
    if len(plan) <= 1:
        return {}

    def _fetch(
        entry: tuple[str, str, list[str]],
    ) -> tuple[
        str,
        list[str],
        tuple[dict[str, Any] | None, tuple[list[dict[str, Any]], bool, str | None, int, int]],
    ]:
        route_key, chat_id, argv = entry
        fetched = _read_provider_events(
            runner=runner,
            argv=argv,
            route_key=route_key,
            chat_id=chat_id,
            command_prefix=command_prefix,
            profile=profile,
            profile_app_id_cache=profile_app_id_cache,
        )
        return route_key, argv, fetched

    prefetched: dict[
        str,
        tuple[
            list[str],
            tuple[dict[str, Any] | None, tuple[list[dict[str, Any]], bool, str | None, int, int]],
        ],
    ] = {}
    with ThreadPoolExecutor(max_workers=min(max_workers, len(plan))) as pool:
        for route_key, argv, fetched in pool.map(_fetch, plan):
            prefetched[route_key] = (argv, fetched)
    return prefetched


def _route_receipt(
    *,
    config: Mapping[str, Any],
    route: Mapping[str, Any],
    source_fingerprint: str,
    now: datetime,
    initial_lookback_seconds: int,
    overlap_seconds: int,
    page_size: int,
    lark_cli_executable: str,
    runner: Runner,
    reaction_budget: _ReactionAttemptBudget,
    historical_context_only: bool,
    emit_received_reactions: bool,
    profile_app_id_cache: _ProfileAppIdCache | None = None,
    prefetched: tuple[
        list[str],
        tuple[dict[str, Any] | None, tuple[list[dict[str, Any]], bool, str | None, int, int]],
    ]
    | None = None,
) -> dict[str, Any]:
    route_key = str(route["route_key"])
    cursor_path = _cursor_path(
        Path(config["project"]),
        route_key=route_key,
        source_fingerprint=source_fingerprint,
    )
    try:
        lock = exclusive_file_lock(
            cursor_path,
            policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
            operation="lark_turn_start_sync",
        )
        with lock:
            existing = _load_cursor(
                cursor_path,
                route_key=route_key,
                source_fingerprint=source_fingerprint,
            )
            state, _transition = _window_state(
                existing,
                route_key=route_key,
                source_fingerprint=source_fingerprint,
                now=now,
                initial_lookback_seconds=initial_lookback_seconds,
                overlap_seconds=overlap_seconds,
            )
            argv = _provider_argv(
                command_prefix=_executable_prefix(lark_cli_executable),
                profile=str(config["profile"]),
                chat_id=str(route["chat_id"]),
                state=state,
                page_size=page_size,
            )
            command_prefix = _executable_prefix(lark_cli_executable)
            if prefetched is not None and prefetched[0] == argv:
                failure, provider_page = prefetched[1]
            else:
                failure, provider_page = _read_provider_events(
                    runner=runner,
                    argv=argv,
                    route_key=route_key,
                    chat_id=str(route["chat_id"]),
                    command_prefix=command_prefix,
                    profile=str(config["profile"]),
                    profile_app_id_cache=profile_app_id_cache,
                )
            if failure is not None:
                return failure
            (
                events,
                has_more,
                next_page_token,
                skipped_count,
                self_message_skipped_count,
            ) = provider_page
            events = _events_for_route(events, route=route)
            newly_missing = [
                event
                for event in events
                if not (
                    route["inbox"]["inbox_path"] / f"{event['message_id']}.json"
                ).is_file()
            ]
            if events:
                ingest = ingest_routed_lark_event_inbox(
                    project=config["project"],
                    config_path=config["config_path"],
                    events=[
                        {
                            **event,
                            "route_key": route_key,
                            **(
                                {"historical_context_only": True}
                                if historical_context_only
                                else {}
                            ),
                        }
                        for event in events
                    ],
                    execute=True,
                )
            else:
                ingest = {
                    "accepted_count": 0,
                    "duplicate_count": 0,
                    "write_performed": False,
                }
            try:
                verified_count = _verify_inbox_events(route, newly_missing)
            except ValueError:
                return {
                    "ok": False,
                    "status": "inbox_readback_failed",
                    "error_code": "inbox_readback_failed",
                    "external_read_performed": True,
                    "local_private_state_mutated": bool(ingest["write_performed"]),
                }
            try:
                candidate_message_ids, next_backlog_cursor_message_id = (
                    _turn_start_read_candidate_ids(
                        config=config,
                        route=route,
                        page_events=events,
                        historical_context_only=historical_context_only,
                        page_size=page_size,
                        backlog_cursor_message_id=(
                            str(state.get("backlog_cursor_message_id") or "") or None
                        ),
                    )
                )
                first_read_count = record_lark_inbox_turn_start_reads(
                    inbox=route["inbox"]["inbox_path"],
                    message_ids=candidate_message_ids,
                )
                reaction_enabled = emit_received_reactions and bool(
                    route["inbox"]["reply"].get("received_reaction_emoji")
                )
                pending_reaction_message_ids = (
                    lark_inbox_pending_turn_start_read_message_ids(
                        inbox=route["inbox"]["inbox_path"]
                    )
                    if reaction_enabled
                    else []
                )
                reaction_message_ids, reaction_deferred_count = (
                    _bounded_reaction_message_ids(
                        pending_reaction_message_ids,
                        route_key=route_key,
                        cursor_message_id=(
                            str(state.get("reaction_cursor_message_id") or "") or None
                        ),
                        budget=reaction_budget,
                    )
                )
            except (OSError, TypeError, ValueError):
                return {
                    "ok": False,
                    "status": "turn_start_read_receipt_failed",
                    "error_code": "turn_start_read_receipt_failed",
                    "accepted_count": int(ingest["accepted_count"]),
                    "external_read_performed": True,
                    "local_private_state_mutated": bool(ingest["write_performed"]),
                }
            # Retry from the durable Agent-read set, not only the provider's
            # overlap page. A failed ACK therefore remains recoverable after
            # the history cursor advances beyond the message timestamp.
            reaction_results = [
                ensure_lark_event_inbox_received_reaction(
                    project=config["project"],
                    config_path=route["event_inbox_config_ref"],
                    event={"message_id": message_id},
                    create_reaction=lambda message_id, emoji_type: (
                        _create_lark_event_received_reaction(
                            {"message_id": message_id},
                            runner=runner,
                            command_prefix=command_prefix,
                            profile=str(config["profile"]),
                            emoji_type=emoji_type,
                        )
                    ),
                    delete_reaction=lambda message_id, reaction_id: (
                        _delete_lark_event_reaction(
                            runner=runner,
                            command_prefix=command_prefix,
                            profile=str(config["profile"]),
                            message_id=message_id,
                            reaction_id=reaction_id,
                        )
                    ),
                )
                for message_id in reaction_message_ids
            ]
            reaction_failures = [
                result for result in reaction_results if result["ok"] is not True
            ]
            updated = {
                **state,
                "next_page_token": next_page_token,
                "page_count": int(state["page_count"]) + 1,
                "message_count": int(state["message_count"]) + len(events),
                "last_page_digest": _page_digest(events, next_page_token),
            }
            if reaction_message_ids:
                updated["reaction_cursor_message_id"] = reaction_message_ids[-1]
            if next_backlog_cursor_message_id:
                updated["backlog_cursor_message_id"] = next_backlog_cursor_message_id
            try:
                _write_cursor(cursor_path, updated)
                readback = _load_cursor(
                    cursor_path,
                    route_key=route_key,
                    source_fingerprint=source_fingerprint,
                )
                if readback != updated:
                    raise ValueError("Lark turn-start sync cursor readback mismatch")
            except (OSError, TypeError, ValueError):
                return {
                    "ok": False,
                    "status": "cursor_readback_failed",
                    "error_code": "cursor_readback_failed",
                    "accepted_count": int(ingest["accepted_count"]),
                    "first_read_count": first_read_count,
                    "external_read_performed": True,
                    "local_private_state_mutated": bool(ingest["write_performed"]),
                }
            return {
                "ok": not reaction_failures,
                "status": (
                    "received_reaction_failed"
                    if reaction_failures
                    else "page_pending"
                    if has_more
                    else "synced"
                ),
                "error_code": (
                    "received_reaction_failed" if reaction_failures else None
                ),
                "accepted_count": int(ingest["accepted_count"]),
                "first_read_count": first_read_count,
                "duplicate_count": int(ingest["duplicate_count"]),
                "skipped_count": skipped_count,
                "self_message_skipped_count": self_message_skipped_count,
                "verified_count": verified_count,
                "external_read_performed": True,
                "received_reaction_count": sum(
                    int(result["created_count"]) for result in reaction_results
                ),
                "received_reaction_failure_count": len(reaction_failures),
                "received_reaction_deferred_count": reaction_deferred_count,
                "read_ack_attempt_count": sum(
                    int(result["read_ack_attempted"] is True)
                    for result in reaction_results
                ),
                "external_writes_performed": any(
                    result["external_writes_performed"] is True
                    for result in reaction_results
                ),
                "local_private_state_mutated": True,
            }
    except LockAcquireTimeoutError:
        return {
            "ok": False,
            "status": "sync_already_running",
            "error_code": "sync_already_running",
            "external_read_performed": False,
            "local_private_state_mutated": False,
        }


def _dispatch_failure(
    status: str,
    *,
    external_read_performed: bool = False,
    local_private_state_mutated: bool = False,
) -> dict[str, Any]:
    return {
        "ok": False,
        "status": status,
        "error_code": status,
        "external_read_performed": external_read_performed,
        "local_private_state_mutated": local_private_state_mutated,
    }


def _dispatch_route_receipts(
    *,
    config: Mapping[str, Any],
    policy: Mapping[str, Any],
    observed_at: datetime,
    lark_cli_executable: str,
    runner: Runner,
    historical_context_only: bool,
    emit_received_reactions: bool,
    max_fetch_workers: int | None = None,
) -> list[dict[str, Any]]:
    source_fingerprint = _dispatch_source_fingerprint(config)
    cursor_path = _dispatch_cursor_path(
        Path(config["project"]),
        source_fingerprint=source_fingerprint,
    )
    try:
        lock = exclusive_file_lock(
            cursor_path,
            policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
            operation="lark_turn_start_dispatch",
        )
        with lock:
            try:
                cursor = _load_dispatch_cursor(
                    cursor_path,
                    source_fingerprint=source_fingerprint,
                )
            except (OSError, TypeError, ValueError):
                return [_dispatch_failure("dispatch_cursor_unreadable")]
            eligible_routes = [
                route
                for route in config["routes"]
                if route_supports_turn_start_sync(route)
            ]
            routes = _rotate_routes_after(
                eligible_routes,
                last_route_key=(cursor or {}).get("last_route_key"),
            )
            reaction_budget = _ReactionAttemptBudget(
                TURN_START_REACTION_ATTEMPT_LIMIT
            )
            profile_app_id_cache = _ProfileAppIdCache()
            effective_workers = _resolve_parallel_fetch_workers(
                max_fetch_workers=max_fetch_workers,
                policy=policy,
                runner=runner,
            )
            prefetched_pages = _prefetch_route_pages(
                config=config,
                routes=routes,
                now=observed_at,
                initial_lookback_seconds=int(policy["initial_lookback_seconds"]),
                overlap_seconds=int(policy["overlap_seconds"]),
                page_size=int(policy["page_size"]),
                lark_cli_executable=lark_cli_executable,
                runner=runner,
                profile_app_id_cache=profile_app_id_cache,
                max_workers=effective_workers,
            )
            receipts = [
                _route_receipt(
                    config=config,
                    route=route,
                    source_fingerprint=_route_source_fingerprint(
                        config=config,
                        route=route,
                    ),
                    now=observed_at,
                    initial_lookback_seconds=int(policy["initial_lookback_seconds"]),
                    overlap_seconds=int(policy["overlap_seconds"]),
                    page_size=int(policy["page_size"]),
                    lark_cli_executable=lark_cli_executable,
                    runner=runner,
                    reaction_budget=reaction_budget,
                    historical_context_only=historical_context_only,
                    emit_received_reactions=emit_received_reactions,
                    profile_app_id_cache=profile_app_id_cache,
                    prefetched=prefetched_pages.get(str(route["route_key"])),
                )
                for route in routes
            ]
            last_route_key = reaction_budget.last_consuming_route_key
            if not last_route_key:
                return receipts
            updated = {
                "schema_version": DISPATCH_CURSOR_SCHEMA_VERSION,
                "source_fingerprint": source_fingerprint,
                "last_route_key": last_route_key,
            }
            try:
                _write_cursor(cursor_path, updated)
                readback = _load_dispatch_cursor(
                    cursor_path,
                    source_fingerprint=source_fingerprint,
                )
                if readback != updated:
                    raise ValueError(
                        "Lark turn-start dispatch cursor readback mismatch"
                    )
            except (OSError, TypeError, ValueError):
                receipts.append(
                    _dispatch_failure(
                        "dispatch_cursor_readback_failed",
                        external_read_performed=any(
                            receipt.get("external_read_performed") is True
                            for receipt in receipts
                        ),
                        local_private_state_mutated=any(
                            receipt.get("local_private_state_mutated") is True
                            for receipt in receipts
                        ),
                    )
                )
            return receipts
    except LockAcquireTimeoutError:
        return [_dispatch_failure("sync_already_running")]


def sync_lark_turn_start_inbox(
    *,
    project: str | Path,
    config_path: str | Path,
    lark_cli_executable: str = "lark-cli",
    runner: Runner = subprocess.run,
    now: datetime | None = None,
    historical_context_only: bool = False,
    emit_received_reactions: bool = True,
    max_fetch_workers: int | None = None,
) -> dict[str, Any]:
    """Sync one bounded page per configured route and return a content-free receipt."""

    config = _turn_start_config(
        project=project,
        config_path=config_path,
    )
    policy = config["turn_start_sync"]
    if policy["enabled"] is not True:
        return {
            "ok": True,
            "schema_version": SYNC_SCHEMA_VERSION,
            "status": "not_applicable",
            "observation_count": 0,
            "agent_read_required": False,
            "external_reads_performed": False,
            "external_writes_performed": False,
            "self_message_skipped_count": 0,
            "local_private_state_mutated": False,
            "error_code": None,
            "private_content_returned": False,
            "provider_payload_returned": False,
        }
    observed_at = (now or datetime.now(UTC)).astimezone(UTC)
    receipts = _dispatch_route_receipts(
        config=config,
        policy=policy,
        observed_at=observed_at,
        lark_cli_executable=lark_cli_executable,
        runner=runner,
        historical_context_only=historical_context_only,
        emit_received_reactions=emit_received_reactions,
        max_fetch_workers=max_fetch_workers,
    )
    failures = [receipt for receipt in receipts if receipt["ok"] is not True]
    # A realtime collector may have persisted a message before this hook sees
    # the same provider-history item. The owner-private read receipt is
    # independent of optional provider reactions, so it remains the sole
    # authority for whether this turn newly placed content in the Agent chain.
    observation_count = sum(
        int(
            receipt["first_read_count"]
            if "first_read_count" in receipt
            else receipt.get("accepted_count") or 0
        )
        for receipt in receipts
    )
    agent_read_required = bool(observation_count)
    if failures and agent_read_required:
        status = "partial"
        error_code = "route_sync_partial"
    elif failures and len(failures) == len(receipts):
        status = "unavailable"
        error_code = str(failures[0]["error_code"])
    elif failures:
        status = "partial"
        error_code = "route_sync_partial"
    elif agent_read_required:
        status = "observed"
        error_code = None
    else:
        status = "empty"
        error_code = None
    return {
        "ok": not failures,
        "schema_version": SYNC_SCHEMA_VERSION,
        "status": status,
        "observation_count": observation_count,
        "agent_read_required": agent_read_required,
        "external_reads_performed": any(
            receipt.get("external_read_performed") is True for receipt in receipts
        ),
        "received_reaction_count": sum(
            int(receipt.get("received_reaction_count") or 0) for receipt in receipts
        ),
        "received_reaction_failure_count": sum(
            int(receipt.get("received_reaction_failure_count") or 0)
            for receipt in receipts
        ),
        "received_reaction_deferred_count": sum(
            int(receipt.get("received_reaction_deferred_count") or 0)
            for receipt in receipts
        ),
        "read_ack_attempt_count": sum(
            int(receipt.get("read_ack_attempt_count") or 0) for receipt in receipts
        ),
        "self_message_skipped_count": sum(
            int(receipt.get("self_message_skipped_count") or 0) for receipt in receipts
        ),
        "external_writes_performed": any(
            receipt.get("external_writes_performed") is True for receipt in receipts
        ),
        "local_private_state_mutated": any(
            receipt.get("local_private_state_mutated") is True for receipt in receipts
        ),
        "error_code": error_code,
        "private_content_returned": False,
        "provider_payload_returned": False,
    }
