"""Lost responses must not orphan validated Todos or roll back newer validators."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from canonical_authority_fixture import isolate_sqlite_runtime, promoted_create_fixture
from loopx.cli import main as loopx_cli_main
from loopx.control_plane.coordination.local_authority import (
    LocalCoordinationAuthorityUnavailable, read_canonical_todos_if_promoted,
)
from loopx.control_plane.effect_runtime import (
    EffectRuntimeResponseAmbiguous,
    close_stale_cleanup_sweeps,
    effect_runtime_result,
    restart_effect_runtime,
)
from loopx.control_plane.coordination.authority_source_capture import authority_registry_source
from loopx.control_plane.todos import provider_create, provider_update
from loopx.control_plane.todos.completion_validation_store import (
    completion_validation_declaration_path, read_completion_validation_declaration,
    prepare_completion_validation_declaration,
)
from loopx.todos import add_goal_todo, update_goal_todo

REPO = Path(__file__).resolve().parents[2]


def _invoke_loopx_cli(
    arguments: list[str],
    *,
    expected_exit: int = 0,
    via_subprocess: bool = False,
) -> dict[str, Any]:
    if via_subprocess:
        result = subprocess.run(
            [sys.executable, "-m", "loopx.cli", *arguments],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == expected_exit, result.stdout + result.stderr
        return json.loads(result.stdout)

    stdout, stderr = io.StringIO(), io.StringIO()
    previous_cwd = Path.cwd()
    os.chdir(REPO)
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                exit_code = int(loopx_cli_main(arguments))
            except SystemExit as exc:
                exit_code = (
                    exc.code
                    if isinstance(exc.code, int)
                    else (0 if exc.code is None else 1)
                )
    finally:
        os.chdir(previous_cwd)
    out, err = stdout.getvalue(), stderr.getvalue()
    assert exit_code == expected_exit, out + err
    return json.loads(out)


def _teardown_sqlite_runtime() -> None:
    restart_effect_runtime(wait_for_exit=True)
    close_stale_cleanup_sweeps()


@pytest.fixture(params=["file", "sqlite"])
def promoted(request, tmp_path, monkeypatch):
    if request.param == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    try:
        yield promoted_create_fixture(tmp_path, provider=request.param)
    finally:
        if request.param == "sqlite":
            _teardown_sqlite_runtime()


def read(runtime):
    return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="goal-a")


def intent(registry):
    return dict(registry_path=registry, goal_id="goal-a", role="agent",
                text="Validate a durable artifact", claimed_by="agent-a", agent_id="agent-a",
                operation_id="create-durable-artifact", validation_label="artifact check",
                validation_command_json=json.dumps([sys.executable, "-c", "raise SystemExit(0)"]))


@pytest.mark.parametrize("options, normalized", [
    (
        {"role": "user", "task_class": "user_action", "priority": "P3",
         "text": "Verify\u001c recovery", "note": "Keep\u001f this"},
        {"role": "user", "task_class": "user_action", "bound_agent": "agent-a",
         "text": "[P3] Verify recovery", "priority": "P3", "title": "Verify recovery",
         "note": "Keep\u001f this"},
    ),
    (
        {"role": "user", "task_class": "user_action", "text": "[p3] Verify recovery"},
        {"role": "user", "task_class": "user_action", "bound_agent": "agent-a",
         "text": "[P3] Verify recovery", "priority": "P3", "title": "Verify recovery"},
    ),
    (
        {"role": "user", "task_class": "user_gate", "text": "Choose the next step"},
        {"role": "user", "task_class": "user_gate", "bound_agent": "agent-a",
         "blocks_agent": "agent-a", "text": "Choose the next step"},
    ),
    (
        {"role": "user", "task_class": "user_action", "goal_bound": True,
         "text": "Read the result"},
        {"role": "user", "task_class": "user_action", "goal_bound": True,
         "text": "Read the result"},
    ),
    (
        {"role": "agent", "task_class": "advancement_task", "action_kind": "implement",
         "claimed_by": "agent-a", "required_capabilities": ["shell", "filesystem_read", "shell"],
         "text": "Deliver the artifact"},
        {"role": "agent", "task_class": "advancement_task", "action_kind": "implement",
         "claimed_by": "agent-a", "required_capabilities": ["shell", "filesystem_read"],
         "text": "Deliver the artifact"},
    ),
    (
        {"role": "agent", "action_kind": "verify", "claimed_by": "agent-a",
         "priority": "P1", "text": "Check the artifact"},
        {"role": "agent", "task_class": "advancement_task", "action_kind": "verify",
         "claimed_by": "agent-a", "priority": "P1", "title": "Check the artifact",
         "text": "[P1] Check the artifact"},
    ),
    (
        {"role": "user", "task_class": "user_action", "text": "Read the artifact",
         "agent_id": "\u001cAGENT\u0085A\u001f"},
        {"role": "user", "task_class": "user_action", "text": "Read the artifact",
         "bound_agent": "agent-a"},
    ),
    (
        {"role": "agent", "text": "Validate the artifact", "claimed_by": "\u001cAGENT\u0085A\u001f"},
        {"role": "agent", "text": "Validate the artifact", "claimed_by": "agent-a",
         "task_class": "advancement_task"},
    ),
])
def test_public_cli_replays_prior_normalized_create_without_replacing_new_data(promoted, options, normalized):
    registry, runtime, _ = promoted
    operation = "prior-normalized-create"
    todo_id = "todo_" + hashlib.sha256(operation.encode()).hexdigest()[:24]
    # Independent compatibility inputs, not a snapshot generated by the current
    # facade. Creation preserves note bytes and first-occurrence capability order;
    # text/priority/binding have their own compatibility normalization. Persist
    # the old v1 request through the real native transaction;
    # the public CLI must still address its exact receipt after a later edit.
    todo = {"schema_version": "todo_domain_record_v0", "todo_id": todo_id,
            "status": "open", "done": False, "archive_state": "active", **normalized}
    with authority_registry_source(registry) as source:
        committed = effect_runtime_result("coordination.local_authority.todo_create", {
            "schema_version": "loopx_local_coordination_todo_create_request_v1",
            "runtime_root": str(runtime), "goal_id": "goal-a", "todo": todo,
            "actor_agent_id": "agent-a", "registered_agents": ["agent-a"],
            "registry_source": source, "operation_id": operation, "dry_run": False,
            "observed_at": "2026-01-01T00:00:00Z",
        })
    assert committed["status"] == "applied", committed
    identity = {"goal_id": "goal-a", "todo": todo, "actor_agent_id": "agent-a", "dry_run": False}
    expected_digest = hashlib.sha256(json.dumps(identity, ensure_ascii=False, sort_keys=True,
                                                separators=(",", ":")).encode()).hexdigest()
    receipt = committed["original_receipt"]
    assert receipt["request_sha256"] == expected_digest
    update_goal_todo(registry_path=registry, goal_id="goal-a", todo_id=todo_id,
                     role=options["role"], agent_id="agent-a", note="New data after the original create")
    current = read(runtime)
    assert current["todos"][0]["note"] == "New data after the original create"
    command = ["--registry", str(registry), "--format", "json",
               "todo", "add", "--goal-id", "goal-a", "--operation-id", operation]
    for field, value in options.items():
        flag = "--" + field.replace("_", "-")
        if value is True:
            command.append(flag)
        else:
            for entry in value if isinstance(value, list) else [value]:
                # CLI's capability option is singular and repeatable.
                command.extend(["--required-capability" if field == "required_capabilities" else flag, entry])
    if options["role"] == "user" and "agent_id" not in options:
        command.extend(["--agent-id", "agent-a"])
    replay = _invoke_loopx_cli(command)
    assert replay["status"] == "replayed", replay
    assert replay["original_receipt"] == receipt
    assert read(runtime) == current


def project(registry, runtime):
    before = read(runtime)
    _invoke_loopx_cli([
        "--registry", str(registry), "--format", "json",
        "todo", "project-markdown", "--goal-id", "goal-a",
        "--provider-revision", before["provider_revision"], "--execute",
    ])
    assert read(runtime) == before


def test_lost_response_replays_exact_create_after_another_edit(promoted, monkeypatch):
    registry, runtime, state = promoted
    real = provider_create.effect_runtime_result
    def lose_response(method, request, **kwargs):
        real(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=1)
    monkeypatch.setattr(provider_create, "effect_runtime_result", lose_response)
    with pytest.raises(LocalCoordinationAuthorityUnavailable) as error:
        add_goal_todo(**intent(registry))
    assert error.value.code == "todo_create_response_ambiguous"
    assert error.value.payload["operation_id"] == "create-durable-artifact"
    committed = read(runtime)
    assert len(committed["todos"]) == 1
    todo = committed["todos"][0]
    alias = completion_validation_declaration_path(runtime_root=runtime, goal_id="goal-a", todo_id=todo["todo_id"])
    assert not alias.exists()
    declaration = read_completion_validation_declaration(
        runtime_root=runtime, goal_id="goal-a", todo_id=todo["todo_id"],
        expected_digest=todo["completion_validation_sha256"],
    )
    assert declaration["validation_command_argv"][-1] == "raise SystemExit(0)"
    project(registry, runtime)  # Recovery works in another process before retrying creation.
    assert todo["todo_id"] in state.read_text()
    monkeypatch.setattr(provider_create, "effect_runtime_result", real)
    update_goal_todo(registry_path=registry, goal_id="goal-a", todo_id=todo["todo_id"],
                     role="agent", agent_id="agent-a", text="A subsequent work declaration")
    before_retry = read(runtime)
    replay = add_goal_todo(**intent(registry))
    assert replay["status"] == "replayed"
    assert replay["todo_id"] == todo["todo_id"]
    assert read(runtime) == before_retry  # No new commit or stale declaration overwrite.
    with pytest.raises(LocalCoordinationAuthorityUnavailable):
        add_goal_todo(**{**intent(registry), "text": "Different intent with the same operation"})
    assert read(runtime) == before_retry


def test_create_replay_preserves_revised_validator(promoted):
    registry, runtime, _ = promoted
    created = add_goal_todo(**intent(registry))
    todo_id = created["todo_id"]
    update_goal_todo(registry_path=registry, goal_id="goal-a", todo_id=todo_id,
                     role="agent", agent_id="agent-a", update_operation_id="revise-check",
                     update_expected_provider_revision=read(runtime)["provider_revision"],
                     validation_command_json=json.dumps([sys.executable, "-c", "raise SystemExit(7)"]),
                     validation_label="revised artifact check")
    revised = read(runtime)
    add_goal_todo(**intent(registry))
    assert read(runtime) == revised
    for digest in (None, revised["todos"][0]["completion_validation_sha256"]):
        stored = read_completion_validation_declaration(
            runtime_root=runtime, goal_id="goal-a", todo_id=todo_id, expected_digest=digest)
        assert stored["validation_command_argv"][-1] == "raise SystemExit(7)"
    project(registry, runtime)


def test_revision_lost_response_still_projects_exact_new_declaration(promoted, monkeypatch):
    registry, runtime, _ = promoted
    created = add_goal_todo(**intent(registry))
    real = provider_update.effect_runtime_result
    def lose_response(method, request, **kwargs):
        real(method, request, **kwargs)
        raise EffectRuntimeResponseAmbiguous(method, timeout=1)
    monkeypatch.setattr(provider_update, "effect_runtime_result", lose_response)
    with pytest.raises(LocalCoordinationAuthorityUnavailable) as error:
        update_goal_todo(registry_path=registry, goal_id="goal-a", todo_id=created["todo_id"],
                         role="agent", agent_id="agent-a", update_operation_id="revise-after-loss",
                         update_expected_provider_revision=read(runtime)["provider_revision"],
                         validation_command_json=json.dumps([sys.executable, "-c", "raise SystemExit(3)"]))
    assert error.value.code == "runtime_response_ambiguous"
    assert error.value.payload["todo_id"] == created["todo_id"]
    assert error.value.payload["operation_id"] == "revise-after-loss"
    # The public boundary supplies a read of the original operation, never a
    # new write or a claim that its missing response proves writer shutdown.
    command = error.value.payload["recovery_command"]
    assert command[0] == "loopx"
    committed = read(runtime)
    receipt = _invoke_loopx_cli(list(command[1:]), via_subprocess=True)
    assert receipt["status"] == "found" and receipt["operation_id"] == "revise-after-loss"
    assert read(runtime) == committed
    project(registry, runtime)
    canonical = read(runtime)["todos"][0]
    stored = read_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a",
             todo_id=created["todo_id"], expected_digest=canonical["completion_validation_sha256"])
    assert stored["validation_command_argv"][-1] == "raise SystemExit(3)"


def test_prepare_failure_prevents_commit_and_dry_run_publishes_nothing(promoted, monkeypatch):
    registry, runtime, _ = promoted
    before = read(runtime)
    add_goal_todo(**intent(registry), dry_run=True)
    assert not (runtime / "goals/goal-a/todo-validation-declarations").exists()
    def fail(**kwargs):
        raise OSError("private storage unavailable")
    monkeypatch.setattr(provider_create, "prepare_completion_validation_declaration", fail)
    with pytest.raises(OSError, match="private storage"):
        add_goal_todo(**intent(registry))
    assert read(runtime) == before


@pytest.mark.parametrize("corruption", ["content", "identity"])
def test_selected_blob_corruption_cannot_fall_back_to_alias(promoted, corruption):
    registry, runtime, _ = promoted
    todo_id = add_goal_todo(**intent(registry))["todo_id"]
    todo = read(runtime)["todos"][0]
    alias = completion_validation_declaration_path(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id)
    blob = alias.parent / "blobs" / (todo["completion_validation_sha256"] + ".json")
    if os.name == "posix":
        assert blob.stat().st_mode & 0o777 == 0o600
    payload = json.loads(blob.read_text())
    if corruption == "content":
        payload["declaration"]["validation_command_argv"] = ["false"]
    else:
        payload["goal_id"] = "another-goal"
    blob.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="digest or identity"):
        read_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a", todo_id=todo_id,
                                               expected_digest=todo["completion_validation_sha256"])


def test_unselected_prepared_content_does_not_change_canonical_authority(promoted):
    registry, runtime, _ = promoted
    before = read(runtime)
    prepare_completion_validation_declaration(runtime_root=runtime, goal_id="goal-a",
                                             declaration={"validation_command_argv": ["false"]})
    project(registry, runtime)
    assert read(runtime) == before


def test_process_exit_after_commit_recovers_through_public_cli(promoted):
    registry, runtime, _ = promoted
    script = '''
import json, os, sys
from pathlib import Path
from loopx.control_plane.todos import provider_create
from loopx.todos import add_goal_todo
real = provider_create.effect_runtime_result
def exit_after_commit(method, request, **kwargs):
    real(method, request, **kwargs)
    os._exit(77)
provider_create.effect_runtime_result = exit_after_commit
add_goal_todo(registry_path=Path(sys.argv[1]), goal_id="goal-a", role="agent",
    text="Survive process exit", claimed_by="agent-a", agent_id="agent-a",
    operation_id="process-exit-create", validation_command_json='["python3", "-c", "pass"]')
'''
    child = subprocess.run([sys.executable, "-c", script, str(registry)],
                           capture_output=True, text=True, timeout=60)
    assert child.returncode == 77, child.stdout + child.stderr
    before = read(runtime)
    assert len(before["todos"]) == 1
    project(registry, runtime)
    result = _invoke_loopx_cli([
        "--registry", str(registry), "--format", "json",
        "todo", "add", "--goal-id", "goal-a", "--role", "agent", "--text", "Survive process exit",
        "--claimed-by", "agent-a", "--operation-id", "process-exit-create",
        "--validation-command-json", '["python3", "-c", "pass"]',
    ], via_subprocess=True)
    assert result["status"] == "replayed"
    assert result["todo_id"] == before["todos"][0]["todo_id"]
    assert read(runtime) == before


def test_create_transaction_does_not_prefetch_the_complete_source(promoted, monkeypatch):
    registry, runtime, _ = promoted
    reads = []
    real = provider_create.read_canonical_todo

    def observe(**kwargs):
        reads.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(provider_create, "read_canonical_todo", observe)
    created = add_goal_todo(**intent(registry))
    current = read(runtime)
    assert current["todos"][0]["todo_id"] == created["todo_id"]
    assert current["todos"][0]["completion_validation_required"] is True
    # Fresh creation has no source facts to consume in Python. The native
    # transaction validates its complete head; projection retains its own read.
    assert reads == []
    add_goal_todo(**intent(registry))
    assert len(reads) == 1  # Validator replay still verifies the current digest.
    assert reads[0]["todo_id"] == created["todo_id"]
    assert read(runtime) == current


@pytest.mark.parametrize("existing_receipt", [False, True])
def test_create_transaction_rejects_an_inconsistent_complete_head(promoted, existing_receipt):
    registry, runtime, state = promoted
    original = {key: value for key, value in intent(registry).items()
                if not key.startswith("validation_")}
    if existing_receipt:
        add_goal_todo(**original)
    provider = Path(__file__).resolve().parents[2] / "loopx/control_plane/coordination/local_authority_provider.ts"
    script = (
        f"import {{openLocalAuthorityStore}} from {json.dumps(provider.as_uri())};"
        "const store=await openLocalAuthorityStore(process.argv[1],'goal-a');"
        "const loaded=await store.loadAuthority('goal-a');"
        "if(process.argv[2]==='damage'){"
        "const projection=structuredClone(loaded.head);projection.todo_read_model.todo_count+=1;"
        "const commit=await store.commitAuthority({expected_provider_revision:loaded.provider_revision,"
        "operation_id:'inconsistent-fixture',events:[],next_projection:projection,receipts:[]});"
        "if(commit.status!=='applied')throw new Error(JSON.stringify(commit));"
        "}"
        "process.stdout.write(JSON.stringify(await store.loadAuthority('goal-a')));"
    )

    def head(action):
        child = subprocess.run(
            ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
             "-e", script, str(runtime), action], capture_output=True, text=True, timeout=45,
        )
        assert child.returncode == 0, child.stderr
        return json.loads(child.stdout)

    damaged = head("damage")
    display = state.read_bytes()
    with pytest.raises(LocalCoordinationAuthorityUnavailable):
        add_goal_todo(**{**intent(registry), "operation_id": "new-create-on-damaged-head"})
    assert head("read") == damaged
    assert state.read_bytes() == display
    assert len(damaged["head"]["todos"]) == int(existing_receipt)
    if existing_receipt:
        replay = add_goal_todo(**original)
        assert replay["status"] == "replayed"
        assert replay["changed"] is False
        assert replay["projection_delivery"] == "pending"
        assert head("read") == damaged  # A historical receipt grants no new write.
        assert state.read_bytes() == display


def test_missing_promoted_provider_cannot_create_through_markdown(promoted):
    registry, runtime, state = promoted
    before = read(runtime)
    display = state.read_bytes()
    backend = runtime / "authority" / {
        "file_v0": "file-v0", "sqlite_v0": "sqlite-v0",
    }[before["source_authority"]]
    offline = backend.with_name(backend.name + "-offline")
    backend.rename(offline)
    try:
        child = subprocess.run([
            sys.executable, "-m", "loopx.cli", "--registry", str(registry), "--format", "json",
            "todo", "add", "--goal-id", "goal-a", "--role", "agent",
            "--text", "Reject a missing canonical provider", "--claimed-by", "agent-a",
            "--operation-id", "missing-provider-create",
        ], capture_output=True, text=True, timeout=60)
        assert child.returncode != 0, child.stdout + child.stderr
        assert json.loads(child.stdout)["ok"] is False
        assert state.read_bytes() == display
    finally:
        offline.rename(backend)
    assert read(runtime) == before
