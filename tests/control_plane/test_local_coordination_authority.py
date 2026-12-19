from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from canonical_authority_fixture import (
    initialize_canonical_authority, single_snapshot_page,
    promoted_create_fixture as _promoted_create_fixture,
)

from loopx.control_plane.coordination import local_authority as local_authority_module
from loopx.control_plane.coordination.legacy_writer_fence import (
    legacy_coordination_writer_fence_path,
)
from loopx.control_plane.coordination.local_authority import (
    CanonicalAuthorityRequired,
    LocalCoordinationAuthorityRejection,
    LocalCoordinationAuthorityUnavailable,
    claim_canonical_todo_if_promoted,
    read_canonical_todos_if_promoted,
)
from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.todos import (
    provider_create,
    provider_projection,
    provider_terminal_lifecycle,
)
from loopx.control_plane.todos.active_state_editing import (
    TODO_SECTION_HEADINGS,
)
from loopx.control_plane.todos.completion_validation_projection import (
    completion_validation_declaration_sha256,
)
from loopx.control_plane.todos.completion_validation_store import (
    completion_validation_declaration_path,
    read_completion_validation_declaration,
)
from loopx.control_plane.todos.provider_update import (
    update_canonical_todo_if_promoted,
)
from loopx.control_plane.todos.contract import format_todo_metadata_line
from loopx.todos import (
    add_goal_todo,
    archive_completed_todos,
    complete_goal_todo,
    list_goal_todos,
    supersede_goal_todo,
)


def _assert_same_todo_content(current, expected):
    assert current["projection_envelope"]["coverage"] == expected["projection_envelope"]["coverage"]
    assert {key: value for key, value in current.items() if key != "projection_envelope"} == {
        key: value for key, value in expected.items() if key != "projection_envelope"}


def _engage_fence(runtime_root: Path, goal_id: str = "goal-a") -> None:
    path = legacy_coordination_writer_fence_path(
        runtime_root=runtime_root,
        goal_id=goal_id,
    )
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"state": "engaged"}), encoding="utf-8")


def _todo_read_model(todo_count: int) -> dict[str, object]:
    return {
        "schema_version": "loopx_todo_canonical_read_record_v0",
        "todo_count": todo_count,
    }


