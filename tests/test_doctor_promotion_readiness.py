from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.control_plane.runtime.promotion_readiness import (
    PROMOTION_READINESS_CLASSIFICATION,
    PROMOTION_READINESS_RUNTIME_INDEX,
)
from loopx.doctor import latest_promotion_readiness_event


def test_latest_promotion_readiness_uses_utc_instant_across_offsets(
    tmp_path: Path,
) -> None:
    index_path = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    index_path.parent.mkdir(parents=True)
    rows = [
        {
            "classification": PROMOTION_READINESS_CLASSIFICATION,
            "generated_at": "2026-01-01T08:30:00+08:00",
            "recommended_action": "Older offset readiness.",
        },
        {
            "classification": PROMOTION_READINESS_CLASSIFICATION,
            "generated_at": "2026-01-01T01:00:00Z",
            "recommended_action": "Newer UTC readiness.",
        },
    ]
    index_path.write_text(
        "".join(json.dumps(row) + "\n" for row in rows),
        encoding="utf-8",
    )

    result = latest_promotion_readiness_event(tmp_path)

    assert result["source"] == "runtime_release_ledger"
    assert result["generated_at"] == "2026-01-01T01:00:00Z"
    assert result["recommended_action"] == "Newer UTC readiness."


def test_promotion_readiness_checks_artifacts_only_for_the_winner(
    tmp_path: Path,
    monkeypatch,
) -> None:
    index = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    index.parent.mkdir(parents=True)
    rows = [
        ("2026-01-01T00:00:00Z", "older"),
        ("2026-01-02T00:00:00Z", "first-winner"),
        ("2026-01-02T00:00:00Z", "equal-key"),
    ]
    artifacts = {
        tmp_path / f"{name}.{extension}"
        for _, name in rows
        for extension in ("json", "md")
    }
    missing_markdown = tmp_path / "first-winner.md"
    for artifact in artifacts - {missing_markdown}:
        artifact.touch()

    index.write_text(
        "".join(
            json.dumps(
                {
                    "classification": PROMOTION_READINESS_CLASSIFICATION,
                    "generated_at": timestamp,
                    "recommended_action": name,
                    "json_path": str(tmp_path / f"{name}.json"),
                    "markdown_path": str(tmp_path / f"{name}.md"),
                }
            )
            + "\n"
            for timestamp, name in rows
        ),
        encoding="utf-8",
    )
    probes = []
    real_is_file = Path.is_file

    def record_artifact_probe(path: Path) -> bool:
        if path in artifacts:
            probes.append(path)
        return real_is_file(path)

    monkeypatch.setattr(Path, "is_file", record_artifact_probe)
    result = latest_promotion_readiness_event(tmp_path)

    assert result["recommended_action"] == "first-winner"
    assert result["json_exists"] is True
    assert result["markdown_exists"] is False
    assert probes == [tmp_path / "first-winner.json", missing_markdown]


@pytest.mark.parametrize(
    "index_path",
    [PROMOTION_READINESS_RUNTIME_INDEX, Path("goals/historical/runs/index.jsonl")],
    ids=["release", "legacy"],
)
@pytest.mark.parametrize("artifact_input", ["omitted", "blank", "directory"])
def test_promotion_readiness_reports_presence_only_for_artifact_files(
    tmp_path: Path, index_path: Path, artifact_input: str
) -> None:
    index = tmp_path / index_path
    index.parent.mkdir(parents=True)
    row = {
        "classification": PROMOTION_READINESS_CLASSIFICATION,
        "generated_at": "2026-01-01T00:00:00Z",
    }
    if artifact_input == "blank":
        row.update(json_path="", markdown_path="  ")
    elif artifact_input == "directory":
        row.update(json_path=str(index.parent), markdown_path=str(index.parent))
    index.write_text(json.dumps(row) + "\n", encoding="utf-8")

    result = latest_promotion_readiness_event(tmp_path)

    assert result["available"] is True
    assert result["generated_at"] == row["generated_at"]
    assert result["json_exists"] is False
    assert result["markdown_exists"] is False


