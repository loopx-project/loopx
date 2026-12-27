"""Auto-derived Goals recover across title-derivation upgrades while explicit titles keep exact request matching (#10702).

``start-goal --execute`` folds the display name into the first Turn's identity
digest (``creation_operation_id``) and every recovery recomputes that digest
against the registered creation record:

- A Goal created under the pre-#10702 132-character auto-derived default title
  still replays and recovers from its original unflagged request on the current
  version.
- A Goal created with an explicit ``--display-name`` keeps exact request
  matching: omitting ``--display-name`` (or supplying a different title) on
  plain replay or ``--retry-failed-turn`` is rejected before the independent
  verifier runs (0 checker invocations), while replaying or retrying with the
  original explicit ``--display-name`` succeeds.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.cli_commands.start_goal_managed import (
    _resolve_first_turn_identity,
    _start_operation_id,
)
from loopx.control_plane.projects.identity import (
    derive_goal_display_name,
    legacy_derive_goal_display_name,
)
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from tests.test_core_distribution import HOST_SOURCE, VALIDATOR_SOURCE

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, "start-goal-title-rt-"):
        yield
OBJECTIVE = (
    "Produce and independently check the first quarterly report. "
    "Then archive the intermediate artifacts under the shared review folder."
)
EXPLICIT_TITLE = "Ops Rotation Handbook"
LEGACY_CLI_DRIVER = (
    "import sys, loopx.control_plane.projects.identity as identity, "
    "loopx.cli_commands.start_goal_managed as managed; "
    "managed.derive_goal_display_name = identity.legacy_derive_goal_display_name; "
    "from loopx.cli import main; raise SystemExit(main())"
)


def _old_default_title(objective: str) -> str | None:
    """The pre-#10702 default: a public-safe 132-character raw truncation."""

    return legacy_derive_goal_display_name(objective)


def _run(
    arguments: list[str], *, expected: int = 0, legacy_derivation: bool = False,
) -> dict[str, Any]:
    entrypoint = ["-c", LEGACY_CLI_DRIVER] if legacy_derivation else ["-m", "loopx.cli"]
    command = [sys.executable, *entrypoint, *arguments]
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
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    display_name: str | None,
    legacy_derivation: bool = False,
) -> tuple[Path, dict[str, Any], Path, str]:
    """Create a Goal whose first Turn ran and awaits checker recovery."""

    project = tmp_path / "project"
    project.mkdir()
    checker_source = VALIDATOR_SOURCE.replace("json.load(sys.stdin)",
        "json.load(sys.stdin)\nwith pathlib.Path('checker-invocations').open('a') as f:f.write('checked\\n')")
    checker = project / "independent-check"
    _restore_checker(checker, checker_source)
    creation = _run(
        _start_command(project, checker, display_name=display_name),
        expected=1,
        legacy_derivation=legacy_derivation,
    )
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
        tmp_path, monkeypatch, display_name=None, legacy_derivation=True,
    )
    registered = json.loads(
        (project / ".loopx/registry.json").read_text(encoding="utf-8")
    )["goals"]
    goal = next(row for row in registered if row["id"] == creation["goal_id"])
    assert goal["display_name"] == old_title

    # Restore the checker upfront so any mistaken execution during replay or
    # mismatched retry would record an invocation immediately.
    _restore_checker(checker, checker_source)

    # A different explicit title is a different request: rejected before the
    # verifier runs, leaving the checker untouched.
    wrong = _run(_start_command(project, checker, display_name="A different handbook", retry=True),
        expected=1)
    assert "No matching first Turn" in wrong["error"]
    assert not (project / "checker-invocations").exists()

    # Plain replay of the original unflagged request stays a side-effect-free
    # replay even after upgrading to concise default derivation.
    plain = _run(_start_command(project, checker), expected=1)
    assert plain["replayed"] is True
    assert all(value is False for value in plain["effects"].values())
    assert not (project / "checker-invocations").exists()

    # The original request — no --display-name — recovers through the legacy
    # auto-derived title that creation registered.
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

    _restore_checker(checker, checker_source)

    # Same-version plain replay of the original request stays a no-op.
    plain = _run(_start_command(project, checker), expected=1)
    assert plain["replayed"] is True
    assert all(value is False for value in plain["effects"].values())
    assert not (project / "checker-invocations").exists()

    recovered = _run(_start_command(project, checker, retry=True))
    _assert_recovered(project, creation, recovered)


