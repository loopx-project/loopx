"""Real local CLI: reread only the decision after a relevant source changes."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.entrypoint import main as entrypoint_main
from tests.control_plane.canonical_authority_fixture import (
    advance_canonical_fixture_authority,
    managed_module_sqlite_runtime,
)
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, TODO_ID, TURN_ID, REPO_ROOT, _run_cli as _orig_run_cli,
    _write_fixture, _spend_run_count,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="checkpoint-read-"):
        yield


@pytest.fixture(scope="module", autouse=True)
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _run_cli_in_process(
    registry_path: Path,
    runtime: Path,
    *args: str,
    cwd: Path = REPO_ROOT,
    raw_guard: bool = True,
) -> tuple[int, dict]:
    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    argv = [
        "--registry", str(registry_path),
        "--runtime-root", str(runtime),
        "--format", "json",
        *args,
    ]
    out, err = io.StringIO(), io.StringIO()
    prev_cwd = os.getcwd()
    try:
        os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = entrypoint_main(argv)
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else 1
    finally:
        os.chdir(prev_cwd)
    return rc, json.loads(out.getvalue())


@pytest.fixture(autouse=True)
def _in_process_quota_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    import tests.control_plane.test_quota_settlement_cli as settlement_cli

    monkeypatch.setattr(settlement_cli, "_run_cli", _run_cli_in_process)
    monkeypatch.setitem(globals(), "_run_cli", _run_cli_in_process)


_run_cli = _orig_run_cli


def _export_vision(tmp_path: Path) -> Path:
    vision = tmp_path / "vision.json"
    vision.write_text(json.dumps({
        "vision_patch": {"vision_summary": "Validate the export.", "acceptance_summary": "The export exists."},
        "path_delta": {"outcome": "continue", "prior_assumption": "The export is required.",
                       "observed_reality": "The scoped export is still required.", "retained": ["Check the export."],
                       "evidence_refs": ["requirement:export"]}}))
    return vision


def _missing(root: Path, *, provider: str = "sqlite", vision: Path | None = None, history=()):
    project, runtime, registry = _write_fixture(root, provider=provider)
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID)
    vision_args = ("--agent-vision-json", str(vision)) if vision else (
        "--vision-summary", "Validate the scoped change.", "--vision-acceptance", "Focused checks pass.")
    for args in (
        ("refresh-state", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
         *vision_args,
         "--no-global-sync", "--suppress-external-sinks"),
        ("quota", "should-run", "--codex-app", *binding, ),
    ):
        rc, result = _run_cli(registry, runtime, *args, cwd=project)
        assert rc == 0, result
    if history:
        with (runtime / "goals" / GOAL_ID / "runs" / "index.jsonl").open("a") as stream:
            for row in history:
                stream.write(json.dumps(row) + "\n")
    delivery = ("refresh-state", *binding, "--classification", "validated_change",
                "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
                "--no-global-sync", "--suppress-external-sinks")
    rc, original = _run_cli(registry, runtime, *delivery, cwd=project)
    assert rc == 0 and original["vision_checkpoint"]["decision"] == "missing_required", original
    return project, runtime, registry, binding, delivery, original


def test_checkpoint_recovery_is_not_a_fresh_turn_preflight(tmp_path):
    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
               "--todo-id", TODO_ID, "--turn-instance-id", TURN_ID)
    rc, admitted = _orig_run_cli(registry, runtime, "quota", "should-run",
                                  "--codex-app", *binding, cwd=project)
    assert rc == 0, admitted
    rc, recovery = _orig_run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 1, recovery
    assert recovery["error"] == "checkpoint-context requires the original committed Turn writeback"
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize(
    "provider,suffix",
    [
        ("file", ""),
        ("sqlite", "@case-a/run-1"),
        ("file", "@case-a:run-1"),
    ],
    ids=["file-plain", "sqlite-slash-suffix", "file-colon-suffix"],
)
def test_public_scoped_wait_retains_dependency_through_original_turn_recovery(
    tmp_path, provider, suffix,
):
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.goals.goal_frontier.fallback_source import select_fallback_source_items
    from loopx.control_plane.effect_runtime import restart_effect_runtime

    project, runtime, registry, binding, delivery, original = _missing(tmp_path, provider=provider)
    source = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL_ID)["todos"]
    monitor_id = "todo_scope_monitor"
    source.append({"schema_version": "todo_item_v0", "todo_id": monitor_id, "index": 2,
                   "role": "agent", "status": "open", "done": False, "text": "Observe case changes.",
                   "task_class": "continuous_monitor", "archive_state": "active",
                   "source_section": "Agent Todo", "claimed_by": AGENT_ID,
                   "material_change_generation": 0})
    successor_id = "todo_independent_successor"
    source.append({"schema_version": "todo_item_v0", "todo_id": successor_id, "index": 3,
                   "role": "agent", "status": "open", "done": False, "text": "Validate independent work.",
                   "task_class": "advancement_task", "action_kind": "validate", "archive_state": "active",
                   "source_section": "Agent Todo", "claimed_by": AGENT_ID})
    advance_canonical_fixture_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=source, handoff_mode="soft_claim"),
        operation_id="fixture-monitor-source")
    token = f"monitor_changed:{monitor_id}{suffix}"
    rc, updated = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--resume-when", token,
        "--successor-todo-id", successor_id,
        "--execute", cwd=project)
    assert rc == 0 and updated["ok"], json.dumps(updated)
    source = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=GOAL_ID)["todos"]
    assert next(row for row in source if row["todo_id"] == TODO_ID)["resume_when"] == token
    index = runtime / f"goals/{GOAL_ID}/runs/index.jsonl"
    before = index.read_bytes()
    original_bytes = Path(original["json_path"]).read_bytes()

    rc, context = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0, context
    assert [row["todo_id"] for row in context["basis"]["dependencies"]] == [monitor_id]
    assert context["basis"]["todo"]["resume_when"] == token
    selected = select_fallback_source_items(source, {TODO_ID})
    assert isinstance(selected, list)
    assert {row["todo_id"] for row in selected} == {TODO_ID, monitor_id}
    rc, changed = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", monitor_id, "--agent-id", AGENT_ID, "--note", "New source evidence.",
        "--execute", cwd=project)
    assert rc == 0 and changed["ok"], changed
    supplement = (*delivery, "--vision-unchanged-reason", "The scoped dependency still applies.")
    rc, stale = _run_cli(registry, runtime, *supplement,
        "--checkpoint-read-context", context["read_context_id"], cwd=project)
    assert rc == 1 and stale["error_code"] == "checkpoint_read_context_stale", stale
    assert "dependencies" in stale["checkpoint_read_context"]["changed_components"]
    assert index.read_bytes() == before

    retired = restart_effect_runtime(wait_for_exit=True)
    assert retired["status"] == "stopped", retired
    rc, fresh = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0, fresh
    assert fresh["basis"]["dependencies"][0]["note"] == "New source evidence."
    rc, repaired = _run_cli(registry, runtime, *supplement,
        "--checkpoint-read-context", fresh["read_context_id"], cwd=project)
    assert rc == 0 and repaired["vision_checkpoint"]["satisfied"], repaired
    assert repaired["settlement_identity"] == original["settlement_identity"]
    after = index.read_bytes()
    rc, replay = _run_cli(registry, runtime, *supplement,
        "--checkpoint-read-context", fresh["read_context_id"], cwd=project)
    assert rc == 0 and replay["idempotent_replay"], replay
    assert index.read_bytes() == after
    assert Path(original["json_path"]).read_bytes() == original_bytes
    assert _spend_run_count(runtime) == 0


def test_missing_replaced_stale_context_requires_reread_and_preserves_delivery(tmp_path):
    project, runtime, registry, binding, delivery, original = _missing(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    index = runtime / f"goals/{GOAL_ID}/runs/index.jsonl"
    before = index.read_bytes()
    original_bytes = Path(original["json_path"]).read_bytes()
    vision = ("--vision-unchanged-reason", "The current scope and acceptance still apply.")
    rc, missing = _run_cli(registry, runtime, *delivery, *vision, cwd=project)
    assert rc == 1 and missing["error_code"] == "checkpoint_read_context_required", missing
    rc, a = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0, a
    rc, b = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0 and b["read_context_id"] != a["read_context_id"], b
    rc, replaced = _run_cli(registry, runtime, *delivery, *vision,
        "--checkpoint-read-context", a["read_context_id"], cwd=project)
    assert rc == 1 and replaced["error_code"] == "checkpoint_read_context_unknown_or_replaced", replaced

    # A synthetic source edit represents a peer's completed update. The separate
    # concurrency test proves the cooperating writer cannot cross the commit guard.
    rc, updated = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--text", "Validate the updated delivery scope.",
        "--execute", cwd=project)
    assert rc == 0 and updated["ok"], updated
    rc, stale = _run_cli(registry, runtime, *delivery, *vision,
        "--checkpoint-read-context", b["read_context_id"], cwd=project)
    assert rc == 1 and stale["error_code"] == "checkpoint_read_context_stale", stale
    assert "todo" in stale["checkpoint_read_context"]["changed_components"]
    assert index.read_bytes() == before
    assert Path(original["json_path"]).read_bytes() == original_bytes
    assert _spend_run_count(runtime) == 0

    rc, fresh = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0 and "updated delivery scope" in fresh["basis"]["todo"]["text"], fresh
    supplement = (*delivery, *vision, "--checkpoint-read-context", fresh["read_context_id"])
    rc, result = _run_cli(registry, runtime, *supplement, cwd=project)
    assert rc == 0 and result["appended"] and result["vision_checkpoint"]["satisfied"], result
    assert result["vision_checkpoint"]["read_context"]["read_context_id"] == fresh["read_context_id"]
    after = index.read_bytes()
    rc, inapplicable = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 1 and inapplicable["error_code"] == "checkpoint_context_not_missing", inapplicable
    assert inapplicable["checkpoint_read_context"]["reread_required"] is False
    assert "normal guard" in inapplicable["error"]
    assert index.read_bytes() == after, "an inapplicable recovery must not append another receipt"
    state.write_text(state.read_text(encoding="utf-8") + "\n## Acceptance\n\nNew acceptance after commit.\n", encoding="utf-8")
    rc, replay = _run_cli(registry, runtime, *supplement, cwd=project)
    assert rc == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert index.read_bytes() == after
    assert Path(original["json_path"]).read_bytes() == original_bytes
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_large_goal_context_keeps_complete_basis_and_checkpoint_only_recovery(
    tmp_path, provider,
):
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

    project, runtime, registry, binding, delivery, original = _missing(tmp_path, provider=provider)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    if provider != "legacy":
        todo = {"schema_version": "todo_item_v0", "todo_id": TODO_ID, "index": 1,
                "role": "agent", "status": "open", "done": False,
                "text": "Validate and settle the selected delivery.",
                "task_class": "advancement_task", "archive_state": "active",
                "source_section": "Agent Todo"}
        projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=[todo])
        advance_canonical_fixture_authority(runtime, GOAL_ID, projection, operation_id="fixture-checkpoint-context")
    # The original failure came from complete source prose, not from the
    # small prior Turn receipt. Retain the original over-2-MiB workload even
    # when a larger ordinary wire lets it travel inline.
    large_prose = "This is retained Goal context.\n" * 115_000
    assert len(large_prose.encode()) > 2 * 1024 * 1024
    state.write_text(state.read_text(encoding="utf-8") + "\n## Context\n\n" + large_prose,
                     encoding="utf-8")
    rc, context = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0, {key: value for key, value in context.items() if key != "basis"}
    assert context["basis"]["goal"]["prose"].endswith(large_prose.strip())
    assert context["basis"]["source"]["authority"] == (
        "legacy_markdown" if provider == "legacy" else f"{provider}_v0")
    state.write_text(state.read_text(encoding="utf-8") + "\nUpdated acceptance context.\n",
                     encoding="utf-8")
    supplement = (*delivery,
        "--vision-unchanged-reason", "The current scope and acceptance still apply.")
    rc, stale = _run_cli(registry, runtime, *supplement,
        "--checkpoint-read-context", context["read_context_id"], cwd=project)
    assert rc == 1 and stale["error_code"] == "checkpoint_read_context_stale", stale
    assert "goal" in stale["checkpoint_read_context"]["changed_components"]
    rc, context = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0 and context["basis"]["goal"]["prose"].endswith(
        "Updated acceptance context."), context.get("error")
    rc, result = _run_cli(registry, runtime, *supplement,
        "--checkpoint-read-context", context["read_context_id"], cwd=project)
    assert rc == 0 and result["vision_checkpoint"]["satisfied"], result
    assert result["settlement_identity"] == original["settlement_identity"]
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_context_reads_real_canonical_todo_and_owner_acceptance(tmp_path, monkeypatch, provider):
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.coordination.local_authority_shadow_projection import canonical_bytes
    from loopx.control_plane.goals.checkpoint_context_io import read_checkpoint_context
    import hashlib

    if provider == "sqlite":
        import tempfile
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    project, runtime, registry, _, _, _ = _missing(tmp_path, provider=provider)
    todo = {"schema_version": "todo_item_v0", "todo_id": TODO_ID, "index": 1,
            "role": "agent", "status": "done", "done": True, "text": "Canonical delivered result",
            "task_class": "advancement_task", "archive_state": "active", "source_section": "Agent Todo"}
    projection = build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=[todo])
    document = {"objective": "Canonical owner objective", "non_goals": [], "bindings": [],
        "criteria": [{"id": "renders", "description": "The page renders", "validation_argv": ["true"],
                      "validation_timeout_seconds": 5, "validation_files": []}]}
    projection["goal_acceptance"] = {"schema_version": "loopx_goal_acceptance_v0", "enabled": True,
        "revision": 1, "digest": hashlib.sha256(canonical_bytes(document)).hexdigest(),
        "document": document, "bindings": [], "verification": None}
    advance_canonical_fixture_authority(runtime, GOAL_ID, projection, operation_id="fixture-checkpoint-context")
    context = read_checkpoint_context(registry_path=registry, runtime_root_override=str(runtime),
        goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID, turn_instance_id=TURN_ID)
    assert context["basis"]["todo"]["text"] == "Canonical delivered result"
    assert context["basis"]["goal"]["acceptance"]["contract"]["objective"] == "Canonical owner objective"
    assert context["basis"]["goal"]["acceptance"]["contract"]["criteria"] == document["criteria"]
    assert context["basis"]["source"]["authority"] == f"{provider}_v0"


def test_read_and_check_resolve_checkpoint_once_without_retired_calls(tmp_path, monkeypatch):
    from loopx.control_plane.goals import checkpoint_context_io
    from loopx.control_plane.quota.settlement import SettlementIdentity

    project, runtime, registry, _, _, _ = _missing(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    calls = []
    resolve = checkpoint_context_io._checkpoint_effect

    def observe(method, request):
        calls.append((method, request.get("phase")))
        return resolve(method, request)

    monkeypatch.setattr(checkpoint_context_io, "_checkpoint_effect", observe)
    context = checkpoint_context_io.read_checkpoint_context(
        registry_path=registry, runtime_root_override=str(runtime), goal_id=GOAL_ID,
        agent_id=AGENT_ID, todo_id=TODO_ID, turn_instance_id=TURN_ID,
    )
    assert calls == [("goal.checkpoint_read_context.resolve", "read")]

    identity = SettlementIdentity.from_runtime_payload(context["settlement_identity"])
    calls.clear()
    with checkpoint_context_io.checkpoint_commit_guard(
        runtime_root=runtime, registry_path=registry, state_file=state,
        identity=identity, read_context_id=context["read_context_id"],
    ) as checked:
        assert checked["ok"]
    assert calls == [("goal.checkpoint_read_context.resolve", "check")]


def test_source_writers_remain_excluded_until_checkpoint_append(tmp_path, monkeypatch):
    from loopx import state_refresh
    from loopx.control_plane.coordination.shadow_management import shadow_maintenance_lock_target
    from loopx.control_plane.goals.checkpoint_context_io import read_checkpoint_context

    project, runtime, registry, _, _, original = _missing(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    context = read_checkpoint_context(registry_path=registry, runtime_root_override=str(runtime),
        goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID, turn_instance_id=TURN_ID)
    # Two independent processes exercise the same mutexes used by the actual
    # canonical acceptance writer and legacy state writer, while refresh is at
    # its real persistence seam (after validation and immediately before append).
    script = """