def test_python_terminal_adapter_rejects_coercible_numeric_values(
    tmp_path: Path,
) -> None:
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_file.write_text("# Goal\n\n## Agent Todo\n", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-a",
                        "repo": str(tmp_path),
                        "state_file": state_file.name,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    for invalid in (True, "1", 1.5):
        with pytest.raises(ValueError, match="max_active_done must be a non-negative integer"):
            archive_completed_todos(
                registry_path=registry,
                goal_id="goal-a",
                max_active_done=invalid,  # type: ignore[arg-type]
                dry_run=False,
            )
        with pytest.raises(
            ValueError,
            match="task_lease_expected_version must be a non-negative integer or None",
        ):
            complete_goal_todo(
                registry_path=registry,
                goal_id="goal-a",
                todo_id="todo-a",
                evidence="strict adapter validation",
                task_lease_idempotency_key="lease-a",
                task_lease_expected_version=invalid,  # type: ignore[arg-type]
                next_agent_todo="Continue after strict validation.",
                next_task_class="advancement_task",
            )
    assert not runtime_root.exists()



def test_absent_fence_refuses_without_reconstructing_legacy_authority(tmp_path: Path) -> None:
    with pytest.raises(CanonicalAuthorityRequired) as caught:
        read_canonical_todos_if_promoted(runtime_root=tmp_path, goal_id="goal-a")
    assert caught.value.code == "canonical_authority_required"
    assert caught.value.payload["write_admitted"] is False
    assert caught.value.payload["legacy_fallback_used"] is False
    assert not legacy_coordination_writer_fence_path(runtime_root=tmp_path, goal_id="goal-a").exists()


def _read_goal_todos(*, runtime_root):
    return read_canonical_todos_if_promoted(
        runtime_root=runtime_root,
        goal_id="goal-a",
    )


def test_engaged_fence_reads_typescript_provider_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _engage_fence(tmp_path)
    calls: list[tuple[str, float]] = []

    def _read(method: str, _params: object, *, timeout: float,
              large_local_snapshot: bool) -> dict[str, object]:
        assert large_local_snapshot is True
        calls.append((method, timeout))
        return single_snapshot_page({
            "status": "loaded",
            "todos": [{"todo_id": "todo_a", "role": "agent", "status": "open"}],
            "todo_read_model": _todo_read_model(1),
            "provider_revision": "file:1",
            "cursor": "1",
            "source_authority": "file_v0",
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
        })

    monkeypatch.setattr(
        "loopx.control_plane.coordination.local_authority.effect_runtime_result",
        _read,
    )
    result = _read_goal_todos(runtime_root=tmp_path)
    assert result is not None
    assert result["todos"][0]["todo_id"] == "todo_a"
    assert calls == [("coordination.local_authority.todo_snapshot", 15.0)]

    monkeypatch.setattr(
        "loopx.control_plane.coordination.local_authority.effect_runtime_result",
        lambda *_args, **_kwargs: None,
    )
    with pytest.raises(LocalCoordinationAuthorityUnavailable):
        read_canonical_todos_if_promoted(runtime_root=tmp_path, goal_id="goal-a")


def test_promoted_claim_adapter_invokes_typescript_without_markdown_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": "goal-a",
                        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    _engage_fence(tmp_path)
    calls: list[tuple[str, dict[str, object]]] = []

    def _claim(method: str, params: dict[str, object], *, timeout: float) -> dict[str, object]:
        assert timeout > 0
        calls.append((method, params))
        return {
            "status": "applied",
            "changed": True,
            "todo_id": "todo_a",
            "claimed_by": "agent-a",
            "source_authority": "file_v0",
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
        }

    monkeypatch.setattr(
        "loopx.control_plane.coordination.local_authority.effect_runtime_result",
        _claim,
    )
    result = claim_canonical_todo_if_promoted(
        registry_path=registry,
        runtime_root=tmp_path,
        goal_id="goal-a",
        todo_id="todo_a",
        role="agent",
        claimed_by="agent-a",
        actor_agent_id="agent-a",
        dry_run=False,
        task_lease_idempotency_key="turn:claim-and-acquire",
        task_lease_expected_version=0,
    )

    assert result is not None and result["changed"] is True
    assert calls[0][0] == "coordination.local_authority.todo_claim"
    assert calls[0][1]["registered_agents"] == ["agent-a", "agent-b"]
    assert str(calls[0][1]["operation_id"]).startswith("todo-claim:goal-a:todo_a:")
    assert isinstance(calls[0][1]["observed_at"], str)
    assert calls[0][1]["lease_request"] == {
        "idempotency_key": "turn:claim-and-acquire",
        "expected_version": 0,
        "ttl_seconds": None,
    }


def test_promoted_add_invokes_native_create_without_markdown_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry = tmp_path / "registry.json"
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    runtime_root = tmp_path / "runtime"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-a",
                        "repo": str(tmp_path),
                        "state_file": state_file.name,
                        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    _engage_fence(runtime_root)
    assert not state_file.exists()
    calls: list[tuple[str, dict[str, object]]] = []

    def _create(method: str, params: dict[str, object], *, timeout: float) -> dict[str, object]:
        assert timeout > 0
        calls.append((method, params))
        todo = params["todo"]
        assert isinstance(todo, dict)
        return {
            "status": "applied",
            "changed": True,
            "todo_id": todo["todo_id"],
            "todo": todo,
            "source_authority": "file_v0",
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
        }

    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_create.effect_runtime_result", _create
    )
    result = add_goal_todo(
        registry_path=registry,
        goal_id="goal-a",
        role="agent",
        text="Create natively",
        claimed_by="agent-a",
        agent_id="agent-a",
        task_class="advancement_task",
        action_kind="implement",
        validation_command_json='["python", "-c", "pass"]',
    )

    assert result["added"] is True
    assert result["decision_read_from_provider"] is True
    assert result["legacy_fallback_used"] is False
    assert not state_file.exists()
    assert calls[0][0] == "coordination.local_authority.todo_create"
    assert calls[0][1]["todo"]["schema_version"] == "todo_domain_record_v0"
    assert calls[0][1]["todo"]["claimed_by"] == "agent-a"
    assert calls[0][1]["todo"]["completion_validation_required"] is True
    assert len(calls[0][1]["todo"]["completion_validation_sha256"]) == 64
    assert "validation_command_argv" not in calls[0][1]["todo"]
    private_declaration = read_completion_validation_declaration(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id=str(result["todo_id"]),
    )
    assert private_declaration is not None
    assert private_declaration["validation_command_argv"] == ["python", "-c", "pass"]
    assert calls[0][1]["registered_agents"] == ["agent-a", "agent-b"]


