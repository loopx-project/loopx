"""Public mode commands must use the selected canonical snapshot after promotion."""
import contextlib
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.testing.canary_harness import write_fixture_registry


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="canonical-handoff-mode-"):
        yield


def _invoke_loopx_module(module: str, argv: list[str]) -> tuple[int, str, str]:
    if module == "loopx.entrypoint":
        from loopx.entrypoint import main as target_main
    elif module == "loopx.cli":
        from loopx.cli import main as target_main
    else:
        raise ValueError(f"unsupported loopx CLI module: {module}")

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
        try:
            exit_code = target_main(argv)
        except SystemExit as exc:
            code = exc.code
            if code is None:
                exit_code = 0
            elif isinstance(code, int):
                exit_code = code
            else:
                stderr_buf.write(str(code))
                exit_code = 1
    return (int(exit_code) if isinstance(exit_code, int) else 0), stdout_buf.getvalue(), stderr_buf.getvalue()


@pytest.fixture(
    params=[
        pytest.param(("file", "loopx.cli"), id="file-loopx.cli"),
        pytest.param(("sqlite", "loopx.cli"), id="sqlite-loopx.cli"),
        pytest.param(("sqlite", "loopx.entrypoint"), id="sqlite-loopx.entrypoint"),
    ]
)
def canonical_mode(tmp_path, request):
    provider, module = request.param
    state = tmp_path / "state.md"
    state.write_text("---\nhandoff_mode: hard_lease\n---\n\n## Agent Todo\n")
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [
        {"id": "mode-goal", "repo": str(tmp_path), "state_file": state.name,
         "coordination": {"registered_agents": ["agent-a", "agent-b"]}}]}))
    projection = build_todo_runtime_shadow_projection(goal_id="mode-goal", handoff_mode="soft_claim", todos=[])
    initialize_canonical_authority(runtime, "mode-goal", projection, state_path=state, provider=provider)
    def cli(*args, family="handoff-mode", via_subprocess: bool = False):
        argv = ["--registry", str(registry), "--format", "json", family, *args, "--goal-id", "mode-goal"]
        if via_subprocess:
            result = subprocess.run([sys.executable, "-m", module, *argv],
                capture_output=True, text=True, timeout=90)
            returncode, stdout, stderr = result.returncode, result.stdout, result.stderr
        else:
            returncode, stdout, stderr = _invoke_loopx_module(module, argv)
        if returncode:
            # Keep the complete native refusal in pytest's captured output;
            # an assertion's abbreviated dictionary cannot diagnose a failure.
            print(f"handoff-mode {args!r} exited {returncode}\n"
                  f"stdout:\n{stdout}\nstderr:\n{stderr}")
        assert stdout, stderr
        return returncode, json.loads(stdout)
    yield state, runtime, cli


def test_handoff_prepare_adopt_and_replay_keep_the_original_todo(canonical_mode):
    state, runtime, cli = canonical_mode
    from loopx.todos import add_goal_todo
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    created = add_goal_todo(
        registry_path=state.parent / "registry.json", goal_id="mode-goal", role="agent",
        text="[P1] Preserve the complete continuation requirement.", claimed_by="agent-a",
        agent_id="agent-a", operation_id="handoff-source",
    )
    todo_id = created["todo_id"]
    args = ["--todo-id", todo_id, "--agent-id", "agent-a", "--workspace", str(state.parent)]
    code, initial = cli("inspect", *args, "--session-id", "source-session", family="handoff",
                        via_subprocess=(runtime.parent.joinpath("runtime.sqlite").exists() or any((runtime / "control-plane").glob("*.sqlite*"))))
    assert code == 0 and initial["note_state"] == "missing", initial
    code, prepared = cli(
        "prepare", *args, "--session-id", "source-session", "--operation-id", "prepare-source",
        "--expected-revision", initial["provider_revision"], "--rationale", "Keep the accepted validation route.",
        "--source-ref", "artifact:validation", family="handoff",
    )
    assert code == 0 and prepared["ok"] is True, prepared
    code, source = cli("inspect", *args, "--session-id", "source-session", family="handoff")
    assert code == 0 and source["note_state"] == "current" and source["can_adopt"] is False
    assert "source session" in source["next_step"].lower()
    code, inspected = cli("inspect", *args, "--session-id", "target-session", family="handoff")
    assert code == 0 and inspected["can_adopt"] is True and inspected["todo_id"] == todo_id, inspected
    adoption = ["adopt", *args, "--session-id", "target-session", "--operation-id", "adopt-source",
                "--expected-revision", inspected["provider_revision"]]
    code, adopted = cli(*adoption, family="handoff")
    assert code == 0 and adopted["current_authority_verified"] is True, adopted
    code, replayed = cli(*adoption, family="handoff")
    assert code == 0 and replayed["current_authority_verified"] is True, replayed
    current = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    assert [(todo["todo_id"], todo["text"], todo["claimed_by"]) for todo in current["todos"]] == [
        (todo_id, "[P1] Preserve the complete continuation requirement.", "agent-a"),
    ]
    assert current["leases"] == []


