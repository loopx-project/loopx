"""A canonical completion dependency must fence execution, not only selection."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from canonical_authority_fixture import initialize_canonical_authority

from loopx.cli import main as cli_main
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection

REPO = Path(__file__).resolve().parents[2]
GOAL = "dependency-execution"
WAITING = "todo_waiting"
PREREQUISITE = "todo_prerequisite"
FALLBACK = "todo_fallback"

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


@pytest.fixture
def prior_wait():
    return None


@pytest.fixture(params=["file", "sqlite"])
def canonical_dependency(request, tmp_path, prior_wait):
    runtime, state, registry = tmp_path / "runtime", tmp_path / "state.md", tmp_path / "registry.json"
    state.write_text("# Synthetic dependency execution\n\n## Agent Todo\n")
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": GOAL, "repo": str(tmp_path), "state_file": state.name,
        "coordination": {"registered_agents": ["agent-a", "agent-b"]},
        "spawn_policy": {"spawn_allowed": True, "max_children": 4,
                         "explore_harness": {"enabled": True}},
    }]}))
    todos = [{
        "schema_version": "todo_item_v0", "todo_id": todo_id, "role": "agent",
        "status": "open", "done": False, "text": text, "archive_state": "active",
        "source_section": "Agent Todo", "index": index, "task_class": "advancement_task",
        "claimed_by": owner,
    } for index, (todo_id, text, owner) in enumerate([
        (PREREQUISITE, "Complete the actual prerequisite", "agent-b"),
        (WAITING, "Wait for the prerequisite before executing", "agent-a"),
        (FALLBACK, "Advance unrelated work while waiting", "agent-a"),
    ], 1)]
    if prior_wait:
        todos[0].update(status="done", done=True, archive_state=prior_wait,
                        superseded_by=FALLBACK, successor_todo_ids=[FALLBACK])
        todos[1].update(resume_when=f"todo_done:{PREREQUISITE}")
    projection = build_todo_runtime_shadow_projection(
        goal_id=GOAL, handoff_mode="hard_lease", leases=[], todos=todos,
    )
    initialize_canonical_authority(runtime, GOAL, projection, state_path=state, provider=request.param)

    def cli(command, todo_id, *arguments, expected_exit=0, via_subprocess=False):
        argv = [
            "--registry", str(registry), "--format", "json", *command,
            "--goal-id", GOAL, *(["--todo-id", todo_id] if todo_id else []),
            *(str(arg) for arg in arguments),
        ]
        if via_subprocess:
            result = subprocess.run([
                sys.executable, "-m", "loopx.cli", *argv,
            ], cwd=REPO, text=True, capture_output=True, timeout=60, check=False)
            assert result.returncode == expected_exit, result.stdout + result.stderr
            return json.loads(result.stdout)
        stdout_buf = io.StringIO()
        stderr_buf = io.StringIO()
        prev_cwd = os.getcwd()
        try:
            os.chdir(REPO)
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                try:
                    code = cli_main(argv)
                except SystemExit as exc:
                    if exc.code is None:
                        code = 0
                    elif isinstance(exc.code, int):
                        code = exc.code
                    else:
                        stderr_buf.write(str(exc.code))
                        code = 1
        finally:
            os.chdir(prev_cwd)
        assert code == expected_exit, stdout_buf.getvalue() + stderr_buf.getvalue()
        return json.loads(stdout_buf.getvalue())

    yield cli


def _acquire(cli, todo_id, owner, key, version=0, expected_exit=0):
    return cli(["task-lease", "acquire"], todo_id, "--owner", owner, "--idempotency-key", key,
               "--expected-version", str(version), "--ttl-seconds", "600", expected_exit=expected_exit)


def _arm_wait(cli, lease_version):
    return cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
               "--resume-when", f"todo_done:{PREREQUISITE}", "--successor-todo-id", FALLBACK,
               "--task-lease-idempotency-key", "waiting-original",
               "--task-lease-expected-version", str(lease_version))


def _complete(cli, todo_id, owner, key, version):
    return cli(["todo", "complete"], todo_id, "--agent-id", owner,
               "--task-lease-idempotency-key", key, "--task-lease-expected-version", str(version),
               "--evidence", "validation://synthetic-dependency-execution",
               *([] if todo_id == WAITING else ["--no-follow-up"]))


def test_wait_fences_current_proof_and_completion_but_allows_cleanup(canonical_dependency):
    cli = canonical_dependency
    first = _acquire(cli, WAITING, "agent-a", "waiting-original")
    assert first["acquired"]
    _arm_wait(cli, first["lease"]["version"])
    waiting = cli(["todo", "list"], WAITING)["todo"]
    assert waiting["resume_ready"] is False
    assert waiting["resume_condition"]["target_status"] == "open"

    # Replaying a successful receipt cannot supply executable current proof.
    assert not _acquire(cli, WAITING, "agent-a", "waiting-original", expected_exit=1)["ok"]
    assert not cli(["task-lease", "renew"], WAITING, "--owner", "agent-a",
                   "--idempotency-key", "waiting-original", "--expected-version", "1",
                   "--ttl-seconds", "600", expected_exit=1)["ok"]
    rejected = cli(["todo", "complete"], WAITING, "--agent-id", "agent-a",
                   "--task-lease-idempotency-key", "waiting-original", "--task-lease-expected-version", "1",
                   "--evidence", "validation://premature-completion", expected_exit=1)
    assert not rejected["ok"]
    assert rejected["failure_kind"] == "decision_rejection"
    inspected = cli(["task-lease", "inspect"], WAITING, via_subprocess=True)
    assert inspected["lease"]["status"] == "active"
    assert inspected["lease"]["version"] == 1
    assert inspected["active"] is False
    assert cli(["todo", "list"], WAITING)["todo"]["status"] == "open"

    released = cli(["task-lease", "release"], WAITING, "--owner", "agent-a",
                   "--idempotency-key", "waiting-original", "--expected-version", "1")
    assert released["released"]
    assert not _acquire(cli, WAITING, "agent-a", "waiting-next", version=1, expected_exit=1)["ok"]

    # Unrelated work remains executable, so the dependency is not a Goal-wide stop.
    assert _acquire(cli, FALLBACK, "agent-a", "unrelated-work")["acquired"]


@pytest.mark.parametrize("archive_prerequisite", [False, True])
def test_actual_prerequisite_completion_restores_execution(canonical_dependency, archive_prerequisite):
    cli = canonical_dependency
    first = _acquire(cli, WAITING, "agent-a", "waiting-original")
    _arm_wait(cli, first["lease"]["version"])
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a", "--idempotency-key", "waiting-original",
        "--expected-version", "1")

    prerequisite = _acquire(cli, PREREQUISITE, "agent-b", "prerequisite-execution")
    assert _complete(cli, PREREQUISITE, "agent-b", "prerequisite-execution", prerequisite["lease"]["version"])["completed"]
    if archive_prerequisite:
        cli(["todo", "archive-completed"], None, "--role", "agent", "--max-active-done", "0", "--execute")
    waiting = cli(["todo", "list"], WAITING)["todo"]
    assert waiting["resume_ready"] is True
    assert waiting["resume_condition"]["target_status"] == "done"
    if archive_prerequisite:
        assert waiting["resume_condition"]["target_archive_state"] == "archive"
    resumed = _acquire(cli, WAITING, "agent-a", "waiting-next", version=1)
    assert resumed["acquired"]
    assert resumed["lease"]["lease_epoch"] == 2
    request = ("--agent-id", "agent-a", "--note", "Observed original completion.",
               "--update-operation-id", "unrelated-copy", "--task-lease-idempotency-key", "waiting-next",
               "--task-lease-expected-version", resumed["lease"]["version"])
    assert cli(["todo", "update"], WAITING, *request)["status"] == "applied"
    assert cli(["todo", "update"], WAITING, *request)["status"] == "replayed"
    retained = cli(["todo", "list"], WAITING)["todo"]
    assert retained["resume_when"] == f"todo_done:{PREREQUISITE}" and retained["resume_ready"] is True
    assert _complete(cli, WAITING, "agent-a", "waiting-next", resumed["lease"]["version"])["completed"]


def test_wait_rejects_atomic_claim_without_changing_assignment(canonical_dependency):
    cli = canonical_dependency
    first = _acquire(cli, WAITING, "agent-a", "waiting-original")
    _arm_wait(cli, first["lease"]["version"])
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a", "--idempotency-key", "waiting-original",
        "--expected-version", "1")
    request = ["--claimed-by", "agent-a", "--agent-id", "agent-a", "--claim-operation-id", "waiting-claim",
               "--task-lease-idempotency-key", "waiting-claim-execution", "--task-lease-expected-version", "1"]
    assert not cli(["todo", "claim"], WAITING, *request, expected_exit=1)["ok"]
    readback = cli(["todo", "list"], WAITING)["todo"]
    assert readback["claimed_by"] == "agent-a" and readback["resume_ready"] is False
    inspected = cli(["task-lease", "inspect"], WAITING)
    assert inspected["lease"]["status"] == "released" and inspected["lease"]["version"] == 1


def test_explore_plans_follow_dependency_through_handoff_and_completion(canonical_dependency):
    cli = canonical_dependency
    first = _acquire(cli, WAITING, "agent-a", "waiting-original")
    _arm_wait(cli, first["lease"]["version"])
    rejected = cli(["task-lease", "transfer"], WAITING, "--owner", "agent-a",
        "--idempotency-key", "waiting-original", "--expected-version", "1",
        "--new-owner", "agent-b", "--new-idempotency-key", "waiting-receiver",
        "--ttl-seconds", "600", "--transfer-claim", expected_exit=1)
    assert rejected["error_code"] == "todo_dependency_pending"
    assert cli(["todo", "list"], WAITING)["todo"]["claimed_by"] == "agent-a"
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a",
        "--idempotency-key", "waiting-original", "--expected-version", "1")

    def assert_plans(*, ready):
        before = cli(["todo", "list"], WAITING)["todo"]
        for command, selected_key, rejected_key in [
            ("todo-branch-plan", "selected_branches", "rejected_candidates"),
            ("worker-branch-plan", "selected_worker_branches", "rejected_worker_branches"),
        ]:
            plan = cli(["explore", command], None, "--agent-id", "agent-a", "--scheduler-load", "0")
            selected = {todo_id for row in plan[selected_key]
                        for todo_id in row.get("todo_ids", [row["todo_id"]])}
            assert (WAITING in selected) is ready
            assert FALLBACK in selected
            if not ready:
                waiting = next(row for row in plan[rejected_key] if row["todo_id"] == WAITING)
                assert waiting["resume_ready"] is False
                assert waiting["resume_when"] == f"todo_done:{PREREQUISITE}"
                assert not waiting.get("suggested_commands")
        context = cli(["explore", "turn-context"], None, "--agent-id", "agent-a")["harness"]
        assert (WAITING in {row["todo_id"] for row in context["selected_branches"]}) is ready
        if not ready:
            waiting = next(row for row in context["rejected_candidates"] if row["todo_id"] == WAITING)
            assert waiting["resume_ready"] is False
            assert waiting["resume_when"] == f"todo_done:{PREREQUISITE}"
        assert cli(["todo", "list"], WAITING)["todo"] == before

    assert_plans(ready=False)
    prerequisite = _acquire(cli, PREREQUISITE, "agent-b", "prerequisite-original")
    transferred = cli(["task-lease", "transfer"], PREREQUISITE, "--owner", "agent-b",
        "--idempotency-key", "prerequisite-original", "--expected-version", str(prerequisite["lease"]["version"]),
        "--new-owner", "agent-a", "--new-idempotency-key", "prerequisite-receiver",
        "--ttl-seconds", "600", "--transfer-claim")
    assert transferred["transferred"]
    assert_plans(ready=False)
    assert not _acquire(cli, WAITING, "agent-a", "waiting-next", version=1, expected_exit=1)["ok"]
    assert _complete(cli, PREREQUISITE, "agent-a", "prerequisite-receiver", transferred["lease"]["version"])["completed"]
    assert_plans(ready=True)
    resumed = _acquire(cli, WAITING, "agent-a", "waiting-next", version=1)
    assert resumed["acquired"]
    assert _complete(cli, WAITING, "agent-a", "waiting-next", resumed["lease"]["version"])["completed"]


def stage_review_fold(tmp_path, edges, ids):
    """Complete a synthetic plan review. The reviewed Todos remain live."""
    import hashlib
    from loopx.control_plane.turn_driver.codex_context import codex_context_hook

    directory = tmp_path / "context"
    directory.mkdir(mode=0o700)

    def hook(event, **kwargs):
        result = codex_context_hook(str(directory), {
            "session_id": "review", "cwd": str(tmp_path), "hook_event_name": event, **kwargs,
        })
        return result.get("hookSpecificOutput", {})

    hook("SessionStart", source="startup")
    waits = [f"{ids[a]} awaits todo_done:{ids[b]}" for a, b in edges]
    source = tmp_path / "review.json"
    source.write_text(json.dumps({"open_obligations": waits}))
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    unit = {"todo_id": "todo_review", "turn_instance_id": "review-1", "prefix_digest": digest}
    hook("PostToolUse", semantic_unit_anchor={**unit, "anchor_step_index": 2, "anchor_surface_seq": 5})
    folded = hook("PostToolUse", semantic_unit_fold={
        **unit, "enabled": True, "now_step_index": 9, "now_surface_seq": 19,
        "baseline_text": "Compare pending dependencies. " * 600,
        "completion_receipt": {
            "todo_id": unit["todo_id"], "completion_receipt_id": "review-receipt",
            "exit_code": 0, "sha256": digest, "open_obligations": waits,
            "source_ref": {"path": str(source), "sha256": digest},
        },
    })
    assert folded["semanticUnitFold"]["operator"] == "FoldToReceipt", folded
    hook("PreCompact")
    return hook, waits


@pytest.mark.parametrize("fold_before_new_wait", [False, True])
def test_replan_waiting_chain_retires_only_the_named_waiter(canonical_dependency, tmp_path, fold_before_new_wait):
    cli = canonical_dependency
    ids = [PREREQUISITE, WAITING, FALLBACK]
    leases = {}
    checks = []

    def snapshot():
        edges = []
        for index, todo in enumerate(ids):
            read = cli(["todo", "list"], todo)
            row = read["todo"]
            if row["status"] != "done" and row.get("resume_when"):
                assert row["resume_ready"] is False
                target = row["resume_when"].removeprefix("todo_done:")
                edges.append((index, ids.index(target)))
        return read["authority_read"]["provider_revision"], edges

    def terminal(command, todo, allowed):
        nonlocal version
        revision, edges = snapshot()
        args = (["--reason", "Explicitly retire obsolete work", "--next-agent-todo", f"Review scope for {todo}"]
                if command == "supersede" else ["--evidence", "Premature", "--no-follow-up"])
        result = cli(["todo", command], todo, *leases[todo], *args, expected_exit=0 if allowed else 1)
        if allowed:
            assert result["superseded"], result
        else:
            assert result["error_code"] == "todo_dependency_pending", result
        updated, remaining = snapshot()
        changed = int(updated != revision)
        assert changed == allowed
        events.append(f".edit ({version}, .{command} {ids.index(todo)})")
        version += changed
        checks.append(f"example : step ⟨0, {edges}⟩ (0, .{command} {ids.index(todo)}) = "
                      f"(⟨{changed}, {remaining}⟩ : Plan) := by decide")

    independent = cli(["todo", "add"], None, "--claimed-by", "agent-a", "--role", "agent",
                      "--task-class", "advancement_task", "--text", "Continue independent review")
    for todo in ids:
        owner = "agent-b" if todo == PREREQUISITE else "agent-a"
        lease = _acquire(cli, todo, owner, todo)["lease"]
        leases[todo] = ["--agent-id", owner, "--task-lease-idempotency-key", todo,
                        "--task-lease-expected-version", lease["version"]]

    def arm(waiter, target):
        cli(["todo", "update"], waiter, *leases[waiter], "--resume-when", f"todo_done:{target}",
            "--successor-todo-id", independent["todo_id"])

    arm(FALLBACK, WAITING)
    if not fold_before_new_wait:
        arm(WAITING, PREREQUISITE)
    reviewed = snapshot()
    assert reviewed[1] == ([(2, 1)] if fold_before_new_wait else [(1, 0), (2, 1)])
    hook, waits = stage_review_fold(tmp_path, reviewed[1], ids)
    assert snapshot() == reviewed
    events, version = [], 0
    if fold_before_new_wait:
        arm(WAITING, PREREQUISITE)
        events.append(".edit (0, .requireWait (1, 0))")
        version += 1
    assert snapshot()[1] == [(1, 0), (2, 1)]
    terminal("complete", WAITING, False)
    terminal("supersede", WAITING, False)
    terminal("supersede", FALLBACK, True)
    transfer = cli(["task-lease", "transfer"], PREREQUISITE, "--owner", "agent-b",
                   "--idempotency-key", PREREQUISITE, "--expected-version", leases[PREREQUISITE][-1],
                   "--new-owner", "agent-a", "--new-idempotency-key", "receiver",
                   "--ttl-seconds", "600", "--transfer-claim")
    assert transfer["transferred"]
    leases[PREREQUISITE] = ["--agent-id", "agent-a", "--task-lease-idempotency-key", "receiver",
                            "--task-lease-expected-version", transfer["lease"]["version"]]
    current = snapshot()
    hook("PostCompact")
    delivery = hook("SessionStart", source="compact")
    summary, = delivery["semanticUnitCompactionHandoff"]["folds"]
    assert summary["preserved_open_obligations"] == waits
    assert all(wait in delivery["additionalContext"] for wait in waits)
    assert "semanticUnitCompactionHandoff" not in hook("SessionStart", source="compact")
    assert snapshot() == current
    context = cli(["explore", "turn-context"], None, "--agent-id", "agent-a", via_subprocess=True)["harness"]
    projected = []
    for row in context["rejected_candidates"]:
        if row["todo_id"] in ids and row.get("resume_when"):
            assert row["resume_ready"] is False
            projected.append((ids.index(row["todo_id"]), ids.index(row["resume_when"].removeprefix("todo_done:"))))
    assert projected == current[1] == [(1, 0)]
    # The retained notes are historical. Even a completely disjoint
    # handoff must leave the live projection at the newer revision.
    mapping = dict(zip(waits, reviewed[1], strict=True))
    delivered = [mapping[note] for note in summary["preserved_open_obligations"]]
    events.append(f".deliver {delivered}")
    checks.append(f"example : ([{', '.join(events)}] : List ContextEvent).foldl receive "
                  f"(⟨0, {reviewed[1]}⟩, []) = (⟨{version}, {projected}⟩, {delivered}) := by decide")
    assert not {WAITING, FALLBACK} & {row["todo_id"] for row in context["selected_branches"]}
    assert snapshot() == current
    terminal("supersede", PREREQUISITE, False)
    terminal("supersede", WAITING, True)
    assert cli(["todo", "list"], PREREQUISITE, via_subprocess=True)["todo"]["status"] == "open"
    terminal("supersede", PREREQUISITE, True)
    assert not snapshot()[1]
    _check_replan_trace(checks)


def test_waiting_chain_rearmed_edge_survives_a_stale_release(canonical_dependency, tmp_path):
    cli = canonical_dependency
    lease = _acquire(cli, WAITING, "agent-a", "waiting-original")["lease"]["version"]
    revisions = []
    checks, events = [], []

    def observe(pending):
        read = cli(["todo", "list"], WAITING, via_subprocess=True)
        revision = read["authority_read"]["provider_revision"]
        if revision not in revisions:
            revisions.append(revision)
        row = read["todo"]
        assert row["status"] == "open"
        if pending:
            assert row["resume_when"] == f"todo_done:{PREREQUISITE}" and row["resume_ready"] is False
        else:
            assert not row.get("resume_when")
        edges = [(1, 0)] if row.get("resume_when") else []
        checks.append(f"example : ([{', '.join(events)}] : List ContextEvent).foldl receive "
                      f"(⟨0, [(1, 0)]⟩, []) = (⟨{revisions.index(revision)}, {edges}⟩, []) := by decide")
        return revision

    def release(version, operation, *, stale=False):
        reply = cli(["todo", "update"], WAITING, "--agent-id", "agent-a", "--clear-resume-when",
                    "--task-lease-idempotency-key", "waiting-original", "--task-lease-expected-version", lease,
                    "--update-expected-provider-revision", revisions[version], "--update-operation-id", operation,
                    expected_exit=int(stale), via_subprocess=True)
        events.append(f".edit ({version}, .release (1, 0))")
        return reply

    _arm_wait(cli, lease)
    observe(True)
    assert release(0, "initial-release")["status"] == "applied"
    cleared = observe(False)
    assert len(revisions) == 2
    hook, _ = stage_review_fold(tmp_path, [], [PREREQUISITE, WAITING])

    _arm_wait(cli, lease)
    events.append(".edit (1, .requireWait (1, 0))")
    rearmed = observe(True)
    assert rearmed != cleared and len(revisions) == 3
    hook("PostCompact")
    delivered, = hook("SessionStart", source="compact")["semanticUnitCompactionHandoff"]["folds"]
    assert not delivered["preserved_open_obligations"]
    events.append(".deliver []")
    assert observe(True) == rearmed
    assert release(0, "initial-release")["status"] == "replayed"
    assert observe(True) == rearmed
    assert release(0, "delayed-release", stale=True)["error_code"] == "provider_revision_mismatch"
    assert observe(True) == rearmed
    assert release(2, "current-release")["status"] == "applied"
    observe(False)
    assert len(revisions) == 4
    _check_replan_trace(checks)


def _check_replan_trace(checks):
    if os.environ.get("LOOPX_VERIFY_REPLAN_LEAN") == "1":
        model = (REPO / "regression" / "ReplanObligations.lean").read_text()
        proof = subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], text=True, timeout=60,
                               input="\n".join([model, "open ReplanObligations", *checks, ""]), capture_output=True)
        assert proof.returncode == 0, proof.stdout + proof.stderr


def test_future_date_wait_fences_fresh_execution(canonical_dependency):
    cli = canonical_dependency
    first = _acquire(cli, WAITING, "agent-a", "timed-original")
    assert first["acquired"]
    armed = cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
                "--resume-when", "resume_at:2099-01-01T00:00:00Z",
                "--task-lease-idempotency-key", "timed-original",
                "--task-lease-expected-version", "1")
    assert armed["status"] == "applied"
    waiting = cli(["todo", "list"], WAITING)["todo"]
    assert waiting["status"] == "open" and waiting["resume_ready"] is False
    assert not _acquire(cli, WAITING, "agent-a", "timed-original", expected_exit=1)["ok"]
    assert not cli(["task-lease", "renew"], WAITING, "--owner", "agent-a",
                   "--idempotency-key", "timed-original", "--expected-version", "1",
                   "--ttl-seconds", "600", expected_exit=1)["ok"]
    rejected_completion = cli(["todo", "complete"], WAITING, "--agent-id", "agent-a",
                              "--task-lease-idempotency-key", "timed-original",
                              "--task-lease-expected-version", "1", "--no-follow-up",
                              "--evidence", "validation://premature-date-completion", expected_exit=1)
    assert rejected_completion["error_code"] == "todo_dependency_pending"
    assert rejected_completion["failure_kind"] == "decision_rejection"
    inspected = cli(["task-lease", "inspect"], WAITING)
    assert inspected["lease"]["status"] == "active" and inspected["active"] is False
    assert cli(["todo", "list"], WAITING)["todo"]["status"] == "open"
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a",
        "--idempotency-key", "timed-original", "--expected-version", "1")
    rejected = _acquire(cli, WAITING, "agent-a", "timed-next", version=1, expected_exit=1)
    assert rejected["error_code"] == "todo_dependency_pending"
    rejected_claim = cli(["todo", "claim"], WAITING, "--agent-id", "agent-a",
                         "--claimed-by", "agent-a", "--claim-operation-id", "timed-claim",
                         "--task-lease-idempotency-key", "timed-claim-execution",
                         "--task-lease-expected-version", "1", expected_exit=1)
    assert rejected_claim["error_code"] == "todo_dependency_pending"
    assert cli(["task-lease", "inspect"], WAITING)["lease"]["status"] == "released"


def test_owner_can_clear_or_edit_future_date_wait_before_execution(canonical_dependency):
    cli = canonical_dependency
    _acquire(cli, WAITING, "agent-a", "timed-repair")
    cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
        "--task-lease-idempotency-key", "timed-repair", "--task-lease-expected-version", "1")
    repaired = cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
                   "--clear-resume-when", "--task-lease-idempotency-key", "timed-repair",
                   "--task-lease-expected-version", "1")
    assert repaired["status"] == "applied"
    assert "resume_when" not in cli(["todo", "list"], WAITING)["todo"]
    cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
        "--task-lease-idempotency-key", "timed-repair", "--task-lease-expected-version", "1")
    edited = cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
                 "--resume-when", "resume_at:2020-01-01T00:00:00Z",
                 "--task-lease-idempotency-key", "timed-repair", "--task-lease-expected-version", "1")
    assert edited["status"] == "applied"
    assert cli(["todo", "list"], WAITING)["todo"]["resume_ready"] is True
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a",
        "--idempotency-key", "timed-repair", "--expected-version", "1")
    assert _acquire(cli, WAITING, "agent-a", "timed-after-repair", version=1)["acquired"]


def test_due_date_wait_allows_new_execution(canonical_dependency):
    cli = canonical_dependency
    _acquire(cli, WAITING, "agent-a", "timed-due-original")
    cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
        "--resume-when", "resume_at:2020-01-01T00:00:00Z",
        "--task-lease-idempotency-key", "timed-due-original", "--task-lease-expected-version", "1")
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a",
        "--idempotency-key", "timed-due-original", "--expected-version", "1")
    assert cli(["todo", "list"], WAITING)["todo"]["resume_ready"] is True
    assert _acquire(cli, WAITING, "agent-a", "timed-due-next", version=1)["acquired"]
    assert _complete(cli, WAITING, "agent-a", "timed-due-next", 2)["completed"]


def test_owner_can_pause_and_reopen_released_future_date_wait(canonical_dependency):
    cli = canonical_dependency
    _acquire(cli, WAITING, "agent-a", "timed-pause-original")
    cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
        "--task-lease-idempotency-key", "timed-pause-original", "--task-lease-expected-version", "1")
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a",
        "--idempotency-key", "timed-pause-original", "--expected-version", "1")
    waiting = cli(["todo", "list"], WAITING)
    assert waiting["todo"]["resume_ready"] is False
    revision = waiting["authority_read"]["provider_revision"]
    paused = cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
                 "--status", "blocked", "--clear-resume-when", "--reason", "Owner paused the dated wait",
                 "--update-operation-id", "timed-pause", "--update-expected-provider-revision", revision)
    assert paused["status"] == "applied"
    blocked = cli(["todo", "list"], WAITING)
    assert blocked["todo"]["status"] == "blocked"
    assert "resume_when" not in blocked["todo"]
    assert cli(["task-lease", "inspect"], WAITING)["lease"]["status"] == "released"
    reopened = cli(["todo", "update"], WAITING, "--agent-id", "agent-a",
                   "--status", "open", "--clear-resume-when", "--reason", "Owner resumed the work",
                   "--update-operation-id", "timed-reopen", "--update-expected-provider-revision",
                   blocked["authority_read"]["provider_revision"])
    assert reopened["status"] == "applied"
    assert _acquire(cli, WAITING, "agent-a", "timed-after-reopen", version=1)["acquired"]


@pytest.mark.parametrize("route", [("--successor-todo-id", FALLBACK),
                                   ("--next-agent-todo", "Execute replacement work")])
def test_replan_cannot_silently_discharge_wait(canonical_dependency, route):
    cli = canonical_dependency
    first = _acquire(cli, WAITING, "agent-a", "waiting-original")
    _arm_wait(cli, first["lease"]["version"])
    cli(["task-lease", "release"], WAITING, "--owner", "agent-a", "--idempotency-key", "waiting-original",
        "--expected-version", "1")
    lease = _acquire(cli, PREREQUISITE, "agent-b", "replan")["lease"]
    before = cli(["todo", "list"], WAITING)
    args = ("--agent-id", "agent-b", "--reason", "Replace the plan with existing work.",
            *route, "--task-lease-idempotency-key", "replan",
            "--task-lease-expected-version", lease["version"])
    for mode in (["--dry-run"], []):
        refused = cli(["todo", "supersede"], PREREQUISITE, *args, *mode, expected_exit=1)
        assert refused["error_code"] == "todo_dependency_pending", refused
        retained = cli(["todo", "list"], WAITING)
        assert retained["authority_read"]["provider_revision"] == before["authority_read"]["provider_revision"]
        assert retained["todo"]["resume_ready"] is False
        assert cli(["task-lease", "inspect"], PREREQUISITE)["lease"] == lease
    assert not _acquire(cli, WAITING, "agent-a", "premature", version=1, expected_exit=1)["ok"]

    # The waiting owner explicitly retires the dependency without granting execution.
    paused = cli(["todo", "update"], WAITING, "--agent-id", "agent-a", "--status", "blocked",
                 "--clear-resume-when", "--reason", "Owner retired this prerequisite",
                 "--update-operation-id", "retire-wait", "--update-expected-provider-revision",
                 before["authority_read"]["provider_revision"])
    assert paused["status"] == "applied"
    assert cli(["todo", "supersede"], PREREQUISITE, *args)["superseded"]
    assert cli(["todo", "list"], WAITING)["todo"]["status"] == "blocked"


@pytest.mark.parametrize("route", [(), ("--successor-todo-id", FALLBACK)])
@pytest.mark.parametrize("status", ["deferred", "blocked"])
def test_new_wait_cannot_consume_a_replaced_prerequisite(canonical_dependency, route, status):
    cli = canonical_dependency
    lease = _acquire(cli, PREREQUISITE, "agent-b", "replace")["lease"]
    cli(["todo", "supersede"], PREREQUISITE, "--agent-id", "agent-b", "--reason", "Use another route.",
        *route, "--task-lease-idempotency-key", "replace",
        "--task-lease-expected-version", lease["version"])
    before = cli(["todo", "list"], WAITING)
    request = ("--agent-id", "agent-a", "--status", status, "--reason", "Await actual completion.",
               "--resume-when", f"todo_done:{PREREQUISITE}", "--update-operation-id", "late-wait",
               "--update-expected-provider-revision", before["authority_read"]["provider_revision"])
    for mode in (["--dry-run"], []):
        refused = cli(["todo", "update"], WAITING, *request, *mode, expected_exit=1)
        assert "todo_done dependency is already complete" in json.dumps(refused)
        retained = cli(["todo", "list"], WAITING)
        assert retained["authority_read"]["provider_revision"] == before["authority_read"]["provider_revision"]
        assert retained["todo"] == before["todo"]


@pytest.mark.parametrize("prior_wait", ["active", "archive"])
def test_stored_wait_cannot_consume_replacement_as_completion(canonical_dependency, prior_wait):
    cli = canonical_dependency
    waiting = cli(["todo", "list"], WAITING)["todo"]
    assert waiting["resume_ready"] is False
    assert waiting["resume_condition"]["invalid_target"] is True
    rejected = _acquire(cli, WAITING, "agent-a", "prior-wait", expected_exit=1)
    assert rejected["error_code"] == "todo_dependency_invalid", rejected


@pytest.mark.parametrize("state", ["open", "deferred"])
def test_add_wait_cannot_consume_retirement_without_successor(canonical_dependency, state):
    cli = canonical_dependency
    lease = _acquire(cli, PREREQUISITE, "agent-b", "replace")["lease"]
    cli(["todo", "supersede"], PREREQUISITE, "--agent-id", "agent-b", "--reason", "Retire.",
        "--task-lease-idempotency-key", "replace", "--task-lease-expected-version", lease["version"])
    before = cli(["todo", "list"], WAITING)
    refused = cli(["todo", "add"], None, "--claimed-by", "agent-a", "--role", "agent",
                  "--task-class", "advancement_task", "--text", "Review result",
                  "--resume-when", f"todo_done:{PREREQUISITE}", "--status", state, expected_exit=1)
    assert "todo_done dependency is already complete" in json.dumps(refused)
    assert cli(["todo", "list"], WAITING)["authority_read"] == before["authority_read"]
