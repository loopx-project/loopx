from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from canonical_authority_fixture import managed_module_sqlite_runtime, promoted_create_fixture

from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
from loopx.control_plane.todos import provider_update
from loopx.control_plane.todos.completion_validation_store import (
    completion_validation_declaration_path,
    read_completion_validation_declaration,
)
from loopx.todos import add_goal_todo, complete_goal_todo, list_goal_todos, update_goal_todo


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="comp-val-bind-rt-"):
        yield


def canonical(runtime_root: Path) -> dict:
    result = read_canonical_todos_if_promoted(runtime_root=runtime_root, goal_id="goal-a")
    assert result is not None
    return result


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_public_cli_first_binding_replays_and_still_runs_real_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    created = add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent",
                            text="Check independently before completing", claimed_by="agent-a", agent_id="agent-a")
    todo_id = created["todo_id"]
    before = canonical(runtime)
    assert "completion_validation_sha256" not in before["todos"][0]
    # A marker proves binding/preview/replay never executes the validation command.
    marker = tmp_path / "validator-executed"
    argv = [sys.executable, "-c", f"from pathlib import Path; Path({str(marker)!r}).touch(); raise SystemExit(4)"]
    command = [sys.executable, "-m", "loopx.cli", "--format", "json", "--registry", str(registry),
               "--runtime-root", str(runtime), "todo", "update", "--goal-id", "goal-a", "--todo-id", todo_id,
               "--agent-id", "agent-a", "--update-operation-id", "first-bind",
               "--update-expected-provider-revision", before["provider_revision"],
               "--validation-command-json", json.dumps(argv), "--validation-label", "Independent check"]

    def run(extra: list[str] | None = None) -> dict:
        proc = subprocess.run(command + (extra or []), capture_output=True, text=True, timeout=45)
        assert proc.returncode == 0, proc.stderr + proc.stdout
        return json.loads(proc.stdout)

    assert run(["--dry-run"])["status"] == "planned"
    assert canonical(runtime) == before
    assert not marker.exists()
    assert run()["status"] == "applied"
    bound = canonical(runtime)
    work = bound["todos"][0]
    assert work["status"] == "open"
    assert work["completion_validation_required"] is True
    first = work["completion_validation_revision_history"][0]
    assert first["schema_version"] == "loopx_todo_completion_validation_revision_receipt_v1"
    assert first["previous_declaration_sha256"] is None
    public_work = next(row for row in list_goal_todos(registry_path=registry, goal_id="goal-a")["todos"]
                       if row["todo_id"] == todo_id)
    assert public_work["completion_validation_revision_history"] == work["completion_validation_revision_history"]
    assert public_work["completion_validation_sha256"] == work["completion_validation_sha256"]
    assert "validation_command_argv" not in public_work
    assert "validation_command" not in public_work
    assert read_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id)["validation_command_argv"] == argv
    assert run()["status"] == "replayed"
    assert canonical(runtime) == bound
    assert not marker.exists()

    failed = complete_goal_todo(registry_path=registry, runtime_root_arg=str(runtime), goal_id="goal-a",
                                todo_id=todo_id, role="agent", agent_id="agent-a", claimed_by="agent-a", no_followup=True)
    assert failed["status"] == "failed"
    assert failed["validation_blocked_completion"] is True
    assert marker.exists()
    assert canonical(runtime)["todos"][0]["status"] == "open"
    current = canonical(runtime)
    replacement = [sys.executable, "-c", "raise SystemExit(0)"]
    assert update_goal_todo(registry_path=registry, runtime_root_arg=str(runtime), goal_id="goal-a",
                           todo_id=todo_id, role="agent", agent_id="agent-a", update_operation_id="replace",
                           update_expected_provider_revision=current["provider_revision"],
                           validation_command_json=json.dumps(replacement), validation_label="Independent check")["status"] == "applied"
    replaced = canonical(runtime)
    assert replaced["todos"][0]["completion_validation_revision"] == 2
    # The original first-binding replay is historical, not permission to restore old bytes.
    replay = subprocess.run(command, capture_output=True, text=True, timeout=45)
    assert replay.returncode != 0
    assert "publication_mismatch" in replay.stdout + replay.stderr
    assert canonical(runtime) == replaced
    completed = complete_goal_todo(registry_path=registry, runtime_root_arg=str(runtime), goal_id="goal-a",
                                   todo_id=todo_id, role="agent", agent_id="agent-a", claimed_by="agent-a", no_followup=True)
    assert completed["status"] == "done"
    assert completed["validation_receipt"]["passed"] is True
    assert completed["validation_receipt"]["validation_declaration_sha256"] == replaced["todos"][0]["completion_validation_sha256"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_first_binding_recovers_lost_private_publication_with_same_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    created = add_goal_todo(registry_path=registry, goal_id="goal-a", role="agent",
                            text="Recover declaration publication", claimed_by="agent-a", agent_id="agent-a")
    todo_id = created["todo_id"]
    before = canonical(runtime)
    args = dict(registry_path=registry, runtime_root_arg=str(runtime), goal_id="goal-a", todo_id=todo_id,
                role="agent", agent_id="agent-a", update_operation_id="bind-recover",
                update_expected_provider_revision=before["provider_revision"],
                validation_command_json=json.dumps([sys.executable, "-c", "raise SystemExit(0)"]))
    publish = provider_update.persist_completion_validation_declaration

    def lose_publication(**_kwargs):
        raise OSError("Synthetic post-commit publication failure")

    monkeypatch.setattr(provider_update, "persist_completion_validation_declaration", lose_publication)
    with pytest.raises(OSError, match="post-commit"):
        update_goal_todo(**args)
    committed = canonical(runtime)
    assert committed["todos"][0]["completion_validation_revision"] == 1
    sidecar = completion_validation_declaration_path(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id)
    assert not sidecar.exists()
    monkeypatch.setattr(provider_update, "persist_completion_validation_declaration", publish)
    assert update_goal_todo(**args)["status"] == "replayed"
    assert canonical(runtime) == committed
    assert sidecar.exists()
    assert read_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id) is not None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_validation_revision_transports_only_its_target(tmp_path, monkeypatch, provider):
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination import local_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, state = tmp_path / "runtime", tmp_path / "state.md"
    state.write_text("# Goal\n\n## Agent Todo\n")
    records = [{"schema_version": "todo_item_v0", "todo_id": f"todo_{index:03}",
                "role": "agent", "status": "open", "done": False,
                "text": f"Original work {index}", "note": "Retained unrelated evidence. " * 3000,
                "archive_state": "active", "source_section": "Agent Todo", "index": index + 1}
               for index in range(40)]
    records[-1]["note"] = "The selected record retains its complete validation history."
    projection = build_todo_runtime_shadow_projection(goal_id="goal-a", todos=records)
    initialize_canonical_authority(runtime, "goal-a", projection, state_path=state, provider=provider)
    before = canonical(runtime)
    responses = []
    rpc = local_authority.effect_runtime_result

    def observed(method, params, **kwargs):
        result = rpc(method, params, **kwargs)
        responses.append(json.dumps(result).encode())
        return result

    with monkeypatch.context() as observation:
        observation.setattr(local_authority, "effect_runtime_result", observed)
        request = provider_update._completion_validation_revision_request(
            runtime_root=runtime, goal_id="goal-a", todo_id="todo_039",
            operation_id="first-binding", declaration={"label": "Independent validation"},
        )
    assert request["schema_version"] == "loopx_todo_completion_validation_revision_v1"
    assert request["expected_declaration_sha256"] is None
    assert responses and sum(map(len, responses)) < 16_384
    assert all(b"Retained unrelated evidence." not in response for response in responses)
    assert canonical(runtime) == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_exact_update_source_preserves_a_large_target_and_distinguishes_absence(tmp_path, monkeypatch, provider):
    from canonical_authority_fixture import initialize_canonical_authority
    from loopx.control_plane.coordination.local_authority import (
        CanonicalAuthorityRequired, read_canonical_todo,
    )
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.effect_runtime import MAX_RESPONSE_BYTES

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, state = tmp_path / "runtime", tmp_path / "state.md"
    state.write_text("# Goal\n\n## Agent Todo\n")
    fragment = "完整证据🙂"
    note = fragment * (MAX_RESPONSE_BYTES // len(fragment.encode()) + 1)
    assert len(note.encode()) > MAX_RESPONSE_BYTES
    projection = build_todo_runtime_shadow_projection(goal_id="goal-a", todos=[{
        "schema_version": "todo_item_v0", "todo_id": "todo_large", "role": "agent", "status": "open",
        "done": False, "text": "Keep the complete target", "note": note,
        "archive_state": "active", "source_section": "Agent Todo", "index": 1,
    }])
    initialize_canonical_authority(runtime, "goal-a", projection, state_path=state, provider=provider)
    assert read_canonical_todo(runtime_root=runtime, goal_id="goal-a", todo_id="todo_large") == projection["todos"][0]
    assert read_canonical_todo(runtime_root=runtime, goal_id="goal-a", todo_id="todo_missing") is None
    with pytest.raises(CanonicalAuthorityRequired):
        read_canonical_todo(runtime_root=tmp_path / "absent", goal_id="goal-a", todo_id="todo_large")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("operation", ["create-replay", "complete", "supersede"])
def test_canonical_mutation_preparation_transports_only_its_target(tmp_path, monkeypatch, provider, operation):
    from canonical_authority_fixture import advance_canonical_fixture_authority
    from loopx.control_plane.coordination import local_authority
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos import provider_create, provider_terminal_lifecycle
    from loopx.todos import supersede_goal_todo

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime, _ = promoted_create_fixture(tmp_path, provider=provider)
    marker = tmp_path / "validator-calls"
    command = [sys.executable, "-c", f"from pathlib import Path; p=Path({str(marker)!r}); p.write_text(p.read_text()+'x' if p.exists() else 'x')"]
    create = dict(registry_path=registry, goal_id="goal-a", role="agent", agent_id="agent-a",
                  text="Check the selected artifact", claimed_by="agent-a", operation_id="create-target",
                  validation_command_json=json.dumps(command))
    created = add_goal_todo(**create)
    todo_id = created["todo_id"]
    target = canonical(runtime)["todos"][0]
    unrelated_note = "Retained unrelated evidence. " * 3000
    others = [{"schema_version": "todo_item_v0", "todo_id": f"todo_other_{index:03}",
               "role": "agent", "status": "open", "done": False, "text": f"Other work {index}",
               "note": unrelated_note, "archive_state": "active", "source_section": "Agent Todo",
               "index": index + 2} for index in range(39)]
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-a", todos=[target, *others], handoff_mode="soft_claim",
    )
    advance_canonical_fixture_authority(runtime, "goal-a", projection, operation_id="unrelated-evidence")
    before = canonical(runtime)
    responses = []
    recording = True
    rpc = local_authority.effect_runtime_result

    def observed(method, params, **kwargs):
        result = rpc(method, params, **kwargs)
        if recording:
            responses.append(json.dumps(result).encode())
        return result

    owner = provider_create if operation == "create-replay" else provider_terminal_lifecycle
    settle = owner.settle_canonical_todo_projection

    def settle_with_complete_source(*args, **kwargs):
        nonlocal recording
        # Markdown delivery still needs every record. Measure preparation only.
        recording = False
        return settle(*args, **kwargs)

    def apply():
        if operation == "create-replay":
            return add_goal_todo(**create)
        kwargs = dict(registry_path=registry, goal_id="goal-a", todo_id=todo_id,
                      role="agent", agent_id="agent-a", completion_turn_key="target-transport")
        if operation == "complete":
            return complete_goal_todo(**kwargs, no_followup=True)
        return supersede_goal_todo(**kwargs, reason="Use the existing successor", successor_todo_ids=[others[0]["todo_id"]])

    with monkeypatch.context() as observation:
        observation.setattr(local_authority, "effect_runtime_result", observed)
        observation.setattr(owner, "settle_canonical_todo_projection", settle_with_complete_source)
        result = apply()
        assert responses and sum(map(len, responses)) < 16_384
        assert all(b"Retained unrelated evidence." not in response for response in responses)
    after = canonical(runtime)
    if operation == "create-replay":
        assert result["status"] == "replayed" and after == before
    else:
        assert result["status"] == "done"
        assert next(row for row in after["todos"] if row["todo_id"] == todo_id)["status"] == "done"
        assert all(row["note"] == unrelated_note for row in after["todos"] if row["todo_id"] != todo_id)
        assert apply()["idempotent_replay"] is True
        assert canonical(runtime) == after
    assert marker.read_text() == "x" if operation == "complete" else not marker.exists()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("operation", ["complete", "supersede"])
