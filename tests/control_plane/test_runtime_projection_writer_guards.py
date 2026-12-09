"""Fail-closed guards on the shared compact runtime projection writer.

The callers' own smokes drive the happy path end to end. This module pins what
those journeys never reach — the refusals — plus the unpatched success at the
writer's own boundary, which is the control that makes the readback refusal
mean what it claims: the fixture projects fine, and only a blind read side
turns it into a rejection.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.runtime import runtime_projection_writer
from loopx.control_plane.runtime.runtime_projection_writer import (
    write_compact_runtime_projection,
)

GOAL_ID = "projection-writer-guards"
MARKER_FIELD = "shared_runtime_projection"
IDENTITY_FIELDS = ("source_generated_at", "source_projection_sha256_16")


def _record(**marker_overrides: Any) -> dict[str, Any]:
    marker: dict[str, Any] = {
        "source_generated_at": "2026-09-25T09:00:00+08:00",
        "source_projection_sha256_16": "0123456789abcdef",
    }
    marker.update(marker_overrides)
    return {
        "generated_at": "2026-09-25T09:00:00+08:00",
        MARKER_FIELD: marker,
    }


def _index_record() -> dict[str, Any]:
    # The appended index row carries the same marker as the record, because that
    # is what the writer scans for on readback. Without it a fixture defect, not
    # a broken read side, is what makes the writer refuse.
    return {
        "goal_id": GOAL_ID,
        "kind": "projection",
        MARKER_FIELD: _record()[MARKER_FIELD],
    }


def _call(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    params: dict[str, Any] = {
        "target_runtime_root": tmp_path / "runtime",
        "goal_id": GOAL_ID,
        "record": _record(),
        "index_record": _index_record(),
        "marker_field": MARKER_FIELD,
        "identity_fields": IDENTITY_FIELDS,
        "markdown_renderer": lambda record: "# projection\n",
        "dry_run": False,
    }
    params.update(overrides)
    return write_compact_runtime_projection(**params)


def _index_path(tmp_path: Path) -> Path:
    return tmp_path / "runtime" / "goals" / GOAL_ID / "runs" / "index.jsonl"


def _index_rows(tmp_path: Path) -> list[dict[str, Any]]:
    lines = _index_path(tmp_path).read_text(encoding="utf-8").strip().splitlines()
    return [json.loads(line) for line in lines]


def test_missing_marker_rejects_before_any_write(tmp_path: Path) -> None:
    record = _record()
    del record[MARKER_FIELD]

    with pytest.raises(ValueError, match="must include object marker"):
        _call(tmp_path, record=record)

    assert not _index_path(tmp_path).exists()
    assert not (tmp_path / "runtime" / "goals").exists()


def test_non_object_marker_rejects_before_any_write(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must include object marker"):
        _call(tmp_path, record={**_record(), MARKER_FIELD: "already-ran"})

    assert not _index_path(tmp_path).exists()


def test_blank_identity_field_rejects_before_any_write(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="is missing identity fields") as raised:
        _call(tmp_path, record=_record(source_projection_sha256_16=""))

    # The rejection names which identities the caller has to supply, so a fix is
    # not a guess about which of the tuple was empty.
    for field in IDENTITY_FIELDS:
        assert field in str(raised.value)
    assert not _index_path(tmp_path).exists()


def test_identity_rejection_precedes_the_dry_run_report(tmp_path: Path) -> None:
    record = _record()
    del record[MARKER_FIELD]

    with pytest.raises(ValueError, match="must include object marker"):
        _call(tmp_path, record=record, dry_run=True)

    assert not (tmp_path / "runtime" / "goals").exists()


def test_dry_run_reports_without_writing(tmp_path: Path) -> None:
    result = _call(tmp_path, dry_run=True)

    assert result["status"] == "would_project"
    assert result["dry_run"] is True
    assert result["readback_verified"] is False
    assert "json_path" not in result
    assert not _index_path(tmp_path).exists()


def test_unpatched_append_projects_and_reads_back(tmp_path: Path) -> None:
    result = _call(tmp_path)

    assert result["status"] == "projected"
    assert result["readback_verified"] is True
    assert Path(result["json_path"]).exists()
    assert Path(result["markdown_path"]).exists()
    assert len(_index_rows(tmp_path)) == 1


@pytest.mark.parametrize("missing_path_key", ["json_path", "markdown_path"])
def test_matching_marker_with_missing_artifact_is_reprojected(
    tmp_path: Path,
    missing_path_key: str,
) -> None:
    first = _call(tmp_path)
    Path(first[missing_path_key]).unlink()

    retried = _call(tmp_path)

    assert retried["status"] == "projected"
    assert retried["readback_verified"] is True
    assert Path(retried["json_path"]).exists()
    assert Path(retried["markdown_path"]).exists()
    assert retried["json_path"] != first["json_path"]
    assert retried["markdown_path"] != first["markdown_path"]
    assert len(_index_rows(tmp_path)) == 2


def test_readback_mismatch_fails_closed_after_append(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The writer's own contract is "append, then prove it reads back". With the
    # read side blind, it must refuse the claim instead of reporting success.
    # The unpatched twin above is what makes this refusal about the read side
    # rather than about the fixture.
    monkeypatch.setattr(
        runtime_projection_writer,
        "has_complete_runtime_projection",
        lambda *_args, **_kwargs: False,
    )

    with pytest.raises(OSError, match="did not pass index readback"):
        _call(tmp_path)

    # The guard protects the claim, not the bytes: the append already landed, so
    # a caller that retries must be prepared to meet `already_current`.
    assert len(_index_rows(tmp_path)) == 1


def test_streaming_projection_stats_only_matching_rows_and_preserves_identity_updates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs_dir = tmp_path / "runtime" / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    index_path = runs_dir / "index.jsonl"
    json_file = runs_dir / "matched.json"
    md_file = runs_dir / "matched.md"
    json_file.write_text("{}\n", encoding="utf-8")
    md_file.write_text("# matched\n", encoding="utf-8")

    marker = _record()[MARKER_FIELD]
    identity = tuple(marker[field] for field in IDENTITY_FIELDS)
    unrelated = [
        json.dumps(
            {
                "generated_at": f"2026-09-25T08:{i:02d}:00+08:00",
                "classification": "unrelated_run",
                "json_path": str(runs_dir / f"missing-{i}.json"),
                "markdown_path": str(runs_dir / f"missing-{i}.md"),
            }
        )
        for i in range(40)
    ]
    # Escape the first letter of marker_field to verify \u-escaped JSON keys still parse.
    escaped_key = f"\\u{ord(MARKER_FIELD[0]):04x}{MARKER_FIELD[1:]}"
    escaped_row = (
        '{"generated_at": "2026-09-25T09:00:00+08:00", '
        f'"json_path": {json.dumps(str(json_file))}, '
        f'"markdown_path": {json.dumps(str(md_file))}, '
        f'"{escaped_key}": {json.dumps(marker)}}}'
    )
    index_path.write_text("\n".join([*unrelated, escaped_row]) + "\n", encoding="utf-8")

    observed_counts: list[int] = []
    real_observe = runtime_projection_writer._observe_run_artifacts

    def spy_observe(records: Any, **kwargs: Any) -> None:
        observed_counts.append(len(list(records)))
        real_observe(records, **kwargs)

    real_loads = json.loads
    parse_calls = 0

    def spy_loads(payload: str) -> Any:
        nonlocal parse_calls
        parse_calls += 1
        return real_loads(payload)

    monkeypatch.setattr(runtime_projection_writer, "_observe_run_artifacts", spy_observe)
    monkeypatch.setattr(json, "loads", spy_loads)

    assert runtime_projection_writer.has_complete_runtime_projection(
        index_path,
        runs_dir=runs_dir,
        goal_id=GOAL_ID,
        marker_field=MARKER_FIELD,
        identity_fields=IDENTITY_FIELDS,
        identity=identity,
    ) is True
    assert parse_calls == 1
    assert observed_counts == [1]

    # A later row sharing index_identity that clears marker_field invalidates the earlier match.
    override_row = json.dumps(
        {
            "generated_at": "2026-09-25T09:00:00+08:00",
            "json_path": str(json_file),
            "markdown_path": str(md_file),
            MARKER_FIELD: None,
        }
    )
    index_path.write_text(
        "\n".join([*unrelated, escaped_row, override_row]) + "\n",
        encoding="utf-8",
    )
    assert runtime_projection_writer.has_complete_runtime_projection(
        index_path,
        runs_dir=runs_dir,
        goal_id=GOAL_ID,
        marker_field=MARKER_FIELD,
        identity_fields=IDENTITY_FIELDS,
        identity=identity,
    ) is False


def test_derive_open_replan_obligation_inventory_skips_eager_artifact_stat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.history as history_mod
    from loopx.control_plane.status.autonomous_replan_projection import (
        derive_open_replan_obligation_inventory,
    )

    runs_dir = tmp_path / "goals" / GOAL_ID / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    (runs_dir / "index.jsonl").write_text(
        json.dumps(
            {
                "generated_at": "2026-09-25T09:00:00+08:00",
                "classification": "quota_monitor_poll",
                "agent_id": "codex-peer-a",
                "json_path": str(runs_dir / "missing.json"),
                "markdown_path": str(runs_dir / "missing.md"),
            }
        )
        + "\n",
        encoding="utf-8",
    )

    def forbid_stat(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("_observe_run_artifacts must not run for replan derivation")

    monkeypatch.setattr(history_mod, "_observe_run_artifacts", forbid_stat)
    result = derive_open_replan_obligation_inventory(
        runtime_root=tmp_path,
        goal_id=GOAL_ID,
        goal={"id": GOAL_ID},
    )
    assert isinstance(result, dict)
