"""Record framing for the JSONL run index.

Records are LF-delimited. A JSON string value may hold U+0085, U+2028 or U+2029
(the writer uses `ensure_ascii=False`), and `str.splitlines()` used to treat
those characters as record boundaries, so a valid record arrived as two
unparseable fragments and was dropped.

This file pins both halves of the contract: those characters stay inside the
value, and the physical line shape of a file does not change when a reader
splits it, so the two rewrite consumers (duplicate repair and collision
rebuild) cannot grow a trailing blank row.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx import history
from loopx.control_plane.runtime import run_index_rebuild

NEL = "\x85"
GOAL_ID = "goal-jsonl-framing"
GENERATED_AT = "2026-09-16T00:00:00+00:00"


def test_run_index_record_with_a_raw_separator_stays_one_record(tmp_path: Path) -> None:
    """`json.dumps(..., ensure_ascii=False)` keeps U+0085 verbatim in a value.

    `str.splitlines()` treats U+0085, U+2028 and U+2029 as line breaks, so the
    record arrived as two fragments that both failed to parse and the row was
    dropped instead of being read.
    """

    index = tmp_path / "run_index.jsonl"
    record = {"agent_id": "agent-a", "text": f"note{NEL}with-nel"}
    index.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")

    _, rows = run_index_rebuild.read_index_rows(index)

    assert [row for _, row in rows] == [record]


def test_run_index_ordinary_records_are_unaffected(tmp_path: Path) -> None:
    index = tmp_path / "run_index.jsonl"
    records = [{"agent_id": "agent-a", "index": value} for value in range(3)]
    index.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in records),
        encoding="utf-8",
    )

    _, rows = run_index_rebuild.read_index_rows(index)

    assert [row for _, row in rows] == records


@pytest.mark.parametrize(
    ("tail", "expected_goal_ids"),
    [
        (b'{"goal_id":"interrupted"', [GOAL_ID]),
        (
            json.dumps(
                {"goal_id": "previous-goal", "generated_at": "2026-09-15T00:00:00Z"}
            ).encode("utf-8"),
            ["previous-goal", GOAL_ID],
        ),
    ],
    ids=["torn-tail", "valid-unterminated-tail"],
)
def test_history_append_starts_a_new_record_after_an_unterminated_tail(
    tmp_path: Path,
    tail: bytes,
    expected_goal_ids: list[str],
) -> None:
    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    index_path = runs_dir / "index.jsonl"
    index_path.write_bytes(tail)
    record = {"goal_id": GOAL_ID, "generated_at": GENERATED_AT}

    history.write_reserved_run_artifacts(
        runs_dir=runs_dir,
        generated_at=GENERATED_AT,
        record=record.copy(),
        index_record=record.copy(),
        payload=record.copy(),
        render_markdown=lambda _payload: "# run",
    )

    snapshot = history.load_index_snapshot(index_path)
    assert tail + b"\n" in index_path.read_bytes()
    assert [row["goal_id"] for row in snapshot.records] == expected_goal_ids


def test_a_row_torn_inside_a_multibyte_character_is_skipped_only_when_asked(
    tmp_path: Path,
) -> None:
    """A write torn mid-character is not text; only an opted-in reader skips it.

    The writer keeps non-ASCII text verbatim (`ensure_ascii=False`), so an
    interrupted append can end in a partial UTF-8 sequence. The torn row could
    be a spend, a Vision or a replan ack, so a reader that gates a write must
    keep failing on it. A reader that reports the damage itself opts in and
    reads the count.
    """

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    index_path = runs_dir / "index.jsonl"
    complete = {"goal_id": GOAL_ID, "generated_at": "2026-09-15T00:00:00Z"}
    torn = json.dumps(
        {"goal_id": GOAL_ID, "generated_at": GENERATED_AT, "summary": "进度更新"},
        ensure_ascii=False,
    ).encode("utf-8")
    index_path.write_bytes(
        (json.dumps(complete) + "\n").encode("utf-8")
        + torn[: torn.index("进".encode("utf-8")) + 1]
    )

    with pytest.raises(UnicodeDecodeError):
        history.load_index_snapshot(index_path)
    with pytest.raises(UnicodeDecodeError):
        history.load_index(index_path)

    snapshot = history.load_index_snapshot(index_path, tolerate_undecodable=True)
    assert [row["generated_at"] for row in snapshot.records] == [
        complete["generated_at"]
    ]
    assert (snapshot.raw_count, snapshot.invalid_count, snapshot.undecodable_count) == (
        2,
        1,
        1,
    )
    # The digest still covers the original bytes, so a rewrite is detectable.
    assert snapshot.digest == history.load_index_snapshot(
        index_path, tolerate_undecodable=True
    ).digest


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        '{"a": 1}\n',
        '{"a": 1}',
        f'{{"a": "nel{NEL}value"}}\n',
        '{"a": 1}\n\n{"b": 2}\n',
        '{"a": 1}\n{"b": 2}',
        '{"a": 1}\n\n',
    ],
)
def test_split_index_lines_keeps_every_physical_line(text: str) -> None:
    """A terminating LF ends the last record, while an interior empty row stays."""

    lines = run_index_rebuild.split_index_lines(text)

    assert "\n".join(lines) + ("\n" if text.endswith("\n") else "") == text


def _history_fixture(root: Path) -> tuple[Path, Path, Path]:
    runtime_root = root / "runtime"
    index_path = runtime_root / "goals" / GOAL_ID / "runs" / "index.jsonl"
    index_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path = root / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime_root),
                "projects": [],
                "goals": [],
            }
        ),
        encoding="utf-8",
    )
    return registry_path, runtime_root, index_path


def _write_duplicate_rows(index_path: Path, *, separator: str, terminal_newline: bool) -> None:
    duplicate = json.dumps(
        {"goal_id": GOAL_ID, "generated_at": GENERATED_AT, "note": f"nel{NEL}value"},
        ensure_ascii=False,
    )
    text = separator.join([duplicate, duplicate]) + (separator if terminal_newline else "")
    index_path.write_bytes(text.encode("utf-8"))


@pytest.mark.parametrize("separator", ["\n", "\r\n"])
@pytest.mark.parametrize("terminal_newline", [True, False])
def test_duplicate_repair_keeps_the_physical_line_shape(
    tmp_path: Path,
    separator: str,
    terminal_newline: bool,
) -> None:
    """A repair must not serialize the LF that terminated the file as a row."""

    registry_path, runtime_root, index_path = _history_fixture(tmp_path)
    _write_duplicate_rows(index_path, separator=separator, terminal_newline=terminal_newline)
    assert index_path.read_bytes().count(b"\n") == (2 if terminal_newline else 1)

    first = history.repair_index_duplicates(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id=GOAL_ID,
        limit=10,
        execute=True,
    )
    assert first["removed_row_count"] == 1

    repaired = index_path.read_text(encoding="utf-8")
    assert repaired.endswith("\n")
    assert not repaired.endswith("\n\n")
    physical_lines = run_index_rebuild.split_index_lines(repaired)
    assert len(physical_lines) == 1
    assert json.loads(physical_lines[0])["note"] == f"nel{NEL}value"

    again = history.repair_index_duplicates(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id=GOAL_ID,
        limit=10,
        execute=True,
    )
    assert again["removed_row_count"] == 0
    assert index_path.read_text(encoding="utf-8") == repaired


def test_collision_rebuild_keeps_the_backup_and_index_bytes(tmp_path: Path) -> None:
    """Both consumers of raw index lines keep the original file shape."""

    runs_dir = tmp_path / "runs"
    runs_dir.mkdir()
    index_path = runs_dir / "index.jsonl"
    shared_paths = {
        "json_path": str(runs_dir / "legacy.json"),
        "markdown_path": str(runs_dir / "legacy.md"),
    }
    rows = [
        {
            "goal_id": GOAL_ID,
            "generated_at": GENERATED_AT,
            "classification": "quota_monitor_poll",
            "todo_id": todo_id,
            **shared_paths,
        }
        for todo_id in ("todo-a", "todo-b")
    ]
    original = "".join(json.dumps(row) + "\n" for row in rows)
    index_path.write_text(original, encoding="utf-8")

    groups = run_index_rebuild.collision_review_groups(index_path, GOAL_ID)
    plan = run_index_rebuild.build_collision_rebuild_plan(
        groups,
        goal_filter=GOAL_ID,
        total_collision_group_count=len(groups),
        truncated=False,
    )

    rebuilt = run_index_rebuild.apply_reviewed_collision_rebuild(
        plan,
        plan_sha256=plan["plan_sha256"],
    )

    assert Path(rebuilt[0]["backup_path"]).read_text(encoding="utf-8") == original
    rebuilt_content = index_path.read_text(encoding="utf-8")
    assert rebuilt_content.endswith("\n")
    assert not rebuilt_content.endswith("\n\n")
    physical_lines = run_index_rebuild.split_index_lines(rebuilt_content)
    assert len(physical_lines) == 2
    assert [json.loads(line)["todo_id"] for line in physical_lines] == ["todo-a", "todo-b"]


def _quota_history(tmp_path: Path, index_bytes: bytes) -> dict:
    goal_id = "torn-spend-goal"
    tmp_path.mkdir(parents=True, exist_ok=True)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": goal_id,
                        "quota": {
                            "compute": 1.0,
                            "window_hours": 100000,
                            "slot_minutes": 1,
                            "allowed_slots": 1,
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    runs_dir = tmp_path / "runtime" / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True)
    (runs_dir / "index.jsonl").write_bytes(index_bytes)
    return history.collect_history(
        registry_path=registry_path,
        runtime_root=tmp_path / "runtime",
        goal_id=goal_id,
        limit=10,
        tolerate_undecodable=True,
    )["goals"][0]["quota"]


def _spend_row(generated_at: str, summary: str) -> bytes:
    return json.dumps(
        {
            "goal_id": "torn-spend-goal",
            "generated_at": generated_at,
            "classification": "quota_slot_spent",
            "summary": summary,
            "quota_event": {
                "event_type": "quota_slot_spent",
                "slots": 1,
                "turn_instance_id": "turn-1",
                "run_generated_at": generated_at,
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")


def test_torn_spend_row_is_reported_as_unreadable_not_as_zero_spend(
    tmp_path: Path,
) -> None:
    spend = _spend_row("2026-09-15T00:00:00+00:00", "进度更新")
    torn = spend[: spend.index("进".encode("utf-8")) + 1]

    intact = _quota_history(tmp_path / "intact", spend + b"\n")
    damaged = _quota_history(tmp_path / "damaged", torn)

    assert intact["spent_slots"] == 1
    assert "unreadable_event_count" not in intact
    # The torn row may be the spend the projection could not count: the quota
    # must say its usage is unknown instead of reading as an exact zero.
    assert damaged["spent_slots"] == 0
    assert damaged["unreadable_event_count"] == 1
    assert damaged["unreadable_event_reasons"] == ["event_invalid"]


def test_torn_unrelated_row_still_marks_usage_unreadable_but_keeps_the_spend(
    tmp_path: Path,
) -> None:
    spend = _spend_row("2026-09-15T00:00:00+00:00", "done")
    other = json.dumps(
        {"goal_id": "torn-spend-goal", "generated_at": "2026-09-16T00:00:00+00:00", "summary": "进度更新"},
        ensure_ascii=False,
    ).encode("utf-8")
    torn = other[: other.index("进".encode("utf-8")) + 1]

    quota = _quota_history(tmp_path, spend + b"\n" + torn)

    # The intact spend is still counted; only the unknown row is flagged.
    assert quota["spent_slots"] == 1
    assert quota["unreadable_event_count"] == 1


def test_history_export_keeps_the_prior_corpus_when_a_row_cannot_be_decoded(
    tmp_path: Path,
) -> None:
    from loopx.extensions.openviking_semantic_preference.history_export import (
        export_goal_conclusions,
    )

    goal_id = "torn-export-goal"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(json.dumps({"goals": [{"id": goal_id}]}), encoding="utf-8")
    runs_dir = tmp_path / "runtime" / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True)
    index_path = runs_dir / "index.jsonl"

    def row(generated_at: str, summary: str) -> bytes:
        return json.dumps(
            {
                "goal_id": goal_id,
                "generated_at": generated_at,
                "classification": "progress",
                "recommended_action": summary,
            },
            ensure_ascii=False,
        ).encode("utf-8")

    older = row("2026-09-15T00:00:00+00:00", "older conclusion")
    newer = row("2026-09-16T00:00:00+00:00", "进度更新")
    good = older + b"\n" + newer + b"\n"
    index_path.write_bytes(good)
    kwargs = {
        "goal_id": goal_id,
        "registry_path": registry_path,
        "runtime_root": tmp_path / "runtime",
        "out_dir": tmp_path / "out",
    }
    first = export_goal_conclusions(**kwargs)
    assert first["public_projection"]["written"] == 2
    corpus = tmp_path / "out" / goal_id / "history-conclusions"
    before = {path.name: path.read_bytes() for path in corpus.iterdir()}

    # The newer row is torn inside a multibyte character: the export must keep
    # the last verified corpus instead of replacing it with a smaller one.
    index_path.write_bytes(older + b"\n" + newer[: newer.index("进".encode("utf-8")) + 1])
    with pytest.raises(UnicodeDecodeError):
        export_goal_conclusions(**kwargs)
    assert {path.name: path.read_bytes() for path in corpus.iterdir()} == before

    index_path.write_bytes(good)
    assert export_goal_conclusions(**kwargs)["public_projection"]["written"] == 2


def _history_payload(tmp_path: Path, index_bytes: bytes, *, registered: bool) -> dict:
    goal_id = "markdown-goal"
    tmp_path.mkdir(parents=True, exist_ok=True)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"goals": [{"id": goal_id}] if registered else []}), encoding="utf-8"
    )
    runs_dir = tmp_path / "runtime" / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True)
    (runs_dir / "index.jsonl").write_bytes(index_bytes)
    return history.collect_history(
        registry_path=registry_path,
        runtime_root=tmp_path / "runtime",
        goal_id=goal_id,
        limit=10,
        tolerate_undecodable=True,
    )


def _two_rows(goal_id: str = "markdown-goal") -> bytes:
    rows = [
        {"goal_id": goal_id, "generated_at": f"2026-09-1{n}T00:00:00+00:00", "classification": "progress"}
        for n in (4, 5)
    ]
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


@pytest.mark.parametrize("registered", [True, False], ids=["registered", "runtime_only"])
def test_default_history_markdown_distinguishes_a_torn_row_from_a_healthy_duplicate(
    tmp_path: Path, registered: bool
) -> None:
    torn_row = json.dumps(
        {"goal_id": "markdown-goal", "generated_at": "2026-09-16T00:00:00+00:00", "summary": "进度更新"},
        ensure_ascii=False,
    ).encode("utf-8")
    torn = _two_rows() + torn_row[: torn_row.index("进".encode("utf-8")) + 1]
    # A healthy duplicate of an existing row also adds one raw record and no run.
    duplicate = _two_rows() + _two_rows().splitlines()[0] + b"\n"

    torn_payload = _history_payload(tmp_path / "torn", torn, registered=registered)
    healthy_payload = _history_payload(tmp_path / "healthy", duplicate, registered=registered)
    torn_text = history.render_history_markdown({"ok": True, **torn_payload})
    healthy_text = history.render_history_markdown({"ok": True, **healthy_payload})

    assert torn_payload["goals"][0]["unreadable_index_rows"] == 1
    assert "unreadable_index_rows" not in healthy_payload["goals"][0]
    assert "WARNING unreadable_index_rows: `1`" in torn_text
    assert "unreadable_index_rows=`1`" in torn_text
    assert "WARNING" not in healthy_text and "unreadable_index_rows" not in healthy_text
    assert torn_text != healthy_text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n",
        '{"a": 1}\n',
        '{"a": 1}',
        f'{{"a": "nel{NEL}value"}}\n',
        '{"a": 1}\n\n{"b": 2}\n',
        '{"a": 1}\n{"b": 2}',
        '{"a": 1}\n\n',
    ],
)
def test_iter_physical_index_lines_with_offsets_matches_split_index_lines(
    tmp_path: Path, text: str
) -> None:
    index_path = tmp_path / "index.jsonl"
    index_path.write_bytes(text.encode("utf-8"))

    streamed = [
        raw.decode("utf-8")
        for _, _, _, raw in run_index_rebuild.iter_physical_index_lines_with_offsets(
            index_path
        )
    ]
    assert streamed == run_index_rebuild.split_index_lines(text)


def test_streamed_duplicate_inspect_repair_and_collision_rebuild_preserve_nel_framing(
    tmp_path: Path,
) -> None:
    goal_id = "stream-framing-goal"
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"goals": [{"id": goal_id, "status": "active"}]}), encoding="utf-8"
    )
    runs_dir = tmp_path / "runtime" / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True)
    index_path = runs_dir / "index.jsonl"

    unique_nel_row = {
        "goal_id": goal_id,
        "generated_at": "2026-09-14T00:00:00+00:00",
        "json_path": str(runs_dir / "unique.json"),
        "markdown_path": str(runs_dir / "unique.md"),
        "classification": "validated_progress",
        "summary": f"keep{NEL}intact",
    }
    exact_dup_row = {
        "goal_id": goal_id,
        "generated_at": "2026-09-15T00:00:00+00:00",
        "json_path": str(runs_dir / "dup.json"),
        "markdown_path": str(runs_dir / "dup.md"),
        "classification": "validated_progress",
    }
    collision_a = {
        "goal_id": goal_id,
        "generated_at": "2026-09-16T00:00:00+00:00",
        "json_path": str(runs_dir / "col.json"),
        "markdown_path": str(runs_dir / "col.md"),
        "classification": "kind_a",
        "todo_id": "todo_a",
    }
    collision_b = {
        "goal_id": goal_id,
        "generated_at": "2026-09-16T00:00:00+00:00",
        "json_path": str(runs_dir / "col.json"),
        "markdown_path": str(runs_dir / "col.md"),
        "classification": "kind_b",
        "todo_id": "todo_b",
    }
    rows = [unique_nel_row, exact_dup_row, exact_dup_row, collision_a, collision_b]
    index_path.write_bytes(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf-8")
    )

    inspected = history.inspect_index_duplicates(
        registry_path=registry_path,
        runtime_root_override=str(tmp_path / "runtime"),
        goal_id=goal_id,
        limit=20,
    )
    assert inspected["raw_index_records"] == 5
    assert inspected["duplicate_group_count"] == 2

    repaired = history.repair_index_duplicates(
        registry_path=registry_path,
        runtime_root_override=str(tmp_path / "runtime"),
        goal_id=goal_id,
        limit=20,
        execute=True,
    )
    assert repaired["removed_row_count"] == 1
    assert repaired["unrepaired_group_count"] == 1

    # Verify the NEL row remained a single intact physical row after streamed rewrite
    remaining = [
        json.loads(raw.decode("utf-8"))
        for _, _, _, raw in run_index_rebuild.iter_physical_index_lines_with_offsets(
            index_path
        )
    ]
    assert len(remaining) == 4
    assert remaining[0] == unique_nel_row

    # Verify streamed collision rebuild & mismatched backup rejection
    groups = run_index_rebuild.collision_review_groups(index_path, goal_id)
    assert len(groups) == 1
    plan = run_index_rebuild.build_collision_rebuild_plan(
        groups,
        goal_filter=goal_id,
        total_collision_group_count=1,
        truncated=False,
    )
    plan_sha = str(plan["plan_sha256"])
    bad_backup = index_path.with_name(f"index.pre-collision-rebuild-{plan_sha[:16]}.jsonl")
    bad_backup.write_bytes(b"corrupted-backup\n")
    with pytest.raises(ValueError, match="different content"):
        run_index_rebuild.apply_reviewed_collision_rebuild(plan, plan_sha256=plan_sha)

    bad_backup.unlink()
    rebuilt = run_index_rebuild.apply_reviewed_collision_rebuild(
        plan, plan_sha256=plan_sha
    )
    assert len(rebuilt) == 1
    assert rebuilt[0]["preserved_row_count"] == 2
    assert run_index_rebuild.collision_review_groups(index_path, goal_id) == []
    after_rebuild = [
        json.loads(raw.decode("utf-8"))
        for _, _, _, raw in run_index_rebuild.iter_physical_index_lines_with_offsets(
            index_path
        )
    ]
    assert len(after_rebuild) == 4
    assert after_rebuild[0] == unique_nel_row


def test_collision_rebuild_plan_preserves_first_seen_group_order(tmp_path: Path) -> None:
    """Interleaved A, B, B, A rows must keep [1, 4] before [2, 3] for v0 plan digests."""

    goal_id = "collision-order-goal"
    runs_dir = tmp_path / "runtime" / "goals" / goal_id / "runs"
    runs_dir.mkdir(parents=True)
    index_path = runs_dir / "index.jsonl"

    row_a1 = {
        "goal_id": goal_id,
        "generated_at": "2026-09-16T00:00:01+00:00",
        "json_path": str(runs_dir / "col-a.json"),
        "markdown_path": str(runs_dir / "col-a.md"),
        "classification": "kind_a1",
        "todo_id": "todo_a1",
    }
    row_b1 = {
        "goal_id": goal_id,
        "generated_at": "2026-09-16T00:00:02+00:00",
        "json_path": str(runs_dir / "col-b.json"),
        "markdown_path": str(runs_dir / "col-b.md"),
        "classification": "kind_b1",
        "todo_id": "todo_b1",
    }
    row_b2 = {
        "goal_id": goal_id,
        "generated_at": "2026-09-16T00:00:02+00:00",
        "json_path": str(runs_dir / "col-b.json"),
        "markdown_path": str(runs_dir / "col-b.md"),
        "classification": "kind_b2",
        "todo_id": "todo_b2",
    }
    row_a2 = {
        "goal_id": goal_id,
        "generated_at": "2026-09-16T00:00:01+00:00",
        "json_path": str(runs_dir / "col-a.json"),
        "markdown_path": str(runs_dir / "col-a.md"),
        "classification": "kind_a2",
        "todo_id": "todo_a2",
    }
    index_path.write_bytes(
        "".join(
            json.dumps(r, ensure_ascii=False) + "\n"
            for r in (row_a1, row_b1, row_b2, row_a2)
        ).encode("utf-8")
    )

    groups = run_index_rebuild.collision_review_groups(index_path, goal_id)
    assert [group["line_numbers"] for group in groups] == [[1, 4], [2, 3]]

    # A previously reviewed v0 plan ordered by first-seen appearance validates & executes cleanly.
    reviewed_plan = run_index_rebuild.build_collision_rebuild_plan(
        groups,
        goal_filter=goal_id,
        total_collision_group_count=len(groups),
        truncated=False,
    )
    current_plan = run_index_rebuild.build_collision_rebuild_plan(
        run_index_rebuild.collision_review_groups(index_path, goal_id),
        goal_filter=goal_id,
        total_collision_group_count=2,
        truncated=False,
    )
    digest = run_index_rebuild.validate_reviewed_collision_plan(reviewed_plan, current_plan)
    assert digest == reviewed_plan["plan_sha256"]

    # Mutating the index still makes the old reviewed plan stale and rejected.
    mutated_rows = [
        {**row_a1, "classification": "kind_a1_changed"},
        row_b1,
        row_b2,
        row_a2,
    ]
    index_path.write_bytes(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in mutated_rows).encode(
            "utf-8"
        )
    )
    mutated_plan = run_index_rebuild.build_collision_rebuild_plan(
        run_index_rebuild.collision_review_groups(index_path, goal_id),
        goal_filter=goal_id,
        total_collision_group_count=2,
        truncated=False,
    )
    with pytest.raises(ValueError, match="stale"):
        run_index_rebuild.validate_reviewed_collision_plan(reviewed_plan, mutated_plan)

    # Restore unchanged rows and execute the reviewed plan preserving all 4 rows.
    index_path.write_bytes(
        "".join(
            json.dumps(r, ensure_ascii=False) + "\n"
            for r in (row_a1, row_b1, row_b2, row_a2)
        ).encode("utf-8")
    )
    rebuilt = run_index_rebuild.apply_reviewed_collision_rebuild(
        reviewed_plan, plan_sha256=digest
    )
    assert len(rebuilt) == 1
    assert rebuilt[0]["preserved_row_count"] == 4
    final_rows = [
        json.loads(raw.decode("utf-8"))
        for _, _, _, raw in run_index_rebuild.iter_physical_index_lines_with_offsets(
            index_path
        )
    ]
    assert len(final_rows) == 4


def test_duplicate_inspection_reads_same_snapshot_across_concurrent_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rereading duplicate rows on the same file handle survives atomic index replacement."""

    registry_path, runtime_root, index_path = _history_fixture(tmp_path)
    dup_a = {
        "goal_id": GOAL_ID,
        "generated_at": "2026-09-15T00:00:01+00:00",
        "json_path": str(index_path.parent / "dup-a.json"),
        "markdown_path": str(index_path.parent / "dup-a.md"),
        "classification": "validated_progress",
        "padding": "A" * 200,
    }
    dup_b = {
        "goal_id": GOAL_ID,
        "generated_at": "2026-09-15T00:00:02+00:00",
        "json_path": str(index_path.parent / "dup-b.json"),
        "markdown_path": str(index_path.parent / "dup-b.md"),
        "classification": "validated_progress",
        "padding": "B" * 200,
    }
    index_path.write_bytes(
        "".join(
            json.dumps(r, ensure_ascii=False) + "\n"
            for r in (dup_a, dup_b, dup_b, dup_a)
        ).encode("utf-8")
    )

    original_iter = run_index_rebuild._iter_physical_index_lines_from_handle
    repaired_once = {"done": False}

    def iter_then_concurrent_repair(handle):
        yield from original_iter(handle)
        if not repaired_once["done"]:
            repaired_once["done"] = True
            # Atomically replace index.jsonl with a much shorter repaired file between pass 1 and pass 2.
            repaired = history.repair_index_duplicates(
                registry_path=registry_path,
                runtime_root_override=str(runtime_root),
                goal_id=GOAL_ID,
                limit=20,
                execute=True,
            )
            assert repaired["removed_row_count"] == 2

    monkeypatch.setattr(
        run_index_rebuild,
        "_iter_physical_index_lines_from_handle",
        iter_then_concurrent_repair,
    )

    inspected = history.inspect_index_duplicates(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        goal_id=GOAL_ID,
        limit=20,
    )
    assert repaired_once["done"] is True
    assert inspected["raw_index_records"] == 4
    assert inspected["duplicate_group_count"] == 2
    assert [group["line_numbers"] for group in inspected["groups"]] == [[1, 4], [2, 3]]
    # On-disk file now reflects the concurrent atomic repair (2 deduplicated rows).
    assert len(run_index_rebuild.split_index_lines(index_path.read_text(encoding="utf-8"))) == 2
