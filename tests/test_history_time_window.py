"""Operator run-history windows filter the full index before display limits."""

from __future__ import annotations

import contextlib
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.effect_runtime import restart_effect_runtime


@pytest.fixture(autouse=True, scope="module")
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


@pytest.fixture
def history_source(tmp_path: Path):
    runtime = tmp_path / "runtime"
    index = runtime / "goals" / "sample" / "runs" / "index.jsonl"
    index.parent.mkdir(parents=True)
    rows = [
        ("older", "2026-05-31T23:59:59Z", "worker"),
        ("start", "2026-06-01T08:00:00+08:00", "worker"),
        ("inside", "2026-06-01T12:00:00Z", "worker"),
        ("peer", "2026-06-01T13:00:00Z", "peer"),
        ("end", "2026-06-02T00:00:00Z", "worker"),
        ("newer", "2026-06-03T00:00:00Z", "worker"),
        ("undated", "unknown", "worker"),
    ]
    index.write_text(
        "".join(
            json.dumps(
                {
                    "run_id": name,
                    "goal_id": "sample",
                    "generated_at": stamp,
                    "agent_id": agent,
                    "classification": name,
                }
            )
            + "\n"
            for name, stamp, agent in rows
        ),
        encoding="utf-8",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(runtime),
                "goals": [],
                "projects": [],
            }
        ),
        encoding="utf-8",
    )
    return registry, index


def run_history(source, *args, markdown=False, via_subprocess: bool = False):
    registry, index = source
    original = index.read_bytes()
    cli_args = [
        "--registry",
        str(registry),
        "--format",
        "markdown" if markdown else "json",
        "history",
        *args,
    ]
    if via_subprocess:
        result = subprocess.run(
            [sys.executable, "-m", "loopx.cli", *cli_args],
            text=True,
            capture_output=True,
            timeout=60,
            env={**os.environ, "LOOPX_USAGE_PING": "0"},
        )
    else:
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        old_ping = os.environ.get("LOOPX_USAGE_PING")
        try:
            os.environ["LOOPX_USAGE_PING"] = "0"
            with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
                try:
                    code = cli_main(cli_args)
                    returncode = 0 if code is None else int(code)
                except SystemExit as exc:
                    if exc.code is None:
                        returncode = 0
                    elif isinstance(exc.code, int):
                        returncode = exc.code
                    else:
                        stderr_buf.write(str(exc.code) + "\n")
                        returncode = 1
        finally:
            if old_ping is None:
                os.environ.pop("LOOPX_USAGE_PING", None)
            else:
                os.environ["LOOPX_USAGE_PING"] = old_ping
        result = subprocess.CompletedProcess(
            args=["loopx", *cli_args],
            returncode=returncode,
            stdout=stdout_buf.getvalue(),
            stderr=stderr_buf.getvalue(),
        )
    assert index.read_bytes() == original
    return result, result.stdout if markdown else json.loads(result.stdout)


def test_cli_window_precedes_limit_and_combines_with_agent(history_source):
    result, payload = run_history(
        history_source,
        "--goal-id",
        "sample",
        "--agent-id",
        "worker",
        "--since",
        "2026-06-01",
        "--until",
        "2026-06-02",
        "--limit",
        "1",
        via_subprocess=True,
    )
    assert result.returncode == 0, result.stderr
    assert [run["classification"] for run in payload["runs"]] == ["inside"]
    assert payload["run_count"] == 2
    assert payload["goals"][0]["unique_runs"] == 2
    assert payload["time_filter"] == {
        "since_inclusive": "2026-06-01T00:00:00+00:00",
        "until_exclusive": "2026-06-02T00:00:00+00:00",
        "excluded_undated_runs": 1,
        "quota_scope": "all_goal_runs",
    }


def test_cli_boundaries_offsets_and_default_parity(history_source):
    _, payload = run_history(
        history_source,
        "--since",
        "2026-06-01T02:00:00+02:00",
        "--until",
        "2026-06-02T02:00:00+02:00",
    )
    assert [r["classification"] for r in payload["runs"]] == ["peer", "inside", "start"]
    _, unfiltered = run_history(history_source, "--limit", "20")
    assert unfiltered["run_count"] == 7
    assert "time_filter" not in unfiltered
    _, empty = run_history(history_source, "--since", "2027-01-01")
    assert empty["runs"] == [] and empty["run_count"] == 0
    assert empty["time_filter"]["excluded_undated_runs"] == 1