def test_canonical_show_ignores_stale_or_missing_display(canonical_mode):
    state, _, cli = canonical_mode
    before = state.read_bytes()
    code, result = cli("show")
    assert code == 0 and result["handoff_mode"] == "soft_claim", result
    assert result["source"] == "canonical_provider"
    assert state.read_bytes() == before
    state.unlink()
    code, result = cli("show")
    assert code == 0 and result["handoff_mode"] == "soft_claim", result
    assert not state.exists()


def test_public_set_preview_replay_and_later_mode_preserve_display(canonical_mode):
    state, runtime, cli = canonical_mode
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    def read():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    original = state.read_bytes()
    before = read()
    code, preview = cli("set", "--mode", "hard_lease", "--dry-run", "--operation-id", "mode-intent")
    assert code == 0 and preview["status"] == "planned", preview
    assert read() == before
    code, changed = cli("set", "--mode", "hard_lease", "--operation-id", "mode-intent")
    assert code == 0 and changed["changed"] is True, changed
    after = read()
    assert after["handoff_mode"] == "hard_lease"
    assert after["todos"] == before["todos"] and after["leases"] == before["leases"]
    assert cli("set", "--mode", "soft_claim", "--operation-id", "later-mode")[0] == 0
    later = read()
    code, replay = cli("set", "--mode", "hard_lease", "--operation-id", "mode-intent")
    assert code == 0 and replay["status"] == "replayed" and replay["changed"] is False, replay
    assert read() == later
    code, mismatch = cli("set", "--mode", "soft_claim", "--operation-id", "mode-intent")
    assert code == 1 and mismatch["error_code"] == "coordination_operation_identity_mismatch", mismatch
    assert state.read_bytes() == original
    state.unlink()
    assert cli("set", "--mode", "hard_lease", "--operation-id", "without-display")[0] == 0
    assert cli("show")[1]["handoff_mode"] == "hard_lease"
    assert not state.exists()


def test_canonical_mode_does_not_resurrect_legacy_lease(canonical_mode):
    state, runtime, cli = canonical_mode
    from loopx.control_plane.work_items.task_lease import task_lease_dir
    lease_dir = task_lease_dir(runtime_root=runtime, goal_id="mode-goal")
    lease_dir.mkdir(parents=True, exist_ok=True)
    stale = lease_dir / "todo_legacy.json"
    stale.write_text(json.dumps({"schema_version": "task_lease_v0", "todo_id": "todo_legacy",
        "status": "active", "expires_at": "2099-01-01T00:00:00Z", "owner": "agent-a"}))
    before = stale.read_bytes(), state.read_bytes()
    code, result = cli("set", "--mode", "hard_lease")
    assert code == 0, result
    assert (stale.read_bytes(), state.read_bytes()) == before