def test_latest_promotion_readiness_runtime_hit_skips_goals_directory_scan(
    tmp_path: Path,
    monkeypatch,
) -> None:
    index_path = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    index_path.parent.mkdir(parents=True)
    index_path.write_text(
        json.dumps(
            {
                "classification": PROMOTION_READINESS_CLASSIFICATION,
                "generated_at": "2026-02-01T08:00:00+08:00",
                "recommended_action": "Runtime ledger match.",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    legacy = tmp_path / "goals" / "goal-a" / "runs" / "index.jsonl"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(
        json.dumps(
            {
                "classification": PROMOTION_READINESS_CLASSIFICATION,
                "generated_at": "2026-03-01T08:00:00+08:00",
                "recommended_action": "Legacy should stay unread.",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    def _forbid_glob(self: Path, pattern: str):
        raise AssertionError(f"unexpected glob on {self} ({pattern})")

    import os

    real_scandir = os.scandir

    def _forbid_goals_scandir(path="."):
        if Path(path) == tmp_path / "goals":
            raise AssertionError("goals directory must not be scanned on runtime ledger hit")
        return real_scandir(path)

    with monkeypatch.context() as ctx:
        ctx.setattr(Path, "glob", _forbid_glob)
        ctx.setattr(os, "scandir", _forbid_goals_scandir)

        result = latest_promotion_readiness_event(tmp_path)
        assert result["available"] is True
        assert result["source"] == "runtime_release_ledger"
        assert result["recommended_action"] == "Runtime ledger match."

        scoped = latest_promotion_readiness_event(tmp_path, goal_id="goal-a")
        assert scoped["available"] is True
        assert scoped["source"] == "runtime_release_ledger"


def test_latest_promotion_readiness_legacy_fallback_handles_unicode_escapes_hidden_and_symlinks(
    tmp_path: Path,
    monkeypatch,
) -> None:
    # Empty runtime ledger must fall back cleanly to legacy goals/*/runs/index.jsonl.
    runtime_index = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    runtime_index.parent.mkdir(parents=True)
    runtime_index.write_text('{"classification":"validated_progress"}\n', encoding="utf-8")

    # Hidden goal dir with unicode-escaped classification + literal U+2028 note.
    hidden_index = tmp_path / "goals" / ".hidden-goal" / "runs" / "index.jsonl"
    hidden_index.parent.mkdir(parents=True)
    escaped_cls = r"\u0063" + PROMOTION_READINESS_CLASSIFICATION[1:]
    hidden_index.write_text(
        '{"classification":"validated_progress","generated_at":"2026-04-01T00:00:00Z"}\n'
        + f'{{"classification":"{escaped_cls}","generated_at":"2026-02-02T01:00:00Z","recommended_action":"escaped\\u2028match"}}\n',
        encoding="utf-8",
    )

    # Regular goal dir + symlinked goal dir pointing to a newer legacy run.
    target_dir = tmp_path / "external-goal"
    (target_dir / "runs").mkdir(parents=True)
    (target_dir / "runs" / "index.jsonl").write_text(
        json.dumps(
            {
                "classification": PROMOTION_READINESS_CLASSIFICATION,
                "generated_at": "2026-02-03T01:00:00Z",
                "recommended_action": "Symlinked legacy match.",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (tmp_path / "goals" / "sym-goal").symlink_to(target_dir)

    def _forbid_glob(self: Path, pattern: str):
        raise AssertionError(f"unexpected glob on {self} ({pattern})")

    monkeypatch.setattr(Path, "glob", _forbid_glob)

    hidden_only = latest_promotion_readiness_event(tmp_path, goal_id=".hidden-goal")
    assert hidden_only["available"] is True
    assert hidden_only["source"] == "goal_run_history_legacy"
    assert hidden_only["goal_id"] == ".hidden-goal"
    assert hidden_only["classification"] == PROMOTION_READINESS_CLASSIFICATION

    all_goals = latest_promotion_readiness_event(tmp_path)
    assert all_goals["available"] is True
    assert all_goals["source"] == "goal_run_history_legacy"
    assert all_goals["goal_id"] == "sym-goal"
    assert all_goals["recommended_action"] == "Symlinked legacy match."


def test_latest_promotion_readiness_degrades_on_mid_stream_oserror(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime_index = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    runtime_index.parent.mkdir(parents=True)
    runtime_index.write_text('{"classification":"placeholder"}\n', encoding="utf-8")

    legacy_index = tmp_path / "goals" / "goal-fallback" / "runs" / "index.jsonl"
    legacy_index.parent.mkdir(parents=True)
    legacy_index.write_text(
        json.dumps(
            {
                "classification": PROMOTION_READINESS_CLASSIFICATION,
                "generated_at": "2026-02-04T01:00:00Z",
                "recommended_action": "Legacy fallback after mid-read error.",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    class _InterruptingRuntimeReader:
        def __init__(self) -> None:
            self._lines = iter(
                [
                    json.dumps(
                        {
                            "classification": PROMOTION_READINESS_CLASSIFICATION,
                            "generated_at": "2026-02-05T01:00:00Z",
                            "recommended_action": "Partial runtime record must be discarded.",
                        }
                    )
                    + "\n"
                ]
            )

        def __enter__(self) -> "_InterruptingRuntimeReader":
            return self

        def __exit__(self, *_args: object) -> bool:
            return False

        def __iter__(self) -> "_InterruptingRuntimeReader":
            return self

        def __next__(self) -> str:
            try:
                return next(self._lines)
            except StopIteration as exc:
                raise OSError("simulated mid-stream read interruption") from exc

    from loopx.control_plane.runtime import promotion_readiness as readiness

    real_open = readiness.open_regular_binary_read

    def _patched_open(path: Path, *args, **kwargs):
        if path == runtime_index:
            return _InterruptingRuntimeReader()
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(readiness, "open_regular_binary_read", _patched_open)

    result = latest_promotion_readiness_event(tmp_path)
    assert result["available"] is True
    assert result["source"] == "goal_run_history_legacy"
    assert result["goal_id"] == "goal-fallback"
    assert result["recommended_action"] == "Legacy fallback after mid-read error."


def test_promotion_readiness_chunked_binary_prefilter_preserves_boundary_rows(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from loopx.control_plane.runtime import promotion_readiness as readiness

    monkeypatch.setattr(readiness, "_PREFILTER_CHUNK_BYTES", 64)
    index_path = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    index_path.parent.mkdir(parents=True)
    escaped_cls = r"\u0063" + PROMOTION_READINESS_CLASSIFICATION[1:]
    filler = json.dumps(
        {
            "classification": "validated_progress",
            "generated_at": "2026-03-01T00:00:00Z",
            "recommended_action": "non-ascii-summary-\u4e2d\u6587-" + ("a" * 80),
        },
        ensure_ascii=False,
    )
    literal_match = json.dumps(
        {
            "classification": PROMOTION_READINESS_CLASSIFICATION,
            "generated_at": "2026-03-02T00:00:00Z",
            "recommended_action": "Boundary literal match",
        }
    )
    escaped_match = (
        f'{{"classification":"{escaped_cls}",'
        f'"generated_at":"2026-03-03T00:00:00Z",'
        f'"recommended_action":"Boundary escaped match"}}'
    )
    index_path.write_text(
        "\n".join([filler, filler, literal_match, filler, escaped_match]) + "\n",
        encoding="utf-8",
    )

    result = latest_promotion_readiness_event(tmp_path)
    assert result["available"] is True
    assert result["source"] == "runtime_release_ledger"
    assert result["generated_at"] == "2026-03-03T00:00:00Z"
    assert result["recommended_action"] == "Boundary escaped match"


@pytest.mark.parametrize("extra", [set(), {"second_token"}])
def test_promotion_scan_skips_unrelated_unicode_but_keeps_escaped_tokens(
    tmp_path: Path, monkeypatch, extra: set[str],
) -> None:
    from loopx.control_plane.runtime import promotion_readiness as readiness

    token = PROMOTION_READINESS_CLASSIFICATION
    index = tmp_path / "index.jsonl"
    unrelated = json.dumps({"classification": "progress", "summary": "进入下一步"})
    escaped = "".join(f"\\u{ord(char):04X}" for char in token)
    rows = [
        unrelated,
        '{"classification":"' + escaped + '","sequence":1}',
        '{"classification":"other","summary":"' + token + '"}',
        '{"classification":"' + token + '","sequence":2}',
        '{"classification":"' + token + '"',
    ]
    index.write_text("\n".join(rows), encoding="utf-8")

    decoded: list[str] = []
    loads = json.loads

    def observe(line: str | bytes):
        decoded.append(
            line.decode("utf-8").rstrip() if isinstance(line, bytes) else line.rstrip()
        )
        return loads(line)

    monkeypatch.setattr(readiness.json, "loads", observe)
    matches = list(readiness._promotion_readiness_rows(index, {token} | extra))
    assert [row["sequence"] for row in matches] == [1, 2]
    # The unrelated row is never decoded. Both candidate rows are decoded once,
    # and the truncated JSON is also decoded once before JSONDecodeError skips it.
    assert decoded == [rows[1], rows[2], rows[3], rows[4]]


@pytest.mark.parametrize("classifications", [{"validated_progress"}, {"验证"}])
def test_promotion_readiness_reader_preserves_invalid_utf8_failure(
    tmp_path: Path,
    monkeypatch,
    classifications: set[str],
) -> None:
    from loopx.control_plane.runtime import promotion_readiness as readiness

    monkeypatch.setattr(readiness, "_PREFILTER_CHUNK_BYTES", 64)
    index_path = tmp_path / PROMOTION_READINESS_RUNTIME_INDEX
    index_path.parent.mkdir(parents=True)
    index_path.write_bytes(
        b'{"classification":"progress","summary":"ok"}\n'
        b'{"classification":"progress","summary":"\xff"}\n'
    )

    with pytest.raises(UnicodeDecodeError):
        list(readiness._promotion_readiness_rows(index_path, classifications))
