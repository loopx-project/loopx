"""Observe bound Codex threads through Codex's local store.

Codex records each thread in ``<CODEX_HOME>/state_<n>.sqlite`` (``threads``
table) and appends every turn event to the thread's rollout JSONL. Neither is a
public Codex contract, so this adapter checks each shape it depends on and
reports ``unknown`` for anything else. It opens the store read-only and uses
only record types and timestamps; message content is never projected.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tomllib
from threading import Lock
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from .hosts.codex_capabilities import (
    CODEX_APP_HOST_CAPABILITIES as CODEX_APP_HOST_CAPABILITIES,
)
from .hosts.codex_rollout_cursor import Reader, RolloutCursor
from .control_plane.runtime.file_paths import open_binary_read_sharing_delete as open_rollout
from .control_plane.agents.host_thread_activity import (
    HostDeliveryExpectation,
    HostDeliveryScope,
    HostThreadActivity,
    HostThreadObserver,
    HostThreadState,
    HostThreadUnknownReason,
)

# The surface describes the session, not the observer's machine. On an SSH
# source host a codex-app-ssh task has a local store too. Missing local records
# remain unknown; this observer never connects to another host or starts work.
CODEX_LOCAL_STORE_SURFACES = frozenset({"codex-app", "codex-app-ssh", "codex-cli-tui", "codex-ide-plugin"})

# An installed app automation drives the app surface; the home's other local
# surfaces keep their own loop, so the automation cadence is not theirs to carry.
CODEX_APP_BINDING_SURFACE = "codex-app"
CODEX_HOMES_ENV = "LOOPX_CODEX_HOMES"

_STATE_DB_RE = re.compile(r"^state_(\d+)\.sqlite$")
_REQUIRED_THREAD_COLUMNS = frozenset({"id", "rollout_path", "archived"})
_OBSERVATION_CHUNK_BYTES = 256 * 1024
_OBSERVATION_READ_BYTES = 8 * 1024 * 1024
_ROLLOUT_CACHE_LIMIT = 256

# The canonical rrule parser reads INTERVAL with JavaScript's integer
# conversion, which reports no value outside this range.
_MAX_SAFE_INTEGER = 2**53 - 1
_MAX_SAFE_INTEGER_DIGITS = len(str(_MAX_SAFE_INTEGER))

_rollout_cache: dict[str, RolloutCursor] = {}
_rollout_cache_lock = Lock()


class _UnrecognizedStore(Exception):
    pass


def codex_homes(env: Mapping[str, str] | None = None, user_home: Path | None = None) -> list[Path]:
    """Return Codex homes to search, in order.

    ``LOOPX_CODEX_HOMES`` (``os.pathsep``-separated) is used verbatim when set.
    Otherwise ``CODEX_HOME``, ``~/.codex`` and sibling ``~/.codex-*`` homes are
    searched, because Codex App installs can each keep their own home.
    Preserve distinct path names: callers also use them as profile aliases.
    Relative entries use the process working directory when their store is read.
    """

    env = os.environ if env is None else env
    user_home = Path.home() if user_home is None else user_home
    explicit = env.get(CODEX_HOMES_ENV)
    if explicit is not None:
        candidates = [Path(part).expanduser() for part in explicit.split(os.pathsep) if part.strip()]
    else:
        candidates = [Path(env["CODEX_HOME"]).expanduser()] if env.get("CODEX_HOME") else []
        candidates.append(user_home / ".codex")
        candidates.extend(sorted(user_home.glob(".codex-*")))
    homes: list[Path] = []
    for candidate in candidates:
        if candidate.is_dir() and candidate not in homes:
            homes.append(candidate)
    return homes


def _state_db(home: Path) -> Path | None:
    versions = [
        (int(match.group(1)), path)
        for path in home.iterdir()
        if (match := _STATE_DB_RE.match(path.name)) and path.is_file()
    ]
    return max(versions)[1] if versions else None


def _query_threads(uri: str, thread_ids: list[str], *, timeout: float = 5.0) -> dict[str, tuple[Any, Any]]:
    connection = sqlite3.connect(uri, uri=True, timeout=timeout)
    try:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(threads)")}
        if not _REQUIRED_THREAD_COLUMNS <= columns:
            raise _UnrecognizedStore(uri)
        placeholders = ",".join("?" for _ in thread_ids)
        rows = connection.execute(
            f"SELECT id, rollout_path, archived FROM threads WHERE id IN ({placeholders})",
            thread_ids,
        ).fetchall()
    finally:
        connection.close()
    return {str(row[0]): (row[1], row[2]) for row in rows}


def _thread_rows(db: Path, thread_ids: list[str], *, timeout: float = 5.0) -> dict[str, tuple[Any, Any]]:
    # Configured homes may be relative; SQLite file URIs require an absolute path.
    uri = db.absolute().as_uri()
    try:
        return _query_threads(f"{uri}?mode=ro", thread_ids, timeout=timeout)
    except sqlite3.OperationalError:
        # A WAL store whose -shm is absent cannot be read with mode=ro.
        # Without a -wal file the main file is the whole store.
        if Path(f"{db}-wal").exists():
            raise
        return _query_threads(f"{uri}?immutable=1", thread_ids, timeout=timeout)


def current_codex_execution_identity(
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Read metadata for the exact invoking session in its selected home only.

    Store discovery remains provider I/O; the shared TypeScript runtime owns
    Turn matching, public projection and declaration consistency. Never use the
    store's mutable model preferences as execution evidence.
    """
    from .control_plane.effect_runtime import effect_runtime_result

    env = os.environ if env is None else env
    thread = env.get("CODEX_THREAD_ID") or env.get("CODEX_SESSION_ID")
    if not thread:
        return {"status": "unavailable", "reason": "session_not_bound"}
    home = Path(env.get("CODEX_HOME") or str(Path.home() / ".codex")).expanduser().resolve()
    try:
        db = _state_db(home)
        rows = _thread_rows(db, [thread]) if db else {}
    except (OSError, sqlite3.Error, _UnrecognizedStore):
        return {"status": "unavailable", "reason": "host_store_unavailable"}
    row = rows.get(thread)
    if row is None:
        return {"status": "unavailable", "reason": "session_not_found"}
    path, archived = row
    if archived != 0 or not isinstance(path, str) or not path:
        return {"status": "unavailable", "reason": "session_record_unavailable"}
    try:
        result: dict[str, Any] = effect_runtime_result("runtime.execution_identity.codex", {
            "home": str(home), "path": path, "thread_id": thread,
        })
        return result
    except RuntimeError:
        return {"status": "unavailable", "reason": "host_runtime_unavailable"}


