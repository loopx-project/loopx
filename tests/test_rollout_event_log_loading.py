from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import loopx.rollout_event_log as rollout_event_log
from loopx.rollout_event_log import (
    append_rollout_event,
    append_rollout_event_once,
    build_rollout_event,
    iter_rollout_events,
    load_rollout_events,
)


@pytest.mark.parametrize("legacy_runtime", [False, True])
def test_rollout_script_keeps_one_default_route_and_explicit_overrides(
    tmp_path: Path, legacy_runtime: bool,
) -> None:
    home = tmp_path / "home"
    current, legacy = home / ".loopx", home / ".codex" / "loopx"
    if legacy_runtime:
        legacy.mkdir(parents=True)
        (legacy / "registry.global.json").write_text('{"goals": []}', encoding="utf-8")
    selected = legacy if legacy_runtime else current
    script = Path(__file__).resolve().parents[1] / "scripts" / "goal_rollout_event_log.py"
    env = dict(os.environ, HOME=str(home), LOOPX_USAGE_PING="0")
    command = [sys.executable, str(script), "append", "--goal-id", "fixture",
               "--event-kind", "quota_should_run"]

    def run(*extra: str):
        return subprocess.run([*command, *extra], env=env, capture_output=True,
                              text=True, encoding="utf-8", timeout=15)

    written = run()
    assert written.returncode == 0, written.stderr
    log = selected / "goals" / "fixture" / "rollout-event-log.jsonl"
    before = log.read_bytes()
    for root in (current, legacy):
        root.mkdir(parents=True, exist_ok=True)
        (root / "registry.global.json").write_text('{"goals": []}', encoding="utf-8")
    refused = run()
    assert refused.returncode != 0
    assert "Both default LoopX registries exist" in refused.stderr
    assert log.read_bytes() == before
    explicit = tmp_path / "explicit-runtime"
    assert run("--runtime-root", str(explicit)).returncode == 0
    assert (explicit / "goals/fixture/rollout-event-log.jsonl").exists()
    explicit_log = tmp_path / "explicit-log.jsonl"
    assert run("--log-path", str(explicit_log)).returncode == 0
    assert explicit_log.exists()


def test_limited_rollout_event_load_keeps_only_a_bounded_window(
    tmp_path: Path,
    monkeypatch,
) -> None:
    class TrackedEvent(dict[str, object]):
        alive = 0
        peak = 0

        def __init__(self, value: dict[str, object]) -> None:
            super().__init__(value)
            type(self).alive += 1
            type(self).peak = max(type(self).peak, type(self).alive)

        def __del__(self) -> None:
            type(self).alive -= 1

    log = tmp_path / "events.jsonl"
    log.write_text("".join(json.dumps({
        "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
        "index": index,
    }) + "\n" for index in range(100)), encoding="utf-8")
    original_loads = json.loads

    def tracked_loads(value):
        return TrackedEvent(original_loads(value))

    monkeypatch.setattr(rollout_event_log.json, "loads", tracked_loads)

    events = rollout_event_log.load_rollout_events(log, limit=3)

    assert [event["index"] for event in events] == [97, 98, 99]
    assert TrackedEvent.peak <= 4


