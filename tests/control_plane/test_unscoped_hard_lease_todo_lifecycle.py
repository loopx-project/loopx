"""End-to-end lifecycle invariants for unscoped zero-agent hard_lease Goals.

Freshly bootstrapped Goals default to canonical SQLite + ``hard_lease`` with no
registered agents (``registered_agents: []``). With zero registered agents, no
caller can acquire a task lease, so genuinely unowned, unleased actorless Todo
updates, pause/resume transitions, completions, and supersedes must proceed
under the provider CAS without fabricating a lease.

Every boundary remains fail-closed: registering even one agent, passing an
unregistered actor, touching owned/bound/excluded records, supplying explicit
lease proof, editing ownership, or retaining any lease history from a former
agent must still be rejected.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as loopx_main
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityRejection,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.work_items.task_lease import (
    acquire_task_lease,
    release_task_lease,
)
from loopx.todos import (
    add_goal_todo,
    complete_goal_todo,
    list_goal_todos,
    supersede_goal_todo,
    update_goal_todo,
)
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)

GOAL_ID = "unscoped-hard-lease-goal"
FORMER_AGENT = "agent-a"


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(
        tmp_path_factory,
        prefix="unscoped-hard-lease-lifecycle-",
    ):
        yield


def _run_cli(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> tuple[int, dict[str, Any]]:
    rc = loopx_main(["--format", "json", *argv])
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    return rc, payload


def _canonical_workspace(
    tmp_path: Path,
    *,
    provider: str,
    registered_agents: list[str] | None = None,
) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    state = repo / "ACTIVE_GOAL_STATE.md"
    state.write_text(
        "\n".join(
            [
                "---",
                f"goal_id: {GOAL_ID}",
                "updated_at: 2026-08-01T00:00:00+00:00",
                "handoff_mode: hard_lease",
                "---",
                "",
                "## Agent Todo",
                "",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    registry = tmp_path / "registry.global.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": GOAL_ID,
                        "domain": "engineering",
                        "status": "active",
                        "repo": str(repo),
                        "state_file": state.name,
                        "adapter": {"kind": "generic_project_goal_v0"},
                        "coordination": {
                            "registered_agents": (
                                []
                                if registered_agents is None
                                else list(registered_agents)
                            ),
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id=GOAL_ID,
        todos=[],
        leases=[],
        handoff_mode="hard_lease",
    )
    initialize_canonical_authority(
        tmp_path / "runtime",
        GOAL_ID,
        projection,
        state_path=state,
        provider=provider,
    )
    return registry, state


def _set_registered_agents(registry: Path, agents: list[str]) -> None:
    payload = json.loads(registry.read_text(encoding="utf-8"))
    payload["goals"][0]["coordination"]["registered_agents"] = list(agents)
    registry.write_text(json.dumps(payload), encoding="utf-8")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_zero_agent_hard_lease_full_todo_lifecycle(
    tmp_path: Path,
    provider: str,
) -> None:
    registry, _ = _canonical_workspace(tmp_path, provider=provider)

    # 1. Agent advancement Todo: copy edit, work-requirement edit, block/reopen,
    # defer/resume, and complete all succeed under provider CAS.
    created = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Verify unscoped hard_lease lifecycle end to end",
    )
    assert created["ok"] is True
    todo_id = str(created["todo_id"])

    edited = update_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        note="Recorded intermediate check",
        priority="P1",
        required_write_scopes=["docs/**"],
    )
    assert edited["ok"] is True

    blocked = update_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        status="blocked",
        reason="Waiting for upstream CI result",
    )
    assert blocked["ok"] is True

    reopened = update_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        status="open",
        reason="Upstream CI finished",
    )
    assert reopened["ok"] is True

    deferred = update_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        status="deferred",
        resume_when="resume_at:2026-08-02T00:00:00Z",
        reason="Wait until scheduled window",
    )
    assert deferred["ok"] is True

    resumed = update_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        status="open",
        clear_resume_when=True,
        reason="Window arrived",
    )
    assert resumed["ok"] is True

    completed = complete_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        evidence="All checks passed",
        no_followup=True,
    )
    assert completed["ok"] is True
    assert completed["terminal_decision"]["authority_mode"] == "single_agent_compatibility"
    assert completed["terminal_decision"]["lease_fence"] == "not_required"
    assert completed["terminal_decision"]["next_lease"] is None

    # 2. Superseding both open and deferred Agent Todos succeeds cleanly.
    successor = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Replacement task",
    )
    successor_id = str(successor["todo_id"])

    open_retire = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Open task to supersede",
    )
    superseded_open = supersede_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=str(open_retire["todo_id"]),
        successor_todo_ids=[successor_id],
        reason="Replaced by narrower slice",
    )
    assert superseded_open["ok"] is True

    deferred_retire = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Deferred task to supersede",
        status="deferred",
        resume_when="resume_at:2026-08-03T00:00:00Z",
    )
    superseded_deferred = supersede_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        todo_id=str(deferred_retire["todo_id"]),
        successor_todo_ids=[successor_id],
        reason="No longer needed",
    )
    assert superseded_deferred["ok"] is True

    # 3. User action and unlinked User gate: update + terminal completion.
    action = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="user",
        task_class="user_action",
        text="Review local release notes",
    )
    action_id = str(action["todo_id"])
    assert (
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=action_id,
            note="Checked notes",
        )["ok"]
        is True
    )
    assert (
        complete_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=action_id,
            decision_outcome="cancel",
        )["ok"]
        is True
    )

    gate = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="user",
        task_class="user_gate",
        text="Approve release step",
    )
    gate_id = str(gate["todo_id"])
    assert (
        complete_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=gate_id,
            decision_outcome="approve",
        )["ok"]
        is True
    )

    for done_id in (
        todo_id,
        str(open_retire["todo_id"]),
        str(deferred_retire["todo_id"]),
        action_id,
        gate_id,
    ):
        item = list_goal_todos(registry_path=registry, goal_id=GOAL_ID, todo_id=done_id)["todo"]
        assert item["status"] == "done"
    open_item = list_goal_todos(registry_path=registry, goal_id=GOAL_ID, todo_id=successor_id)["todo"]
    assert open_item["status"] == "open"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_zero_agent_hard_lease_fail_closed_boundaries(
    tmp_path: Path,
    provider: str,
) -> None:
    registry, _ = _canonical_workspace(tmp_path, provider=provider)
    created = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Guarded hard_lease task",
    )
    todo_id = str(created["todo_id"])

    # Unregistered actor is rejected on both update and complete.
    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            agent_id="ghost",
            note="Must reject",
        )
    assert exc.value.code == "actor_not_registered"

    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        complete_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            agent_id="ghost",
        )
    assert exc.value.code == "actor_not_registered"

    # Explicit lease fence is never bypassed on update or complete.
    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            note="Must reject stale fence",
            task_lease_idempotency_key="stale-key",
            task_lease_expected_version=1,
        )
    assert exc.value.code == "handoff_mode_requires_lease"

    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        complete_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            task_lease_idempotency_key="stale-key",
            task_lease_expected_version=1,
        )
    assert exc.value.code == "handoff_mode_requires_lease"

    # Ownership mutation remains rejected under hard_lease.
    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            clear_claim=True,
        )
    assert exc.value.code == "handoff_mode_requires_lease"

    # Registering even one agent immediately restores strict hard_lease fencing.
    _set_registered_agents(registry, [FORMER_AGENT])
    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        complete_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
        )
    assert exc.value.code == "handoff_mode_requires_lease"

    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            note="Must require lease once an agent is registered",
        )
    assert exc.value.code == "handoff_mode_requires_lease"

    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            status="blocked",
            reason="Must require registered actor",
        )
    assert exc.value.code == "actor_not_registered"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("lease_state", ["active", "released"])
def test_unscoped_zero_agent_never_bypasses_retained_former_agent_lease(
    tmp_path: Path,
    provider: str,
    lease_state: str,
) -> None:
    registry, _ = _canonical_workspace(
        tmp_path,
        provider=provider,
        registered_agents=[FORMER_AGENT],
    )
    created = add_goal_todo(
        registry_path=registry,
        goal_id=GOAL_ID,
        role="agent",
        text="Task with former-agent lease lineage",
    )
    todo_id = str(created["todo_id"])
    runtime_root = tmp_path / "runtime"
    acquired = acquire_task_lease(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        todo_id=todo_id,
        owner=FORMER_AGENT,
        idempotency_key="former-exec",
        ttl_seconds=int(timedelta(hours=1).total_seconds()),
    )
    assert acquired["ok"] is True
    if lease_state == "released":
        released = release_task_lease(
            registry_path=registry,
            runtime_root=runtime_root,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            owner=FORMER_AGENT,
            idempotency_key="former-exec",
            expected_version=int(acquired["lease"]["version"]),
        )
        assert released["ok"] is True

    # Remove the formerly registered agent; retained lease lineage must stay
    # fail-closed rather than being silently bypassed.
    _set_registered_agents(registry, [])

    with pytest.raises(LocalCoordinationAuthorityRejection) as exc:
        complete_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
        )
    assert exc.value.code in {
        "actor_required",
        "handoff_mode_requires_lease",
        "handoff_mode_lease_claim_divergence",
    }

    with pytest.raises(LocalCoordinationAuthorityRejection):
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            note="Must not bypass retained lease",
        )

    with pytest.raises(LocalCoordinationAuthorityRejection):
        update_goal_todo(
            registry_path=registry,
            goal_id=GOAL_ID,
            todo_id=todo_id,
            status="blocked",
            reason="Must not bypass retained lease",
        )


def test_real_cli_bootstrap_default_hard_lease_goal_can_update_and_complete_todos(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "workspace"
    project.mkdir()
    runtime_root = tmp_path / "runtime"
    registry = project / ".loopx" / "registry.json"
    monkeypatch.setenv("LOOPX_RUNTIME_ROOT", str(runtime_root))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()

    rc, bootstrapped = _run_cli(
        capsys,
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "bootstrap",
            "--project",
            str(project),
            "--goal-id",
            "cli-unscoped-bootstrap",
            "--objective",
            "Verify default bootstrapped unscoped hard_lease Todo lifecycle",
        ],
    )
    assert rc == 0 and bootstrapped["ok"] is True

    rc, added = _run_cli(
        capsys,
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "todo",
            "add",
            "--goal-id",
            "cli-unscoped-bootstrap",
            "--role",
            "agent",
            "--text",
            "Ship and close default bootstrapped task",
        ],
    )
    assert rc == 0 and added["ok"] is True
    todo_id = str(added["todo_id"])

    rc, updated = _run_cli(
        capsys,
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "todo",
            "update",
            "--goal-id",
            "cli-unscoped-bootstrap",
            "--todo-id",
            todo_id,
            "--note",
            "Updated via real CLI",
        ],
    )
    assert rc == 0 and updated["ok"] is True

    rc, completed = _run_cli(
        capsys,
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "todo",
            "complete",
            "--goal-id",
            "cli-unscoped-bootstrap",
            "--todo-id",
            todo_id,
            "--evidence",
            "Verified via real CLI",
            "--no-follow-up",
        ],
    )
    assert rc == 0 and completed["ok"] is True
    assert completed["completed"] is True
    assert completed["source_authority"] == "sqlite_v0"