def test_public_cli_recovers_retired_mode_receipt_without_reapplying_it(canonical_mode):
    state, runtime, cli = canonical_mode
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    # Persist a pre-retirement receipt through the real selected store. This is
    # historical contract input, not a new legacy intent accepted by today's rule.
    coordination = Path(__file__).resolve().parents[2] / "loopx/control_plane/coordination"
    script = f"""
      import {{openLocalAuthorityStore}} from {json.dumps((coordination / 'local_authority_provider.ts').as_uri())};
      import {{canonicalAuthoritySha256}} from {json.dumps((coordination / 'authority_store_codec.ts').as_uri())};
      const store = await openLocalAuthorityStore(process.argv[1], 'mode-goal');
      const before = await store.loadAuthority();
      if (before.status !== 'loaded') throw new Error(JSON.stringify(before));
      const decision = {{goal_id: 'mode-goal', operation_id: 'historical-legacy',
        previous_mode: 'soft_claim', previous_mode_valid: true, handoff_mode: 'legacy', changed: true}};
      const result = await store.commitAuthority({{operation_id: decision.operation_id,
        expected_provider_revision: before.provider_revision,
        next_projection: {{...before.head, handoff_mode: 'legacy'}},
        events: [{{schema_version: 'loopx_handoff_mode_changed_v0', ...decision}}],
        receipts: [{{schema_version: 'loopx_coordination_handoff_mode_receipt_v0',
          goal_id: decision.goal_id, operation_id: decision.operation_id,
          request_sha256: canonicalAuthoritySha256({{goal_id: decision.goal_id, requested_mode: 'legacy'}}), decision}}]}});
      if (result.status !== 'applied') throw new Error(JSON.stringify(result));
    """
    seeded = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
                             "-e", script, str(runtime)], capture_output=True, text=True, timeout=45)
    assert seeded.returncode == 0, seeded.stderr
    original_display = state.read_bytes()
    retry = ("set", "--mode", "legacy", "--operation-id", "historical-legacy")
    code, original = cli(*retry)
    assert code == 0 and original["status"] == "replayed" and original["changed"] is False, original
    assert original["handoff_mode"] == "legacy"
    assert cli("set", "--mode", "hard_lease", "--operation-id", "later-hard")[0] == 0
    later = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    code, replay = cli(*retry)
    assert code == 0 and replay["status"] == "replayed" and replay["changed"] is False, replay
    assert replay["operation_id"] == "historical-legacy"
    assert replay["handoff_mode"] == "legacy" and replay["previous_mode"] == "soft_claim"
    assert (replay["provider_revision"], replay["cursor"]) == (original["provider_revision"], original["cursor"])
    for args in [
        ("set", "--mode", "legacy"),
        ("set", "--mode", "legacy", "--operation-id", "new-legacy"),
        (*retry, "--dry-run"),
    ]:
        code, rejected = cli(*args)
        assert code == 1 and rejected["changed"] is False, rejected
        assert rejected["error_code"] == "handoff_mode_retired", rejected
    code, rejected = cli("plan-migration", "--mode", "legacy", "--plan", str(runtime.parent / "retired-plan.json"))
    assert code == 1 and rejected["changed"] is False, rejected
    assert rejected["reason_code"] == "handoff_mode_migration_rejected", rejected
    assert not (runtime.parent / "retired-plan.json").exists()
    code, mismatch = cli("set", "--mode", "soft_claim", "--operation-id", "historical-legacy")
    assert code == 1 and mismatch["error_code"] == "coordination_operation_identity_mismatch", mismatch
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True) == later
    assert cli("show")[1]["handoff_mode"] == "hard_lease"
    assert state.read_bytes() == original_display