def observe_codex_app_heartbeat_interrupt(
    env: Mapping[str, str] | None = None,
    *,
    bound_thread_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Check whether the invoking Codex App scheduled wake follows a user Stop.

    Store lookup remains read-only provider I/O; the shared TypeScript runtime
    owns rollout boundary checks and turn-sequence classification. Local paths,
    thread ids, and message contents are never returned.
    """
    from .control_plane.effect_runtime import effect_runtime_result

    env = os.environ if env is None else env
    thread = str(env.get("CODEX_THREAD_ID") or env.get("CODEX_SESSION_ID") or "").strip()
    if not thread:
        return {"status": "unavailable", "reason": "session_not_bound"}
    allowed_threads = {
        str(item or "").strip()
        for item in (bound_thread_ids or ())
        if str(item or "").strip()
    }
    if allowed_threads and thread not in allowed_threads:
        return {"status": "not_interrupted", "reason": "thread_not_bound_to_lane"}
    home = Path(env.get("CODEX_HOME") or str(Path.home() / ".codex")).expanduser().resolve()
    if not home.is_dir():
        return {"status": "unavailable", "reason": "host_store_unavailable"}
    try:
        db = _state_db(home)
        rows = _thread_rows(db, [thread], timeout=0.5) if db else {}
    except (OSError, sqlite3.Error, _UnrecognizedStore):
        return {"status": "unavailable", "reason": "host_store_unavailable"}
    row = rows.get(thread)
    if row is None:
        return {"status": "unavailable", "reason": "session_not_found"}
    path, archived = row
    if archived != 0 or not isinstance(path, str) or not path:
        return {"status": "unavailable", "reason": "session_record_unavailable"}
    try:
        raw = effect_runtime_result(
            "runtime.codex_heartbeat_interrupt.observe",
            {"home": str(home), "path": path, "thread_id": thread},
        )
    except (RuntimeError, OSError, TypeError, ValueError):
        return {"status": "unavailable", "reason": "host_runtime_unavailable"}
    if not isinstance(raw, Mapping):
        return {"status": "unavailable", "reason": "host_runtime_unavailable"}
    status = str(raw.get("status") or "")
    reason = str(raw.get("reason") or "")
    if status == "interrupted" and raw.get("abort_reason") == "interrupted":
        return {
            "schema_version": "host_turn_interrupt_v0",
            "status": "interrupted",
            "host_surface": "codex_app",
            "reason": reason or "preceding_turn_user_interrupted",
            "abort_reason": "interrupted",
            "aborted_at": raw.get("aborted_at") if isinstance(raw.get("aborted_at"), str) else None,
            "current_turn_trigger": (
                raw.get("current_turn_trigger")
                if isinstance(raw.get("current_turn_trigger"), str)
                else None
            ),
        }
    if status in {"not_interrupted", "unavailable"}:
        return {"status": status, "reason": reason or "host_record_unavailable"}
    return {"status": "unavailable", "reason": "host_runtime_unavailable"}


def observe_codex_thread_execution_identity(
    thread_id: str,
    *,
    homes: list[Path] | None = None,
) -> dict[str, Any]:
    """Read the latest recorded Turn identity for a bound Codex thread across homes."""
    from .control_plane.effect_runtime import effect_runtime_result

    normalized = str(thread_id or "").strip()
    if not normalized:
        return {"status": "unavailable", "reason": "session_not_bound"}
    search_homes = codex_homes() if homes is None else homes
    fallback = "session_not_found"
    for home in search_homes:
        try:
            db = _state_db(home)
            if db is None:
                continue
            rows = _thread_rows(db, [normalized])
        except _UnrecognizedStore:
            fallback = "host_store_unavailable"
            continue
        except (OSError, sqlite3.Error):
            if fallback == "session_not_found":
                fallback = "host_store_unavailable"
            continue
        row = rows.get(normalized)
        if row is None:
            continue
        path, archived = row
        if archived != 0 or not isinstance(path, str) or not path:
            return {"status": "unavailable", "reason": "session_record_unavailable"}
        try:
            result: dict[str, Any] = effect_runtime_result(
                "runtime.execution_identity.codex",
                {
                    "home": str(home.expanduser().resolve()),
                    "path": path,
                    "thread_id": normalized,
                    "allow_completed_turn": True,
                },
            )
            return result
        except RuntimeError:
            return {"status": "unavailable", "reason": "host_runtime_unavailable"}
    return {"status": "unavailable", "reason": fallback}


def _rollout_stamp(stat: os.stat_result) -> tuple[int, int, int, int]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _confirm_windows_rollout(
    path: Path, cursor: RolloutCursor, source: os.stat_result,
    result: HostThreadActivity, reader: Reader,
) -> bool:
    if not reader.remaining or result.state is HostThreadState.UNKNOWN:
        return False
    # A fresh descriptor and cursor verify the header and independently choose
    # the marker and latest event, including when the first read used a
    # retained forward cursor. The repeat uses only the unused read budget.
    expected = _rollout_stamp(source)
    with open_rollout(path) as handle:
        before = os.fstat(handle.fileno())
        if _rollout_stamp(before) != expected:
            return False
        fresh = RolloutCursor(cursor.binding, cursor.thread_id)
        confirmation = fresh.observe(
            Reader(handle, reader.remaining, chunk_bytes=reader.chunk_bytes), before,
        )
        after = os.fstat(handle.fileno())
        return (
            confirmation == result
            and _rollout_stamp(after) == expected
            and after.st_ctime_ns == before.st_ctime_ns
            and Path(os.path.realpath(path)) == path
            and _rollout_stamp(path.stat()) == expected
        )


class _ObservedRollout(NamedTuple):
    path: Path
    stat: os.stat_result

    def matches(self, current: os.stat_result) -> bool:
        # A same-size rewrite may preserve mtime. Compare change time too,
        # using the final descriptor metadata after any Windows confirmation.
        return (
            _rollout_stamp(current) == _rollout_stamp(self.stat)
            and current.st_ctime_ns == self.stat.st_ctime_ns
        )


def _rollout_activity(
    rollout_path: Any, home: Path, *, thread_id: str, cache_root: Path | None = None,
    observed: dict[tuple[Path, str], _ObservedRollout] | None = None,
) -> HostThreadActivity:
    if not isinstance(rollout_path, str) or not rollout_path:
        return HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED)
    path, root = Path(os.path.realpath(rollout_path)), Path(os.path.realpath(home))
    if not path.is_relative_to(root):
        return HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED)
    # Never write to Codex's store, even if an optional cache is misconfigured.
    if cache_root is not None:
        try:
            if cache_root.resolve().is_relative_to(root):
                cache_root = None
        except (OSError, RuntimeError):
            cache_root = None
    binding = hashlib.sha256(f"{root}\0{path}\0{thread_id}".encode()).hexdigest()
    try:
        if not path.is_file():
            return HostThreadActivity.unknown(HostThreadUnknownReason.STORE_UNAVAILABLE)
        with open_rollout(path) as handle:
            stat = os.fstat(handle.fileno())
            if Path(os.path.realpath(path)) != path or (stat.st_dev, stat.st_ino) != (path.stat().st_dev, path.stat().st_ino):
                return HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED)
            reader = Reader(handle, _OBSERVATION_READ_BYTES, chunk_bytes=_OBSERVATION_CHUNK_BYTES)
            with _rollout_cache_lock:
                cursor = _rollout_cache.get(binding)
                if cursor is None:
                    cursor = RolloutCursor(binding, thread_id)
                    if len(_rollout_cache) >= _ROLLOUT_CACHE_LIMIT:
                        _rollout_cache.pop(next(iter(_rollout_cache)))
                    _rollout_cache[binding] = cursor
            if not cursor.lock.acquire(blocking=False):
                return HostThreadActivity.unknown(HostThreadUnknownReason.STORE_UNAVAILABLE)
            try:
                result = cursor.observe(reader, stat, cache_root=cache_root)
                end, named = os.fstat(handle.fileno()), path.stat()
                if Path(os.path.realpath(path)) != path or (end.st_dev, end.st_ino) != (named.st_dev, named.st_ino) or end.st_size < stat.st_size:
                    _rollout_cache.pop(binding, None)
                    return HostThreadActivity.unknown(HostThreadUnknownReason.STORE_UNAVAILABLE)
                if end.st_size == stat.st_size and end.st_mtime_ns != stat.st_mtime_ns:
                    _rollout_cache.pop(binding, None)
                    return HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED)
                if end.st_size == stat.st_size and end.st_ctime_ns != stat.st_ctime_ns:
                    # Don't persist the first cursor across ambiguous metadata.
                    _rollout_cache.pop(binding, None)
                    if not (
                        os.name == "nt" and stat.st_dev and stat.st_ino
                        and _rollout_stamp(stat) == _rollout_stamp(end)
                        and _confirm_windows_rollout(path, cursor, end, result, reader)
                    ):
                        return HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED)
                else:
                    cursor.save(cache_root)
                # An append may contain a newer end/cancel. Do not publish an old
                # open marker across that unread interval; the next read catches up.
                if end.st_size != stat.st_size:
                    return HostThreadActivity.unknown(HostThreadUnknownReason.NO_TURN_MARKER)
                if observed is not None and result.state is not HostThreadState.UNKNOWN:
                    observed[home, thread_id] = _ObservedRollout(path, end)
                return result
            finally:
                cursor.lock.release()

    except OSError:
        return HostThreadActivity.unknown(HostThreadUnknownReason.STORE_UNAVAILABLE)


def observe_codex_threads(
    thread_ids: Iterable[str],
    *,
    homes: list[Path] | None = None,
    cache_root: Path | None = None,
    _observed: dict[tuple[Path, str], _ObservedRollout] | None = None,
) -> dict[str, HostThreadActivity]:
    remaining = sorted(set(thread_ids))
    if not remaining:
        return {}
    homes = codex_homes() if homes is None else homes
    result: dict[str, HostThreadActivity] = {}
    fallback = HostThreadUnknownReason.THREAD_NOT_FOUND
    for home in homes:
        if not remaining:
            break
        try:
            db = _state_db(home)
            if db is None:
                continue
            rows = _thread_rows(db, remaining)
        except _UnrecognizedStore:
            fallback = HostThreadUnknownReason.RECORD_UNRECOGNIZED
            continue
        except (OSError, sqlite3.Error):
            if fallback is HostThreadUnknownReason.THREAD_NOT_FOUND:
                fallback = HostThreadUnknownReason.STORE_UNAVAILABLE
            continue
        for thread_id, (rollout_path, archived) in rows.items():
            if archived not in (0, 1, False, True):
                result[thread_id] = HostThreadActivity.unknown(HostThreadUnknownReason.RECORD_UNRECOGNIZED)
            elif archived:
                result[thread_id] = HostThreadActivity(state=HostThreadState.ARCHIVED)
            else:
                result[thread_id] = _rollout_activity(
                    rollout_path, home, thread_id=thread_id, cache_root=cache_root,
                    observed=_observed,
                )
        remaining = [thread_id for thread_id in remaining if thread_id not in rows]
    for thread_id in remaining:
        result[thread_id] = HostThreadActivity.unknown(fallback)
    return result


def codex_thread_observers(
    homes: list[Path] | None = None, *, cache_root: Path | None = None,
) -> dict[str, HostThreadObserver]:
    def observe(thread_ids: Iterable[str]) -> dict[str, HostThreadActivity]:
        return observe_codex_threads(thread_ids, homes=homes, cache_root=cache_root)

    return {surface: observe for surface in CODEX_LOCAL_STORE_SURFACES}


def _automation_rrule_interval_minutes(rrule: Any) -> int | None:
    """Read the interval a minutely automation rrule asks for.

    The canonical parse is ``schedulerRruleIntervalMinutes`` in the TypeScript
    scheduler (``scheduler/state_store.ts``). Its Python twin
    (``scheduler_rrule_interval_minutes``) is an effect-runtime call, so reading
    an installed automation through it would give the status route a scheduler
    runtime dependency. This mirrors the canonical contract rather than keeping
    a second, looser dialect: the same normalization, the same first-``=``
    split, an exact ``FREQ=MINUTELY``, and a positive integer ``INTERVAL``. An
    rrule this adapter cannot read reports no interval, never one.
    """

    text = str(rrule or "").strip()
    text = re.sub(r"\s+", " ", text)
    if text.upper().startswith("RRULE:"):
        text = text[6:].strip()
    parts: dict[str, str] = {}
    for part in text.split(";"):
        separator = part.find("=")
        if separator < 0:
            continue
        parts[part[:separator].strip().upper()] = part[separator + 1 :].strip()
    if parts.get("FREQ", "").upper() != "MINUTELY":
        return None
    # ``INTERVAL`` is read the way the canonical parser reads it: absent,
    # non-numeric and out-of-range all report no interval, so an unreadable
    # rrule can never be measured as if it fired every minute.
    raw_interval = parts.get("INTERVAL", "")
    if re.fullmatch(r"[+-]?[0-9]+", raw_interval) is None:
        return None
    # Rule the value out by its significant digits before asking the interpreter
    # to build it. Python refuses an integer of more than
    # ``sys.get_int_max_str_digits()`` digits, and an unreadable manifest must
    # never escape this provider: the status route turns a local projection
    # failure into one 500 for the whole workspace, so a single oversized
    # manifest would hide every healthy lane. The canonical parser reports no
    # value for anything this large either.
    negative = raw_interval.startswith("-")
    digits = raw_interval.lstrip("+-").lstrip("0")
    if len(digits) > _MAX_SAFE_INTEGER_DIGITS:
        return None
    # Convert the significant digits only: the interpreter's limit counts
    # leading zeros too, so the length check above must bound what is converted.
    interval = int(("-" if negative else "") + digits) if digits else 0
    if interval > _MAX_SAFE_INTEGER or interval < -_MAX_SAFE_INTEGER:
        return None
    return interval if interval > 0 else None


class _InstalledHeartbeat(NamedTuple):
    home: Path
    interval_minutes: int
    automation_id: str
    prompt_sha256: str


def _installed_automations(
    homes: list[Path] | None = None,
) -> dict[tuple[str, str, str], _InstalledHeartbeat]:
    """Map each installed heartbeat automation to the lane it serves.

    A lane is identified the way the canonical resolver identifies it
    (``loopx.upgrade.resolve_codex_app_automation_rrule``): Goal, agent and the
    bound ``target_thread_id``. Only a ``kind = "heartbeat"`` manifest carries a
    heartbeat cadence, and an automation that cannot be placed on one lane -- or
    two that claim the same lane -- is omitted, so the window stays ``unknown``
    instead of being measured against another lane's cadence.
    """

    from .upgrade import (
        infer_agent_id_from_prompt,
        infer_goal_id_from_prompt,
        prompt_digest,
    )

    installations: dict[tuple[str, str, str], _InstalledHeartbeat] = {}
    ambiguous: set[tuple[str, str, str]] = set()
    identities: set[tuple[int, int]] = set()
    for home in codex_homes() if homes is None else homes:
        # Discovery retains logical profile names; read each physical store only
        # once here so an alias cannot masquerade as a second installed heartbeat.
        try:
            directory = home.stat()
            identity = (directory.st_dev, directory.st_ino)
            if identity in identities:
                continue
            paths = sorted((home / "automations").glob("*/automation.toml"))
        except OSError:
            # A discovered home can disappear or become unreadable during the
            # scan. Preserve healthy sources and retry this home on the next read.
            continue
        identities.add(identity)
        for path in paths:
            try:
                item = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
                continue
            if str(item.get("status") or "").upper() != "ACTIVE":
                continue
            # Another kind installed for the same Goal is a different loop, not
            # this lane's heartbeat.
            if str(item.get("kind") or "").strip().lower() != "heartbeat":
                continue
            prompt = item.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                continue
            goal_id = infer_goal_id_from_prompt(prompt)
            agent_id = infer_agent_id_from_prompt(prompt)
            target_thread_id = str(item.get("target_thread_id") or "").strip()
            interval = _automation_rrule_interval_minutes(item.get("rrule"))
            if not goal_id or not agent_id or not target_thread_id or interval is None:
                continue
            # The digest, not the body, is what reaches an evidence comparison:
            # the installed prompt is the only text a scheduled delivery must
            # reproduce byte-for-byte, and a digest never leaves this process.
            key = (goal_id, agent_id, target_thread_id)
            if key in installations:
                # Two automations claim one lane: neither is that lane's cadence.
                del installations[key]
                ambiguous.add(key)
                continue
            if key not in ambiguous:
                installations[key] = _InstalledHeartbeat(
                    home=home,
                    interval_minutes=interval,
                    automation_id=str(item.get("id") or path.parent.name).strip(),
                    prompt_sha256=prompt_digest(prompt.strip()),
                )
    return installations


# The backward scan mirrors the activity observer's budget: a heartbeat turn can
# append hundreds of tool records, so a record count would stop long before the
# `task_started` that opens it. A turn larger than this budget is reported as
# unattributed rather than guessed.
_EVIDENCE_TAIL_BYTES = 8 * 1024 * 1024
_INSTRUCTIONS_OPEN = "<instructions>"
_INSTRUCTIONS_CLOSE = "</instructions>"
_AUTOMATION_ID_OPEN = "<automation_id>"
_AUTOMATION_ID_CLOSE = "</automation_id>"
# The host's own labels for a turn it started from an installed automation. The
# canonical heartbeat transport contract
# (``loopx_codex_provider_routing.contract.qualify_heartbeat_transport``) names
# ``automation_heartbeat``; a current Codex App rollout records the same turn as
# ``automation_heartbeat_scheduled``. Both describe a scheduled delivery, while
# a ``composer`` turn, a ``guardian_review`` and a resumed turn do not. The set
# stays closed on purpose: a value this adapter has not seen is reported
# unverified rather than assumed to be the automation, because a wrong ``fresh``
# hides exactly the fault this readback exists to name.
_HEARTBEAT_TURN_TRIGGERS = frozenset(
    {"automation_heartbeat", "automation_heartbeat_scheduled"}
)
_HEARTBEAT_TRANSPORT_FIELDS = {
    "payload_kind": "heartbeat_xml",
    "delivery_kind": "user_input",
    "message_role": "user",
}


def _message_text(payload: Mapping[str, Any]) -> str | None:
    """Return one user message's text, or ``None`` for any other record shape."""

    if payload.get("type") != "message" or payload.get("role") != "user":
        return None
    content = payload.get("content")
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for item in content:
        if isinstance(item, Mapping) and item.get("type") == "input_text":
            part = item.get("text")
            if not isinstance(part, str):
                return None
            parts.append(part)
    return "".join(parts) if parts else None


def _heartbeat_automation_id(text: str) -> tuple[bool, str]:
    """Return whether a message names an automation, and which one.

    A malformed or empty element still counts as naming one: it is not the
    lane's automation, so it cannot be read as "the envelope omitted the id".
    """

    start = text.find(_AUTOMATION_ID_OPEN)
    if start < 0:
        return False, ""
    start += len(_AUTOMATION_ID_OPEN)
    end = text.find(_AUTOMATION_ID_CLOSE, start)
    if end < 0:
        return True, ""
    return True, text[start:end].strip()


def _delivered_prompt_digests(payload: Mapping[str, Any]) -> list[tuple[str, bool, str]]:
    """Return the (digest, automation id) pairs one message can carry.

    Codex App injects a scheduled prompt either verbatim or inside its
    ``<heartbeat>`` envelope, where the installed body sits in
    ``<instructions>`` and ``<automation_id>`` names the installation. Both
    spellings compare equal by digest; the envelope also has to name this lane's
    automation, and a message with neither spelling is a hand-written one and
    matches nothing here.
    """

    text = _message_text(payload)
    if text is None:
        return []
    found: list[tuple[str, bool, str]] = []
    stripped = text.strip()
    if stripped:
        # A verbatim prompt names no automation; whether it may count is the
        # turn's to say.
        found.append((_prompt_digest_of(stripped), False, ""))
    start = text.find(_INSTRUCTIONS_OPEN)
    if start >= 0:
        start += len(_INSTRUCTIONS_OPEN)
        end = text.find(_INSTRUCTIONS_CLOSE, start)
        if end > start:
            inner = text[start:end].strip()
            if inner:
                named, automation = _heartbeat_automation_id(text)
                found.append((_prompt_digest_of(inner), named, automation))
    return found


def _heartbeat_turn(payload: Mapping[str, Any]) -> bool:
    """Return whether the host attributes this turn to a scheduled heartbeat.

    A turn's own ``turn_attribution.turn_trigger`` is the host's testimony that
    an automation started it. Text that happens to equal the installed prompt
    is only a pointer: a hand-typed message in a ``composer`` turn, or a
    guardian review, must never be read as a scheduled delivery. The two
    triggers a release has been observed to publish for a scheduled turn are
    both accepted, so the adapter does not read a real tick as a manual one.
    Transport fields the rollout carries are checked against the same contract
    when present; the rollout is not required to repeat fields it does not
    record.
    """

    attribution = payload.get("turn_attribution")
    if not isinstance(attribution, Mapping):
        return False
    trigger = attribution.get("turn_trigger")
    if not isinstance(trigger, str) or trigger not in _HEARTBEAT_TURN_TRIGGERS:
        return False
    turn_id = attribution.get("turn_id")
    if isinstance(turn_id, str) and turn_id:
        started = payload.get("turn_id")
        if isinstance(started, str) and started and started != turn_id:
            # One record claiming two turns cannot attribute either of them.
            return False
    for field, expected in _HEARTBEAT_TRANSPORT_FIELDS.items():
        observed = attribution.get(field)
        if observed is None:
            observed = payload.get(field)
        if observed is not None and observed != expected:
            return False
    return True


def _rollout_prompt_evidence(
    rollout: _ObservedRollout, digest: str, automation_id: str
) -> str | None:
    """Return when this thread's newest turn received the installed prompt.

    Walks a bounded tail of the thread's own rollout backward. The newest
    ``task_started`` opens the turn under examination, and that turn must carry
    one of the host's automation triggers before anything inside it counts; a
    user message whose prompt (or heartbeat-envelope body) hashes to
    the installed prompt is then its scheduled delivery. A hand-written message
    -- even one that repeats the installed text verbatim -- a resumed turn or an
    empty turn produces no match, so none of them can make a silent lane look
    healthy.
    """

    path = rollout.path
    try:
        if Path(os.path.realpath(path)) != path:
            return None
        with open_rollout(path) as handle:
            # Reuse only the exact file version observed for activity. A new
            # turn, rewrite or rotation belongs to the next diagnosis.
            if not rollout.matches(os.fstat(handle.fileno())):
                return None
            size = rollout.stat.st_size
            truncated = size > _EVIDENCE_TAIL_BYTES
            handle.seek(max(0, size - _EVIDENCE_TAIL_BYTES))
            length = min(size, _EVIDENCE_TAIL_BYTES)
            tail = handle.read(length)
            if (
                len(tail) != length
                or not rollout.matches(os.fstat(handle.fileno()))
                or not rollout.matches(path.stat())
                or Path(os.path.realpath(path)) != path
            ):
                return None
    except OSError:
        return None
    lines = tail.split(b"\n")
    if truncated:
        # The first fragment starts mid-record; drop it.
        lines = lines[1:]
    delivered_at: str | None = None
    trailing = True
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            row = json.loads(raw)
        except ValueError:
            # The host appends while this runs, so the last line can be a
            # record still being written. It carries no delivery yet; one
            # unreadable record anywhere else is a broken store, not evidence.
            if trailing:
                trailing = False
                continue
            return None
        trailing = False
        if not isinstance(row, Mapping):
            return None
        payload = row.get("payload")
        timestamp = row.get("timestamp")
        if not isinstance(payload, Mapping) or not isinstance(timestamp, str):
            return None
        if row.get("type") == "event_msg" and payload.get("type") == "task_started":
            # The newest turn decides twice: the host must attribute it to a
            # scheduled heartbeat, and a message inside it must match. Text
            # alone is a pointer, so a manual turn repeating the prompt stays
            # unverified.
            return delivered_at if _heartbeat_turn(payload) else None
        if row.get("type") == "response_item":
            for carried_digest, named_automation, envelope_automation in (
                _delivered_prompt_digests(payload)
            ):
                if carried_digest != digest:
                    continue
                if named_automation and envelope_automation != automation_id:
                    # Another installation's envelope body is not this lane's.
                    continue
                # A prompt repeated inside one turn is still that turn's delivery.
                delivered_at = delivered_at or timestamp
                break
    # The whole bounded tail belongs to one turn that never showed its start.
    return None


def _prompt_digest_of(text: str) -> str:
    from .upgrade import prompt_digest

    return prompt_digest(text)


def indexed_active_codex_rollout(home: Path, thread_id: str) -> Path | None:
    """Read one active native thread's rollout in the selected host store."""
    try:
        db = _state_db(home)
        row = _thread_rows(db, [thread_id], timeout=0.1).get(thread_id) if db else None
    except (_UnrecognizedStore, OSError, sqlite3.Error):
        return None
    if row is None:
        return None
    raw, archived = row
    if archived != 0 or not isinstance(raw, str) or not raw:
        return None
    path = Path(os.path.realpath(raw))
    if not path.is_relative_to(os.path.realpath(home)):
        return None
    return path if path.is_relative_to(home / "sessions") else None


def _placements(
    scopes: Iterable[HostDeliveryScope],
    installations: Mapping[tuple[str, str, str], _InstalledHeartbeat],
) -> dict[HostDeliveryScope, _InstalledHeartbeat]:
    placed: dict[HostDeliveryScope, _InstalledHeartbeat] = {}
    for scope in scopes:
        if scope.host_surface != CODEX_APP_BINDING_SURFACE or not scope.thread_id:
            continue
        entry = installations.get((scope.goal_id, scope.agent_id, scope.thread_id))
        if entry is not None:
            placed[scope] = entry
    return placed


def _expectations(
    placed: Mapping[HostDeliveryScope, _InstalledHeartbeat],
) -> dict[HostDeliveryScope, HostDeliveryExpectation]:
    return {
        scope: HostDeliveryExpectation(
            expected_interval_minutes=entry.interval_minutes,
            source="codex_app_automation_rrule",
        )
        for scope, entry in placed.items()
    }


class CodexDeliveryObservation:
    """Keep the local sources for one Doctor run out of the public projection."""

    def __init__(self) -> None:
        self._rollouts: dict[tuple[Path, str], _ObservedRollout] = {}
        self._installations: dict[tuple[str, str, str], _InstalledHeartbeat] = {}

    def observe(self, thread_ids: Iterable[str]) -> dict[str, HostThreadActivity]:
        homes = codex_homes()
        self._rollouts.clear()
        activity = observe_codex_threads(thread_ids, homes=homes, _observed=self._rollouts)
        self._installations = _installed_automations(homes)
        return activity

    def expectations(
        self, scopes: Iterable[HostDeliveryScope],
    ) -> dict[HostDeliveryScope, HostDeliveryExpectation]:
        return _expectations(_placements(scopes, self._installations))

    def evidence(self, scopes: Iterable[HostDeliveryScope]) -> dict[HostDeliveryScope, str | None]:
        return _delivery_evidence(_placements(scopes, self._installations), self._rollouts)


def _delivery_evidence(
    placed: Mapping[HostDeliveryScope, _InstalledHeartbeat],
    rollouts: Mapping[tuple[Path, str], _ObservedRollout],
) -> dict[HostDeliveryScope, str | None]:
    evidence: dict[HostDeliveryScope, str | None] = {}
    for scope, entry in placed.items():
        rollout = rollouts.get((entry.home, scope.thread_id or ""))
        if rollout is not None:
            evidence[scope] = _rollout_prompt_evidence(
                rollout, entry.prompt_sha256, entry.automation_id,
            )
    return evidence


def codex_delivery_evidence(
    scopes: Iterable[HostDeliveryScope],
    *,
    homes: list[Path] | None = None,
) -> dict[HostDeliveryScope, str | None]:
    """Read standalone evidence for installed App lanes using the activity observer."""
    wanted = [s for s in scopes if s.host_surface == CODEX_APP_BINDING_SURFACE and s.thread_id]
    if not wanted:
        return {}
    profiles = codex_homes() if homes is None else homes
    placed = _placements(wanted, _installed_automations(profiles))
    rollouts: dict[tuple[Path, str], _ObservedRollout] = {}
    observe_codex_threads(
        (scope.thread_id for scope in placed if scope.thread_id),
        homes=profiles, _observed=rollouts,
    )
    return _delivery_evidence(placed, rollouts)


def codex_delivery_expectations(
    scopes: Iterable[HostDeliveryScope],
    *,
    homes: list[Path] | None = None,
) -> dict[HostDeliveryScope, HostDeliveryExpectation]:
    """Read cadence alone for the status projection without opening rollouts."""
    wanted = [s for s in scopes if s.host_surface == CODEX_APP_BINDING_SURFACE and s.thread_id]
    if not wanted:
        return {}
    return _expectations(_placements(wanted, _installed_automations(homes)))