def test_concurrent_validated_create_publishes_only_the_canonical_winner(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry_path, runtime_root, _state_file = _promoted_create_fixture(tmp_path)
    real_read = provider_create.read_canonical_todos_if_promoted
    barrier = Barrier(2)

    def synchronized_read(**kwargs: object) -> dict[str, object] | None:
        result = real_read(**kwargs)  # type: ignore[arg-type]
        barrier.wait(timeout=10)
        return result

    monkeypatch.setattr(
        provider_create,
        "read_canonical_todos_if_promoted",
        synchronized_read,
    )

    def create(label: str, exit_code: int) -> tuple[str, object]:
        try:
            return (
                "accepted",
                add_goal_todo(
                    registry_path=registry_path,
                    goal_id="goal-a",
                    role="agent",
                    text="Resolve concurrent validation ownership",
                    claimed_by="agent-a",
                    agent_id="agent-a",
                    validation_command_json=json.dumps(
                        ["python3", "-c", f"raise SystemExit({exit_code})"]
                    ),
                    validation_label=label,
                ),
            )
        except LocalCoordinationAuthorityUnavailable as exc:
            return ("rejected", exc.code)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda values: create(*values),
                [("candidate-a", 0), ("candidate-b", 7)],
            )
        )
    assert [kind for kind, _value in results].count("accepted") == 1
    assert [kind for kind, _value in results].count("rejected") == 1
    assert next(value for kind, value in results if kind == "rejected") == (
        "todo_semantic_duplicate_conflict"
    )

    canonical = read_canonical_todos_if_promoted(
        runtime_root=runtime_root, goal_id="goal-a"
    )
    assert canonical is not None and len(canonical["todos"]) == 1
    canonical_todo = canonical["todos"][0]
    canonical_todo_id = str(canonical_todo["todo_id"])
    stored = read_completion_validation_declaration(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id=canonical_todo_id,
    )
    assert stored is not None
    assert completion_validation_declaration_sha256(stored) == (
        canonical_todo["completion_validation_sha256"]
    )
    declaration_dir = completion_validation_declaration_path(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id=canonical_todo_id,
    ).parent
    assert [path.name for path in declaration_dir.glob("*.json")] == [
        f"{canonical_todo_id}.json"
    ]