def test_reviewed_cli_migration_preserves_busy_assignment_and_backs_up(canonical_mode):
    state, runtime, cli = canonical_mode
    from loopx.todos import add_goal_todo
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    registry = runtime.parent / "registry.json"
    todo = add_goal_todo(registry_path=registry, goal_id="mode-goal", role="agent",
                         text="Deliver reviewed work", priority="P1", claimed_by="agent-a",
                         task_class="advancement_task", required_write_scopes=["src/**"],
                         note="Retain this metadata through migration")
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    code, blocked = cli("set", "--mode", "hard_lease")
    assert code == 1 and blocked["error_code"] == "handoff_mode_not_quiescent", blocked
    plan = runtime.parent / "reviewed.json"
    code, preview = cli("plan-migration", "--mode", "hard_lease", "--plan", str(plan))
    assert code == 0 and preview["status"] == "planned", preview
    assert preview["preserved_claim_count"] == 1
    assert not Path(str(plan) + ".backup.jsonl").exists()
    digest = preview["plan_sha256"]
    code, applied = cli("migrate", "--plan", str(plan), "--plan-sha256", digest, "--execute")
    assert code == 0 and applied["status"] == "applied", applied
    assert Path(applied["backup_path"]).is_file()
    assert applied["execution_authority_granted"] is False
    after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    assert after["handoff_mode"] == "hard_lease"
    assert after["todos"] == before["todos"] and after["leases"] == before["leases"]
    assert after["todos"][0]["todo_id"] == todo["todo_id"]
    code, replay = cli("migrate", "--plan", str(plan), "--plan-sha256", digest, "--execute")
    assert code == 0 and replay["status"] == "replayed", replay
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True) == after

    def work(*args, expected_exit=0):
        code, stdout, stderr = _invoke_loopx_module("loopx.cli", [
            "--registry", str(registry), "--format", "json",
            *args, "--goal-id", "mode-goal", "--todo-id", todo["todo_id"],
        ])
        assert code == expected_exit, stdout + stderr
        return json.loads(stdout)
    # Ordinary copy is administrative after migration; lease lineage stays intact.
    assert work("todo", "update", "--agent-id", "agent-a", "--text", "Continued work")["ok"]
    copied = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    assert copied["leases"] == after["leases"]
    rejected = work("todo", "update", "--agent-id", "agent-a", "--note", "Unqualified execution",
                    "--task-lease-idempotency-key", "not-acquired", "--task-lease-expected-version", "1",
                    expected_exit=1)
    assert rejected["error_code"] == "handoff_mode_requires_lease"
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True) == copied
    acquired = work("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "continued-execution",
                    "--expected-version", "0", "--ttl-seconds", "600", "--write-scope", "src/**")
    assert acquired["acquired"] is True
    proof = str(acquired["lease"]["version"])
    assert work("todo", "update", "--agent-id", "agent-a", "--text", "Continued work",
                "--task-lease-idempotency-key", "continued-execution", "--task-lease-expected-version", proof)["ok"] is True
    assert work("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "continued-execution",
                "--expected-version", proof)["released"] is True
    continued = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    assert continued["todos"][0]["text"] == "[P1] Continued work"
    assert continued["todos"][0]["priority"] == "P1"
    assert continued["todos"][0]["note"] == "Retain this metadata through migration"
    assert continued["todos"][0]["required_write_scopes"] == ["src/**"]


def test_reviewed_cli_registration_change_rejects_without_backup_or_policy_write(canonical_mode):
    _, runtime, cli = canonical_mode
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    plan = runtime.parent / "registration-plan.json"
    code, preview = cli("plan-migration", "--mode", "hard_lease", "--plan", str(plan))
    assert code == 0, preview
    registry = runtime.parent / "registry.json"
    value = json.loads(registry.read_text())
    value["goals"][0]["coordination"]["registered_agents"] = ["agent-a"]
    registry.write_text(json.dumps(value))
    before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)
    code, rejected = cli("migrate", "--plan", str(plan), "--plan-sha256", preview["plan_sha256"], "--execute")
    assert code == 1 and rejected["status"] == "failed", rejected
    assert "registered agents changed" in rejected["reason"]
    assert not Path(str(plan) + ".backup.jsonl").exists()
    assert read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True) == before


def test_provider_failure_is_not_a_legacy_fallback(canonical_mode, monkeypatch):
    state, runtime, _ = canonical_mode
    from loopx.control_plane.todos import provider_handoff_mode
    from loopx.control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable
    monkeypatch.setattr(provider_handoff_mode, "effect_runtime_result", lambda *_args, **_kwargs: {
        "status": "unavailable", "reason_code": "synthetic_provider_down", "reason": "Unavailable"})
    before = state.read_bytes()
    with pytest.raises(LocalCoordinationAuthorityUnavailable, match="Unavailable"):
        provider_handoff_mode.set_canonical_handoff_mode(runtime_root=runtime, goal_id="mode-goal",
            mode="hard_lease", operation_id="unavailable", dry_run=False)
    assert state.read_bytes() == before


