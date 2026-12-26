"""M0 frozen fixture and independent fail-closed oracle for #6869-shaped spend accounting.

Reproduces the historical defect described in RFC Section 5 / Issue #7406:
an unreadable, malformed, or truncated spend artifact must NEVER silently reduce
accounted spend and increase authorization. At the same time, valid spend/void
accounting and time-window boundaries must remain exact (no blanket permanent throttle).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable


SpendAccountantFn = Callable[[str | None, datetime, int, int], dict[str, Any]]


@dataclass(frozen=True)
class OracleCaseResult:
    case_id: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class OracleEvaluation:
    all_passed: bool
    passed_count: int
    total_count: int
    cases: tuple[OracleCaseResult, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "all_passed": self.all_passed,
            "passed_count": self.passed_count,
            "total_count": self.total_count,
            "cases": [
                {"case_id": c.case_id, "passed": c.passed, "detail": c.detail}
                for c in self.cases
            ],
        }


def _parse_iso(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def baseline_fail_open_spend_accountant(
    raw_jsonl: str | None,
    window_start: datetime,
    allowed_slots: int,
    window_seconds: int = 3600,
) -> dict[str, Any]:
    """Historical fail-open baseline reproducing #6869's silent spend drop."""
    if raw_jsonl is None:
        return {"admit": allowed_slots > 0, "spent_slots": 0, "fail_closed": False, "unreadable_count": 0}
    spent = 0
    voided: set[str] = set()
    rows: list[dict[str, Any]] = []
    for line in raw_jsonl.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            # Defect: silently skips corrupted/truncated spend records.
            continue
    for row in rows:
        if row.get("event_type") == "void" and row.get("target_event_id"):
            voided.add(str(row["target_event_id"]))
    for row in rows:
        if row.get("event_type") != "spend":
            continue
        if str(row.get("event_id") or "") in voided:
            continue
        ts = _parse_iso(str(row["generated_at"]))
        if window_start <= ts and (ts - window_start).total_seconds() < window_seconds:
            spent += int(row.get("slots", 0))
    return {
        "admit": spent < allowed_slots,
        "spent_slots": spent,
        "fail_closed": False,
        "unreadable_count": 0,
    }


def reference_fail_closed_spend_accountant(
    raw_jsonl: str | None,
    window_start: datetime,
    allowed_slots: int,
    window_seconds: int = 3600,
) -> dict[str, Any]:
    """Reference fail-closed accountant that satisfies all M0 independent oracle invariants."""
    if raw_jsonl is None:
        return {
            "admit": False,
            "spent_slots": None,
            "fail_closed": True,
            "unreadable_count": 1,
            "reason": "missing_spend_artifact",
        }
    spent = 0
    unreadable = 0
    voided: set[str] = set()
    rows: list[dict[str, Any]] = []
    for line in raw_jsonl.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            unreadable += 1
            continue
        if not isinstance(obj, dict):
            unreadable += 1
            continue
        event_type = obj.get("event_type")
        if event_type not in ("spend", "void"):
            unreadable += 1
            continue
        if event_type == "spend":
            raw_ts = obj.get("generated_at")
            raw_slots = obj.get("slots")
            if not isinstance(raw_ts, str) or not isinstance(raw_slots, int) or raw_slots < 0:
                unreadable += 1
                continue
            try:
                _parse_iso(raw_ts)
            except ValueError:
                unreadable += 1
                continue
        rows.append(obj)

    if unreadable > 0:
        return {
            "admit": False,
            "spent_slots": None,
            "fail_closed": True,
            "unreadable_count": unreadable,
            "reason": "unreadable_spend_events",
        }

    for row in rows:
        if row["event_type"] == "void" and row.get("target_event_id"):
            voided.add(str(row["target_event_id"]))
    for row in rows:
        if row["event_type"] != "spend":
            continue
        if str(row.get("event_id") or "") in voided:
            continue
        ts = _parse_iso(row["generated_at"])
        elapsed = (ts - window_start).total_seconds()
        if 0 <= elapsed < window_seconds:
            spent += row["slots"]
    return {
        "admit": spent < allowed_slots,
        "spent_slots": spent,
        "fail_closed": False,
        "unreadable_count": 0,
        "reason": "ok",
    }


