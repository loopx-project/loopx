"""Owner-local cursor and history-window transitions for Lark catch-up."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal

from .private_json import write_private_json_atomic

CURSOR_SCHEMA_VERSION = "lark_group_history_cursor_v1"
LEGACY_CURSOR_SCHEMA_VERSION = "lark_group_history_cursor_v0"


def normalize_group_history_timestamp(value: str, *, field: str) -> str:
    normalized = str(value or "").strip()
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError(f"{field} must be an RFC3339 timestamp") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field} must include a timezone")
    return parsed.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _timestamp_order_key(value: str) -> datetime:
    """Compare normalized RFC3339 values by time, not variable-width text."""

    return datetime.fromisoformat(value)


def group_history_source_fingerprint(
    *,
    route_key: str,
    profile: str,
    chat_id: str,
    event_inbox_config_ref: str,
    inbox_path_ref: str,
    capture_scope: str,
    route_binding_ref: str = "",
) -> str:
    value = (
        f"{route_key}\0{profile}\0{chat_id}\0{event_inbox_config_ref}"
        f"\0{inbox_path_ref}\0{capture_scope}"
    ).encode()
    if route_binding_ref:
        value += f"\0{route_binding_ref}".encode()
    return f"sha256:{hashlib.sha256(value).hexdigest()[:24]}"


def group_history_cursor_path(project: Path, route_key: str) -> Path:
    return project / ".loopx" / "inbox" / ".history" / f"{route_key}.json"


def group_history_cursor_digest(state: Mapping[str, Any]) -> str:
    payload = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(payload).hexdigest()[:16]


def load_group_history_cursor(
    path: Path,
    *,
    route_key: str,
    source_fingerprint: str,
) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("Lark group-history cursor is unreadable") from exc
    if not isinstance(payload, Mapping) or payload.get("schema_version") not in {
        LEGACY_CURSOR_SCHEMA_VERSION,
        CURSOR_SCHEMA_VERSION,
    }:
        raise ValueError("Lark group-history cursor schema is invalid")
    legacy_cursor = payload.get("schema_version") == LEGACY_CURSOR_SCHEMA_VERSION
    if payload.get("route_key") != route_key:
        raise ValueError("Lark group-history cursor route binding changed")
    if payload.get("source_fingerprint") != source_fingerprint:
        raise ValueError("Lark group-history cursor source binding changed")
    window_kind = str(payload.get("window_kind") or "")
    if window_kind not in {"initial", "earlier", "forward"}:
        raise ValueError("Lark group-history cursor window kind is invalid")
    window_start = normalize_group_history_timestamp(
        str(payload.get("window_start") or ""), field="window_start"
    )
    window_end = normalize_group_history_timestamp(
        str(payload.get("window_end") or ""), field="window_end"
    )
    coverage_start = normalize_group_history_timestamp(
        str(payload.get("coverage_start") or ""), field="coverage_start"
    )
    raw_coverage_end = payload.get("coverage_end")
    if legacy_cursor:
        # v0 did not retain the latest completed upper bound after an earlier
        # backfill.  Falling back to that window's end may replay already
        # ingested messages, but it cannot skip unseen provider history.
        raw_coverage_end = (
            window_end
            if window_kind == "earlier" or payload.get("history_complete")
            else window_start
        )
    coverage_end = normalize_group_history_timestamp(
        str(raw_coverage_end or ""), field="coverage_end"
    )
    window_start_time = _timestamp_order_key(window_start)
    window_end_time = _timestamp_order_key(window_end)
    coverage_start_time = _timestamp_order_key(coverage_start)
    coverage_end_time = _timestamp_order_key(coverage_end)
    if (
        not window_start_time < window_end_time
        or not coverage_start_time <= coverage_end_time
        or (coverage_end_time > window_end_time and window_kind != "earlier")
    ):
        raise ValueError("Lark group-history cursor window is invalid")
    history_complete = payload.get("history_complete")
    earlier_start_used = payload.get("earlier_start_used")
    if not isinstance(history_complete, bool) or not isinstance(
        earlier_start_used, bool
    ):
        raise TypeError("Lark group-history cursor state flags are invalid")
    next_page_token = payload.get("next_page_token")
    if next_page_token is not None and (
        not isinstance(next_page_token, str) or not next_page_token.strip()
    ):
        raise ValueError("Lark group-history cursor page token is invalid")
    if history_complete and next_page_token is not None:
        raise ValueError("completed Lark group-history cursor cannot have a page token")
    if (
        not history_complete
        and int(payload.get("page_count") or 0) > 0
        and next_page_token is None
    ):
        raise ValueError("active Lark group-history cursor requires a page token")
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
        raise ValueError("Lark group-history cursor counters are invalid")
    if window_kind == "initial" and (
        coverage_start != window_start
        or earlier_start_used
        or coverage_end != (window_end if history_complete else window_start)
    ):
        raise ValueError("initial Lark group-history cursor state is inconsistent")
    if window_kind == "earlier" and (
        not earlier_start_used
        or coverage_start != (window_start if history_complete else window_end)
        or coverage_end < window_end
    ):
        raise ValueError("earlier Lark group-history cursor state is inconsistent")
    if window_kind == "forward" and (
        coverage_start > window_start
        or coverage_end != (window_end if history_complete else window_start)
    ):
        raise ValueError("forward Lark group-history cursor state is inconsistent")
    last_page_digest = str(payload.get("last_page_digest") or "")
    if not re.fullmatch(r"[0-9a-f]{16}", last_page_digest):
        raise ValueError("Lark group-history cursor page digest is invalid")
    raw_verified_times = payload.get("verified_create_times")
    verified_create_times: dict[str, str] = {}
    if raw_verified_times is not None:
        if not isinstance(raw_verified_times, Mapping):
            raise ValueError("Lark group-history cursor verified_create_times is invalid")
        for key, value in raw_verified_times.items():
            if (
                not isinstance(key, str)
                or not key.strip()
                or not isinstance(value, str)
                or not value.strip()
                or len(value) > 40
            ):
                raise ValueError("Lark group-history cursor verified_create_times is invalid")
            verified_create_times[key] = value
    raw_verified_identities = payload.get("verified_identities")
    verified_identities: dict[str, dict[str, str]] = {}
    if raw_verified_identities is not None:
        if not isinstance(raw_verified_identities, Mapping):
            raise ValueError("Lark group-history cursor verified_identities is invalid")
        for mid, raw_fields in raw_verified_identities.items():
            if not isinstance(mid, str) or not mid.strip() or not isinstance(raw_fields, Mapping):
                raise ValueError("Lark group-history cursor verified_identities is invalid")
            cleaned: dict[str, str] = {}
            for field, val in raw_fields.items():
                if (
                    field not in {"root_id", "thread_id"}
                    or not isinstance(val, str)
                    or not val.strip()
                    or len(val) > 200
                ):
                    raise ValueError("Lark group-history cursor verified_identities is invalid")
                cleaned[field] = val
            if cleaned:
                verified_identities[mid] = cleaned
    return {
        "schema_version": CURSOR_SCHEMA_VERSION,
        "route_key": route_key,
        "source_fingerprint": source_fingerprint,
        "window_kind": window_kind,
        "window_start": window_start,
        "window_end": window_end,
        "coverage_start": coverage_start,
        "coverage_end": coverage_end,
        "next_page_token": next_page_token,
        "history_complete": history_complete,
        "earlier_start_used": earlier_start_used,
        "page_count": page_count,
        "message_count": message_count,
        "last_page_digest": last_page_digest,
        **({"verified_create_times": verified_create_times} if verified_create_times else {}),
        **({"verified_identities": verified_identities} if verified_identities else {}),
    }


def write_group_history_cursor(path: Path, state: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    write_private_json_atomic(path, state)


def _new_group_history_cursor(
    *,
    route_key: str,
    source_fingerprint: str,
    window_start: str,
    window_end: str,
    window_kind: str,
    coverage_start: str,
    coverage_end: str,
    earlier_start_used: bool,
    verified_create_times: Mapping[str, str] | None = None,
    verified_identities: Mapping[str, Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": CURSOR_SCHEMA_VERSION,
        "route_key": route_key,
        "source_fingerprint": source_fingerprint,
        "window_kind": window_kind,
        "window_start": window_start,
        "window_end": window_end,
        "coverage_start": coverage_start,
        "coverage_end": coverage_end,
        "next_page_token": None,
        "history_complete": False,
        "earlier_start_used": earlier_start_used,
        "page_count": 0,
        "message_count": 0,
        "last_page_digest": "",
        **({"verified_create_times": dict(verified_create_times)} if verified_create_times else {}),
        **(
            {"verified_identities": {str(k): dict(v) for k, v in verified_identities.items() if v}}
            if verified_identities
            else {}
        ),
    }


def resolve_group_history_window(
    *,
    existing: Mapping[str, Any] | None,
    route_key: str,
    source_fingerprint: str,
    requested_start: str,
    snapshot_end: str,
) -> tuple[dict[str, Any], str, bool]:
    requested_start_time = _timestamp_order_key(requested_start)
    snapshot_end_time = _timestamp_order_key(snapshot_end)
    if existing is None:
        if requested_start_time >= snapshot_end_time:
            raise ValueError("Lark group-history start must be earlier than now")
        return (
            _new_group_history_cursor(
                route_key=route_key,
                source_fingerprint=source_fingerprint,
                window_start=requested_start,
                window_end=snapshot_end,
                window_kind="initial",
                coverage_start=requested_start,
                coverage_end=requested_start,
                earlier_start_used=False,
            ),
            "initialized",
            False,
        )
    state = dict(existing)
    coverage_start_time = _timestamp_order_key(str(state["coverage_start"]))
    coverage_end_time = _timestamp_order_key(str(state["coverage_end"]))
    window_start_time = _timestamp_order_key(str(state["window_start"]))
    if state["history_complete"] is not True:
        forward_start_is_covered = (
            state["window_kind"] == "forward"
            and coverage_start_time <= requested_start_time <= window_start_time
        )
        if requested_start != state["window_start"] and not forward_start_is_covered:
            raise ValueError(
                "active Lark group-history catch-up requires the same start"
            )
        return state, "resumed", False
    if (
        requested_start_time >= coverage_start_time
        and snapshot_end_time <= coverage_end_time
    ):
        return state, "replayed", True
    if requested_start_time < coverage_start_time:
        if state["earlier_start_used"] is True:
            raise ValueError(
                "Lark group-history earlier-start backfill is already used"
            )
        return (
            _new_group_history_cursor(
                route_key=route_key,
                source_fingerprint=source_fingerprint,
                window_start=requested_start,
                window_end=str(state["coverage_start"]),
                window_kind="earlier",
                coverage_start=str(state["coverage_start"]),
                coverage_end=str(state["coverage_end"]),
                earlier_start_used=True,
                verified_create_times=state.get("verified_create_times"),
                verified_identities=state.get("verified_identities"),
            ),
            "earlier_window_initialized",
            False,
        )
    return (
        _new_group_history_cursor(
            route_key=route_key,
            source_fingerprint=source_fingerprint,
            window_start=str(state["coverage_end"]),
            window_end=snapshot_end,
            window_kind="forward",
            coverage_start=str(state["coverage_start"]),
            coverage_end=str(state["coverage_end"]),
            earlier_start_used=bool(state["earlier_start_used"]),
            verified_create_times=state.get("verified_create_times"),
            verified_identities=state.get("verified_identities"),
        ),
        "forward_window_initialized",
        False,
    )


_EVENT_SCHEMA_VERSION = "lark_event_inbox_event_v0"
_FORMATTED_CREATE_TIME_PATTERN = re.compile(
    r"^(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})"
    r"[T ](?P<hour>\d{2}):(?P<minute>\d{2})"
    r"(?::(?P<second>\d{2})(?:\.(?P<fraction>\d{1,6}))?)?"
    r"(?P<tz>Z|[+-]\d{2}:?\d{2})?$"
)
_TIME_PRECISION_RANK = {"minute": 0, "second": 1, "millisecond": 2}
_CreateTimePrecision = Literal["minute", "second", "millisecond"]


def _parse_create_time(value: object) -> tuple[datetime, _CreateTimePrecision] | None:
    """Parse provider epoch or formatted timestamps together with their comparison precision."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        raw = str(value)
    elif isinstance(value, str):
        raw = value.strip()
    else:
        return None
    if not raw:
        return None
    if raw.isascii() and raw.isdigit():
        if len(raw) <= 10:
            seconds, ms = int(raw), 0
            precision: _CreateTimePrecision = "second"
        elif len(raw) <= 14:
            seconds, ms = divmod(int(raw), 1000)
            precision = "millisecond"
        else:
            return None
        try:
            parsed = datetime.fromtimestamp(seconds, tz=UTC) + timedelta(milliseconds=ms)
        except (OverflowError, OSError, ValueError):
            return None
        return parsed, precision

    match = _FORMATTED_CREATE_TIME_PATTERN.fullmatch(raw)
    if match is None:
        return None
    tz_raw = match.group("tz")
    tzinfo: timezone | None = None
    if tz_raw == "Z":
        tzinfo = UTC
    elif tz_raw:
        sign = 1 if tz_raw[0] == "+" else -1
        digits = tz_raw[1:].replace(":", "")
        hours, mins = int(digits[:2]), int(digits[2:4])
        if hours > 23 or mins > 59:
            return None
        tzinfo = timezone(sign * timedelta(hours=hours, minutes=mins))
    fraction = match.group("fraction")
    microsecond = int(fraction.ljust(6, "0")) if fraction else 0
    second = int(match.group("second")) if match.group("second") is not None else 0
    try:
        dt = datetime(
            int(match.group("year")),
            int(match.group("month")),
            int(match.group("day")),
            int(match.group("hour")),
            int(match.group("minute")),
            second,
            microsecond,
            tzinfo=tzinfo,
        )
        if tzinfo is not None:
            dt = dt.astimezone(UTC)
    except (OverflowError, OSError, ValueError):
        return None
    if fraction:
        return dt, "millisecond"
    if match.group("second") is not None:
        return dt, "second"
    return dt, "minute"