def test_validated_create_recovers_sidecar_after_commit_before_publish_crash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    registry_path, runtime_root, _state_file = _promoted_create_fixture(tmp_path)
    real_persist = provider_create.persist_completion_validation_declaration
    persist_calls = 0

    def crash_once(**kwargs: object) -> str:
        nonlocal persist_calls
        persist_calls += 1
        if persist_calls == 1:
            raise OSError("injected validation sidecar publication crash")
        return real_persist(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(
        provider_create,
        "persist_completion_validation_declaration",
        crash_once,
    )
    create_kwargs = {
        "registry_path": registry_path,
        "goal_id": "goal-a",
        "role": "agent",
        "text": "Recover the private declaration publication",
        "claimed_by": "agent-a",
        "agent_id": "agent-a",
        "validation_command_json": json.dumps(
            ["python3", "-c", "raise SystemExit(0)"]
        ),
        "validation_label": "recover publication",
    }
    with pytest.raises(OSError, match="publication crash"):
        add_goal_todo(**create_kwargs)

    canonical = _read_goal_todos(runtime_root=runtime_root)
    assert canonical is not None and len(canonical["todos"]) == 1
    todo_id = str(canonical["todos"][0]["todo_id"])
    assert read_completion_validation_declaration(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id=todo_id,
    ) is None

    recovered = add_goal_todo(**create_kwargs)
    assert recovered["status"] == "no_change"
    assert recovered["todo_id"] == todo_id
    assert recovered["added"] is False
    assert recovered["already_exists"] is True
    stored = read_completion_validation_declaration(
        runtime_root=runtime_root,
        goal_id="goal-a",
        todo_id=todo_id,
    )
    assert stored is not None
    assert completion_validation_declaration_sha256(stored) == (
        canonical["todos"][0]["completion_validation_sha256"]
    )
    canonical_after = _read_goal_todos(runtime_root=runtime_root)
    assert canonical_after is not None and len(canonical_after["todos"]) == 1


def test_promoted_validator_revision_rejects_noncanonical_transport_before_commit(
    tmp_path: Path,
) -> None:
    registry_path, runtime_root, state_file = _promoted_create_fixture(tmp_path)
    created = add_goal_todo(
        registry_path=registry_path,
        goal_id="goal-a",
        role="agent",
        text="Keep validator authority and sidecar atomic",
        claimed_by="agent-a",
        agent_id="agent-a",
        validation_command_json=json.dumps([sys.executable, "-c", "raise SystemExit(4)"]),
        validation_label="focused validation",
    )
    todo_id = str(created["todo_id"])
    before = read_canonical_todos_if_promoted(
        runtime_root=runtime_root, goal_id="goal-a"
    )
    assert before is not None
    private_before = read_completion_validation_declaration(
        runtime_root=runtime_root, goal_id="goal-a", todo_id=todo_id
    )
    assert private_before is not None

    invalid_replacements = (
        {
            "validation_command": None,
            "validation_command_argv": '["true"]',
            "validation_label": None,
            "validation_timeout_seconds": None,
        },
        {
            "validation_command": " true ",
            "validation_command_argv": None,
            "validation_label": None,
            "validation_timeout_seconds": None,
        },
    )
    for idx, replacement in enumerate(invalid_replacements):
        with pytest.raises(LocalCoordinationAuthorityUnavailable) as exc_info:
            update_canonical_todo_if_promoted(
                registry_path=registry_path,
                runtime_root=runtime_root,
                goal_id="goal-a",
                todo_id=todo_id,
                actor_agent_id="agent-a",
                role="agent",
                text=None,
                note=None,
                dry_run=False,
                project=state_file.parents[3],
                state_file=state_file,
                operation_id=f"reject-noncanonical-validator-{idx}",
                expected_provider_revision=str(before["provider_revision"]),
                completion_validation_revision=replacement,
            )
        assert exc_info.value.code == "invalid_local_coordination_todo_update_request"
        assert read_canonical_todos_if_promoted(
            runtime_root=runtime_root, goal_id="goal-a"
        ) == before
        assert read_completion_validation_declaration(
            runtime_root=runtime_root, goal_id="goal-a", todo_id=todo_id
        ) == private_before



def _write_coordination_registry(registry_path, runtime_root, project):
    return registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-a",
                        "status": "active",
                        "repo": str(project),
                        "state_file": ".codex/goals/goal-a/ACTIVE_GOAL_STATE.md",
                        "coordination": {
                            "registered_agents": ["agent-a", "agent-b"]
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )


def _claim_registry(tmp_path: Path) -> Path:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": "goal-a",
                        "coordination": {"registered_agents": ["agent-a"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry


def _seed_promoted_store(
    runtime_root: Path, *, handoff_mode: str | None = None
) -> None:
    """Initialize one open agent Todo in the canonical provider and engage its fence.

    This branch's bootstrap binds a registered source state path and takes the
    management locks, so the promotion is seeded through the shared fixture that
    runs the real FileAuthorityStore and the real fence engagement instead of the
    effect-runtime bootstrap/commit/promote sequence.
    """

    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-a",
        todos=[
            {
                "schema_version": "todo_item_v0",
                "index": 1,
                "done": False,
                "text": "Claim through the promoted provider head",
                "todo_id": "todo_a",
                "role": "agent",
                "status": "open",
                "archive_state": "active",
                "source_section": TODO_SECTION_HEADINGS["agent"],
            }
        ],
    )
    # Normal claim tests need a current policy; historical wire shape does not
    # imply the retired ownership strategy. Explicit modes stay caller-owned.
    projection["handoff_mode"] = str(handoff_mode) if handoff_mode is not None else "soft_claim"
    state_path = runtime_root / "ACTIVE_GOAL_STATE.md"
    if not state_path.exists():
        state_path.write_text(
            "---\ngoal_id: goal-a\n---\n\n## Agent Todo\n\n", encoding="utf-8"
        )
    initialize_canonical_authority(runtime_root, "goal-a", projection, state_path=state_path)


def _claim_fixture_todo(tmp_path):
    return claim_canonical_todo_if_promoted(
        registry_path=_claim_registry(tmp_path),
        runtime_root=tmp_path,
        goal_id="goal-a",
        todo_id="todo_a",
        role="agent",
        claimed_by="agent-a",
        actor_agent_id="agent-a",
        dry_run=False,
    )


def test_promoted_claim_rejection_preserves_legacy_valueerror_contract(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Promoted claim rejections must stay catchable via ``except ValueError``.

    The legacy kernel raised ValueError for decision rejections such as
    todo_not_open; external Python API callers rely on that contract.
    """
    _engage_fence(tmp_path)
    monkeypatch.setattr(
        "loopx.control_plane.coordination.local_authority.effect_runtime_result",
        lambda method, params, **_kwargs: {
            "status": "failed",
            "failure_kind": "decision_rejection",
            "reason_code": "todo_not_open",
            "reason": "todo claim requires status=open",
            "source_authority": "file_v0",
            "decision_read_from_provider": True,
            "legacy_fallback_used": False,
        },
    )
    with pytest.raises(ValueError) as exc_info:
        _claim_fixture_todo(tmp_path)
    rejection = exc_info.value
    assert isinstance(rejection, LocalCoordinationAuthorityRejection)
    # Callers that already migrated to the authority-unavailable handling of
    # promoted claims keep working: the rejection is still its subclass.
    assert isinstance(rejection, LocalCoordinationAuthorityUnavailable)
    assert rejection.code == "todo_not_open"
    assert str(rejection) == "todo claim requires status=open"

    monkeypatch.setattr(
        "loopx.control_plane.coordination.local_authority.effect_runtime_result",
        lambda *_args, **_kwargs: {
            "schema_version": "loopx_coordination_todo_claim_result_v0",
            "status": "failed",
            "failure_kind": "protocol_failure",
            "reason_code": "invalid_local_coordination_todo_claim_request",
            "reason": "todo_id must be a non-empty string",
        },
    )
    with pytest.raises(LocalCoordinationAuthorityUnavailable) as outage:
        _claim_fixture_todo(tmp_path)
    assert not isinstance(outage.value, ValueError)


def test_todo_list_uses_provider_after_cutover_even_when_markdown_disagrees(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    state_file = project / ".codex/goals/goal-a/ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        "# Goal\n\n## Agent Todos\n\n- [ ] stale Markdown Todo <!-- loopx:todo todo_id=todo_stale status=open -->\n",
        encoding="utf-8",
    )
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    _write_coordination_registry(registry_path, runtime_root, project)
    projection = build_todo_runtime_shadow_projection(goal_id="goal-a", todos=[{
        "schema_version": "todo_item_v0", "todo_id": "todo_provider", "index": 1,
        "role": "agent", "status": "open", "done": False, "text": "provider Todo",
        "task_class": "advancement_task", "archive_state": "active", "source_section": "Agent Todo",
    }])
    initialize_canonical_authority(runtime_root, "goal-a", projection, state_path=state_file)
    state_file.unlink()
    result = list_goal_todos(registry_path=registry_path, goal_id="goal-a")

    assert result["source"] == "file_v0"
    assert [item["todo_id"] for item in result["todos"]] == ["todo_provider"]
    assert result["authority_read"]["legacy_fallback_used"] is False


def test_public_terminal_optional_prose_matches_canonical_providers(
    tmp_path: Path,
) -> None:
    """Preserve optional prose/U+0085 whitespace normalization on File provider (File/SQLite parity covered by VT-COORD-HOOK-04)."""
    provider = "file"
    cases = [
        ("note", " \u0085 ", None),
        ("evidence", " first\u0085  second ", "first second"),
        ("reason", " first\u0085  second ", "first second"),
    ]

    root = tmp_path / provider
    runtime_root = root / "runtime"
    project = root / "project"
    state_file = project / "ACTIVE_GOAL_STATE.md"
    project.mkdir(parents=True)
    records: list[dict[str, object]] = []
    todo_lines: list[str] = []
    for index, (field, _value, _expected) in enumerate(cases, start=1):
        todo_id = f"todo_prose_{index:02d}"
        text = f"Exercise optional {field} case {index}"
        metadata = format_todo_metadata_line(
            todo_id=todo_id,
            status="open",
            task_class="advancement_task",
            claimed_by="agent-a",
        )
        todo_lines.extend([f"- [ ] {text}", str(metadata)])
        records.append(
            {
                "schema_version": "todo_item_v0",
                "index": index,
                "done": False,
                "text": text,
                "todo_id": todo_id,
                "role": "agent",
                "status": "open",
                "archive_state": "active",
                "source_section": TODO_SECTION_HEADINGS["agent"],
                "task_class": "advancement_task",
                "claimed_by": "agent-a",
            }
        )
    state_file.write_text(
        "# Goal\n\n## User Todo / Owner Review Reading Queue\n\n"
        "## Agent Todo\n\n" + "\n".join(todo_lines) +
        "\n\n## Completed Work Archive\n",
        encoding="utf-8",
    )
    registry_path = root / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-a",
                        "status": "active",
                        "repo": str(project),
                        "state_file": state_file.name,
                        "coordination": {
                            "agent_model": "peer_v1",
                            "registered_agents": ["agent-a"],
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    initialize_canonical_authority(
        runtime_root,
        "goal-a",
        build_todo_runtime_shadow_projection(
            goal_id="goal-a",
            todos=records,
            handoff_mode="soft_claim",
        ),
        state_path=state_file,
        provider=provider,
    )

    for index, (field, value, _expected) in enumerate(cases, start=1):
        common = {
            "registry_path": registry_path,
            "runtime_root_arg": str(runtime_root),
            "goal_id": "goal-a",
            "todo_id": f"todo_prose_{index:02d}",
            "role": "agent",
            "agent_id": "agent-a",
        }
        if field == "reason":
            result = supersede_goal_todo(**common, reason=value)
            assert result["superseded"] is True
        else:
            result = complete_goal_todo(
                **common,
                claimed_by="agent-a",
                no_followup=True,
                **{field: value},
            )
            assert result["completed"] is True

    projection = _read_goal_todos(runtime_root=runtime_root)
    assert projection is not None
    by_id = {todo["todo_id"]: todo for todo in projection["todos"]}
    canonical = {
        f"{field}:{index}": by_id[f"todo_prose_{index:02d}"].get(field)
        for index, (field, _value, _expected) in enumerate(cases, start=1)
    }
    expected = {
        f"{field}:{index}": value
        for index, (field, _input, value) in enumerate(cases, start=1)
    }
    assert canonical == expected



def test_promoted_terminal_rejection_code_survives_public_python_facade(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    state_file = project / "ACTIVE_GOAL_STATE.md"
    project.mkdir()
    state_file.write_text("# Goal\n\n## Agent Todo\n", encoding="utf-8")
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-a",
                        "repo": str(project),
                        "state_file": state_file.name,
                        "coordination": {"registered_agents": ["agent-a"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-a",
        todos=[
            {
                "schema_version": "todo_item_v0",
                "index": 1,
                "done": False,
                "text": "Complete through the promoted provider",
                "todo_id": "todo_terminal",
                "role": "agent",
                "status": "open",
                "archive_state": "active",
                "source_section": TODO_SECTION_HEADINGS["agent"],
                "task_class": "advancement_task",
                "claimed_by": "agent-a",
            }
        ],
        handoff_mode="soft_claim",
    )
    initialize_canonical_authority(
        runtime_root, "goal-a", projection, state_path=state_file
    )

    for reason_code in (
        "version_mismatch",
        "lease_cas_mismatch",
        "actor_not_registered",
        "handoff_mode_requires_lease",
    ):
        monkeypatch.setattr(
            "loopx.control_plane.todos.provider_terminal_lifecycle.effect_runtime_result",
            lambda *_args, _code=reason_code, **_kwargs: {
                "schema_version": "loopx_coordination_todo_terminal_lifecycle_result_v0",
                "status": "failed",
                "changed": False,
                "failure_kind": "decision_rejection",
                "reason_code": _code,
                "reason": f"terminal request rejected: {_code}",
                "source_authority": "file_v0",
                "decision_read_from_provider": True,
                "legacy_fallback_used": False,
            },
        )
        with pytest.raises(LocalCoordinationAuthorityRejection) as exc_info:
            complete_goal_todo(
                registry_path=registry_path,
                goal_id="goal-a",
                todo_id="todo_terminal",
                claimed_by="agent-a",
                agent_id="agent-a",
                no_followup=True,
            )
        assert exc_info.value.code == reason_code
        assert exc_info.value.payload["reason_code"] == reason_code



def test_promoted_terminal_retry_reuses_receipt_after_projection_crash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    project = tmp_path / "project"
    state_file = project / "ACTIVE_GOAL_STATE.md"
    project.mkdir()
    state_file.write_text("# Goal\n\n## Agent Todo\n", encoding="utf-8")
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-a",
                        "repo": str(project),
                        "state_file": state_file.name,
                        "coordination": {"registered_agents": ["agent-a"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-a",
        todos=[
            {
                "schema_version": "todo_item_v0",
                "index": 1,
                "done": False,
                "text": "Complete once despite a projection crash",
                "todo_id": "todo_terminal",
                "role": "agent",
                "status": "open",
                "archive_state": "active",
                "source_section": TODO_SECTION_HEADINGS["agent"],
                "task_class": "advancement_task",
                "claimed_by": "agent-a",
            }
        ],
        handoff_mode="soft_claim",
    )
    initialize_canonical_authority(
        runtime_root, "goal-a", projection, state_path=state_file
    )
    runtime_calls: list[str] = []
    original_effect_runtime_result = provider_terminal_lifecycle.effect_runtime_result
    original_authority_runtime_result = local_authority_module.effect_runtime_result

    def count_runtime_call(
        method: str, params: dict[str, object], **kwargs: object
    ) -> object:
        runtime_calls.append(method)
        return original_effect_runtime_result(method, params, **kwargs)

    def count_authority_runtime_call(
        method: str, params: dict[str, object], **kwargs: object
    ) -> object:
        runtime_calls.append(method)
        return original_authority_runtime_result(method, params, **kwargs)

    monkeypatch.setattr(
        provider_terminal_lifecycle,
        "effect_runtime_result",
        count_runtime_call,
    )
    monkeypatch.setattr(
        local_authority_module,
        "effect_runtime_result",
        count_authority_runtime_call,
    )
    original_settle = provider_projection.settle_canonical_todo_projection

    def _crash_projection(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise OSError("injected projection delivery crash")

    # The adapter imports this symbol directly, so fail only the compatibility
    # delivery after the canonical transaction has committed.
    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_terminal_lifecycle.settle_canonical_todo_projection",
        _crash_projection,
    )
    request = {
        "registry_path": registry_path,
        "goal_id": "goal-a",
        "todo_id": "todo_terminal",
        "claimed_by": "agent-a",
        "agent_id": "agent-a",
        "next_agent_todo": "Continue after the recovered projection.",
        "next_claimed_by": "agent-a",
        "next_task_class": "advancement_task",
    }
    with pytest.raises(OSError, match="projection delivery crash"):
        complete_goal_todo(**request)
    assert runtime_calls == [
        "coordination.local_authority.todo_snapshot",
        "coordination.local_authority.todo_terminal",
    ]

    monkeypatch.setattr(
        "loopx.control_plane.todos.provider_terminal_lifecycle.settle_canonical_todo_projection",
        original_settle,
    )
    replay = complete_goal_todo(**request)
    assert replay["status"] == "done"
    assert replay["provider_status"] == "replayed"
    assert replay["idempotent_replay"] is True
    assert runtime_calls == [
        "coordination.local_authority.todo_snapshot",
        "coordination.local_authority.todo_terminal",
        "coordination.local_authority.todo_snapshot",
        "coordination.local_authority.todo_terminal",
        "coordination.local_authority.todo_snapshot",
        "coordination.local_authority.todo_snapshot",
    ]
    canonical = read_canonical_todos_if_promoted(
        runtime_root=runtime_root, goal_id="goal-a"
    )
    assert canonical is not None
    successors = [
        todo
        for todo in canonical["todos"]
        if todo["todo_id"] != "todo_terminal"
    ]
    assert len(successors) == 1
    assert successors[0]["text"] == "Continue after the recovered projection."

    prose_replay = complete_goal_todo(
        **request,
        note="Retry with a clearer explanation.",
        evidence="Public retry evidence may be enriched.",
    )
    assert prose_replay["provider_status"] == "replayed"
    assert prose_replay["idempotent_replay"] is True

    with pytest.raises(LocalCoordinationAuthorityRejection) as exc_info:
        complete_goal_todo(
            **{
                **request,
                "next_agent_todo": "Start a genuinely different continuation.",
            }
        )
    assert exc_info.value.code == "coordination_operation_identity_mismatch"


def test_promoted_claim_protocol_failures_stay_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Protocol, storage-integrity, and legacy kind-absent failures stay outages, not ValueErrors."""
    _engage_fence(tmp_path)
    registry_path = _claim_registry(tmp_path)

    cases = (
        (
            "coordination_operation_identity_mismatch",
            "operation id names a different coordination request",
            "protocol_failure",
        ),
        (
            "invalid_coordination_projection",
            "canonical projection could not be decoded",
            "protocol_failure",
        ),
        (
            "invalid_coordination_todo_claim_receipt",
            "stored claim receipt could not be verified",
            "protocol_failure",
        ),
        (
            "todo_not_open",
            "todo claim requires status=open",
            None,
        ),
    )
    for reason_code, reason, failure_kind in cases:
        payload: dict[str, object] = {
            "schema_version": "loopx_coordination_todo_claim_result_v0",
            "status": "failed",
            "reason_code": reason_code,
            "reason": reason,
        }
        if failure_kind is not None:
            payload["failure_kind"] = failure_kind
        monkeypatch.setattr(
            "loopx.control_plane.coordination.local_authority.effect_runtime_result",
            lambda *_args, _p=payload, **_kwargs: dict(_p),
        )
        with pytest.raises(LocalCoordinationAuthorityUnavailable) as exc_info:
            claim_canonical_todo_if_promoted(
                registry_path=registry_path,
                runtime_root=tmp_path,
                goal_id="goal-a",
                todo_id="todo_x1",
                role="agent",
                claimed_by="agent-a",
                actor_agent_id="agent-a",
                dry_run=False,
            )
        assert not isinstance(exc_info.value, ValueError)
        if failure_kind is not None:
            assert exc_info.value.code == reason_code


@pytest.mark.parametrize("corruption", [
    {"schema_version": "wrong"}, {"source_authority": "legacy"},
    {"decision_read_from_provider": False}, {"legacy_fallback_used": True},
    {"todo_id": "other"}, {"provider_revision": None}, {"cursor": ""},
    {"status": "missing"}, {"todo": {"todo_id": "other"}}, {"todo": None},
])
def test_exact_todo_read_refuses_unproven_identity(monkeypatch, tmp_path, corruption):
    from loopx.control_plane.coordination.coordination_state_contract_generated import (
        LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA,
    )
    response = {"schema_version": LOCAL_COORDINATION_TODO_READ_RESULT_SCHEMA,
                "status": "found", "todo_id": "todo_a", "todo": {"todo_id": "todo_a"},
                "source_authority": "file_v0", "decision_read_from_provider": True,
                "legacy_fallback_used": False, "provider_revision": "file:1", "cursor": "1"}
    monkeypatch.setattr(local_authority_module, "effect_runtime_result", lambda *args, **kwargs: {**response, **corruption})
    with pytest.raises(LocalCoordinationAuthorityUnavailable):
        local_authority_module.read_canonical_todo(runtime_root=tmp_path, goal_id="goal-a", todo_id="todo_a")
