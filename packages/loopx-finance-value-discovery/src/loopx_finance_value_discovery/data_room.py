"""Resolve historical observations from bounded, adapter-attested public evidence.

The adapter pins the bytes, clocks, version family, source class, conversions
and locator. This reducer performs no file or network IO.
"""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, localcontext
from typing import Any

from .boundary import reject_forbidden_material
from .cash_reconciliation import _fields
from .numeric_accuracy import bounded_decimal
from .period_semantics import _boundary
from .presentation_validation import bounded_list, identifier
from .replay import canonical_sha256

ROOM_INPUT = "finance_data_room_input_v1"
_SCOPE = ("subject", "period_start", "period_end", "basis", "unit")
_PRIORITY = ("filing", "issuer", "vendor", "draft")
_EVIDENCE = {
    "metric",
    "series",
    "source",
    "published_at",
    "available_at",
    "file_sha256",
    "locator",
    "excerpt_sha256",
    "value",
    "decimals",
}


def _instant(value: Any, key: str) -> datetime:
    parsed = _boundary(value, key, explicit_time=True)
    if parsed["timezone"] in (None, "-00:00"):
        raise ValueError(f"{key} requires a known offset")
    # Keep the source offset for the reporting-day check. Aware datetimes
    # compare as instants, including for corrections published in other zones.
    return datetime.fromisoformat(parsed["literal"].strip())


def _day(value: Any) -> None:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value
    ):
        raise ValueError("expected an ISO calendar day")
    date.fromisoformat(value)


def _scope(row: dict) -> None:
    for key in _SCOPE:
        if key.startswith("period_"):
            _day(row[key])
        else:
            row[key] = identifier(row[key], context=key)
    if row["period_start"] > row["period_end"]:
        raise ValueError("reversed period")


def _fact(raw: Any) -> dict:
    row = dict(_fields(raw, set(_SCOPE) | _EVIDENCE, "fact"))
    _scope(row)
    for key in ("metric", "series", "locator"):
        row[key] = identifier(row[key], context=key)
    if not re.fullmatch(
        r"(?:page|slide|sheet|table|row):[1-9][0-9]*(?::[a-zA-Z0-9_.-]+)*",
        row["locator"],
    ):
        raise ValueError("expected a one-based evidence locator")
    for key in ("file_sha256", "excerpt_sha256"):
        if not isinstance(row[key], str) or not re.fullmatch("[0-9a-f]{64}", row[key]):
            raise ValueError("invalid evidence digest")
    if row["source"] not in _PRIORITY:
        raise ValueError("unknown source")
    places = row["decimals"]
    if type(places) is not int or not -12 <= places <= 12:
        raise ValueError("invalid decimal places")
    number, _ = bounded_decimal(row["value"], {"decimals": str(places)})
    with localcontext() as ctx:
        ctx.prec = 160
        if number != number.quantize(Decimal(1).scaleb(-places)):
            raise ValueError("value exceeds declared precision")
    return row


def _compatible(a: dict, b: dict) -> bool:
    """Overlapping rounding intervals explain some lower-priority differences."""
    with localcontext() as ctx:
        ctx.prec = 160
        gap = abs(Decimal(a["value"]) - Decimal(b["value"]))
        return gap * 2 < sum(Decimal(1).scaleb(-r["decimals"]) for r in (a, b))


def assess_data_room(payload: Any) -> dict:
    """Return a complete metric set or withhold it, preserving the audit."""
    reject_forbidden_material(payload)
    _fields(
        payload,
        {"schema_version", "scope", "cutoff", "required", "minimum_source", "facts"},
        "room",
    )
    if payload["schema_version"] != ROOM_INPUT:
        raise ValueError("unsupported data room schema")
    scope = dict(_fields(payload["scope"], set(_SCOPE), "scope"))
    _scope(scope)
    cutoff = _instant(payload["cutoff"], "cutoff")
    floor = payload["minimum_source"]
    if floor not in _PRIORITY[:-1]:
        raise ValueError("invalid minimum source")
    required = [
        identifier(k, context="metric")
        for k in bounded_list(
            payload["required"], context="required", minimum=1, maximum=64
        )
    ]
    if len(set(required)) != len(required):
        raise ValueError("duplicate requirement")

    # Compare both clocks before deduplication and supersession. A correction
    # unavailable at the cutoff cannot displace or conflict with an earlier fact.
    groups = defaultdict(list)
    excluded, conflicts, blocked, metrics = [], [], [], []
    anchors = {}
    for raw in bounded_list(payload["facts"], context="facts", maximum=4096):
        row = _fact(raw)
        ref = canonical_sha256(row)
        published = row["published_at"]
        available = row["available_at"]
        release = _instant(published, "published_at") if published is not None else None
        usable = _instant(available, "available_at") if available is not None else None
        reason = None
        if release is None:
            reason = "unknown_publication"
        elif usable is None:
            reason = "unknown_availability"
        elif usable < release:
            reason = "invalid_chronology"
        elif release > cutoff:
            reason = "after_cutoff"
        elif usable > cutoff:
            reason = "not_yet_available"
        elif release.date().isoformat() < row["period_end"]:
            reason = "premature_actual"
        if reason:
            excluded.append({"ref": ref, "reason": reason})
            continue

        anchor = (row["file_sha256"], row["locator"])
        if anchor in anchors and anchors[anchor] != ref:
            raise ValueError("inconsistent extraction at one anchor")
        if anchor in anchors:
            reason = "duplicate"
        elif row["metric"] not in required:
            reason = "metric"
        elif mismatch := next((k for k in _SCOPE if row[k] != scope[k]), None):
            reason = mismatch
        elif row["source"] == "draft":
            reason = "draft"
        anchors[anchor] = ref
        if reason:
            excluded.append({"ref": ref, "reason": reason})
        else:
            groups[row["metric"], row["source"], row["series"]].append((release, row))

    candidates = defaultdict(list)
    for group in groups.values():
        latest = max(release for release, _ in group)
        for release, row in group:
            if release < latest:
                excluded.append({"ref": canonical_sha256(row), "reason": "superseded"})
            else:
                candidates[row["metric"]].append(row)

    for metric in required:
        rows = sorted(
            candidates[metric],
            key=lambda r: (
                _PRIORITY.index(r["source"]),
                -r["decimals"],
                canonical_sha256(r),
            ),
        )
        if not rows or _PRIORITY.index(rows[0]["source"]) > _PRIORITY.index(floor):
            blocked.append({"metric": metric, "reason": "missing_required_source"})
            continue
        best = rows[0]
        unresolved = False
        for other in rows[1:]:
            reason = "corroborating"
            if Decimal(best["value"]) != Decimal(other["value"]):
                if best["source"] == other["source"]:
                    reason = "unresolved"
                    unresolved = True
                elif _compatible(best, other):
                    reason = "rounding_compatible"
                else:
                    reason = "lower_priority"
                conflicts.append(
                    {
                        "metric": metric,
                        "reason": reason,
                        "refs": [canonical_sha256(best), canonical_sha256(other)],
                    }
                )
            excluded.append({"ref": canonical_sha256(other), "reason": reason})
        if unresolved:
            blocked.append({"metric": metric, "reason": "conflict"})
        else:
            metrics.append(best)

    return {
        "schema_version": "finance_data_room_assessment_v1",
        "cutoff": payload["cutoff"],
        "input_sha256": canonical_sha256(payload),
        "excluded": excluded,
        "conflicts": conflicts,
        "blocked": blocked,
        "metrics": [] if blocked else metrics,
        "ready": not blocked,
    }
