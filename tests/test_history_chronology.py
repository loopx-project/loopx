from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

import pytest

import loopx.history as history_module
from loopx.control_plane.runtime.run_index_source import RunIndexSnapshot
from loopx.history import collect_history


def _write_history_fixture(
    tmp_path: Path,
    runs_by_goal: dict[str, list[dict[str, Any]]],
) -> tuple[Path, Path]:
    registry_path = tmp_path / "registry.json"
    registry_path.write_text("{}\n", encoding="utf-8")
    runtime_root = tmp_path / "runtime"

    for goal_id, runs in runs_by_goal.items():
        runs_dir = runtime_root / "goals" / goal_id / "runs"
        runs_dir.mkdir(parents=True)
        rows = []
        for position, run in enumerate(runs):
            row = dict(run)
            row.setdefault("json_path", f"artifacts/{goal_id}-{position}.json")
            row.setdefault("markdown_path", f"artifacts/{goal_id}-{position}.md")
            rows.append(json.dumps(row))
        (runs_dir / "index.jsonl").write_text("\n".join(rows) + "\n", encoding="utf-8")

    return registry_path, runtime_root


def _collect_goal_history(
    registry_path: Path, runtime_root: Path, *, goal_id: str | None, limit: int,
) -> dict[str, object]:
    return collect_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=goal_id,
        limit=limit,
    )


def test_collect_history_orders_goal_runs_by_utc_instant(tmp_path: Path) -> None:
    registry_path, runtime_root = _write_history_fixture(
        tmp_path,
        {
            "goal-a": [
                {
                    "classification": "offset-earlier",
                    "generated_at": "2026-08-19T00:30:00+08:00",
                    "agent_id": "agent-a",
                    "agent_vision": {"agent_id": "agent-a", "revision": "earlier"},
                },
                {
                    "classification": "utc-later",
                    "generated_at": "2026-08-18T17:00:00Z",
                    "agent_id": "agent-a",
                    "agent_vision": {"agent_id": "agent-a", "revision": "later"},
                },
            ]
        },
    )

    history = _collect_goal_history(registry_path, runtime_root, goal_id="goal-a", limit=10)

    assert isinstance(history["goals"], list)
    goal = history["goals"][0]
    assert [run["classification"] for run in goal["latest_runs"]] == [
        "utc-later",
        "offset-earlier",
    ]
    assert goal["latest_status_run"]["classification"] == "utc-later"
    semantic_agent = goal["semantic_history"]["agents"][0]
    assert semantic_agent["latest_agent_vision_run"]["classification"] == "utc-later"


def test_collect_history_orders_runs_across_goals_by_utc_instant(
    tmp_path: Path,
) -> None:
    registry_path, runtime_root = _write_history_fixture(
        tmp_path,
        {
            "goal-a": [
                {
                    "classification": "offset-earlier",
                    "generated_at": "2026-08-19T00:30:00+08:00",
                }
            ],
            "goal-b": [
                {
                    "classification": "utc-later",
                    "generated_at": "2026-08-18T17:00:00Z",
                }
            ],
        },
    )

    history = _collect_goal_history(registry_path, runtime_root, goal_id=None, limit=1)

    assert isinstance(history["runs"], list)
    assert [run["classification"] for run in history["runs"]] == ["utc-later"]


@pytest.mark.parametrize("since", [None, "2026-09-16T00:00:00Z"])
def test_history_releases_unselected_rows_before_opening_next_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, since: str | None,
) -> None:
    import gc
    import weakref

    class TrackedRow(dict[str, Any]):
        pass

    tied = {"generated_at": "2026-09-17T00:00:00Z", "markdown_path": "shared.md"}
    rows = [
        {**tied, "json_path": "a.json", "classification": "first"},
        {"generated_at": "2026-09-16T00:00:00Z", "classification": "older"},
        {**tied, "json_path": "b.json", "classification": "second"},
        {**tied, "json_path": "a.json", "classification": "updated"},
    ]
    registry, root = _write_history_fixture(tmp_path, {g: rows for g in ("goal-a", "goal-b", "goal-c")})

    load = history_module.load_index_snapshot
    discarded: list[weakref.ReferenceType[TrackedRow]] = []

    def observe(path: Path, **kwargs: Any) -> RunIndexSnapshot:
        gc.collect()
        assert all(ref() is None for ref in discarded)
        snapshot = load(path, **kwargs)
        older = TrackedRow(snapshot.records[1])
        snapshot.records[1] = older
        discarded.append(weakref.ref(older))
        return snapshot

    monkeypatch.setattr(history_module, "load_index_snapshot", observe)
    history = collect_history(
        registry_path=registry, runtime_root=root, goal_id=None, limit=2, since=since,
    )
    assert len(discarded) == 3
    assert history["run_count"] == 9
    assert isinstance(history["goals"], list)
    for entry in history["goals"]:
        assert entry["raw_index_records"] == 4
        assert [run["classification"] for run in entry["latest_runs"]] == ["second", "updated"]
    assert history["runs"] == history["goals"][0]["latest_runs"]


