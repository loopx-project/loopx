"""Regression tests for goal-amendment-proposal CLI validation and runtime-root anchoring."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import initialize_canonical_source_fixture
from loopx.cli import main as cli_main
from loopx.cli_commands.goal_amendment_proposal import admit_goal_amendment_proposal
from loopx.control_plane.projects.registry_codec import (
    source_session_registry_transaction,
)
from tests.control_plane.test_goal_amendment_proposal import (
    AGENTS,
    GOAL_ID,
    _append_runs,
    _default_todo_specs,
    _goal_state_text,
    _proposal,
    _stall_runs,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli_subprocess(
    argv: list[str], *, cwd: Path
) -> tuple[int, dict[str, Any], str]:
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *argv],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    assert "Traceback" not in proc.stderr, proc.stderr
    assert "Traceback" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _write_relative_runtime_fixture(
    root: Path, *, runtime_rel: str = ".loopx-runtime"
) -> dict[str, Path]:
    project = root / "project"
    runtime = project / runtime_rel
    state_relative = Path(".codex") / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    state_file = project / state_relative
    state_file.parent.mkdir(parents=True)
    state_file.write_text(_goal_state_text(_default_todo_specs()), encoding="utf-8")

    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": runtime_rel,
                "goals": [
                    {
                        "id": GOAL_ID,
                        "domain": "shared-goal-alignment-stage2",
                        "status": "active",
                        "repo": str(project),
                        "state_file": str(state_relative),
                        "quota": {"compute": 1.0, "window_hours": 24},
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": list(AGENTS),
                        },
                    }
                ],
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    paths = {
        "project": project,
        "runtime": runtime,
        "registry": registry,
        "state_file": state_file,
    }
    _append_runs(paths, _stall_runs())
    initialize_canonical_source_fixture(
        runtime, GOAL_ID, state_path=state_file, provider="sqlite"
    )
    return paths


def test_foreign_cwd_relative_common_runtime_root_submit_and_list(
    tmp_path: Path,
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    proposal = _proposal(paths)
    proposal_json = tmp_path / "proposal.json"
    proposal_json.write_text(json.dumps(proposal), encoding="utf-8")

    foreign_submit = tmp_path / "foreign-submit"
    foreign_list = tmp_path / "foreign-list"
    foreign_submit.mkdir()
    foreign_list.mkdir()

    submit_rc, submit_payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-amendment-proposal",
            "--proposal-json",
            str(proposal_json),
        ],
        cwd=foreign_submit,
    )
    assert submit_rc == 0
    assert submit_payload["ok"] is True
    assert submit_payload["admission"] == "admitted"
    assert not (foreign_submit / ".loopx-runtime").exists()

    journal = (
        paths["runtime"] / "goals" / GOAL_ID / "amendment-proposals" / "journal.jsonl"
    )
    assert journal.is_file()

    list_rc, list_payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-amendment-proposal",
            "--list",
            "--goal-id",
            GOAL_ID,
        ],
        cwd=foreign_list,
    )
    assert list_rc == 0
    assert list_payload["ok"] is True
    assert list_payload["count"] == 1
    assert list_payload["rows"][0]["proposal_id"] == proposal["proposal_id"]
    assert not (foreign_list / ".loopx-runtime").exists()


def test_foreign_cwd_relative_cli_runtime_root_override_anchors_to_project(
    tmp_path: Path,
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path, runtime_rel=".custom-runtime")
    registry_data = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_data.pop("common_runtime_root")
    paths["registry"].write_text(json.dumps(registry_data), encoding="utf-8")

    proposal = _proposal(paths)
    proposal_json = tmp_path / "proposal.json"
    proposal_json.write_text(json.dumps(proposal), encoding="utf-8")

    foreign = tmp_path / "foreign-override"
    foreign.mkdir()

    submit_rc, submit_payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "--runtime-root",
            ".custom-runtime",
            "goal-amendment-proposal",
            "--proposal-json",
            str(proposal_json),
        ],
        cwd=foreign,
    )
    assert submit_rc == 0
    assert submit_payload["ok"] is True
    assert not (foreign / ".custom-runtime").exists()

    list_rc, list_payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "--runtime-root",
            ".custom-runtime",
            "goal-amendment-proposal",
            "--list",
            "--goal-id",
            GOAL_ID,
        ],
        cwd=foreign,
    )
    assert list_rc == 0
    assert list_payload["ok"] is True
    assert list_payload["count"] == 1
    assert list_payload["rows"][0]["proposal_id"] == proposal["proposal_id"]
    assert not (foreign / ".custom-runtime").exists()


def test_admit_goal_amendment_proposal_anchors_relative_roots_in_foreign_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    proposal = _proposal(paths)
    foreign = tmp_path / "foreign-python"
    foreign.mkdir()
    monkeypatch.chdir(foreign)

    record = admit_goal_amendment_proposal(
        proposal=proposal,
        project=paths["project"],
        registry_path=paths["registry"],
    )
    assert record["admission"] == "admitted"
    assert not (foreign / ".loopx-runtime").exists()
    journal = (
        paths["runtime"] / "goals" / GOAL_ID / "amendment-proposals" / "journal.jsonl"
    )
    assert journal.is_file()


def test_list_and_proposal_json_are_mutually_exclusive(tmp_path: Path) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    proposal_json = tmp_path / "proposal.json"
    proposal_json.write_text(json.dumps(_proposal(paths)), encoding="utf-8")

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-amendment-proposal",
            "--list",
            "--goal-id",
            GOAL_ID,
            "--proposal-json",
            str(proposal_json),
        ],
        cwd=paths["project"],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "mutually exclusive" in payload["error"]
    journal = (
        paths["runtime"] / "goals" / GOAL_ID / "amendment-proposals" / "journal.jsonl"
    )
    assert not journal.exists()


@pytest.mark.parametrize(
    "bad_common_runtime_root",
    ["", "   ", 12345, ["bad"], {"path": ".loopx-runtime"}],
)
def test_invalid_common_runtime_root_fails_closed(
    tmp_path: Path, bad_common_runtime_root: Any
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    registry_data = json.loads(paths["registry"].read_text(encoding="utf-8"))
    registry_data["common_runtime_root"] = bad_common_runtime_root
    paths["registry"].write_text(json.dumps(registry_data), encoding="utf-8")

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(paths["registry"]),
            "goal-amendment-proposal",
            "--list",
            "--goal-id",
            GOAL_ID,
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


@pytest.mark.parametrize(
    ("flag", "value", "extra_args"),
    [
        ("--runtime-root", "", ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID]),
        ("--runtime-root", "   ", ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID]),
        ("--goal-id", "", ["goal-amendment-proposal", "--list"]),
        ("--goal-id", "   ", ["goal-amendment-proposal", "--list"]),
        ("--proposal-json", "", ["goal-amendment-proposal"]),
        ("--proposal-json", "   ", ["goal-amendment-proposal"]),
        ("--project", "", ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID]),
        ("--project", "   ", ["goal-amendment-proposal", "--list", "--goal-id", GOAL_ID]),
        ("--governed", "", ["goal-amendment-proposal", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--governed", "   ", ["goal-amendment-proposal", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--goal-instance-id", "", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID]),
        ("--goal-instance-id", "   ", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID]),
        ("--agent-id", "", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--agent-id", "   ", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--operation-id", "", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--operation-id", "   ", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--request-json", "", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
        ("--request-json", "   ", ["goal-amendment-proposal", "--governed", "inspect", "--goal-id", GOAL_ID, "--goal-instance-id", "gi_1"]),
    ],
)
def test_blank_cli_flags_fail_closed(
    tmp_path: Path, flag: str, value: str, extra_args: list[str]
) -> None:
    paths = _write_relative_runtime_fixture(tmp_path)
    if flag == "--runtime-root":
        argv = ["--format", "json", "--registry", str(paths["registry"]), flag, value, *extra_args]
    else:
        argv = ["--format", "json", "--registry", str(paths["registry"]), *extra_args, flag, value]

    rc, payload, _ = _run_cli_subprocess(argv, cwd=paths["project"])
    assert rc == 1
    assert payload["ok"] is False
    assert flag in payload["error"]
    assert "empty or whitespace-only" in payload["error"]


@pytest.mark.parametrize("kind", ["malformed", "directory"])
def test_unreadable_registry_returns_structured_json_error(
    tmp_path: Path, kind: str
) -> None:
    bad_registry = tmp_path / ("bad-dir" if kind == "directory" else "bad.json")
    if kind == "directory":
        bad_registry.mkdir()
    else:
        bad_registry.write_text("{not valid json", encoding="utf-8")

    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(bad_registry),
            "goal-amendment-proposal",
            "--list",
            "--goal-id",
            GOAL_ID,
        ],
        cwd=tmp_path,
    )
    assert rc == 1
    assert payload["ok"] is False
    assert "goal registry is unreadable" in payload["error"]


def test_governed_relative_common_runtime_root_anchors_in_foreign_cwd(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    runtime_rel = ".loopx-runtime"
    runtime = project / runtime_rel

    assert (
        cli_main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "project",
                "register",
                "--project-id",
                "amendment-rel-project",
                "--project-kind",
                "work",
                "--knowledge-root",
                str(project),
                "--goal-id",
                "amendment-rel-goal",
                "--objective",
                "Verify relative runtime root anchoring",
                "--non-goal",
                "No remote changes",
                "--acceptance",
                "Independent validation passes",
                "--next-effect",
                "Inspect the current contract",
                "--stop-condition",
                "Stop when inactive",
                "--goal-instance-profile",
                "source_session_v1",
                "--operation-id",
                "create-rel-goal",
                "--registered-agent",
                "agent-a",
                "--canonical-storage",
                "file",
            ]
        )
        == 0
    )
    created = json.loads(capsys.readouterr().out)
    goal_ref = created["goal_ref"]

    # Rewrite common_runtime_root to a project-relative path.
    with source_session_registry_transaction(registry, operation="test") as tx:
        payload_copy = tx.payload_copy()
        payload_copy["common_runtime_root"] = runtime_rel
        tx.commit(payload_copy)

    foreign = tmp_path / "foreign-governed"
    foreign.mkdir()

    # 1) Relative common_runtime_root without --runtime-root from foreign CWD.
    rc, payload, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "goal-amendment-proposal",
            "--governed",
            "inspect",
            "--goal-id",
            goal_ref["goal_id"],
            "--goal-instance-id",
            goal_ref["goal_instance_id"],
            "--agent-id",
            "agent-a",
        ],
        cwd=foreign,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert not (foreign / runtime_rel).exists()

    # 2) Matching relative --runtime-root from foreign CWD also succeeds.
    rc_match, payload_match, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            runtime_rel,
            "goal-amendment-proposal",
            "--governed",
            "inspect",
            "--goal-id",
            goal_ref["goal_id"],
            "--goal-instance-id",
            goal_ref["goal_instance_id"],
            "--agent-id",
            "agent-a",
        ],
        cwd=foreign,
    )
    assert rc_match == 0, payload_match
    assert payload_match["ok"] is True
    assert not (foreign / runtime_rel).exists()

    # 3) Mismatched relative --runtime-root fails closed.
    rc_mismatch, payload_mismatch, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            ".other-runtime",
            "goal-amendment-proposal",
            "--governed",
            "inspect",
            "--goal-id",
            goal_ref["goal_id"],
            "--goal-instance-id",
            goal_ref["goal_instance_id"],
            "--agent-id",
            "agent-a",
        ],
        cwd=foreign,
    )
    assert rc_mismatch == 1
    assert payload_mismatch["ok"] is False
    assert "does not match source Goal routing" in payload_mismatch["error"]

    # 4) Whitespace-only common_runtime_root fails closed.
    with source_session_registry_transaction(registry, operation="test") as tx:
        payload_copy = tx.payload_copy()
        payload_copy["common_runtime_root"] = "   "
        tx.commit(payload_copy)
    rc_ws, payload_ws, _ = _run_cli_subprocess(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "goal-amendment-proposal",
            "--governed",
            "inspect",
            "--goal-id",
            goal_ref["goal_id"],
            "--goal-instance-id",
            goal_ref["goal_instance_id"],
            "--agent-id",
            "agent-a",
        ],
        cwd=foreign,
    )
    assert rc_ws == 1
    assert payload_ws["ok"] is False
    assert "configured runtime root" in payload_ws["error"]