def test_explicit_title_goal_rejects_omitted_title_and_recovers_with_exact_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project, creation, checker, checker_source = _awaiting_recovery_goal(
        tmp_path, monkeypatch, display_name=EXPLICIT_TITLE, legacy_derivation=True,
    )
    registered = json.loads(
        (project / ".loopx/registry.json").read_text(encoding="utf-8")
    )["goals"]
    goal = next(row for row in registered if row["id"] == creation["goal_id"])
    assert goal["display_name"] == EXPLICIT_TITLE

    # Restore the checker before testing negative cases so any widened title
    # fallback would invoke the checker and fail the 0-invocation assertion.
    _restore_checker(checker, checker_source)

    omitted_replay = _run(_start_command(project, checker), expected=1)
    assert "already connected" in omitted_replay["error"]
    assert not (project / "checker-invocations").exists()

    omitted_retry = _run(_start_command(project, checker, retry=True), expected=1)
    assert "No matching first Turn" in omitted_retry["error"]
    assert not (project / "checker-invocations").exists()

    changed_retry = _run(
        _start_command(project, checker, display_name="A different handbook", retry=True),
        expected=1,
    )
    assert "No matching first Turn" in changed_retry["error"]
    assert not (project / "checker-invocations").exists()
    assert (project / "host-invocations").read_text(encoding="utf-8").splitlines() == ["called"]

    plain_exact = _run(_start_command(project, checker, display_name=EXPLICIT_TITLE), expected=1)
    assert plain_exact["replayed"] is True
    assert all(value is False for value in plain_exact["effects"].values())
    assert not (project / "checker-invocations").exists()

    recovered = _run(_start_command(project, checker, display_name=EXPLICIT_TITLE, retry=True))
    _assert_recovered(project, creation, recovered)


def test_legacy_unregistered_auto_title_recovers_only_for_matching_legacy_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "loopx.cli_commands.start_goal_managed.legacy_derive_goal_display_name",
        lambda _objective: None,
    )
    identity_fields: dict[str, object] = {
        "project": "demo-project",
        "runtime_root": "demo-runtime",
        "goal_id": "demo-goal",
        "agent_id": "local-worker",
        "goal": OBJECTIVE,
        "adapter": ["adapter-bin"],
        "validator": ["checker-bin"],
    }
    legacy_op_id = _start_operation_id(identity_fields, None)
    concise_title = derive_goal_display_name(OBJECTIVE)
    assert concise_title is not None

    resolved_title, resolved_op_id = _resolve_first_turn_identity(
        explicit_display_name=None,
        objective=OBJECTIVE,
        registered_goal={"id": "demo-goal", "creation_operation_id": legacy_op_id},
        identity_fields=identity_fields,
    )
    assert resolved_title is None
    assert resolved_op_id == legacy_op_id

    # A non-matching operation id (such as an explicit-title or connect-created
    # record) never adopts the registered record's identity when --display-name
    # is omitted.
    explicit_op_id = _start_operation_id(identity_fields, EXPLICIT_TITLE)
    rejected_title, rejected_op_id = _resolve_first_turn_identity(
        explicit_display_name=None,
        objective=OBJECTIVE,
        registered_goal={
            "id": "demo-goal",
            "display_name": EXPLICIT_TITLE,
            "creation_operation_id": explicit_op_id,
        },
        identity_fields=identity_fields,
    )
    assert rejected_title == concise_title
    assert rejected_op_id == _start_operation_id(identity_fields, concise_title)
    assert rejected_op_id != explicit_op_id