def _truncate_create_time(dt: datetime, precision: _CreateTimePrecision) -> datetime:
    if precision == "minute":
        return dt.replace(second=0, microsecond=0)
    if precision == "second":
        return dt.replace(microsecond=0)
    return dt.replace(microsecond=(dt.microsecond // 1000) * 1000)


_MIN_UTC_OFFSET_SECONDS = -12 * 3600
_MAX_UTC_OFFSET_SECONDS = 14 * 3600
_TZ_OFFSET_STEP_SECONDS = 15 * 60
_CREATE_TIME_TZ_PATTERN = re.compile(
    r"^[+-](?:[01]\d|2[0-3]):[0-5]\d(?:/[+-](?:[01]\d|2[0-3]):[0-5]\d)?$"
)


def _format_utc_offset(delta: timedelta | None) -> str | None:
    if delta is None:
        return None
    total_seconds = int(delta.total_seconds())
    if (
        total_seconds % 60 != 0
        or not _MIN_UTC_OFFSET_SECONDS <= total_seconds <= _MAX_UTC_OFFSET_SECONDS
    ):
        return None
    sign = "+" if total_seconds >= 0 else "-"
    minutes = abs(total_seconds) // 60
    hours, mins = divmod(minutes, 60)
    return f"{sign}{hours:02d}:{mins:02d}"


def local_capture_create_time_tz(value: object) -> str | None:
    """Return the capturing host's local UTC offset token(s) for an offset-free timestamp."""
    parsed = _parse_create_time(value)
    if parsed is None:
        return None
    dt, _prec = parsed
    if dt.tzinfo is not None:
        return None
    offsets: set[str] = set()
    for fold in (0, 1):
        try:
            formatted = _format_utc_offset(dt.replace(fold=fold).astimezone().utcoffset())
        except (OverflowError, OSError, ValueError):
            return None
        if formatted is None:
            return None
        offsets.add(formatted)
    return "/".join(sorted(offsets)) if offsets else None


def _parse_tz_hint_offsets(tz_hint: object) -> tuple[timezone, ...] | None:
    if not isinstance(tz_hint, str):
        return None
    cleaned = tz_hint.strip()
    if not _CREATE_TIME_TZ_PATTERN.fullmatch(cleaned):
        return None
    zones: list[timezone] = []
    for token in cleaned.split("/"):
        sign = 1 if token[0] == "+" else -1
        hours, mins = int(token[1:3]), int(token[4:6])
        offset_sec = sign * (hours * 3600 + mins * 60)
        if not _MIN_UTC_OFFSET_SECONDS <= offset_sec <= _MAX_UTC_OFFSET_SECONDS:
            return None
        zones.append(timezone(timedelta(seconds=offset_sec)))
    return tuple(zones)


def _parse_create_time_instants(
    value: object, tz_hint: object = None
) -> tuple[tuple[datetime, ...], _CreateTimePrecision, bool] | None:
    parsed = _parse_create_time(value)
    if parsed is None:
        return None
    dt, prec = parsed
    if dt.tzinfo is not None:
        return (dt,), prec, True
    zones = _parse_tz_hint_offsets(tz_hint)
    if zones is not None:
        instants = tuple(dt.replace(tzinfo=zone).astimezone(UTC) for zone in zones)
        return instants, prec, True
    return (dt,), prec, False


def equivalent_create_time(
    saved_value: object,
    event_value: object,
    *,
    saved_tz: object = None,
    event_tz: object = None,
    allow_local_clock_fallback: bool = True,
) -> bool:
    """Compare timestamps at their shared precision using authoritative clock provenance."""
    if allow_local_clock_fallback and saved_value == event_value and saved_tz == event_tz:
        return True
    parsed_saved = _parse_create_time_instants(saved_value, saved_tz)
    parsed_event = _parse_create_time_instants(event_value, event_tz)
    if parsed_saved is None or parsed_event is None:
        return False
    saved_dts, prec_saved, saved_proven = parsed_saved
    event_dts, prec_event, event_proven = parsed_event
    if not allow_local_clock_fallback and not (saved_proven and event_proven):
        return False
    shared_precision = min(prec_saved, prec_event, key=_TIME_PRECISION_RANK.__getitem__)
    if saved_proven and event_proven:
        saved_trunc = {_truncate_create_time(dt, shared_precision) for dt in saved_dts}
        event_trunc = {_truncate_create_time(dt, shared_precision) for dt in event_dts}
        return bool(saved_trunc & event_trunc)
    if not saved_proven and not event_proven:
        return _truncate_create_time(saved_dts[0], shared_precision) == _truncate_create_time(
            event_dts[0], shared_precision
        )
    utc_dts, naive_dt = (
        (saved_dts, _truncate_create_time(event_dts[0], shared_precision))
        if saved_proven
        else (event_dts, _truncate_create_time(saved_dts[0], shared_precision))
    )
    return any(
        _truncate_create_time(dt.astimezone().replace(tzinfo=None), shared_precision) == naive_dt
        for dt in utc_dts
    )


def is_unverified_legacy_create_time(
    saved_value: object,
    event_value: object,
    *,
    saved_tz: object = None,
    event_tz: object = None,
    allow_local_clock_fallback: bool = False,
) -> bool:
    """Return True when a retained offset-free timestamp lacks source-clock provenance."""
    if equivalent_create_time(
        saved_value,
        event_value,
        saved_tz=saved_tz,
        event_tz=event_tz,
        allow_local_clock_fallback=allow_local_clock_fallback,
    ):
        return False
    parsed_saved = _parse_create_time_instants(saved_value, saved_tz)
    parsed_event = _parse_create_time_instants(event_value, event_tz)
    if parsed_saved is None or parsed_event is None:
        return False
    saved_dts, prec_saved, saved_proven = parsed_saved
    event_dts, prec_event, event_proven = parsed_event
    if saved_proven or prec_saved != "minute":
        return False
    shared_precision = min(prec_saved, prec_event, key=_TIME_PRECISION_RANK.__getitem__)
    if shared_precision != "minute":
        return False
    saved_minute = _truncate_create_time(saved_dts[0], "minute")
    candidate_saved_utc = {
        saved_minute.replace(tzinfo=timezone(timedelta(seconds=offset))).astimezone(UTC)
        for offset in range(
            _MIN_UTC_OFFSET_SECONDS,
            _MAX_UTC_OFFSET_SECONDS + _TZ_OFFSET_STEP_SECONDS,
            _TZ_OFFSET_STEP_SECONDS,
        )
    }
    if event_proven:
        event_utc = {_truncate_create_time(dt, "minute") for dt in event_dts}
    else:
        event_minute = _truncate_create_time(event_dts[0], "minute")
        event_utc = {
            event_minute.replace(tzinfo=timezone(timedelta(seconds=offset))).astimezone(UTC)
            for offset in range(
                _MIN_UTC_OFFSET_SECONDS,
                _MAX_UTC_OFFSET_SECONDS + _TZ_OFFSET_STEP_SECONDS,
                _TZ_OFFSET_STEP_SECONDS,
            )
        }
    return bool(candidate_saved_utc & event_utc)


_equivalent_create_time = equivalent_create_time


def _recover_history_parent(
    path: Path,
    event: Mapping[str, Any],
    *,
    allow_content_drift: bool = False,
    prior_verified_time: str | None = None,
) -> bool:
    """Fill a missing parent only on a matching route-bound historical capture."""
    if not path.is_file():
        return False
    saved = json.loads(path.read_bytes())
    exact_keys = ("message_id", "route_key") if allow_content_drift else ("message_id", "route_key", "content")
    saved_time = saved.get("create_time") if isinstance(saved, dict) else None
    saved_tz = saved.get("create_time_tz") if isinstance(saved, dict) else None
    if (
        saved_time
        and saved_tz is None
        and prior_verified_time
        and (_parse_create_time_instants(prior_verified_time) or ((), "minute", False))[2]
        and is_unverified_legacy_create_time(
            saved_time, prior_verified_time, allow_local_clock_fallback=False
        )
    ):
        saved_time = prior_verified_time
    if (not isinstance(saved, dict) or "parent_id" in saved or saved.get("reply_to_bot")
            or not event.get("route_key")
            or saved.get("schema_version") != _EVENT_SCHEMA_VERSION
            or any(saved.get(key) != event.get(key) for key in exact_keys)
            or any(saved.get(key) and event.get(key) and saved[key] != event[key]
                   for key in ("root_id", "thread_id", "sender_type"))
            or (saved_time and event.get("create_time")
                and not _equivalent_create_time(
                    saved_time,
                    event["create_time"],
                    saved_tz=saved_tz,
                    event_tz=event.get("create_time_tz"),
                    allow_local_clock_fallback=False,
                ))):
        return False
    write_private_json_atomic(path, {**saved, "parent_id": event["parent_id"]})
    return True


_RECONCILE_KEYS = (
    "message_id",
    "route_key",
    "content",
    "parent_id",
    "root_id",
    "thread_id",
    "sender_type",
    "create_time",
    "create_time_tz",
)


def _compact_reconcile_view(event: Mapping[str, Any]) -> dict[str, Any]:
    return {key: event[key] for key in _RECONCILE_KEYS if key in event}


def _create_time_evidence_rank(
    parsed: tuple[datetime, _CreateTimePrecision], tz_hint: object = None
) -> tuple[int, bool]:
    instant, precision = parsed
    has_provenance = instant.tzinfo is not None or _parse_tz_hint_offsets(tz_hint) is not None
    return _TIME_PRECISION_RANK[precision], has_provenance


def _qualified_verified_create_time(value: object, tz_hint: object = None) -> str:
    raw = str(value or "").strip()
    parsed = _parse_create_time(raw)
    if parsed is not None and parsed[0].tzinfo is None and isinstance(tz_hint, str):
        cleaned_tz = tz_hint.strip()
        if "/" not in cleaned_tz and _CREATE_TIME_TZ_PATTERN.fullmatch(cleaned_tz):
            return f"{raw}{cleaned_tz}"
    return raw


def _is_only_unverified_legacy_timestamp(
    existing: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    allow_content_drift: bool = False,
) -> bool:
    exact_keys = ("message_id", "route_key") if allow_content_drift else ("message_id", "route_key", "content")
    if any(existing.get(key) != candidate.get(key) for key in exact_keys):
        return False
    if any(
        existing.get(key) and candidate.get(key) and existing[key] != candidate[key]
        for key in ("parent_id", "root_id", "thread_id", "sender_type")
    ):
        return False
    return bool(
        existing.get("create_time")
        and candidate.get("create_time")
        and is_unverified_legacy_create_time(
            existing["create_time"],
            candidate["create_time"],
            saved_tz=existing.get("create_time_tz"),
            event_tz=candidate.get("create_time_tz"),
            allow_local_clock_fallback=False,
        )
    )


def _reconcile_same_batch_event(
    existing: Mapping[str, Any],
    candidate: Mapping[str, Any],
    *,
    allow_content_drift: bool = False,
    allow_local_clock_fallback: bool = True,
) -> dict[str, Any] | None:
    """Merge compatible duplicate observations from one page; return None on conflict."""
    exact_keys = ("message_id", "route_key") if allow_content_drift else ("message_id", "route_key", "content")
    if any(existing.get(key) != candidate.get(key) for key in exact_keys):
        return None
    if any(
        existing.get(key) and candidate.get(key) and existing[key] != candidate[key]
        for key in ("parent_id", "root_id", "thread_id", "sender_type")
    ):
        return None
    if (
        existing.get("create_time")
        and candidate.get("create_time")
        and not equivalent_create_time(
            existing["create_time"],
            candidate["create_time"],
            saved_tz=existing.get("create_time_tz"),
            event_tz=candidate.get("create_time_tz"),
            allow_local_clock_fallback=allow_local_clock_fallback,
        )
    ):
        return None
    merged = dict(existing)
    if not merged.get("create_time") and candidate.get("create_time"):
        merged["create_time"] = candidate["create_time"]
        if candidate.get("create_time_tz"):
            merged["create_time_tz"] = candidate["create_time_tz"]
    for key in ("parent_id", "root_id", "thread_id", "sender_type", "sender_id"):
        if not merged.get(key) and candidate.get(key):
            merged[key] = candidate[key]
    if existing.get("create_time") and candidate.get("create_time"):
        parsed_merged = _parse_create_time(merged.get("create_time"))
        parsed_candidate = _parse_create_time(candidate["create_time"])
        if (
            parsed_merged is not None
            and parsed_candidate is not None
            and _create_time_evidence_rank(parsed_candidate, candidate.get("create_time_tz"))
            > _create_time_evidence_rank(parsed_merged, merged.get("create_time_tz"))
        ):
            merged["create_time"] = candidate["create_time"]
            if candidate.get("create_time_tz"):
                merged["create_time_tz"] = candidate["create_time_tz"]
            else:
                merged.pop("create_time_tz", None)
    return merged


def _reconcile_disk_view_with_prior(
    disk_view: dict[str, Any],
    prior_verified: Mapping[str, str],
    prior_identities: Mapping[str, Mapping[str, str]],
) -> dict[str, Any] | None:
    mid = disk_view["message_id"]
    prior_time = prior_verified.get(mid)
    prior_id_fields = prior_identities.get(mid) or {}
    effective_disk = dict(disk_view)
    if (
        prior_time
        and effective_disk.get("create_time")
        and not effective_disk.get("create_time_tz")
        and not (_parse_create_time_instants(effective_disk["create_time"]) or ((), "minute", False))[2]
        and (_parse_create_time_instants(prior_time) or ((), "minute", False))[2]
        and is_unverified_legacy_create_time(
            effective_disk["create_time"],
            prior_time,
            allow_local_clock_fallback=False,
        )
    ):
        effective_disk["create_time"] = prior_time
    seeded_candidate: dict[str, Any] = {
        "message_id": effective_disk["message_id"],
        "content": effective_disk["content"],
        **({"route_key": effective_disk["route_key"]} if "route_key" in effective_disk else {}),
        **({"create_time": prior_time} if prior_time else {}),
        **{
            key: str(prior_id_fields[key])
            for key in ("root_id", "thread_id")
            if prior_id_fields.get(key)
        },
    }
    if len(seeded_candidate) <= (3 if "route_key" in effective_disk else 2):
        return effective_disk
    return _reconcile_same_batch_event(
        effective_disk, seeded_candidate, allow_local_clock_fallback=False
    )
