"""Existing Goals recover through the title their creation registered (#10702).

``start-goal --execute`` folds the display name into the first Turn's identity
digest (``creation_operation_id``) and every recovery recomputes that digest
against the registered creation record. The registered record is authoritative:
a Goal created by a version that derived a different default title (the
pre-#10702 public-safe 132-character raw truncation) must still recover from
its original request on the current version, instead of being rejected before
the independent verifier is consulted.

The old version's persisted state is reproduced exactly by creating with an
explicit ``--display-name`` holding the old default title: the digest and the
registry only see the title value, never how it was derived, so that creation
is byte-identical to an old-binary default creation.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.projects.identity import derive_goal_display_name
from loopx.control_plane.runtime.public_safety import public_safe_compact_text
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_core_distribution import HOST_SOURCE, VALIDATOR_SOURCE

REPO_ROOT = Path(__file__).resolve().parents[1]
OBJECTIVE = (
    "Produce and independently check the first quarterly report. "
    "Then archive the intermediate artifacts under the shared review folder."
)
EXPLICIT_TITLE = "Ops Rotation Handbook"


def _old_default_title(objective: str) -> str | None:
    """The pre-#10702 default: a public-safe 132-character raw truncation."""

    return public_safe_compact_text(objective, limit=132)


def _run(arguments: list[str], *, expected: int = 0) -> dict[str, Any]:
    command = [sys.executable, "-m", "loopx.cli", *arguments]
    environment = {**os.environ, "LOOPX_USAGE_PING": "0"}
    environment.pop("PYTHONPATH", None)
    result = subprocess.run(command, cwd=REPO_ROOT, env=environment,
        capture_output=True, text=True, timeout=180)
    assert result.returncode == expected, (result.stdout, result.stderr)
    payload: dict[str, Any] = json.loads(result.stdout)
    return payload


def _start_command(
    project: Path, checker: Path, *, display_name: str | None = None, retry: bool = False,
) -> list[str]:
    parts = HOST_SOURCE.split("json.dump({", 1)
    # The host removes the checker before reporting, so the first run saves a
    # Turn whose independent validation stays inconclusive until the checker
    # is restored — the exact awaiting-recovery shape the review exercised.
    adapter = f"{parts[0]}pathlib.Path({str(checker)!r}).unlink()\njson.dump({{{parts[1]}"
    arguments = [
        "--format", "json", "start-goal", "--project", str(project),
        "--goal-text", OBJECTIVE, "--execute",
        "--host-adapter-command-json", json.dumps([sys.executable, "-I", "-c", adapter]),
        "--validation-command-json", json.dumps([str(checker)]),
    ]
    if display_name is not None:
        arguments += ["--display-name", display_name]
    if retry:
        arguments.append("--retry-failed-turn")
    return arguments


def _restore_checker(checker: Path, source: str) -> None:
    checker.write_text(f"#!{sys.executable}\n{source}")
    checker.chmod(0o700)


def _awaiting_recovery_goal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, display_name: str | None,
) -> tuple[Path, dict[str, Any], Path, str]:
    """Create a Goal whose first Turn ran and awaits checker recovery."""

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    checker_source = VALIDATOR_SOURCE.replace("json.load(sys.stdin)",
        "json.load(sys.stdin)\nwith pathlib.Path('checker-invocations').open('a') as f:f.write('checked\\n')")
    checker = project / "independent-check"
    _restore_checker(checker, checker_source)
    creation = _run(_start_command(project, checker, display_name=display_name), expected=1)
    assert creation["validation"]["status"] == "inconclusive", creation
    assert creation["effects"]["host_invoked"] is True
    assert "--retry-failed-turn" in creation["recommended_action"]
    assert not (project / "checker-invocations").exists()
    return project, creation, checker, checker_source


def _assert_recovered(
    project: Path, creation: dict[str, Any], recovered: dict[str, Any],
) -> None:
    assert recovered["status"] == "committed", recovered
    assert recovered["validation"]["status"] == "passed"
    assert recovered["resume_turn_key"] == creation["resume_turn_key"]
    assert recovered["todo_id"] == creation["todo_id"]
    assert recovered["turn_instance_id"] == creation["turn_instance_id"]
    assert recovered["effects"]["quota_spent"] is True
    assert recovered["effects"]["host_invoked"] is False
    # The saved host result settled without rerunning the worker, and the
    # restored independent checker ran exactly once.
    assert (project / "host-invocations").read_text(encoding="utf-8").splitlines() == ["called"]
    assert (project / "checker-invocations").read_text(encoding="utf-8").splitlines() == ["checked"]


def test_old_default_title_goal_recovers_on_current_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    old_title = _old_default_title(OBJECTIVE)
    assert old_title is not None
    # The version delta is real: the concise default differs from the raw title
    # the creating version registered.
    assert derive_goal_display_name(OBJECTIVE) != old_title

    project, creation, checker, checker_source = _awaiting_recovery_goal(
        tmp_path, monkeypatch, display_name=old_title,
    )
    registered = json.loads(
        (project / ".loopx/registry.json").read_text(encoding="utf-8")
    )["goals"]
    goal = next(row for row in registered if row["id"] == creation["goal_id"])
    assert goal["display_name"] == old_title

    # A different explicit title is a different request: rejected before the
    # verifier runs, leaving the checker untouched.
    wrong = _run(_start_command(project, checker, display_name="A different handbook", retry=True),
        expected=1)
    assert "No matching first Turn" in wrong["error"]
    assert not (project / "checker-invocations").exists()

    # The original request — no --display-name — recovers through the title the
    # creation record registered, not through today's derivation.
    _restore_checker(checker, checker_source)
    recovered = _run(_start_command(project, checker, retry=True))
    _assert_recovered(project, creation, recovered)


def test_candidate_created_goal_replays_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, creation, checker, checker_source = _awaiting_recovery_goal(
        tmp_path, monkeypatch, display_name=None,
    )
    registered = json.loads(
        (project / ".loopx/registry.json").read_text(encoding="utf-8")
    )["goals"]
    goal = next(row for row in registered if row["id"] == creation["goal_id"])
    assert goal["display_name"] == derive_goal_display_name(OBJECTIVE)

    # Same-version plain replay of the original request stays a no-op.
    plain = _run(_start_command(project, checker), expected=1)
    assert plain["replayed"] is True
    assert all(value is False for value in plain["effects"].values())
    assert not (project / "checker-invocations").exists()

    _restore_checker(checker, checker_source)
    recovered = _run(_start_command(project, checker, retry=True))
    _assert_recovered(project, creation, recovered)


def test_explicit_title_goal_recovers_with_the_same_explicit_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, creation, checker, checker_source = _awaiting_recovery_goal(
        tmp_path, monkeypatch, display_name=EXPLICIT_TITLE,
    )
    registered = json.loads(
        (project / ".loopx/registry.json").read_text(encoding="utf-8")
    )["goals"]
    goal = next(row for row in registered if row["id"] == creation["goal_id"])
    assert goal["display_name"] == EXPLICIT_TITLE

    _restore_checker(checker, checker_source)
    recovered = _run(_start_command(project, checker, display_name=EXPLICIT_TITLE, retry=True))
    _assert_recovered(project, creation, recovered)