def test_terminal_missing_provider_keeps_restore_diagnostic(tmp_path, monkeypatch, operation, provider):
    from loopx.control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
    from loopx.control_plane.effect_runtime import restart_effect_runtime
    from loopx.todos import supersede_goal_todo

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    registry, runtime, state = promoted_create_fixture(tmp_path, provider=provider)
    authority = canonical(runtime)
    restart_effect_runtime(wait_for_exit=True)
    backend = runtime / "authority" / f"{provider}-v0"
    offline = backend.with_name(backend.name + "-offline")
    backend.rename(offline)
    before = state.read_bytes()
    function = complete_goal_todo if operation == "complete" else supersede_goal_todo
    try:
        with pytest.raises(LocalCoordinationAuthorityUnavailable) as failure:
            function(registry_path=registry, goal_id="goal-a", todo_id="todo_absent",
                     role="agent", agent_id="agent-a")
        if provider == "file":
            assert failure.value.code == "local_authority_todo_list_unavailable"
            assert failure.value.payload["recovery"]["action"] == "restore_canonical_authority"
            assert failure.value.payload["recovery"]["legacy_markdown_fallback_allowed"] is False
        else:
            assert failure.value.code == "local_authority_provider_missing"
            assert failure.value.payload["source_authority"] == "sqlite_v0"
            assert failure.value.payload["decision_read_from_provider"] is False
            assert failure.value.payload["legacy_fallback_used"] is False
        assert state.read_bytes() == before
    finally:
        restart_effect_runtime(wait_for_exit=True)
        offline.rename(backend)
    assert canonical(runtime) == authority