from pathlib import Path
import sys
from loopx.file_lock import exclusive_cross_runtime_file_lock, LockAcquireTimeoutError
try:
    with exclusive_cross_runtime_file_lock(Path(sys.argv[1]), timeout_seconds=0):
        print('acquired')
except LockAcquireTimeoutError:
    print('held')
"""

    control = REPO_ROOT / "loopx/control_plane"
    node_script = (
        f"import {{withFileMutationLock}} from {json.dumps((control / 'effect_runtime_io.ts').as_uri())};"
        f"import {{EffectRuntimeLockTimeoutError}} from {json.dumps((control / 'effect_runtime_errors.ts').as_uri())};"
        f"import {{shadowMaintenanceLockPath}} from {json.dumps((control / 'coordination/shadow_management.ts').as_uri())};"
        "try {await withFileMutationLock(shadowMaintenanceLockPath(process.argv[1], process.argv[2]),"
        "async()=>process.stdout.write('acquired'),0);} catch(error) {"
        "if(!(error instanceof EffectRuntimeLockTimeoutError))throw error;process.stdout.write('held');}"
    )

    def probe(target):
        command = ([sys.executable, "-c", script, str(target)] if target == state else
                   ["node", "--no-warnings", "--experimental-strip-types", "--input-type=module",
                    "-e", node_script, str(runtime), GOAL_ID])
        result = subprocess.run(command,
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)})
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    targets = (state, shadow_maintenance_lock_target(runtime, GOAL_ID))
    reserve = state_refresh.reserve_unique_run_paths
    inspected = []

    def before_append(*args, **kwargs):
        for target in targets:
            assert probe(target) == "held"
        inspected.append(True)
        return reserve(*args, **kwargs)

    monkeypatch.setattr(state_refresh, "reserve_unique_run_paths", before_append)
    result = state_refresh.refresh_state_run(registry_path=registry, runtime_root_override=str(runtime),
        goal_id=GOAL_ID, agent_id=AGENT_ID, todo_id=TODO_ID, turn_instance_id=TURN_ID,
        project=None, state_file=None, classification="validated_change", recommended_action=None,
        delivery_batch_scale="implementation", delivery_outcome="outcome_progress",
        vision_unchanged_reason="The current basis remains applicable.",
        checkpoint_read_context_id=context["read_context_id"], dry_run=False, sync_global=False,
        external_delivery={"suppress": True, "resume_key": None})
    assert result["appended"] and result["vision_checkpoint"]["satisfied"]
    assert inspected == [True]
    for target in targets:
        assert probe(target) == "acquired"
    assert result["settlement_identity"] == original["settlement_identity"]
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_scoped_failure_invalidates_vision_reuse_until_reread(tmp_path, provider):
    project, runtime, registry, binding, delivery, original = _missing(
        tmp_path, provider=provider, vision=_export_vision(tmp_path))

    def cli(*args, expected=0):
        code, result = _run_cli(registry, runtime, *args, cwd=project)
        assert code == expected, result
        return result

    def acceptance(action, *args, expected=0):
        return cli("goal-acceptance", action, "--goal-id", GOAL_ID, *args, expected=expected)

    document = project / "checks.json"
    document.write_text(json.dumps({
        "scope": {"kind": "selected_work", "todo_ids": [TODO_ID]},
        "objective": "Deliver a verified export", "non_goals": [],
        "criteria": [{"id": "export", "description": "Export exists", "validation_argv": [
            sys.executable, "-c", "from pathlib import Path; assert Path('artifact').exists()"]}],
        "bindings": [{"todo_id": TODO_ID, "criterion_ids": ["export"]}],
    }))
    acceptance("configure", "--document", str(document), "--expected-provider-revision",
               acceptance("inspect")["provider_revision"], "--operation-id", "setup-checks", "--execute")
    read = cli("checkpoint-context", *binding)
    retry = (*delivery, "--vision-unchanged-reason", "The original route still covers this export.",
             "--checkpoint-read-context")
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    before = index.read_bytes()
    assert not acceptance("verify", "--agent-id", AGENT_ID, "--execute", expected=1)["checks_passed"]
    stale = cli(*retry, read["read_context_id"], expected=1)
    assert stale["error_code"] == "checkpoint_read_context_stale"
    assert stale["checkpoint_read_context"]["changed_components"] == ["goal"]
    assert index.read_bytes() == before and _spend_run_count(runtime) == 0
    failed = cli("checkpoint-context", *binding)
    assert failed["basis"]["goal"]["acceptance"]["failed_checks"] == [
        {"todo_id": TODO_ID, "criterion_ids": ["export"]}]
    (project / "artifact").touch()
    assert acceptance("verify", "--agent-id", AGENT_ID, "--execute")["checks_passed"]
    assert cli(*retry, failed["read_context_id"], expected=1)["error_code"] == "checkpoint_read_context_stale"
    repaired = cli("checkpoint-context", *binding)
    assert repaired["versions"] == read["versions"]
    decision = cli(*retry, repaired["read_context_id"])
    assert decision["settlement_identity"] == original["settlement_identity"]
    assert decision["vision_checkpoint"]["decision"] == "unchanged_with_reason"
    assert decision["vision_checkpoint"]["continuity_basis"]["vision_generated_at"] == (
        read["basis"]["agent_vision"]["generated_at"])
    assert decision["vision_checkpoint"]["satisfied"] and not decision["vision_checkpoint"].get("acceptance_gaps")
    assert decision.get("agent_vision") is None
    saved = index.read_bytes()
    assert cli(*retry, repaired["read_context_id"])["idempotent_replay"]
    assert index.read_bytes() == saved and _spend_run_count(runtime) == 0


def test_unchanged_vision_uses_the_baseline_read_for_this_agent_and_lifetime(tmp_path):
    # Public synthetic history. The first two rows are in reverse wall-clock order.
    def entry(at, **overrides):
        return {"goal_id": GOAL_ID, "agent_id": AGENT_ID, "generated_at": at,
                "agent_vision": {"agent_id": AGENT_ID, "state": "vision_patch_proposed",
                                 "vision_patch": {"vision_summary": "Same route."}}, **overrides}

    current = "2090-01-01T02:00:00Z"
    history = [entry(current), entry("2090-01-01T08:00:00+08:00"),
               entry("2090-01-02T00:00:00Z", agent_id="peer"),
               entry("2090-01-03T00:00:00Z", goal_ref={"goal_id": GOAL_ID, "goal_instance_id": "other"})]
    project, runtime, registry, binding, delivery, _ = _missing(tmp_path, history=history)
    rc, read = _run_cli(registry, runtime, "checkpoint-context", *binding, cwd=project)
    assert rc == 0, read
    assert read["basis"]["agent_vision"]["generated_at"] == current
    rc, saved = _run_cli(registry, runtime, *delivery, "--vision-unchanged-reason", "The scope still applies.",
                         "--checkpoint-read-context", read["read_context_id"], cwd=project)
    assert rc == 0, saved
    assert saved["vision_checkpoint"]["continuity_basis"]["vision_generated_at"] == current
