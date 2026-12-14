"""Real-CLI validation regressions for `loopx reward-memory`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.reward_memory import cli as reward_memory_cli


ROOT = Path(__file__).resolve().parents[2]


def _run(
    tmp_path: Path,
    *args: str,
    output_format: str = "json",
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
            output_format,
            "reward-memory",
            *args,
        ],
        cwd=ROOT,
        env={**os.environ, "LOOPX_USAGE_PING": "0", **(env_extra or {})},
        capture_output=True,
        text=True,
        check=False,
        timeout=45,
    )


@pytest.mark.parametrize(
    "subcommand,extra",
    [
        ("ingest-event", ()),
        ("dogfood-evaluate", ()),
        ("utility-project", ()),
        ("utility-reduce", ()),
        (
            "operator-control",
            ("--action", "retire", "--control-ref", "ctrl-1", "--reasoning-summary", "done"),
        ),
    ],
)
def test_input_path_validation_fails_closed_across_all_input_subcommands(
    tmp_path: Path, subcommand: str, extra: tuple[str, ...],
) -> None:
    existing_file = tmp_path / "regular.txt"
    existing_file.write_text("hi", encoding="utf-8")
    broken_link = tmp_path / "broken.json"
    broken_link.symlink_to(tmp_path / "missing-target.json")
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    non_object = tmp_path / "array.json"
    non_object.write_text("[]", encoding="utf-8")

    cases = [
        ("", "non-empty file path"),
        ("   ", "non-empty file path"),
        (str(tmp_path / "missing.json"), "does not exist"),
        (str(tmp_path), "file, not a directory"),
        (str(broken_link), "broken symlink"),
        (str(existing_file / "child.json"), "non-directory parent"),
        (str(broken_link / "child.json"), "broken symlink parent"),
        (str(bad_utf8), "valid UTF-8 JSON"),
        (str(non_object), "one object"),
    ]
    if os.name != "nt":
        cases.append(("~loopx-missing-account/input.json", "home directory"))

    for raw_path, expected in cases:
        res = _run(tmp_path, subcommand, "--input", raw_path, *extra)
        assert res.returncode == 2, (subcommand, raw_path, res.stdout, res.stderr)
        assert "Traceback" not in res.stderr
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "reward_memory_error_v0"
        assert payload["status"] == "invalid_request"
        assert expected in payload["error"]
        assert str(tmp_path) not in payload["error"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO not supported on this platform")
def test_load_json_object_rejects_fifo_and_bounds_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    fifo = tmp_path / "input.json"
    os.mkfifo(fifo)
    with pytest.raises(ValueError, match="regular file"):
        reward_memory_cli._load_json_object(str(fifo))

    oversized = tmp_path / "large.json"
    oversized.write_text(" " * 64, encoding="utf-8")
    monkeypatch.setattr(reward_memory_cli, "MAX_INPUT_BYTES", 16)
    with pytest.raises(ValueError, match="16 MiB limit"):
        reward_memory_cli._load_json_object(str(oversized))


def test_markdown_error_renders_error_message(tmp_path: Path) -> None:
    res = _run(
        tmp_path,
        "ingest-event",
        "--input",
        str(tmp_path / "missing.json"),
        output_format="markdown",
    )
    assert res.returncode == 2
    assert "invalid_request" in res.stdout
    assert "- error: `--input does not exist`" in res.stdout
    assert "Traceback" not in res.stderr


def test_ingest_event_and_experiment_status_reject_blank_route_flags(tmp_path: Path) -> None:
    fixture = ROOT / "examples" / "fixtures" / "reward-memory-ingest-event.public.json"
    for extra in (
        ("--goal-id", ""),
        ("--agent-id", ""),
        ("--goal-id", "", "--agent-id", ""),
        ("--goal-id", "   ", "--agent-id", "agent-1"),
        ("--goal-id", "goal-1", "--agent-id", "   "),
    ):
        res = _run(tmp_path, "ingest-event", "--input", str(fixture), *extra)
        assert res.returncode == 2, (extra, res.stdout, res.stderr)
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert "non-empty text" in payload["error"]

    for extra in (
        ("--goal-id", "", "--agent-id", "agent-1"),
        ("--goal-id", "goal-1", "--agent-id", "   "),
    ):
        res = _run(tmp_path, "experiment-status", *extra)
        assert res.returncode == 2, (extra, res.stdout, res.stderr)
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert "non-empty text" in payload["error"]


def test_operator_control_rejects_blank_flags_and_retire_edited_summary(tmp_path: Path) -> None:
    sample = tmp_path / "sample.json"
    sample.write_text(json.dumps({}), encoding="utf-8")
    cases = [
        (
            ["--action", "edit", "--control-ref", "", "--reasoning-summary", "ok"],
            "--control-ref",
        ),
        (
            ["--action", "edit", "--control-ref", "ctrl-1", "--reasoning-summary", "   "],
            "--reasoning-summary",
        ),
        (
            [
                "--action", "edit", "--control-ref", "ctrl-1",
                "--reasoning-summary", "ok", "--edited-content-summary", "",
            ],
            "--edited-content-summary",
        ),
        (
            [
                "--action", "retire", "--control-ref", "ctrl-1",
                "--reasoning-summary", "ok", "--edited-content-summary", "new text",
            ],
            "only supported when --action is edit",
        ),
    ]
    for extra, expected in cases:
        res = _run(tmp_path, "operator-control", "--input", str(sample), *extra)
        assert res.returncode == 2, (extra, res.stdout, res.stderr)
        payload = json.loads(res.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]


def test_ingest_event_supports_utf8_bom_and_tilde_home_expansion(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    fixture_text = (
        ROOT / "examples" / "fixtures" / "reward-memory-ingest-event.public.json"
    ).read_text(encoding="utf-8")
    (fake_home / "event.json").write_bytes(b"\xef\xbb\xbf" + fixture_text.encode("utf-8"))
    res = _run(
        tmp_path,
        "ingest-event",
        "--input",
        "~/event.json",
        env_extra={"HOME": str(fake_home), "USERPROFILE": str(fake_home)},
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True
