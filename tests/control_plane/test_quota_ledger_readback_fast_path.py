from __future__ import annotations

import json
from pathlib import Path
import time

from loopx.control_plane.quota import ledger_readback


def test_json_values_equal_matches_canonical_json_across_edge_types() -> None:
    cases = [
        ("abc", "abc", True),
        ("abc", "def", False),
        (1, 1, True),
        (1, True, False),
        (0, False, False),
        (1, 1.0, False),
        (None, None, True),
        (None, "", False),
        ({"b": [1, {"x": "y"}], "a": True}, {"a": True, "b": [1, {"x": "y"}]}, True),
        ({"a": 1}, {"a": True}, False),
        ([1, 2], [1, 2, 3], False),
    ]
    for left, right, expected in cases:
        assert ledger_readback._json_values_equal(left, right) is expected
        assert (ledger_readback._canonical_json(left) == ledger_readback._canonical_json(right)) is expected


def test_quota_artifact_cache_validates_stat_invalidates_on_change_and_isolates_mutations(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    artifact = runs_dir / "spend-1.json"
    payload = {
        "goal_id": "goal-a",
        "classification": ledger_readback.QUOTA_SLOT_SPENT_CLASSIFICATION,
        "generated_at": "2026-12-20T01:00:00+00:00",
        "agent_id": "agent-alpha",
        "quota_event": {
            "event_type": ledger_readback.QUOTA_SLOT_SPENT_CLASSIFICATION,
            "run_generated_at": "2026-12-20T01:00:00+00:00",
            "slots": 1,
            "agent_id": "agent-alpha",
            "metadata": {"labels": ["initial"]},
        },
    }
    artifact.write_text(json.dumps(payload), encoding="utf-8")
    # Fix the clock for the entire test so the just-written file is already
    # past the settle window and both mtime and ctime remain stat-valid.
    fixed_time_ns = time.time_ns() + 10_000_000_000
    monkeypatch.setattr(ledger_readback.time, "time_ns", lambda: fixed_time_ns)
    reads = 0
    original_read_bytes = Path.read_bytes

    def counted_read_bytes(path: Path) -> bytes:
        nonlocal reads
        if path == artifact:
            reads += 1
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", counted_read_bytes)
    ledger_readback._QUOTA_ARTIFACT_CACHE.clear()

    index_row = {
        "goal_id": "goal-a",
        "classification": ledger_readback.QUOTA_SLOT_SPENT_CLASSIFICATION,
        "generated_at": "2026-12-20T01:00:00+00:00",
        "agent_id": "agent-alpha",
        "json_path": str(artifact),
    }

    event1, err1 = ledger_readback.resolve_quota_event_from_run(
        index_row, runs_dir=runs_dir, goal_id="goal-a"
    )
    assert err1 is None and event1 is not None
    assert event1["slots"] == 1
    assert reads == 1
    # Mutating the returned nested value must not poison the cached entry.
    event1["slots"] = 99
    event1["metadata"]["labels"].append("mutated")

    event2, err2 = ledger_readback.resolve_quota_event_from_run(
        index_row, runs_dir=runs_dir, goal_id="goal-a"
    )
    assert err2 is None and event2 is not None
    assert event2["slots"] == 1
    assert event2["metadata"] == {"labels": ["initial"]}
    assert reads == 1

    observation, observation_err = ledger_readback.quota_slot_observation(
        index_row, runs_dir=runs_dir, goal_id="goal-a"
    )
    assert observation_err is None
    assert observation == ("spent", "2026-12-20T01:00:00+00:00", 1)
    assert reads == 1

    # Identity conflict is still enforced on warm cache hits.
    conflicting_row = {**index_row, "agent_id": "agent-other"}
    event3, err3 = ledger_readback.resolve_quota_event_from_run(
        conflicting_row, runs_dir=runs_dir, goal_id="goal-a"
    )
    assert event3 is None
    assert err3 == ledger_readback.QUOTA_EVENT_UNREADABLE_EVENT_INVALID
    assert reads == 1

    # Replacing the file with a different size invalidates the settled cache.
    updated = {
        **payload,
        "quota_event": {
            **payload["quota_event"],
            "slots": 300,
            "metadata": {"labels": ["updated", "v2"]},
        },
    }
    artifact.write_text(json.dumps(updated), encoding="utf-8")
    obs, obs_err = ledger_readback.quota_slot_observation(
        index_row, runs_dir=runs_dir, goal_id="goal-a"
    )
    assert obs_err is None
    assert obs == ("spent", "2026-12-20T01:00:00+00:00", 300)
    assert reads == 2
