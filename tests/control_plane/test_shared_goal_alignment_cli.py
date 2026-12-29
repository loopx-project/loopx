"""CLI tests for read-only shared goal alignment projection.

Verifies ``loopx shared-goal-alignment`` and its ``loopx goal-alignment`` alias:
positive projections, json/markdown format output, unregistered agent reject,
and missing goal/state fail-closed behaviors.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
    promoted_create_fixture,
)
from loopx.cli import main as cli_main

from tests.control_plane.test_shared_goal_alignment import (
    GOAL_ID,
    _default_todo_specs,
    _write_fixture,
)


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(
        tmp_path_factory, prefix="shared-goal-alignment-cli-",
    ):
        yield


def _run_alignment_cli(
    capsys: pytest.CaptureFixture[str],
    registry: Path,
    *argv: str,
) -> tuple[int, dict[str, Any], str]:
    exit_code = cli_main(["--registry", str(registry), *argv])
    captured = capsys.readouterr()
    payload: dict[str, Any] = {}
    if "--format" in argv and "json" in argv:
        payload = json.loads(captured.out)
    return exit_code, payload, captured.out


@pytest.mark.parametrize("command", ["shared-goal-alignment", "goal-alignment"])
def test_unmigrated_alignment_preserves_typed_recovery_without_writes(tmp_path, capsys, command):
    project = tmp_path / "project"
    project.mkdir()
    state = project / "STATE.md"
    state.write_text("# Goal\n\n## Agent Todo\n\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": GOAL_ID, "repo": str(project), "state_file": str(state),
        "coordination": {"registered_agents": ["agent-a"]},
    }]}), encoding="utf-8")
    before = state.read_bytes(), registry.read_bytes()
    code, payload, _ = _run_alignment_cli(capsys, registry, command,
        "--goal-id", GOAL_ID, "--agent-id", "agent-a", "--format", "json")
    assert code == 1 and payload["ok"] is False
    assert payload["error_code"] == "canonical_authority_required"
    assert payload["write_admitted"] is False
    assert payload["legacy_fallback_used"] is False
    assert payload["decision_read_from_provider"] is False
    assert payload["recovery"] == {"action": "migrate_goal_authority", "backup_required": True}
    assert (state.read_bytes(), registry.read_bytes()) == before
    assert not (runtime / "authority").exists()


def test_cli_projects_shared_goal_alignment_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _write_fixture(
        tmp_path,
        todo_specs=_default_todo_specs(),
    )

    exit_code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )

    assert exit_code == 0
    assert payload["ok"] is True
    assert payload["schema_version"] == "shared_goal_alignment_v0"
    assert payload["goal_id"] == GOAL_ID
    assert payload["agent_id"] == "agent-a"
    assert payload["read_only"] is True
    assert payload["source_basis"]["state_event_basis_sequence"] == 0
    assert payload["frontier_basis"]["based_on_state_event_sequence"] is None
    assert payload["frontier_counts"]["current_agent_claimed_advancement_count"] == 1
    assert payload["unclaimed_eligible_work"][0]["todo_id"] == "todo_unclaimed"


def test_cli_projects_shared_goal_alignment_markdown(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _write_fixture(
        tmp_path,
        todo_specs=_default_todo_specs(),
    )

    exit_code, _, stdout = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "markdown",
    )

    assert exit_code == 0
    assert "# LoopX Shared Goal Alignment" in stdout
    assert "- ok: `True`" in stdout
    assert f"- goal_id: `{GOAL_ID}`" in stdout
    assert "- agent_id: `agent-a`" in stdout
    assert "- read_only: `True`" in stdout


def test_cli_alias_goal_alignment(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _write_fixture(
        tmp_path,
        todo_specs=_default_todo_specs(),
    )

    exit_code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )

    assert exit_code == 0
    assert payload["ok"] is True
    assert payload["goal_id"] == GOAL_ID


def test_cli_unregistered_agent_fails_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _write_fixture(
        tmp_path,
        todo_specs=_default_todo_specs(),
    )

    exit_code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-unregistered",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )

    assert exit_code == 1
    assert payload["ok"] is False
    assert "agent is not registered" in payload["error"]


def test_cli_missing_goal_fails_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _write_fixture(
        tmp_path,
        todo_specs=_default_todo_specs(),
    )

    exit_code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        "nonexistent-goal",
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )

    assert exit_code == 1
    assert payload["ok"] is False
    assert "nonexistent-goal" in payload["error"]


def test_cli_missing_display_keeps_canonical_read_only_basis(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    paths = _write_fixture(
        tmp_path,
        todo_specs=_default_todo_specs(),
    )
    paths["state_file"].unlink()

    exit_code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )

    assert exit_code == 0 and payload["ok"] is True
    assert payload["read_only"] is True
    assert payload["source_basis"]["revision_basis"] == "canonical_todo_snapshot"
    assert payload["frontier_counts"]["current_agent_claimed_advancement_count"] == 1
    assert not paths["state_file"].exists()


def test_cli_does_not_use_current_directory_when_registered_state_is_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _write_fixture(tmp_path, todo_specs=_default_todo_specs())
    registry = json.loads(paths["registry"].read_text(encoding="utf-8"))
    goal = next(item for item in registry["goals"] if item["id"] == GOAL_ID)
    goal["repo"] = str(tmp_path / "missing-registered-project")
    paths["registry"].write_text(json.dumps(registry), encoding="utf-8")

    foreign_project = tmp_path / "foreign-project"
    foreign_state = foreign_project / Path(goal["state_file"])
    foreign_state.parent.mkdir(parents=True)
    foreign_state.write_text(
        paths["state_file"].read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    foreign_state.write_text(foreign_state.read_text(encoding="utf-8")
        + "\n- [ ] Foreign-only work\n  <!-- loopx:todo todo_id=todo_foreign_only status=open -->\n", encoding="utf-8")
    foreign_before = foreign_state.read_bytes()
    monkeypatch.chdir(foreign_project)

    exit_code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--format",
        "json",
    )

    assert exit_code == 0 and payload["ok"] is True
    assert payload["read_only"] is True
    assert payload["source_basis"]["revision_basis"] == "canonical_todo_snapshot"
    assert payload["frontier_counts"]["current_agent_claimed_advancement_count"] == 1
    assert "todo_foreign_only" not in json.dumps(payload)
    assert foreign_state.read_bytes() == foreign_before


@pytest.mark.parametrize(
    ("provider", "command"),
    [
        ("file", "shared-goal-alignment"),
        ("sqlite", "shared-goal-alignment"),
        ("sqlite", "goal-alignment"),
    ],
)
def test_cli_preserves_selected_canonical_basis_without_display(tmp_path, capsys, provider, command):
    registry, runtime, state_file = promoted_create_fixture(tmp_path, provider=provider)
    state_file.unlink()
    code, payload, _ = _run_alignment_cli(capsys, registry, command,
        "--goal-id", "goal-a", "--agent-id", "agent-a", "--format", "json")
    assert code == 0, payload
    assert payload["ok"] and payload["read_only"]
    basis = payload["source_basis"]
    assert basis["revision_basis"] == "canonical_todo_snapshot"
    assert basis["todo_basis"]["source_authority"] == f"{provider}_v0"
    assert basis["todo_basis"]["provider_revision"].startswith(f"{provider}:")
    # Independent digest of the fixture's complete empty records, not the output under test.
    from hashlib import sha256
    assert basis["todo_basis"]["records_sha256"] == sha256(b"[]").hexdigest()
    assert payload["frontier_counts"] == {"current_agent_claimed_advancement_count": 0,
        "unclaimed_advancement_count": 0, "other_agent_claimed_advancement_count": 0}
    assert payload["frontier_basis"] == {"basis_source": "unbound",
        "based_on_state_event_sequence": None, "last_agent_event_id": None}
    assert not state_file.exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("fmt", ["json", "markdown"])
def test_cli_surfaces_peer_frontiers_and_collaboration_opportunities(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], fmt: str, provider: str
) -> None:
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.control_plane.test_shared_goal_alignment import _canonical_record

    paths = _write_fixture(tmp_path, todo_specs=[], canonical=False)
    todos = [
        _canonical_record(
            todo_id="todo_verify",
            text="[P0] Verify peer PR",
            status="open",
            task_class="advancement_task",
            action_kind="verify",
            task_domain="control_plane",
            claimed_by="agent-a",
            priority="P0",
            index=1,
        ),
        _canonical_record(
            todo_id="todo_slim",
            text="[P0] Simplify /srv/private/work envelope " + "例" * 100,
            status="open",
            task_class="advancement_task",
            action_kind="refactor",
            task_domain="control_plane",
            completion_validation_required=True,
            claimed_by="agent-b",
            priority="P0",
            index=2,
        ),
    ]
    projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos)
    initialize_canonical_authority(
        paths["runtime"], GOAL_ID, projection, state_path=paths["state_file"], provider=provider
    )
    code, payload, stdout = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        fmt,
    )
    assert code == 0
    if fmt == "json":
        assert len(payload["peer_frontiers"]) == 1
        assert any(o["kind"] == "peer_verification_needed" for o in payload["collaboration_opportunities"])
    else:
        assert "- peer_frontiers:" in stdout
        assert "- collaboration_opportunities:" in stdout
        assert "peer_verification_needed" in stdout
        assert "grants_authority=`False`" in stdout


    assert "Simplify" not in stdout
    code, titled, rendered = _run_alignment_cli(
        capsys, paths["registry"], "goal-alignment", "--goal-id", GOAL_ID,
        "--agent-id", "agent-a", "--project", str(paths["project"]), "--include-titles", "--format", fmt,
    )
    assert code == 0
    assert "Simplify" in rendered and "private/work" not in rendered
    assert "Verify peer PR" not in rendered
    if fmt == "json":
        title = titled["peer_frontiers"][0].pop("compact_title")
        assert 0 < len(title) <= 80
        assert titled["peer_frontiers"] == payload["peer_frontiers"]
        assert titled["collaboration_opportunities"] == payload["collaboration_opportunities"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_idle_caller_single_p0_peer_surfaces_verification_and_unleased_attention(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], provider: str
) -> None:
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.control_plane.test_shared_goal_alignment import _canonical_record

    paths = _write_fixture(tmp_path, todo_specs=[], canonical=False)
    todos = [
        _canonical_record(
            todo_id="todo_single_p0_peer",
            text="[P0] Needs independent verification and is unleased",
            status="open",
            task_class="advancement_task",
            action_kind="refactor",
            task_domain="control_plane",
            completion_validation_required=True,
            claimed_by="agent-b",
            priority="P0",
            index=1,
        )
    ]
    projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos)
    initialize_canonical_authority(
        paths["runtime"], GOAL_ID, projection, state_path=paths["state_file"], provider=provider
    )
    code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )
    assert code == 0, payload
    assert payload["peer_frontiers"][0]["lease_active"] is False
    assert [opp["kind"] for opp in payload["collaboration_opportunities"]] == [
        "peer_verification_needed",
        "peer_unleased_lane_attention",
    ]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_corrupt_peer_lease_epoch_zero_returns_null_while_caller_rejects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], provider: str
) -> None:
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.control_plane.test_shared_goal_alignment import _canonical_record

    paths = _write_fixture(tmp_path, todo_specs=[], canonical=False)
    todos = [
        _canonical_record(
            todo_id="todo_corrupt_peer_lease",
            text="[P0] Peer with epoch zero lease",
            status="open",
            task_class="advancement_task",
            action_kind="refactor",
            task_domain="control_plane",
            claimed_by="agent-b",
            priority="P0",
            index=1,
        )
    ]
    projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos)
    projection["leases"] = [
        {
            "schema_version": "task_lease_v0",
            "goal_id": GOAL_ID,
            "todo_id": "todo_corrupt_peer_lease",
            "status": "active",
            "expires_at": "2099-01-01T00:00:00Z",
            "owner": "agent-b",
            "lease_epoch": 0,
            "version": 1,
        }
    ]
    initialize_canonical_authority(
        paths["runtime"], GOAL_ID, projection, state_path=paths["state_file"], provider=provider
    )
    code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )
    assert code == 0, payload
    assert payload["peer_frontiers"][0]["lease_active"] is None
    assert payload["collaboration_opportunities"] == []

    # Same corrupt epoch=0 lease read from caller fails closed on CLI too.
    caller_code, caller_payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-b",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )
    assert caller_code == 1
    assert caller_payload["ok"] is False
    assert "lease epoch" in caller_payload["error"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_unrecognized_peer_lease_schema_returns_null_without_false_unleased_attention(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], provider: str
) -> None:
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from tests.control_plane.test_shared_goal_alignment import _canonical_record

    paths = _write_fixture(tmp_path, todo_specs=[], canonical=False)
    todos = [
        _canonical_record(
            todo_id="todo_unknown_schema_peer",
            text="[P0] Peer with unrecognized lease schema_version",
            status="open",
            task_class="advancement_task",
            action_kind="refactor",
            task_domain="control_plane",
            claimed_by="agent-b",
            priority="P0",
            index=1,
        )
    ]
    projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos)
    projection["leases"] = [
        {
            "schema_version": "task_lease_v99",
            "goal_id": GOAL_ID,
            "todo_id": "todo_unknown_schema_peer",
            "status": "active",
            "expires_at": "2099-01-01T00:00:00Z",
            "owner": "agent-b",
            "lease_epoch": 2,
            "version": 1,
        }
    ]
    initialize_canonical_authority(
        paths["runtime"], GOAL_ID, projection, state_path=paths["state_file"], provider=provider
    )
    code, payload, _ = _run_alignment_cli(
        capsys,
        paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(paths["project"]),
        "--format",
        "json",
    )
    assert code == 0, payload
    assert payload["peer_frontiers"][0]["lease_active"] is None
    assert payload["collaboration_opportunities"] == []

    # Same fixture updated to known task_lease_v0 flips lease_active to True.
    restored_root = tmp_path / "restored"
    restored_paths = _write_fixture(restored_root, todo_specs=[], canonical=False)
    restored_projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos)
    restored_projection["leases"] = [{**projection["leases"][0], "schema_version": "task_lease_v0"}]
    initialize_canonical_authority(
        restored_paths["runtime"],
        GOAL_ID,
        restored_projection,
        state_path=restored_paths["state_file"],
        provider=provider,
    )
    ok_code, ok_payload, _ = _run_alignment_cli(
        capsys,
        restored_paths["registry"],
        "shared-goal-alignment",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        "agent-a",
        "--project",
        str(restored_paths["project"]),
        "--format",
        "json",
    )
    assert ok_code == 0, ok_payload
    assert ok_payload["peer_frontiers"][0]["lease_active"] is True
    assert ok_payload["collaboration_opportunities"] == []