def test_collect_history_does_not_resort_unbounded_global_history(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = [
        {
            "classification": f"run-{index}",
            "generated_at": f"2026-08-18T17:00:{index:02d}Z",
        }
        for index in range(50)
    ]
    registry_path, runtime_root = _write_history_fixture(
        tmp_path,
        {"goal-a": runs, "goal-b": runs},
    )
    chronology_key = history_module._chronology_key
    chronology_calls = 0

    def count_chronology(value: Any) -> tuple[int, datetime, str]:
        nonlocal chronology_calls
        chronology_calls += 1
        return chronology_key(value)

    monkeypatch.setattr(history_module, "_chronology_key", count_chronology)
    history = _collect_goal_history(registry_path, runtime_root, goal_id=None, limit=1)

    assert history["run_count"] == 100
    assert isinstance(history["runs"], list)
    assert len(history["runs"]) == 1
    assert chronology_calls < 150


def test_collect_history_filters_stopped_goals_before_reading_run_indexes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path, runtime_root = _write_history_fixture(
        tmp_path,
        {
            "goal-active": [{"classification": "active", "generated_at": "2026-08-18T17:00:00Z"}],
            "goal-legacy-runtime": [{"classification": "legacy", "generated_at": "2026-08-18T19:00:00Z"}],
            "goal-stopped": [{"classification": "stopped", "generated_at": "2026-08-18T18:00:00Z"}],
        },
    )
    registry_path.write_text(
        json.dumps(
            {
                "goals": [
                    {"id": "goal-active"},
                    {
                        "id": "goal-stopped",
                        "activation": {
                            "schema_version": "loopx_goal_activation_v1",
                            "state": "stopped",
                        },
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded_indexes: list[str] = []
    original_load_index_snapshot = history_module.load_index_snapshot

    def record_load_index_snapshot(path: Path, **kwargs: Any) -> RunIndexSnapshot:
        loaded_indexes.append(path.parts[-3])
        return original_load_index_snapshot(path, **kwargs)

    monkeypatch.setattr(
        history_module,
        "load_index_snapshot",
        record_load_index_snapshot,
    )

    history = collect_history(
        registry_path=registry_path,
        runtime_root=runtime_root,
        goal_id=None,
        limit=10,
        activation_state_filter="active",
    )

    assert isinstance(history["goals"], list)
    assert [goal["id"] for goal in history["goals"]] == ["goal-active"]
    assert loaded_indexes == ["goal-active"]

    loaded_indexes.clear()
    full_history = _collect_goal_history(registry_path, runtime_root, goal_id=None, limit=10)
    assert isinstance(full_history["goals"], list)
    assert {goal["id"] for goal in full_history["goals"]} == {
        "goal-active",
        "goal-legacy-runtime",
        "goal-stopped",
    }
    assert "goal-legacy-runtime" in loaded_indexes


def test_collect_history_keeps_invalid_legacy_timestamps_below_valid_runs(
    tmp_path: Path,
) -> None:
    registry_path, runtime_root = _write_history_fixture(
        tmp_path,
        {
            "goal-a": [
                {
                    "classification": "malformed",
                    "generated_at": "not-a-time",
                },
                {
                    "classification": "overflow",
                    "generated_at": "0001-01-01T00:00:00+14:00",
                },
                {
                    "classification": "same-instant-z",
                    "generated_at": "2026-01-01T00:00:00Z",
                },
                {
                    "classification": "same-instant-offset",
                    "generated_at": "2026-01-01T08:00:00+08:00",
                },
                {
                    "classification": "missing",
                    "generated_at": None,
                },
            ]
        },
    )

    history = _collect_goal_history(registry_path, runtime_root, goal_id="goal-a", limit=10)

    assert isinstance(history["goals"], list)
    classifications = [
        run["classification"] for run in history["goals"][0]["latest_runs"]
    ]
    assert classifications == [
        "same-instant-offset",
        "same-instant-z",
        "malformed",
        "overflow",
        "missing",
    ]


def test_load_index_reuses_artifact_existence_checks_for_duplicate_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index_path = tmp_path / "index.jsonl"
    row = {
        "generated_at": "2026-01-01T00:00:00Z",
        "json_path": "artifacts/run.json",
        "markdown_path": "artifacts/run.md",
    }
    index_path.write_text(
        "".join(json.dumps(row) + "\n" for _ in range(100)),
        encoding="utf-8",
    )
    calls: list[tuple[Any, Path | None]] = []
    original = history_module._indexed_artifact_exists

    def count_exists(
        value: Any,
        *,
        artifact_root: Path | None,
        runs_dir: Path | None = None,
        goal_id: str | None = None,
        extension: str | None = None,
    ) -> bool:
        calls.append((value, artifact_root))
        return original(
            value,
            artifact_root=artifact_root,
            runs_dir=runs_dir,
            goal_id=goal_id,
            extension=extension,
        )

    monkeypatch.setattr(history_module, "_indexed_artifact_exists", count_exists)

    records, raw_count = history_module.load_index(
        index_path,
        artifact_root=tmp_path,
    )

    assert raw_count == 100
    assert len(records) == 1
    assert calls == [
        ("artifacts/run.json", tmp_path),
        ("artifacts/run.md", tmp_path),
    ]
    assert records[0]["json_exists"] is False
    assert records[0]["markdown_exists"] is False


def test_load_index_snapshot_rejects_comma_multi_object_and_preserves_u2028_and_time_parity(
    tmp_path: Path,
) -> None:
    from datetime import timezone
    from loopx.control_plane.runtime.time import chronology_key, parse_timestamp

    index_path = tmp_path / "index.jsonl"
    # A valid row with literal UTF-8 U+2028 inside JSON string, followed by a
    # single malformed line with comma-joined JSON objects (must count invalid=1).
    u2028_row = json.dumps(
        {
            "generated_at": "2026-11-27T23:23:55.123456Z",
            "json_path": "artifacts/u2028.json",
            "markdown_path": "artifacts/u2028.md",
            "note": "line\u2028break",
        },
        ensure_ascii=False,
    )
    index_path.write_text(
        f"{u2028_row}\n"
        + '{"generated_at":"2026-11-27T23:24:00Z"},{"generated_at":"2026-11-27T23:25:00Z"}\n',
        encoding="utf-8",
    )
    snap = history_module.load_index_snapshot(index_path, include_artifact_status=False)
    assert snap.raw_count == 2
    assert snap.invalid_count == 1
    assert len(snap.records) == 1
    assert snap.records[0]["note"] == "line\u2028break"

    assert parse_timestamp("2026-11-27T23:23:55Z") == datetime(
        2026, 11, 27, 23, 23, 55, tzinfo=timezone.utc
    )
    assert parse_timestamp("2026-11-27T23:23:55.123456Z") == datetime(
        2026, 11, 27, 23, 23, 55, 123456, tzinfo=timezone.utc
    )
    assert parse_timestamp("2026-11-27T24:00:00Z") is None
    assert chronology_key("2026-11-27T23:23:55.000000Z")[0] == 1

    split_plus_comma_path = tmp_path / "split_plus_comma.jsonl"
    split_plus_comma_path.write_text(
        '{"a": 1\n"b": 2}\n{"c": 3},{"d": 4}\n',
        encoding="utf-8",
    )
    split_plus_comma_snap = history_module.load_index_snapshot(
        split_plus_comma_path,
        include_artifact_status=False,
    )
    assert split_plus_comma_snap.raw_count == 3
    assert split_plus_comma_snap.invalid_count == 3
    assert split_plus_comma_snap.records == []

    braced_split_plus_comma_path = tmp_path / "braced_split_plus_comma.jsonl"
    braced_split_plus_comma_path.write_text(
        '{"a": {"x": 1\n"y": 2}}\n{"c": 3},{"d": 4}\n',
        encoding="utf-8",
    )
    braced_split_plus_comma_snap = history_module.load_index_snapshot(
        braced_split_plus_comma_path,
        include_artifact_status=False,
    )
    assert braced_split_plus_comma_snap.raw_count == 3
    assert braced_split_plus_comma_snap.invalid_count == 3
    assert braced_split_plus_comma_snap.records == []


def test_parse_timestamp_offset_fast_path_matches_full_normalizer() -> None:
    from datetime import timezone

    from loopx.control_plane.runtime.time import (
        _parse_timestamp_text,
        _stable_iso_timestamp_text,
        parse_timestamp,
    )

    samples = [
        "2026-12-09T02:38:31+08:00",
        "2026-12-09T02:38:31.123456+08:00",
        "2026-12-09T02:38:31-05:00",
        "2026-12-09T02:38:31+00:00",
        "2026-12-09T02:38:31-00:00",
        "2026-12-09T02:38:31.5-00:00",
        "2026-12-09T02:38:31Z",
        "2026-12-09T02:38:31.123z",
        "2026-12-09T24:00:00+08:00",
        "2026-12-09T02:38:31+24:00",
        "2026-12-09T02:38:31.+08:00",
        "2026-12-09T02:38:31,250+08:00",
        "2026-12-09T12:30.5+08:00",
        "2026-12-09 02:38:31+08:00",
        "2026-12-09T02:38:31.²+08:00",
        "0001-01-01T00:00:00+08:00",
        "9999-12-31T23:59:59-08:00",
    ]
    _parse_timestamp_text.cache_clear()
    for raw in samples:
        stable = _stable_iso_timestamp_text(raw)
        expected: datetime | None
        if stable is None:
            expected = None
        else:
            try:
                parsed = datetime.fromisoformat(stable)
                expected = (
                    parsed.replace(tzinfo=timezone.utc)
                    if parsed.tzinfo is None
                    else parsed.astimezone(timezone.utc)
                )
            except (ValueError, OverflowError):
                expected = None
        assert parse_timestamp(raw) == expected, f"mismatch for {raw!r}"