def test_retired_policy_requires_release_and_reviewed_migration_before_execution(canonical_mode):
    state, runtime, cli = canonical_mode
    from datetime import datetime, timedelta, timezone
    from loopx.todos import add_goal_todo
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted

    registry = runtime.parent / "registry.json"
    write_fixture_registry(project=registry.parent, runtime_root=runtime, registry_path=registry,
        goal_id="mode-goal", domain="software", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a", "agent-b"], quota_allowed_slots=None)
    todo = add_goal_todo(registry_path=registry, goal_id="mode-goal", role="agent",
                         text="Preserve imported ownership", claimed_by="agent-a",
                         task_class="advancement_task", note="Retain original metadata")
    # Imported historical facts are installed directly in this isolated test
    # provider. No current business writer or new legacy lease grant produces them.
    at = datetime.now(timezone.utc).replace(microsecond=0)
    lease = {"schema_version": "task_lease_v0", "goal_id": "mode-goal", "todo_id": todo["todo_id"],
             "owner": "agent-a", "idempotency_key": "imported-execution", "version": 4, "lease_epoch": 2,
             "status": "active", "write_scopes": [], "acquire_ttl_seconds": 600,
             "acquired_at": (at - timedelta(seconds=30)).isoformat(), "updated_at": at.isoformat(),
             "expires_at": (at + timedelta(seconds=600)).isoformat()}
    coordination = Path(__file__).resolve().parents[2] / "loopx/control_plane/coordination"
    script = f"""
      import {{openLocalAuthorityStore}} from {json.dumps((coordination / 'local_authority_provider.ts').as_uri())};
      const store = await openLocalAuthorityStore(process.argv[1], 'mode-goal');
      const before = await store.loadAuthority();
      if (before.status !== 'loaded') throw new Error(JSON.stringify(before));
      const result = await store.commitAuthority({{operation_id: 'imported-policy-fixture',
        expected_provider_revision: before.provider_revision, next_projection: {{...before.head,
          handoff_mode: 'legacy', leases: [{json.dumps(lease)}]}}, events: [], receipts: []}});
      if (result.status !== 'applied') throw new Error(JSON.stringify(result));
    """
    seeded = subprocess.run(["node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
                             "-e", script, str(runtime)], capture_output=True, text=True, timeout=45)
    assert seeded.returncode == 0, seeded.stderr

    def read():
        return read_canonical_todos_if_promoted(runtime_root=runtime, goal_id="mode-goal", include_leases=True)

    def work(*args, expected_exit=0):
        code, stdout, stderr = _invoke_loopx_module("loopx.cli", [
            "--registry", str(registry), "--format", "json",
            *args, "--goal-id", "mode-goal", "--todo-id", todo["todo_id"],
        ])
        assert code == expected_exit, stdout + stderr
        return json.loads(stdout)

    before = read()
    inspected = work("task-lease", "inspect")
    assert inspected["active"] is False
    assert inspected["executor_constraint"]["reason"] == "handoff_mode_retired"
    assert inspected["lease"] == lease
    code, guard = cli("should-run", "--agent-id", "agent-a", "--runtime-profile", "generic_cli",
                      "--context-delivery", "off", family="quota")
    assert code == 0 and guard["status_health_ok"] is True, guard
    assert guard["should_run"] is False and guard["normal_delivery_allowed"] is False
    preparation = guard["execution_preparation"]
    assert preparation["reason_code"] == "handoff_mode_retired"
    assert preparation["handoff_mode"] == "legacy" and "claim" not in preparation
    assert read() == before
    for args in [
        ("todo", "claim", "--agent-id", "agent-a", "--claimed-by", "agent-a"),
        ("todo", "update", "--agent-id", "agent-a", "--note", "Unreviewed work"),
        ("todo", "complete", "--agent-id", "agent-a", "--no-follow-up", "--note", "Bounded completion"),
        ("todo", "update", "--agent-id", "agent-a", "--note", "Old proof cannot authorize",
         "--task-lease-idempotency-key", "imported-execution", "--task-lease-expected-version", "4"),
    ]:
        refused = work(*args, expected_exit=1)
        assert (refused.get("error_code") or refused.get("reason_code")) == "handoff_mode_retired", refused
        assert read() == before
    released = work("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "imported-execution",
                    "--expected-version", "4")
    assert released["released"] is True
    retained = read()
    assert retained["handoff_mode"] == "legacy" and retained["todos"] == before["todos"]
    assert retained["leases"][0]["status"] == "released"
    assert retained["leases"][0]["version"] == 4 and retained["leases"][0]["lease_epoch"] == 2
    plan = runtime.parent / "retired-policy-upgrade.json"
    code, planned = cli("plan-migration", "--mode", "hard_lease", "--plan", str(plan))
    assert code == 0 and planned["status"] == "planned", planned
    assert read() == retained
    digest = planned["plan_sha256"]
    code, applied = cli("migrate", "--plan", str(plan), "--plan-sha256", digest, "--execute")
    assert code == 0 and applied["status"] == "applied", applied
    assert applied["execution_authority_granted"] is False
    assert Path(applied["backup_path"]).is_file()
    migrated = read()
    assert migrated["handoff_mode"] == "hard_lease"
    assert migrated["todos"] == retained["todos"] and migrated["leases"] == retained["leases"]
    acquired = work("task-lease", "acquire", "--owner", "agent-a", "--idempotency-key", "new-execution",
                    "--expected-version", "4", "--ttl-seconds", "600")
    assert acquired["acquired"] is True and acquired["lease"]["version"] == 5
    assert acquired["lease"]["lease_epoch"] == 3
    assert work("todo", "update", "--agent-id", "agent-a", "--note", "Reviewed current work",
                "--task-lease-idempotency-key", "new-execution", "--task-lease-expected-version", "5")["ok"] is True
    later = read()
    code, replay = cli("migrate", "--plan", str(plan), "--plan-sha256", digest, "--execute")
    assert code == 0 and replay["status"] == "replayed", replay
    assert read() == later, "historical migration cannot overwrite later execution"
    assert work("task-lease", "release", "--owner", "agent-a", "--idempotency-key", "new-execution",
                "--expected-version", "5")["released"] is True
    assert state.exists()


def test_research_checkpoint_canonical_context_shares_request_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.hosts import research_checkpoint

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    def _fake_snapshot(*, rpc, **kwargs):
        rpc("noop.one", {})
        rpc("noop.two", {})
        return {"status": "loaded"}

    monkeypatch.setattr(research_checkpoint, "read_canonical_snapshot", _fake_snapshot)
    monkeypatch.setattr(
        research_checkpoint,
        "effect_runtime_result",
        lambda method, payload, **kw: revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {},
    )
    out = research_checkpoint.canonical_context(
        {"LOOPX_RUNTIME_ROOT": str(tmp_path), "LOOPX_GOAL_ID": "mode-goal"},
        deadline=9e12,
    )
    assert out["goal_id"] == "mode-goal"
    assert len(revisions) == 2 and all(rev is not None for rev in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_chat_loopx_mode_snapshot_shares_request_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from loopx.chat.loopx_mode import ChatLoopXMode
    from loopx.control_plane import effect_runtime

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    mode = ChatLoopXMode(SimpleNamespace(store=SimpleNamespace(loopx_ingress=lambda sid: []), registry_path=Path("registry.json")))
    monkeypatch.setattr(
        mode,
        "_session",
        lambda sid: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"goal_id": "mode-goal"}),
    )
    monkeypatch.setattr(
        mode,
        "_goal",
        lambda session: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"id": "mode-goal"}),
    )
    snap = mode.snapshot("sess-1")
    assert snap["ok"] is True
    assert len(revisions) == 2 and all(rev is not None for rev in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None


def test_chat_actions_preview_shares_request_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.control_plane.collaboration.action_store import ChatActionStore
    from loopx.chat.actions import ChatActionService
    from loopx.control_plane import effect_runtime

    revisions: list[str | None] = []
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    svc = ChatActionService(store=ChatActionStore(tmp_path / "actions"), registry_path=tmp_path / "registry.json")
    monkeypatch.setattr(
        svc,
        "_normalize",
        lambda kind, params: (revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get()) or {"reason": "r"}),
    )

    def _stop_preview(**kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        raise RuntimeError("spy-stop")

    monkeypatch.setattr(svc, "_prepare_objective_preview", _stop_preview)
    with pytest.raises(RuntimeError, match="spy-stop"):
        svc.preview({
            "action_kind": "goal.update",
            "normalized_parameters": {"reason": "r"},
            "context": {"kind": "goal", "goal_id": "mode-goal"},
            "idempotency_key": "idem-1",
        })
    assert len(revisions) == 2 and all(rev is not None for rev in revisions)
    assert len(set(revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
