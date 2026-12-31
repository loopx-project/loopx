"""The quota ledger states the debited amount, not just that one row exists.

``DebitClaims`` proves that one effect owns one physical row. That row still
has to carry the right quantity. Every short history of stored slot values is
read by the real ledger and compared with the independent Lean law: stated
counts add, a negative count clamps to zero and an opaque value is reported as
unreadable instead of spending nothing.
"""

from __future__ import annotations

import itertools
import math
import os
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.quota import ledger_readback
from loopx.quota import goal_quota_with_spend_ledger

MODEL = Path(__file__).resolve().parents[2] / "regression" / "DebitClaims.lean"
GOAL_ID = "debit-amount-parity"
NOW = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)
MISSING = object()

# The stored value on the left, the Lean ``Raw`` it must mean on the right.
SPEC: list[tuple[Any, str]] = [
    (1, ".whole 1"),
    (2, ".whole 2"),
    ("3", ".whole 3"),
    (2.9, ".whole 2"),
    (0, ".whole 0"),
    (-3, ".whole (-3)"),
    (True, ".opaque"),
    (None, ".opaque"),
    ("many", ".opaque"),
    (math.inf, ".opaque"),
    (MISSING, ".opaque"),
]
ALPHABET = [SPEC[i] for i in (0, 1, 2, 4, 5, 6, 8, 10)]


def _goal() -> dict[str, Any]:
    return {
        "id": GOAL_ID,
        "quota": {
            "compute": 1.0,
            "window_hours": 24,
            "slot_minutes": 1,
            "allowed_slots": 1000,
        },
    }


def _row(index: int, slots: Any) -> dict[str, Any]:
    event: dict[str, Any] = {"event_type": "quota_slot_spent"}
    if slots is not MISSING:
        event["slots"] = slots
    return {
        "generated_at": (NOW - timedelta(minutes=10 + index)).isoformat(),
        "goal_id": GOAL_ID,
        "classification": "quota_slot_spent",
        "quota_event": event,
    }


def _observe(history: tuple[tuple[Any, str], ...]) -> str:
    ledger = goal_quota_with_spend_ledger(
        _goal(),
        [_row(i, value) for i, (value, _) in enumerate(history)],
        now=NOW,
    )
    rows = ", ".join(raw for _, raw in history)
    return (
        f"example : [{rows}].foldl observe {{}} = "
        f"⟨{ledger['spent_slots']}, {ledger.get('unreadable_event_count', 0)}⟩ := by decide"
    )


def _histories() -> list[tuple[tuple[Any, str], ...]]:
    return [h for n in range(4) for h in itertools.product(ALPHABET, repeat=n)]


def _lean(checks: list[str]) -> subprocess.CompletedProcess[str]:
    source = (
        MODEL.read_text(encoding="utf-8")
        + "\nopen DebitClaims.Amount\n"
        + "\n".join(checks)
        + "\n"
    )
    return subprocess.run(
        ["lean", "-DwarningAsError=true", "--stdin"],
        input=source,
        text=True,
        capture_output=True,
        timeout=120,
        check=False,
    )


needs_lean = pytest.mark.skipif(
    os.environ.get("LOOPX_TEST_NATIVE_LEAN") != "1" or shutil.which("lean") is None,
    reason="set LOOPX_TEST_NATIVE_LEAN=1 with lean on PATH",
)


def test_each_stored_count_reads_as_its_stated_amount() -> None:
    for value, _ in SPEC:
        spent = goal_quota_with_spend_ledger(_goal(), [_row(0, value)], now=NOW)
        if (
            value is True
            or value is None
            or value is MISSING
            or value == "many"
            or value == math.inf
        ):
            assert spent["spent_slots"] == 0
            assert spent["unreadable_event_count"] == 1
        else:
            assert spent["spent_slots"] == max(0, int(float(value)))
            assert spent.get("unreadable_event_count", 0) == 0


@needs_lean
def test_real_ledger_agrees_with_the_independent_amount_law() -> None:
    checks = [_observe(history) for history in _histories()]
    assert len(checks) == 1 + 8 + 64 + 512
    result = _lean(checks)
    assert result.returncode == 0, result.stdout + result.stderr


@needs_lean
@pytest.mark.parametrize(
    "mutation", ["unknown_as_zero", "negative_absolute", "last_row_only"]
)
def test_the_law_rejects_a_ledger_that_misstates_the_amount(
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    original = ledger_readback._slot_count
    if mutation == "unknown_as_zero":
        monkeypatch.setattr(ledger_readback, "_slot_count", lambda v: original(v) or 0)
    elif mutation == "negative_absolute":
        monkeypatch.setattr(
            ledger_readback,
            "_slot_count",
            lambda v: (
                abs(v)
                if isinstance(v, int) and not isinstance(v, bool)
                else original(v)
            ),
        )
    else:
        # Treat a one-row cardinality check as if it fixed the amount.
        monkeypatch.setattr(
            ledger_readback,
            "net_quota_slot_spend",
            lambda contributions: dict(
                list({k: s for k, _, s in contributions}.items())[-1:]
            ),
        )
        monkeypatch.setattr(
            "loopx.quota.net_quota_slot_spend", ledger_readback.net_quota_slot_spend
        )
    mutated = [_observe(history) for history in _histories()]
    result = _lean(mutated)
    assert result.returncode != 0
    assert "error" in result.stdout + result.stderr
