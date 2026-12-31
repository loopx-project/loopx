"""Cutoff, lineage, conflict and evidence invariants for the finance provider."""

import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from loopx_finance_value_discovery.cli import main
from loopx_finance_value_discovery.data_room import ROOM_INPUT, assess_data_room

SCOPE = {
    "subject": "Example",
    "period_start": "2024-01-01",
    "period_end": "2024-12-31",
    "unit": "USD",
    "basis": "consolidated",
}


def fact(index, **changes):
    row = dict(
        **SCOPE,
        metric="sales",
        series="issuer-report",
        source="filing",
        published_at="2025-03-01T06:30:00Z",
        available_at="2025-03-01T06:45:00Z",
        file_sha256=f"{index:064x}",
        locator="page:3:line:4",
        excerpt_sha256="b" * 64,
        value="42.25",
        decimals=2,
    )
    return {**row, **changes}


def room(*rows):
    return {
        "schema_version": ROOM_INPUT,
        "scope": SCOPE,
        "cutoff": "2025-03-01T15:00:00+08:00",
        "required": ["sales"],
        "minimum_source": "filing",
        "facts": list(rows),
    }


def test_provider_stdin_resolves_before_retrieval(monkeypatch, capsys):
    valid = fact(1)
    data = room(
        fact(
            2,
            published_at="2025-03-01T07:01:00Z",
            available_at="2025-03-01T07:02:00Z",
            value="99",
        ),
        fact(3, published_at="2025-03-01T01:00:00Z", value="101"),
        valid,
        valid,
        fact(4, source="vendor", value="42", decimals=0),
        fact(5, source="issuer", value="40"),
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(data)))
    assert main([]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ready"] and out["metrics"] == [valid]
    assert {r["reason"] for r in out["excluded"]} == {
        "after_cutoff",
        "duplicate",
        "superseded",
        "rounding_compatible",
        "lower_priority",
    }
    assert [r["reason"] for r in out["conflicts"]] == [
        "lower_priority",
        "rounding_compatible",
    ]
    assert assess_data_room(room(*reversed(data["facts"])))["metrics"] == [valid]


@pytest.mark.parametrize(
    "changes",
    [
        {"subject": "Other"},
        {"period_start": "2024-04-01"},
        {"period_end": "2024-09-30"},
        {"unit": "EUR"},
        {"basis": "adjusted"},
        {"source": "draft"},
        {"source": "vendor"},
        {"published_at": None},
        {"available_at": None},
        {"published_at": "2024-10-10T00:00:00Z"},
        {"available_at": "2025-03-01T06:29:59Z"},
    ],
)
def test_wrong_evidence_never_fills_a_required_field(changes):
    result = assess_data_room(room(fact(1, **changes)))
    assert not result["ready"] and not result["metrics"]


def test_equal_rank_disagreement_blocks_the_whole_package():
    for other in (
        fact(2, value="43"),
        fact(3, series="different", published_at="2025-01-30T00:00:00Z", value="43"),
    ):
        data = room(fact(1), other, fact(4, metric="profit"))
        data["required"].append("profit")
        result = assess_data_room(data)
        assert result["metrics"] == [] and result["blocked"] == [
            {"metric": "sales", "reason": "conflict"}
        ]
        assert result["conflicts"][0]["reason"] == "unresolved"


@pytest.mark.parametrize(
    "changes",
    [
        {"locator": ""},
        {"locator": "unknown"},
        {"locator": "page:0"},
        {"excerpt_sha256": "123"},
        {"file_sha256": ""},
        {"value": "NaN"},
        {"value": "0.001"},
        {"decimals": True},
        {"source": "unknown"},
        {"published_at": "2025-02-29T00:00:00Z"},
        {"published_at": "2025-03-01"},
        {"available_at": "2025-03-01T07:00:00"},
        {"available_at": "2025-03-01T07:00:00-00:00"},
        {"raw": "private"},
    ],
)
def test_invalid_metadata_fails_closed(changes):
    with pytest.raises(ValueError):
        assess_data_room(room(fact(1, **changes)))


def test_cannot_relabel_the_same_anchor():
    with pytest.raises(ValueError, match="inconsistent extraction"):
        assess_data_room(room(fact(1), fact(1, source="vendor")))


def test_rounding_intervals_that_only_touch_still_report_disagreement():
    result = assess_data_room(room(fact(1), fact(2, source="vendor", value="42.24")))
    assert result["ready"]
    assert result["conflicts"][0]["reason"] == "lower_priority"


def test_a_later_filing_must_not_retire_an_independent_series():
    data = room(
        fact(1),
        fact(
            2,
            series="separate",
            published_at="2025-02-28T00:00:00Z",
            value="42.250",
            decimals=3,
        ),
    )
    out = assess_data_room(data)
    assert out["ready"] and out["metrics"] == [data["facts"][1]]
    assert [d["reason"] for d in out["excluded"]] == ["corroborating"]


def test_day_before_release_withholds_every_metric_even_with_a_vendor_copy():
    data = room(
        fact(1),
        fact(
            2,
            source="vendor",
            published_at="2025-02-27T00:00:00Z",
            available_at="2025-02-28T00:00:00Z",
        ),
    )
    data["cutoff"] = "2025-02-28T00:00:00Z"
    assert not assess_data_room(data)["ready"]
    data["minimum_source"] = "vendor"
    assert assess_data_room(data)["metrics"] == [data["facts"][1]]


def test_late_correction_cannot_rewrite_an_earlier_decision():
    original = fact(1)
    correction = fact(
        2,
        published_at="2025-03-01T01:49:00-05:00",
        available_at="2025-03-01T07:00:00.000001Z",
        value="43",
    )
    data = room(correction, original)
    before = assess_data_room(data)
    assert before["metrics"] == [original]
    assert before["excluded"][0]["reason"] == "not_yet_available"
    data["cutoff"] = correction["available_at"]
    assert assess_data_room(data)["metrics"] == [correction]


def test_latest_release_wins_even_when_the_earlier_copy_arrives_last():
    older = fact(
        1,
        published_at="2025-03-01T14:00:00+08:00",
        available_at="2025-03-01T07:00:00Z",
        value="7",
    )
    assert assess_data_room(room(older, fact(2)))["metrics"] == [fact(2)]


def test_simultaneous_releases_conflict_across_midnight():
    other = fact(2, published_at="2025-02-28T23:30:00-07:00", value="41")
    assert assess_data_room(room(fact(1), other))["blocked"][0]["reason"] == "conflict"


def test_future_anchor_cannot_invalidate_past_evidence():
    later = fact(1, available_at="2025-03-10T00:00:00Z", value="44")
    assert assess_data_room(room(later, fact(1)))["metrics"] == [fact(1)]


@pytest.mark.parametrize("cutoff", [None, "2025-03-01", "2025-03-01T07:00:00"])
def test_requires_precise_decision_time(cutoff):
    with pytest.raises(ValueError):
        assess_data_room({**room(fact(1)), "cutoff": cutoff})


def test_missing_availability_blocks_otherwise_complete_metrics():
    data = room(fact(1), fact(2, metric="profit", available_at=None))
    data["required"].append("profit")
    out = assess_data_room(data)
    assert out["cutoff"] == data["cutoff"]
    assert not out["ready"] and not out["metrics"]
    assert out["excluded"][0]["reason"] == "unknown_availability"
    assert out["blocked"] == [{"metric": "profit", "reason": "missing_required_source"}]
