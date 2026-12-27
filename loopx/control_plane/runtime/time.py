from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from math import isfinite
import re
import time
from typing import Any


_MIN_TIMESTAMP = datetime.min.replace(tzinfo=timezone.utc)
_ISO_DATE = r"\d{4}-W\d{2}(?:-[1-7])?|\d{4}W\d{2}[1-7]?|\d{4}-\d{2}-\d{2}|\d{8}"
_ISO_DATE_WITH_SEPARATOR = re.compile(
    rf"^(?P<date>{_ISO_DATE})(?P<separator>[\s\S])(?P<clock>.*)$"
)
_ISO_CLOCK = re.compile(r"^(\d{2})(?:(:?)(\d{2})(?:\2(\d{2}))?)?([.,]\d+)?$")


def _stable_iso_timestamp_text(text: str) -> str | None:
    """Normalize reduced fractional clocks and reject version-specific 24:00.

    Python 3.11–3.13 accept fractions after an hour or minute, while 3.14
    accepts 24:00 as end-of-day. Keep the retained reader's wire grammar stable
    across supported Python versions: preserve the former inputs and reject the
    latter because the TypeScript Todo codec does not carry an end-of-day date
    rollover.
    """
    match = _ISO_DATE_WITH_SEPARATOR.fullmatch(text)
    if match is None:
        return text
    if match.group("separator") in ("Z", "z"):
        return None

    clock = match.group("clock")
    if not clock:
        return text
    zone_suffix = ""
    if clock.endswith(("Z", "z")):
        clock, zone_suffix = clock[:-1], "+00:00"
    else:
        zone_index = next((i for i, char in enumerate(clock) if i and char in "+-"), None)
        if zone_index is not None:
            clock, zone_suffix = clock[:zone_index], clock[zone_index:]
    if "Z" in clock or "z" in clock:
        # A zone designator stranded inside the clock means the input carried
        # more than one zone marker. Version-specific readers may still rescue
        # it, so reject during normalization before the lenient downstream.
        return None

    def normalize_component(component: str, *, local: bool) -> str | None:
        parsed = _ISO_CLOCK.fullmatch(component)
        if parsed is None:
            return component
        hour, separator, minute, second, fraction = parsed.groups()
        if local and hour == "24":
            return None
        if not local and hour == "00" and minute in (None, "00") and second in (None, "00"):
            # CPython 3.11–3.13 canonicalize a zero-hour offset to UTC even
            # when a fractional component follows it. Keep that wire meaning
            # on 3.14 too, matching the TypeScript codec's zero-offset rule.
            return "00:00:00"
        if fraction is None or second is not None:
            return component
        return f"{hour}:{minute or '00'}:00{fraction}"

    normalized_clock = normalize_component(clock, local=True)
    if normalized_clock is None:
        return None
    if zone_suffix.startswith(("+", "-")):
        normalized_offset = normalize_component(zone_suffix[1:], local=False)
        if normalized_offset is None:
            return text
        zone_suffix = zone_suffix[0] + normalized_offset

    return (
        match.group("date") + match.group("separator") + normalized_clock + zone_suffix
    )


def _try_parse_fast_iso_timestamp(text: str) -> datetime | None:
    # Fast path standard ASCII UTC (`Z`/`z`) and `±HH:MM` ISO-8601 forms without
    # regex overhead, keeping hour 24, fractional offsets, and extended/non-ASCII
    # forms on the full normalizer.
    length = len(text)
    if (
        length < 20
        or not text.isascii()
        or text[4] != "-"
        or text[7] != "-"
        or text[10] != "T"
        or text[13] != ":"
        or text[16] != ":"
        or text[11:13] == "24"
    ):
        return None
    last = text[-1]
    if last == "Z" or last == "z":
        if length == 20 or (text[19] == "." and text[20:-1].isdigit()):
            try:
                return datetime.fromisoformat(text[:-1]).replace(tzinfo=timezone.utc)
            except (ValueError, OverflowError):
                return None
        return None
    if length >= 25 and text[-3] == ":" and (text[-6] == "+" or text[-6] == "-"):
        if text[-5:-3].isdigit() and text[-2:].isdigit():
            body_end = length - 6
            if body_end == 19 or (
                body_end > 20 and text[19] == "." and text[20:body_end].isdigit()
            ):
                try:
                    return datetime.fromisoformat(text).astimezone(timezone.utc)
                except (ValueError, OverflowError):
                    return None
    return None


@lru_cache(maxsize=32768)
def _parse_timestamp_text(text: str) -> datetime | None:
    fast = _try_parse_fast_iso_timestamp(text)
    if fast is not None:
        return fast
    stable_text = _stable_iso_timestamp_text(text)
    if stable_text is None:
        return None
    try:
        parsed = datetime.fromisoformat(stable_text)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    return _parse_timestamp_text(text)


def timestamp_deadline_us(value: object, duration_seconds: int) -> int | None:
    """Keep retained timestamps exact through the eligibility check and wake projection."""
    started = parse_timestamp(value) if isinstance(value, str) else None
    if started is None:
        return None
    started_us = (started - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)
    return started_us + duration_seconds * 1_000_000


def timestamp_age_at_least(value: object, duration_seconds: int, *, now: float | None) -> bool:
    """Compare a retained timestamp with the wall clock without rounding it up."""
    due = timestamp_deadline_us(value, duration_seconds)
    if due is None:
        return False
    if now is None:
        observed_us = time.time_ns() // 1_000
    elif isfinite(now):
        numerator, denominator = now.as_integer_ratio()
        observed_us = numerator * 1_000_000 // denominator
    else:
        return False
    return observed_us >= due


def chronology_key(value: Any) -> tuple[int, datetime, str]:
    """Order timestamps by UTC instant with deterministic legacy fallbacks."""

    raw = str(value or "")
    try:
        parsed = parse_timestamp(value)
    except OverflowError:
        # UTC conversion can overflow at datetime's representable boundaries.
        parsed = None
    if parsed is None:
        return (0, _MIN_TIMESTAMP, raw)
    return (1, parsed, raw)


def now_utc() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def now_utc_iso() -> str:
    return utc_isoformat(now_utc())


def now_local_iso(*, timespec: str = "seconds") -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec=timespec)


def utc_isoformat(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_timestamp() -> str:
    return now_utc().strftime("%Y%m%dT%H%M%SZ")
