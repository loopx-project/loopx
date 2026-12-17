"""Real-CLI input and path validation regressions for `loopx content-ops`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.content_ops import cli as content_ops_cli
from loopx.capabilities.content_ops import media_cli


ROOT = Path(__file__).resolve().parents[2]


def _run(
    tmp_path: Path,
    *args: str,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--registry",
            str(tmp_path / "registry.json"),
            "--runtime-root",
            str(tmp_path / "runtime"),
            "--format",
            "json",
            "content-ops",
            *args,
        ],
        cwd=ROOT,
        env={**os.environ, "LOOPX_USAGE_PING": "0", **(env_extra or {})},
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )


def test_queue_status_fails_closed_on_invalid_file_inputs_and_respects_max_bytes(
    tmp_path: Path,
) -> None:
    existing_file = tmp_path / "plain.txt"
    existing_file.write_text("hi", encoding="utf-8")
    broken_link = tmp_path / "broken.json"
    broken_link.symlink_to(tmp_path / "missing.json")
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    non_object = tmp_path / "array.json"
    non_object.write_text("[]", encoding="utf-8")

    cases = [
        (["--item-json", ""], "non-empty file path"),
        (["--item-json", "   "], "non-empty file path"),
        (["--item-json", str(tmp_path / "missing.json")], "does not exist"),
        (["--item-json", str(tmp_path)], "file, not a directory"),
        (["--item-json", str(broken_link)], "broken symlink"),
        (["--item-json", str(existing_file / "child.json")], "non-directory parent"),
        (["--item-json", str(broken_link / "child.json")], "broken symlink parent"),
        (["--item-json", str(bad_utf8)], "valid UTF-8 JSON"),
        (["--item-json", str(non_object)], "JSON object"),
    ]
    if os.name != "nt":
        cases.append((["--item-json", "~loopx-missing-account/item.json"], "home directory"))

    for extra, expected in cases:
        res = _run(tmp_path, "queue-status", *extra)
        assert res.returncode == 1, (extra, res.stdout, res.stderr)
        assert "Traceback" not in res.stderr
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert payload["mode"] == "content-ops"
        assert "--item-json" in payload["error"]
        assert expected in payload["error"]
        assert str(tmp_path) not in payload["error"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO not supported on this platform")
def test_fifo_inputs_are_rejected_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "stream.json"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="regular file"):
        content_ops_cli._load_json_object(str(fifo), 1024, flag="--item-json")
    with pytest.raises(ValueError, match="regular file"):
        media_cli._load_plan_json(str(fifo), label="Composition plan")


def test_reference_fails_closed_on_blank_input_output_and_invalid_targets(
    tmp_path: Path,
) -> None:
    library = tmp_path / "library.json"
    library.write_text(json.dumps({"schema_version": "content_reference_library_v0", "items": []}), encoding="utf-8")
    existing_file = tmp_path / "blocker.txt"
    existing_file.write_text("file", encoding="utf-8")
    broken_link = tmp_path / "broken-out.json"
    broken_link.symlink_to(tmp_path / "missing-out.json")

    bad_cases = [
        (["search", "--library-json", str(library), "--input-json", ""], "--input-json"),
        (["search", "--library-json", str(library), "--output-json", ""], "--output-json"),
        (["search", "--library-json", str(library), "--output-json", str(tmp_path)], "file, not a directory"),
        (["search", "--library-json", str(library), "--output-json", str(existing_file / "out.json")], "non-directory parent"),
        (["search", "--library-json", str(library), "--output-json", str(broken_link)], "broken symlink"),
        (["inventory", "--library-json", str(library), "--goal-id", "   ", "--store-id", "s1", "--observed-at", "2026-12-14T00:00:00Z"], "inventory requires"),
        (["inventory", "--library-json", str(tmp_path / "missing.json"), "--goal-id", "g1", "--store-id", "s1", "--observed-at", "2026-12-14T00:00:00Z"], "does not exist"),
    ]
    if os.name != "nt":
        bad_cases.append(
            (["search", "--library-json", str(library), "--output-json", "~loopx-missing-account/out.json"], "home directory")
        )

    for cmd_args, expected in bad_cases:
        res = _run(tmp_path, "reference", *cmd_args)
        assert res.returncode == 1, (cmd_args, res.stdout, res.stderr)
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]
        assert "Traceback" not in res.stderr


def test_observe_public_handle_and_api_path_count_validation(tmp_path: Path) -> None:
    for bad_timeout in ("0", "-1", "nan", "inf"):
        res = _run(
            tmp_path,
            "observe-public-handle",
            "--url",
            "https://x.com/OpenAI",
            "--source-item-id",
            "src-1",
            "--timeout-seconds",
            bad_timeout,
            "--no-fetch",
        )
        assert res.returncode == 1, (bad_timeout, res.stdout)
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert "--timeout-seconds" in payload["error"]

    for bad_pair, expected in (
        ("=5", "non-empty PATH=COUNT"),
        ("/v1/a=-1", "non-negative integer"),
        ("/v1/a=abc", "non-negative integer"),
    ):
        res = _run(
            tmp_path,
            "project-chatview-report",
            "--channel-count",
            "1",
            "--recent-record-count",
            "1",
            "--report-count",
            "1",
            "--api-request-count",
            "1",
            "--api-path-count",
            bad_pair,
        )
        assert res.returncode == 1, (bad_pair, res.stdout)
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]


def test_media_prepare_validates_plan_json_and_source_directory(tmp_path: Path) -> None:
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps({}), encoding="utf-8")
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("hi", encoding="utf-8")
    oversized = tmp_path / "big.json"
    oversized.write_text('{"x":"' + ("a" * (256 * 1024 + 32)) + '"}', encoding="utf-8")

    with pytest.raises(ValueError, match="Composition plan exceeds 256 KiB"):
        media_cli._load_plan_json(str(oversized), label="Composition plan")
    with pytest.raises(ValueError, match="must be a directory"):
        media_cli._resolve_source_directory(str(regular_file))
    if os.name != "nt":
        with pytest.raises(ValueError, match="home directory"):
            media_cli._resolve_source_directory("~loopx-missing-account/assets")

    res = _run(
        tmp_path,
        "media",
        "prepare",
        "--goal-id",
        "   ",
        "--plan-json",
        str(plan_file),
        "--source-directory",
        str(tmp_path),
    )
    assert res.returncode == 1
    payload = json.loads(res.stdout)
    assert payload["ok"] is False
    assert "--goal-id" in payload["error"]