def test_recent_rollout_read_does_not_scan_unneeded_history(
    tmp_path: Path, monkeypatch,
) -> None:
    log = tmp_path / "events.jsonl"
    records = [{"schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "index": index, "summary": "retained history " * 32}
               for index in range(3000)]
    log.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
    original_open = Path.open
    observed = {"bytes": 0}

    class CountedRead:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.handle.__exit__(*args)

        def __getattr__(self, name):
            return getattr(self.handle, name)

        def __iter__(self):
            for line in self.handle:
                observed["bytes"] += len(line)
                yield line

        def read(self, size=-1):
            value = self.handle.read(size)
            observed["bytes"] += len(value)
            return value

    def counted_open(path, mode="r", *args, **kwargs):
        handle = original_open(path, mode, *args, **kwargs)
        return CountedRead(handle) if path == log and mode == "rb" else handle

    monkeypatch.setattr(Path, "open", counted_open)

    assert load_rollout_events(log, limit=3) == records[-3:]
    assert observed["bytes"] < log.stat().st_size // 4


@pytest.mark.parametrize("limit", [1, 2, 7, 100])
@pytest.mark.parametrize("final_newline", [False, True])
def test_recent_rollout_read_counts_valid_records_and_preserves_complete_rows(
    tmp_path: Path, limit: int, final_newline: bool,
) -> None:
    log = tmp_path / "events.jsonl"
    records = [{"schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "index": index, "summary": "雪🙂" * (25000 if index == 4 else 3)}
               for index in range(8)]
    invalid = b'\xff\n{"torn":\n[]\nnull\n{"schema_version":"other"}\n\n'
    contents = b"".join(json.dumps(row, ensure_ascii=False).encode("utf-8")
                        + b"\n" + invalid for row in records[:-1])
    contents += json.dumps(records[-1], ensure_ascii=False).encode("utf-8")
    contents += b"\n" if final_newline else b""
    log.write_bytes(contents)

    assert load_rollout_events(log, limit=limit) == records[-limit:]
    assert log.read_bytes() == contents


@pytest.mark.parametrize("limit", [None, 0, -1])
def test_unlimited_rollout_read_retains_its_complete_history(
    tmp_path: Path, limit: int | None,
) -> None:
    log = tmp_path / "events.jsonl"
    records = [{"schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "index": index} for index in range(5)]
    log.write_text("\n".join(json.dumps(row) for row in records), encoding="utf-8")
    assert load_rollout_events(log, limit=limit) == records


def test_recent_rollout_read_reopens_the_current_file(tmp_path: Path) -> None:
    log = tmp_path / "events.jsonl"
    records = [{"schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "index": index} for index in range(3)]
    log.write_text(json.dumps(records[0]) + "\n", encoding="utf-8")
    assert load_rollout_events(log, limit=2) == records[:1]
    with log.open("a", encoding="utf-8") as handle:
        handle.write("\n".join(json.dumps(row) for row in records[1:]))
    assert load_rollout_events(log, limit=2) == records[1:]


def test_recent_rollout_read_preserves_nonseekable_input(
    tmp_path: Path, monkeypatch,
) -> None:
    log = tmp_path / "events.jsonl"
    records = [{"schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "index": index} for index in range(4)]
    contents = "\n".join(json.dumps(row) for row in records).encode()
    original_open = Path.open

    class NonseekableRead(io.BytesIO):
        def seekable(self):
            return False

        def seek(self, *args):
            raise io.UnsupportedOperation("not seekable")

    def opened(path, mode="r", *args, **kwargs):
        return NonseekableRead(contents) if path == log else original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    assert load_rollout_events(log, limit=2) == records[-2:]


@pytest.mark.parametrize("limit", [None, 1])
def test_rollout_read_keeps_missing_file_behavior(tmp_path: Path, limit: int | None) -> None:
    assert load_rollout_events(tmp_path / "missing.jsonl", limit=limit) == []


@pytest.mark.parametrize("row,message", [
    ("{", "must contain valid JSON"),
    ("[]", "must contain an object"),
    ('{"schema_version":"other"}', "must use loopx_rollout_event_v0"),
])
def test_strict_rollout_read_still_reports_the_original_line(
    tmp_path: Path, row: str, message: str,
) -> None:
    log = tmp_path / "events.jsonl"
    log.write_text("\n" + row + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="rollout event log line 2 " + message):
        list(iter_rollout_events(log, strict=True))


def _quota_run_event(*, run_id, recorded_at):
    return build_rollout_event(
        goal_id="goal-a",
        event_kind="quota_should_run",
        agent_id="agent-a",
        run_id=run_id,
        status="run",
        recorded_at=recorded_at,
    )


@pytest.mark.parametrize("idempotent", [False, True])
@pytest.mark.parametrize(
    "torn_record",
    [
        b'{"schema_version":"loopx_rollout_event_v0"',
        b'{"summary":"' + "雪".encode()[:2],
    ],
    ids=["ascii", "mid-utf8"],
)
def test_append_starts_a_new_row_after_a_torn_final_record(
    tmp_path: Path,
    idempotent: bool,
    torn_record: bytes,
) -> None:
    log_path = tmp_path / "rollout-event-log.jsonl"
    existing = _quota_run_event(run_id="turn-before", recorded_at="2026-09-22T00:00:00Z")
    log_path.write_bytes(
        json.dumps(existing, sort_keys=True).encode("utf-8")
        + b"\n"
        + torn_record
    )
    event = _quota_run_event(run_id="turn-a", recorded_at="2026-09-23T00:00:00Z")

    if idempotent:
        written, appended = append_rollout_event_once(
            log_path,
            event,
            identity_fields=("goal_id", "event_kind", "agent_id", "run_id"),
        )
        assert appended is True
    else:
        written = append_rollout_event(log_path, event)

    assert torn_record not in log_path.read_bytes()
    assert load_rollout_events(log_path) == [existing, written]


@pytest.mark.parametrize("idempotent", [False, True])
def test_unterminated_json_row_is_not_an_existing_record(
    tmp_path: Path,
    idempotent: bool,
) -> None:
    """A row missing its committing newline is not a deduplication record."""
    log_path = tmp_path / "rollout-event-log.jsonl"
    event = _quota_run_event(run_id="turn-a", recorded_at="2026-09-23T00:00:00Z")
    encoded = json.dumps(event, sort_keys=True, ensure_ascii=False).encode("utf-8")
    log_path.write_bytes(encoded)
    # The diagnostic reader still sees the decodable tail row.
    assert load_rollout_events(log_path) == [event]

    if idempotent:
        written, appended = append_rollout_event_once(
            log_path,
            event,
            identity_fields=("goal_id", "event_kind", "agent_id", "run_id"),
        )
        assert appended is True
    else:
        written = append_rollout_event(log_path, event)

    # The tail was dropped and the event committed exactly once.
    assert log_path.read_bytes() == encoded + b"\n"
    assert load_rollout_events(log_path) == [event]
    assert written == event


def test_a_torn_record_is_dropped_before_the_next_row(
    tmp_path: Path,
) -> None:
    """Uncommitted torn bytes vanish; the log stays readable by every reader.

    A torn write can hold a complete JSON object and still be missing its
    committing newline.  The append owner drops those bytes instead of finishing
    them, so no reader treats a row its writer never committed as an admission
    and older strict readers still parse the history.
    """

    log_path = tmp_path / "rollout-event-log.jsonl"
    committed = build_rollout_event(
        goal_id="goal-a",
        event_kind="quota_should_run",
        agent_id="agent-a",
        run_id="turn-before",
        recorded_at="2026-09-22T00:00:00Z",
    )
    torn = (
        b'{"agent_id":"agent-a","event_kind":"quota_should_run",'
        b'"goal_id":"goal-a","run_id":"turn-lost",'
        b'"schema_version":"loopx_rollout_event_v0"}'
    )
    log_path.write_bytes(
        json.dumps(committed, sort_keys=True).encode("utf-8") + b"\n" + torn
    )
    appended = build_rollout_event(
        goal_id="goal-a",
        event_kind="todo_complete",
        agent_id="agent-a",
        recorded_at="2026-09-23T00:00:00Z",
    )

    append_rollout_event(log_path, appended)

    assert torn not in log_path.read_bytes()
    assert log_path.read_bytes() == (
        json.dumps(committed, sort_keys=True).encode("utf-8") + b"\n"
        + json.dumps(appended, sort_keys=True).encode("utf-8") + b"\n"
    )
    assert load_rollout_events(log_path) == [committed, appended]
    assert list(iter_rollout_events(log_path, strict=True)) == [committed, appended]


@pytest.mark.parametrize("idempotent", [False, True])
def test_append_replays_an_event_before_a_mid_utf8_torn_record(
    tmp_path: Path,
    idempotent: bool,
) -> None:
    log_path = tmp_path / "rollout-event-log.jsonl"
    event = _quota_run_event(run_id="turn-a", recorded_at="2026-09-23T00:00:00Z")
    torn_record = b'{"summary":"' + "雪".encode()[:2]
    original = (
        json.dumps(event, sort_keys=True, ensure_ascii=False).encode("utf-8")
        + b"\n"
        + torn_record
    )
    log_path.write_bytes(original)

    if idempotent:
        replayed, appended = append_rollout_event_once(
            log_path,
            event,
            identity_fields=("goal_id", "event_kind", "agent_id", "run_id"),
        )
        assert appended is False
    else:
        replayed = append_rollout_event(log_path, event)

    assert replayed == event
    assert log_path.read_bytes() == original


def test_strict_read_reports_a_mid_utf8_torn_record(tmp_path: Path) -> None:
    log_path = tmp_path / "rollout-event-log.jsonl"
    event = build_rollout_event(
        goal_id="goal-a",
        event_kind="quota_should_run",
        recorded_at="2026-09-23T00:00:00Z",
    )
    log_path.write_bytes(
        json.dumps(event, sort_keys=True).encode("utf-8")
        + b"\n"
        + b'{"summary":"'
        + "雪".encode()[:2]
    )

    with pytest.raises(
        ValueError,
        match="rollout event log line 2 must contain valid UTF-8",
    ):
        list(iter_rollout_events(log_path, strict=True))


def test_append_once_isolates_legacy_and_goal_ref_rows(tmp_path: Path) -> None:
    """Append-once deduplication keeps absent-key legacy rows separate from GoalRef rows."""
    log_path = tmp_path / "rollout-event-log.jsonl"
    identity = ("goal_id", "event_kind", "agent_id", "todo_id", "run_id")
    base = dict(goal_id="goal-a", event_kind="refresh_state", agent_id="agent-a", todo_id="todo-1", run_id="turn-a")
    ref_a = {"goal_id": "goal-a", "goal_instance_id": "ginst_11111111111111111111111111111111"}
    ref_b = {"goal_id": "goal-a", "goal_instance_id": "ginst_22222222222222222222222222222222"}

    append_rollout_event(log_path, build_rollout_event(**base, goal_ref=ref_a, recorded_at="2026-09-23T00:00:00Z"))
    append_rollout_event(log_path, {**build_rollout_event(**base, recorded_at="2026-09-23T00:00:01Z"), "goal_ref": None})

    legacy = build_rollout_event(**base, recorded_at="2026-09-23T00:00:02Z")
    written, appended = append_rollout_event_once(log_path, legacy, identity_fields=identity)
    assert appended is True and written == legacy and "goal_ref" not in written

    replayed, appended_again = append_rollout_event_once(
        log_path, build_rollout_event(**base, recorded_at="2026-09-23T00:00:03Z"), identity_fields=identity,
    )
    assert appended_again is False and replayed == legacy

    instance_b = build_rollout_event(**base, goal_ref=ref_b, recorded_at="2026-09-23T00:00:04Z")
    written_b, appended_b = append_rollout_event_once(log_path, instance_b, identity_fields=identity)
    assert appended_b is True and written_b == instance_b
    replayed_b, appended_b_again = append_rollout_event_once(
        log_path, build_rollout_event(**base, goal_ref=ref_b, recorded_at="2026-09-23T00:00:05Z"), identity_fields=identity,
    )
    assert appended_b_again is False and replayed_b == instance_b


def test_iter_reverse_rollout_events_by_kind_chunk_skipping_preserves_boundaries_and_escapes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    log_path = tmp_path / "events.jsonl"
    padding = "x" * 95
    rows = [
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "pr_review_ack",
            "id": "first-plain",
            "pad": padding,
        },
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "quota_should_run",
            "id": "noise-1",
            "pad": padding * 3,
        },
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "pr_review_ack",
            "id": "mid-plain",
            "pad": "p" * 41,
        },
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "quota_spend",
            "id": "noise-2",
            "pad": padding * 3,
        },
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "pr_review_ack",
            "id": "tail-escaped",
            "pad": "y" * 29,
        },
    ]
    escaped_line = (
        json.dumps(rows[4], sort_keys=True)
        .replace('"pr_review_ack"', '"\\u0070r_review_ack"')
        .encode("utf-8")
    )
    payload = (
        json.dumps(rows[0], sort_keys=True).encode("utf-8") + b"\n"
        + json.dumps(rows[1], sort_keys=True).encode("utf-8") + b"\n"
        + b"\xff\n\n"
        + json.dumps(rows[2], sort_keys=True).encode("utf-8") + b"\n"
        + json.dumps(rows[3], sort_keys=True).encode("utf-8") + b"\n"
        + escaped_line
    )
    log_path.write_bytes(payload)

    expected = [
        {"schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION, "event_kind": "pr_review_ack", "id": "tail-escaped", "pad": "y" * 29},
        rows[2],
        rows[0],
    ]
    for size in (1, 17, 64, 128, 256, 1024 * 1024):
        got = list(
            rollout_event_log.iter_reverse_rollout_events_by_kind(
                log_path,
                event_kind="pr_review_ack",
                chunk_size=size,
            )
        )
        assert got == expected

    original_open = Path.open

    class NonseekableRead(io.BytesIO):
        def seekable(self):
            return False

    def opened(path, mode="r", *args, **kwargs):
        return NonseekableRead(payload) if path == log_path else original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    assert (
        list(
            rollout_event_log.iter_reverse_rollout_events_by_kind(
                log_path,
                event_kind="pr_review_ack",
                chunk_size=64,
            )
        )
        == expected
    )


@pytest.mark.parametrize("bad_chunk_size", [0, -1, -64, False, True])
def test_reverse_rollout_scan_rejects_nonpositive_or_bool_chunk_size_immediately(
    tmp_path: Path,
    bad_chunk_size: int,
) -> None:
    log_path = tmp_path / "events.jsonl"
    row = {
        "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
        "event_kind": "pr_review_ack",
        "id": "only-row",
    }
    log_path.write_bytes(json.dumps(row, sort_keys=True).encode("utf-8") + b"\n")

    with pytest.raises(ValueError, match="chunk_size must be a positive integer"):
        rollout_event_log.iter_reverse_rollout_events_by_kind(
            log_path,
            event_kind="pr_review_ack",
            chunk_size=bad_chunk_size,
        )

    with log_path.open("rb") as handle:
        with pytest.raises(ValueError, match="chunk_size must be a positive integer"):
            rollout_event_log._iter_reverse_rollout_candidate_lines(
                handle,
                b"pr_review_ack",
                chunk_size=bad_chunk_size,
            )


def test_iter_reverse_rollout_events_by_kind_matches_line_by_line_reverse_for_small_and_large_chunks(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "utf8-events.jsonl"
    rows = [
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "pr_review_ack",
            "summary": "中文摘要-1",
            "id": "r1",
        },
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "quota_spend",
            "summary": "忽略行-" + ("雪" * 12),
            "id": "r2",
        },
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_kind": "pr_review_ack",
            "summary": "多字节边界-雪花",
            "id": "r3",
        },
    ]
    log_path.write_bytes(
        b"\n".join(json.dumps(row, ensure_ascii=False, sort_keys=True).encode("utf-8") for row in rows)
        + b"\n"
    )
    baseline = [
        event
        for event in reversed(list(iter_rollout_events(log_path)))
        if event.get("event_kind") == "pr_review_ack"
    ]
    for size in (1, 17, 1024 * 1024):
        assert (
            list(
                rollout_event_log.iter_reverse_rollout_events_by_kind(
                    log_path,
                    event_kind="pr_review_ack",
                    chunk_size=size,
                )
            )
            == baseline
        )


def test_iter_reverse_rollout_events_by_kind_handles_unicode_escape_and_literal_backslash(
    tmp_path: Path,
) -> None:
    log_path = tmp_path / "escaped-events.jsonl"
    raw_lines = [
        b'{"event_kind":"quota_spend","id":"plain-1","schema_version":"loopx_rollout_event_v0"}',
        b'{"event_kind":"quota_spend","id":"slash-2","note":"dir\\\\file","schema_version":"loopx_rollout_event_v0"}',
        b'{"event_kind":"\\u0070r_review_ack","id":"u-escaped-3","schema_version":"loopx_rollout_event_v0"}',
        b'{"event_kind":"pr_review_ack","id":"direct-4","schema_version":"loopx_rollout_event_v0"}',
    ]
    log_path.write_bytes(b"\n".join(raw_lines) + b"\n")

    for size in (7, 64, 1024 * 1024):
        events = list(
            rollout_event_log.iter_reverse_rollout_events_by_kind(
                log_path,
                event_kind="pr_review_ack",
                chunk_size=size,
            )
        )
        assert [event["id"] for event in events] == ["direct-4", "u-escaped-3"]


def test_append_rollout_event_once_prefilters_non_matching_lines_and_preserves_unicode_and_conflict_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "rollout-event-log.jsonl"
    seed_lines = [
        json.dumps(
            {
                "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "event_id": f"ev_seed_{idx:04d}",
                "goal_id": "goal-prefilter",
                "agent_id": "agent-a",
                "event_kind": "quota_should_run",
                "turn_instance_id": f"2026-12-19T00:{idx // 60:02d}:{idx % 60:02d}Z",
            },
            ensure_ascii=False,
        )
        for idx in range(200)
    ]
    # Include a \u-escaped row whose turn_instance_id starts with \u0032 ("2").
    escaped_row = (
        '{"schema_version":"loopx_rollout_event_v0","event_id":"ev_u_escaped",'
        '"goal_id":"goal-prefilter","agent_id":"agent-a","event_kind":"quota_should_run",'
        '"turn_instance_id":"\\u0032026-12-19T23:59:59Z"}'
    )
    # Include an unterminated trailing line that must be ignored by committed_only=True.
    unterminated_tail = (
        '{"schema_version":"loopx_rollout_event_v0","event_id":"ev_new_brand",'
        '"goal_id":"goal-prefilter","agent_id":"agent-a","event_kind":"quota_should_run",'
        '"turn_instance_id":"2026-12-19T22:00:00Z"}'
    )
    log_path.write_bytes(
        ("\n".join([*seed_lines, escaped_row]) + "\n" + unterminated_tail).encode("utf-8")
    )

    loads_calls = 0
    real_loads = rollout_event_log.json.loads

    def _counting_loads(*args, **kwargs):
        nonlocal loads_calls
        if args and isinstance(args[0], str) and "loopx_rollout_event_v0" in args[0]:
            loads_calls += 1
        return real_loads(*args, **kwargs)

    monkeypatch.setattr(rollout_event_log.json, "loads", _counting_loads)

    # 1) Brand-new event: skips all 200 plain non-matching lines (parses only the 1 \u-escaped row),
    #    ignores unterminated tail, and appends cleanly.
    new_event = {
        "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
        "event_id": "ev_new_brand",
        "goal_id": "goal-prefilter",
        "agent_id": "agent-a",
        "event_kind": "quota_should_run",
        "turn_instance_id": "2026-12-19T22:00:00Z",
    }
    saved, appended = rollout_event_log.append_rollout_event_once(
        log_path,
        new_event,
        identity_fields=("goal_id", "agent_id", "event_kind", "turn_instance_id"),
    )
    assert appended is True
    assert saved["event_id"] == "ev_new_brand"
    assert loads_calls == 1

    # 2) Idempotent replay against \u-escaped existing row still matches accurately.
    loads_calls = 0
    replayed, appended_escaped = rollout_event_log.append_rollout_event_once(
        log_path,
        {
            "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
            "event_id": "ev_other_id",
            "goal_id": "goal-prefilter",
            "agent_id": "agent-a",
            "event_kind": "quota_should_run",
            "turn_instance_id": "2026-12-19T23:59:59Z",
        },
        identity_fields=("goal_id", "agent_id", "event_kind", "turn_instance_id"),
    )
    assert appended_escaped is False
    assert replayed["event_id"] == "ev_u_escaped"
    assert loads_calls == 1

    # 3) Conflicting event_id with different body still fails closed with ValueError.
    loads_calls = 0
    with pytest.raises(ValueError, match="conflicting rollout event_id: ev_seed_0042"):
        rollout_event_log.append_rollout_event_once(
            log_path,
            {
                "schema_version": rollout_event_log.ROLLOUT_EVENT_SCHEMA_VERSION,
                "event_id": "ev_seed_0042",
                "goal_id": "goal-prefilter",
                "agent_id": "agent-a",
                "event_kind": "quota_should_run",
                "turn_instance_id": "2026-12-19T22:30:00Z",
            },
            identity_fields=("goal_id", "agent_id", "event_kind", "turn_instance_id"),
        )
    assert loads_calls == 1