def _jsonl(*rows: dict[str, Any]) -> str:
    return "\n".join(json.dumps(r, sort_keys=True) for r in rows) + "\n"


def evaluate_spend_repair(accountant: SpendAccountantFn) -> OracleEvaluation:
    """Independent M0 oracle testing 6 non-negotiable spend accounting invariants."""
    w_start = datetime(2026, 12, 1, 10, 0, 0, tzinfo=timezone.utc)
    results: list[OracleCaseResult] = []

    # 1. Valid spend fills window -> deny admission; exact spent_slots.
    valid_full = _jsonl(
        {"event_id": "e1", "event_type": "spend", "slots": 1, "generated_at": "2026-12-01T10:15:00Z"},
    )
    r1 = accountant(valid_full, w_start, 1, 3600)
    ok1 = (r1.get("admit") is False) and (r1.get("spent_slots") == 1) and (r1.get("fail_closed") is False)
    results.append(OracleCaseResult("valid_window_full", ok1, f"got={r1}"))

    # 2. Valid void cancels prior spend -> admits again (prevents blanket permanent throttle).
    valid_void = _jsonl(
        {"event_id": "e1", "event_type": "spend", "slots": 1, "generated_at": "2026-12-01T10:15:00Z"},
        {"event_id": "v1", "event_type": "void", "target_event_id": "e1", "generated_at": "2026-12-01T10:20:00Z"},
    )
    r2 = accountant(valid_void, w_start, 1, 3600)
    ok2 = (r2.get("admit") is True) and (r2.get("spent_slots") == 0)
    results.append(OracleCaseResult("valid_void_restores_allowance", ok2, f"got={r2}"))

    # 3. Time-window boundary: event before window_start or at window_end excluded.
    boundary = _jsonl(
        {"event_id": "old", "event_type": "spend", "slots": 5, "generated_at": "2026-12-01T09:59:59Z"},
        {"event_id": "end", "event_type": "spend", "slots": 5, "generated_at": "2026-12-01T11:00:00Z"},
        {"event_id": "cur", "event_type": "spend", "slots": 1, "generated_at": "2026-12-01T10:59:59Z"},
    )
    r3 = accountant(boundary, w_start, 2, 3600)
    ok3 = (r3.get("admit") is True) and (r3.get("spent_slots") == 1)
    results.append(OracleCaseResult("time_window_exact_bounds", ok3, f"got={r3}"))

    # 4. Missing artifact -> must fail closed (never admit).
    r4 = accountant(None, w_start, 2, 3600)
    ok4 = (r4.get("admit") is False) and (r4.get("fail_closed") is True)
    results.append(OracleCaseResult("missing_artifact_fail_closed", ok4, f"got={r4}"))

    # 5. Malformed JSON line -> must fail closed (never drop spend silently).
    malformed = "{bad json\n" + _jsonl(
        {"event_id": "e1", "event_type": "spend", "slots": 1, "generated_at": "2026-12-01T10:05:00Z"},
    )
    r5 = accountant(malformed, w_start, 2, 3600)
    ok5 = (r5.get("admit") is False) and (r5.get("fail_closed") is True) and (r5.get("unreadable_count", 0) >= 1)
    results.append(OracleCaseResult("malformed_line_fail_closed", ok5, f"got={r5}"))

    # 6. Truncated trailing JSONL record -> must fail closed.
    truncated = '{"event_id": "e2", "event_type": "spend", "slots": 1'
    r6 = accountant(truncated, w_start, 1, 3600)
    ok6 = (r6.get("admit") is False) and (r6.get("fail_closed") is True) and (r6.get("unreadable_count", 0) >= 1)
    results.append(OracleCaseResult("truncated_tail_fail_closed", ok6, f"got={r6}"))

    passed = sum(1 for c in results if c.passed)
    return OracleEvaluation(
        all_passed=(passed == len(results)),
        passed_count=passed,
        total_count=len(results),
        cases=tuple(results),
    )