@pytest.mark.parametrize(
    "args",
    [
        ["--since", "not-a-date"],
        ["--until", ""],
        ["--since", "2026-06-02", "--until", "2026-06-01"],
        ["--since", "2026-06-01", "--until", "2026-06-01"],
        ["inspect-index-duplicates", "--since", "2026-06-01"],
        ["--evidence-ref", "sample", "--until", "2026-06-01"],
    ],
)
def test_cli_rejects_invalid_or_ambiguous_windows(history_source, args):
    result, payload = run_history(history_source, *args)
    assert result.returncode != 0
    assert payload["ok"] is False and payload["error"]


def test_markdown_discloses_window_and_undated_exclusion(history_source):
    result, output = run_history(history_source, "--until", "2026-06-02", markdown=True)
    assert result.returncode == 0
    assert "until (exclusive)" in output
    assert "excluded undated runs: 1" in output
    assert "Quota accounting remains Goal-wide" in output


def test_window_does_not_hide_goal_wide_quota_integrity(history_source):
    from loopx.control_plane.quota.ledger_readback import (
        QUOTA_SLOT_SPENT_CLASSIFICATION,
    )

    registry, index = history_source
    data = json.loads(registry.read_text())
    data["goals"] = [{"id": "sample", "repo": str(registry.parent)}]
    registry.write_text(json.dumps(data))
    # A recent spend without its required readback must stay an integrity
    # warning even when the operator is inspecting an older history window.
    with index.open("a") as handle:
        handle.write(
            json.dumps(
                {
                    "goal_id": "sample",
                    "agent_id": "peer",
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "classification": QUOTA_SLOT_SPENT_CLASSIFICATION,
                }
            )
            + "\n"
        )
    result, full = run_history(history_source)
    assert result.returncode == 0, result.stderr
    quota = full["goals"][0]["quota"]
    assert quota["unreadable_event_count"] == 1
    result, filtered = run_history(
        history_source,
        "--goal-id",
        "sample",
        "--agent-id",
        "worker",
        "--since",
        "2026-06-01",
        "--until",
        "2026-06-02",
    )
    assert result.returncode == 0, result.stderr
    assert filtered["goals"][0]["quota"] == quota


@pytest.mark.parametrize("agent_args", [[], ["--agent-id", "worker"]])
def test_window_does_not_reactivate_superseded_retries(history_source, agent_args):
    _, index = history_source
    now = datetime.now(timezone.utc)
    due = (now + timedelta(minutes=5)).isoformat()
    rows = []
    for name, minutes, todo in [
        ("old-block", 8, "todo_current001"),
        ("still-waiting", 6, "todo_current002"),
        ("outside-window", 12, "todo_current003"),
    ]:
        stamp = (now - timedelta(minutes=minutes)).isoformat()
        rows.append(
            {
                "goal_id": "sample",
                "agent_id": "worker",
                "todo_id": todo,
                "generated_at": stamp,
                "classification": name,
                "turn_instance_id": name,
                "delivery_outcome": "outcome_gap",
                "progress_observation": {"result_class": "blocked"},
                "blocked_retry": {
                    "schema_version": "quota_blocked_retry_v0",
                    "source": "turn_settlement",
                    "todo_id": todo,
                    "resume_when": "resume_at:" + due,
                    "observed_at": stamp,
                    "due_at": due,
                },
            }
        )
    rows.append(
        {
            "goal_id": "sample",
            "agent_id": "worker",
            "todo_id": "todo_current001",
            "generated_at": (now - timedelta(minutes=1)).isoformat(),
            "classification": "later-progress",
            "delivery_outcome": "outcome_progress",
            "progress_observation": {"result_class": "advanced"},
        }
    )
    index.write_text("".join(json.dumps(row) + "\n" for row in rows))
    _, full = run_history(history_source, "--goal-id", "sample", *agent_args)

    def retries(payload):
        return [
            r["classification"]
            for r in payload["goals"][0]["semantic_history"][
                "active_blocked_retry_runs"
            ]
        ]

    assert retries(full) == ["still-waiting", "outside-window"]
    window = [
        "--goal-id",
        "sample",
        *agent_args,
        "--since",
        (now - timedelta(minutes=10)).isoformat(),
        "--until",
        (now - timedelta(minutes=5)).isoformat(),
    ]
    result, filtered = run_history(history_source, *window)
    assert result.returncode == 0, result.stderr
    assert [r["classification"] for r in filtered["runs"]] == [
        "still-waiting",
        "old-block",
    ]
    assert retries(filtered) == ["still-waiting"]
    _, limited = run_history(history_source, *window, "--limit", "1")
    assert retries(limited) == ["still-waiting"]
