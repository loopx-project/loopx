"""Managed host integration over real linked Git directories and the original Session."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.managed_worktree import observed_worktree
from loopx.repository_identity import workspace_git_environment
from tests.control_plane.canonical_authority_fixture import continuation_inventory
from tests.test_native_steward_private import finish, steward as steward
from tests.test_native_steward_turn_host import cli, managed_fixture


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True,
        env=workspace_git_environment(), capture_output=True, text=True).stdout.strip()


def _peer_checkout(steward, tmp_path, monkeypatch, provider, *, candidate=None):
    store, runtime, *_ = steward
    runtime.codex_home = tmp_path / "profile"
    runtime.codex_home.mkdir()
    service, session, _, todo, original, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, candidate=candidate,
    )
    sid = session["session_id"]
    row = store.load_session(sid)
    agent = row["managed_agent_id"]
    assert "message_read_only" not in service.inspect(sid, agent_id=agent)
    prepare_peer_repository(runtime, row["goal_id"], original)
    return service, row, agent, todo, original, capture


def prepare_peer_repository(runtime, goal_id, original):
    repo = original.parent
    git(repo, "init", "-b", "main")
    git(repo, "add", original.name)
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "-m", "fixture")
    git(repo, "remote", "add", "origin", "https://example.invalid/team/project.git")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    original.write_text("local edit")
    register_peer(runtime, goal_id, repo)


def register_peer(runtime, goal_id, repo):
    registry = json.loads(runtime.registry_path.read_text())
    goal = next(g for g in registry["goals"] if g["id"] == goal_id)
    goal["coordination"]["registered_agents"].append("peer")
    # Pre-existing workspace ownership is sufficient, even if a later approval
    # only records one additional path. No second repository grant is required.
    goal["coordination"]["write_scope"] = [repo.resolve().as_posix() + "/**"]
    goal["coordination"].pop("checkpointed_boundary_authority", None)
    runtime.registry_path.write_text(json.dumps(registry))


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_managed_without_git(steward, tmp_path, monkeypatch, provider):
    store, runtime, *_ = steward
    service, session, actor, _, original, _ = managed_fixture(
        steward, tmp_path, monkeypatch, provider, candidate=_progress_candidate(),
    )
    sid, agent = session["session_id"], actor["agent_id"]
    register_peer(runtime, actor["goal_id"], original.parent)
    todo = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--action-kind", "validate",
        "--text", "Check the readiness signal and record progress.", "--execute")["todo_id"]
    calls = []
    run = subprocess.run

    def without_git(argv, *args, **kwargs):
        if argv[0] == "git":
            calls.append(argv)
            raise FileNotFoundError("git")
        return run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", without_git)
    service.prepare_continuation(sid, agent_id=agent)
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    for index in range(2):
        turn, created = service.submit(sid, agent_id=agent, operation_id=f"local-{index}", todo_id=todo, _automatic=True)
        assert created and turn["loopx_request"]["actor"]["workspace_path"] == str(original.parent)
        result = finish(runtime, turn)["response"]["native_loopx"]
        assert result["status"] == "committed" and result["quota_slot_spend_count"] == 1
    assert not calls and not store.load_session(sid).get("managed_worktree")


def _progress_candidate():
    return {
        "result_kind": "validated_progress", "classification": "implementation",
        "summary": "Checked the readiness source.", "next_action": "Verify the remaining cases.",
        "delivery_batch_scale": "implementation", "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "The goal still needs the remaining cases.",
        "work_evidence": ["Read managed-source.txt"],
        "validation_evidence": ["The checkout contains the original readiness signal"],
    }


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("recreate", [False, True])
def test_implicit_progress_uses_the_checkout_that_can_settle(steward, tmp_path, monkeypatch, provider, recreate):
    service, row, agent, _, original, _ = _peer_checkout(
        steward, tmp_path, monkeypatch, provider, candidate=_progress_candidate(),
    )
    store, runtime, *_ = steward
    sid = row["session_id"]
    todo = cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--action-kind", "validate",
        "--text", "Check the readiness signal and record progress.", "--execute")["todo_id"]
    service.prepare_continuation(sid, agent_id=agent)
    checkout = observed_worktree(store, store.load_session(sid))
    assert checkout and (checkout / original.name).read_text() == "ready"
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    if recreate:
        from loopx.capabilities.native_chat.managed_worktree import admit_idle_request

        git(original.parent, "worktree", "remove", str(checkout))
        checkout.mkdir()
        foreign = checkout / "user-data"
        foreign.write_text("keep")
        preview = admit_idle_request(service, sid, agent)
        actor, _ = continuation.check_continuation(service, preview["actor"], (), session=store.load_session(sid))
        checkout = observed_worktree(store, store.load_session(sid))
        assert checkout != foreign.parent and actor["workspace_path"] == str(checkout)
    accepted, created = service.submit(sid, agent_id=agent, operation_id="progress", todo_id=todo, _automatic=True)
    assert created and accepted["loopx_request"]["actor"]["workspace_path"] == str(checkout)
    result = finish(runtime, accepted)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["result_kind"] == "validated_progress", result.get("reason")
    assert result["receipt"]["lineage"]["todo_id"] == todo
    assert result["effects"]["state_written"] and result["quota_slot_spend_count"] == 1
    if recreate:
        assert list(foreign.parent.iterdir()) == [foreign] and foreign.read_text() == "keep"
    assert original.read_text() == "local edit"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_inspection_repository_is_not_the_sessions_delivery_checkout(steward, tmp_path, monkeypatch, provider):
    service, row, agent, _, original, _ = _peer_checkout(
        steward, tmp_path, monkeypatch, provider, candidate={**_progress_candidate(), "classification": "verification",
            "delivery_batch_scale": "multi_surface"},
    )
    store, runtime, *_ = steward
    sid = row["session_id"]
    todo = cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--action-kind", "pr_review",
        "--task-repository", "git:example.invalid/team/other", "--task-domain", "validation",
        "--required-capability", "filesystem_read", "--required-capability", "shell",
        "--text", "Check the readiness signal and record progress.", "--execute")["todo_id"]
    service.prepare_continuation(sid, agent_id=agent)
    assert observed_worktree(store, store.load_session(sid)) is None
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    write = cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P2", "--task-class", "advancement_task", "--action-kind", "implement",
        "--task-repository", "git:example.invalid/team/other", "--task-domain", "code",
        "--text", "Implement an edit in the other repository.", "--execute")["todo_id"]
    holds = set()
    actor = service._request(sid, agent, "preview")["actor"]
    rows = continuation.native_agent_todos(runtime, actor, holds)
    assert {write, todo}.issubset({r["todo_id"] for r in rows}) and holds == {write}
    current_holds = set()
    inventory = continuation._inventory(runtime, actor, {
        "selected_todo": {"todo_id": todo},
        "agent_todo_summary": {"resume_blocked_items": [{"todo_id": write}]},
    }, current_holds)
    assert current_holds == holds
    assert inventory["todos"] == [r for r in rows if r["status"] == "open"]
    assert inventory["candidate_ids"][0] == todo and write not in inventory["candidate_ids"]
    # A newly incompatible explicit binding must also stop before task execution.
    attempt, created = service.submit(sid, agent_id=agent, operation_id="edit", todo_id=write, _automatic=True)
    assert created
    refusal = finish(runtime, attempt)["response"]["native_loopx"]
    assert refusal.get("error_code") == "agent_workspace_repair", refusal.get("error")
    assert refusal["effects"]["host_invoked"] is False and refusal["effects"]["quota_spent"] is False
    assert "journal_observation" not in refusal and "resume_turn_key" not in refusal
    accepted, created = service.submit(sid, agent_id=agent, operation_id="progress", todo_id=todo, _automatic=True)
    assert created and accepted["loopx_request"]["actor"]["workspace_path"] == str(original.parent)
    result = finish(runtime, accepted)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["result_kind"] == "validated_progress", result.get("reason")
    assert result["receipt"]["lineage"]["todo_id"] == todo
    assert result["effects"]["state_written"] and result["quota_slot_spend_count"] == 1
    assert original.read_text() == "local edit"


def _enrolled_checkout(steward, tmp_path, monkeypatch, provider):
    service, row, agent, _, original, _ = _peer_checkout(
        steward, tmp_path, monkeypatch, provider, candidate={**_progress_candidate(),
            "classification": "verification", "delivery_batch_scale": "multi_surface"},
    )
    store, runtime, *_ = steward
    sid = row["session_id"]
    def add(priority, kind, *args):
        return cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
            "--priority", priority, "--task-class", "advancement_task", "--action-kind", kind,
            "--text", "Observe the project readiness for " + kind, *args, "--execute")["todo_id"]

    write = add("P2", "implement", "--task-domain", "code", "--task-repository", "git:example.invalid/team/project")
    service.prepare_continuation(sid, agent_id=agent)
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    bound = store.load_session(sid)
    checkout = observed_worktree(store, bound)
    return service, sid, agent, original, write, bound, checkout, add


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_parked_worktree_does_not_strand_independent_review(steward, tmp_path, monkeypatch, provider):
    from loopx.capabilities.native_chat.managed_worktree import admit_idle_request

    store, runtime, *_ = steward
    service, sid, agent, original, write, bound, checkout, add = _enrolled_checkout(
        steward, tmp_path, monkeypatch, provider,
    )
    repo = original.parent
    (checkout / original.name).write_text("unfinished")
    parked = checkout.with_name("parked")
    git(repo, "worktree", "move", str(checkout), str(parked))
    # Re-enabling automatic checks must not execute or relocate the pending edit.
    service.configure_continuation(sid, agent_id=agent, continue_goal=False)
    assert service.configure_continuation(sid, agent_id=agent, continue_goal=True)["continue_goal"]
    assert not checkout.exists() and store.load_session(sid)["managed_worktree"] == str(checkout)
    review = add("P0", "pr_review", "--task-repository", "git:example.invalid/team/other", "--task-domain", "validation",
                 "--required-capability", "filesystem_read", "--required-capability", "shell")
    with pytest.raises(ValueError, match="worktree"):
        service.submit(sid, agent_id=agent, operation_id="edit", todo_id=write, _automatic=True)
    preview = admit_idle_request(service, sid, agent)
    assert preview["actor"]["workspace_path"] == str(repo)
    turn = continuation.advance_idle_session(service, preview["actor"])
    assert turn and turn["loopx_request"]["todo_id"] == review
    result = finish(runtime, turn)["response"]["native_loopx"]
    assert result["status"] == "committed" and result["receipt"]["lineage"]["todo_id"] == review
    assert not checkout.exists() and original.read_text() == "local edit"
    assert store.load_session(sid)["managed_worktree_registration"] == bound["managed_worktree_registration"]
    git(repo, "worktree", "move", str(parked), str(checkout))
    assert observed_worktree(store, store.load_session(sid)) == checkout
    assert (checkout / original.name).read_text() == "unfinished"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("inspection,occupied", [(True, False), (True, True), (False, True)])
def test_returned_answer_does_not_launch_or_adopt_a_replacement_checkout(
    steward, tmp_path, monkeypatch, provider, inspection, occupied,
):
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    store, runtime, *_ = steward
    service, sid, agent, original, write, bound, checkout, add = _enrolled_checkout(
        steward, tmp_path, monkeypatch, provider,
    )
    todo = add("P0", "pr_review", "--task-repository", "git:example.invalid/team/other", "--task-domain", "validation",
               "--required-capability", "filesystem_read", "--required-capability", "shell") if inspection else add("P0", "validate")
    run = CodexAppServerAdapter.start_native_task_turn
    replies = []

    def move_on_return(*args, **kwargs):
        reply = run(*args, **kwargs)
        replies.append(reply)
        git(original.parent, "worktree", "move", str(checkout), str(checkout.with_name("parked")))
        if occupied:
            checkout.mkdir()
            (checkout / "other").write_text("retained")
        return reply

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", move_on_return)
    accepted, created = service.submit(sid, agent_id=agent, operation_id="inspect", todo_id=todo, _automatic=True)
    assert created and accepted["loopx_request"]["actor"]["workspace_path"] == str(checkout)
    result = finish(runtime, accepted)["response"]["native_loopx"]
    if inspection:
        assert result["status"] == "committed" and result["receipt"]["lineage"]["todo_id"] == todo
        assert result["quota_slot_spend_count"] == 1
    else:
        assert not result["ok"] and result["quota_slot_spend_count"] == 0
    with pytest.raises(ValueError, match="worktree"):
        service.submit(sid, agent_id=agent, operation_id="edit", todo_id=write, _automatic=True)
    assert len(replies) == 1 and original.read_text() == "local edit"
    assert store.load_session(sid)["managed_worktree_registration"] == bound["managed_worktree_registration"]
    if occupied:
        assert (checkout / "other").read_text() == "retained"
    else:
        assert not checkout.exists()


def test_review_with_write_or_unknown_requirements_still_needs_the_producing_repository():
    from loopx.control_plane.agents.workspace_guard import peer_candidate_requires_worktree
    from loopx.control_plane.quota.settlement_workspace_causality import build_delivery_workspace_causality

    review = {"todo_id": "todo_review", "task_class": "advancement_task", "action_kind": "pr_review",
              "task_repository": "git:example.invalid/team/other", "required_capabilities": ["filesystem_read"]}
    for patch in (
        {"required_write_scopes": ["src/**"]}, {"required_capabilities": []}, {"required_capabilities": ["shell"]},
        {"required_capabilities": ["filesystem_read", "filesystem_write"]}, {"action_kind": "pr_review_fix"},
        {"action_kind": "verify"}, {"action_kind": "implement"},
    ):
        task = {**review, **patch}
        assert peer_candidate_requires_worktree(task)
        assert build_delivery_workspace_causality(task)["requirement"] == "required"


def _prior_choice_timeout(service, runtime, sid, agent, actor, todos, *, missing_response=False):
    # A retained pre-isolation attempt. Both the transcript and the native
    # events predate the independent checkout and must stay unchanged.
    rows = continuation.native_agent_todos(runtime, actor)
    choices = {r["todo_id"]: continuation.advancement_turn_id(r) for r in rows if r["todo_id"] in todos}
    operation = continuation.choice_operation(choices)
    request = {**service._request(sid, agent, operation), "advancement_choices": choices}
    store = service.store
    before = store.accept_managed_turn(sid, client_turn_id="managed." + operation, message="Select a task.",
                                       origin="native_loopx", loopx_execution=True, loopx_request=request)
    tid = before.turn["turn_id"]
    native = {"ok": False, "schema_version": "loopx_turn_execution_v0", "mode": "run_once",
              "error_code": "lock_acquire_timeout", "effects_scope": "current_invocation",
              "agent_selection": {"host_invoked": False, "todo_id": None},
              "effects": {"host_invoked": False, "state_written": False, "scheduler_acknowledged": False,
                          "quota_spent": False}}
    for kind, payload in (("agent.phase", {"phase": "manager_context"}), ("manager.context", {}),
                          ("native_loopx.result", native)):
        store.append_event(sid, tid, kind=kind, payload=payload)
    response = {"native_loopx": native}
    if missing_response:
        store.append_event(sid, tid, kind="turn.completed", payload={})
    else:
        store.append_completed_response_events(sid, tid, response=response)
    store.update_turn(sid, tid, status="completed", completed_at="2020-01-01T00:00:00Z", delta_count=0,
                      response=response)
    store.update_session(sid, active_turn_id=None)
    return store.load_turn(sid, tid)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("action", "migrated", "auth"), [
    ("implement", False, False), ("validate", False, False),
    pytest.param("validate", True, False, id="after-migration"),
    pytest.param("validate", True, True, id="after-migration-auth"),
    pytest.param("validate", "incomplete", False, id="after-migration-missing-response"),
])
def test_choice_can_pick_repository_work_under_one_long_interval(
    steward, tmp_path, monkeypatch, provider, action, migrated, auth,
):
    from loopx.capabilities.native_chat import managed_retry
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter
    from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors

    service, row, agent, first, original, _ = _peer_checkout(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid, goal = row["session_id"], row["goal_id"]
    second = cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
        "--priority", "P2", "--task-class", "advancement_task", "--text", "Update the repository.",
        "--action-kind", action, "--task-domain", "code",
        "--validation-command-json", json.dumps([sys.executable, "-c",
            "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'"]),
        "--execute")["todo_id"]
    cli(runtime, "automation-cadence", "--goal-id", goal, "--agent-id", agent, "--min-interval-minutes", "720",
        "--expected-revision", "0", "--owner-reference", "fixture-owner", "--execute")
    actor = service._request(sid, agent, "preview")["actor"]
    guard = continuation._should_run_guard(runtime, goal_id=goal, agent_id=agent, allowed_reply_routes=(),
        workspace=original.parent, turn_host="codex-app-server")
    assert guard["effective_action"] == "normal_run" and guard["selected_todo"]["todo_id"] == first
    prior = _prior_choice_timeout(
        service, runtime, sid, agent, actor, {first, second}, missing_response=migrated == "incomplete",
    ) if migrated else None
    launches = []
    invoke = CodexAppServerAdapter.start_native_task_turn

    def choose(adapter, prompt, sink, policy, **kwargs):
        launches.append((policy["type"], adapter.upstream_thread_id))
        writable = policy["type"] == "workspaceWrite"
        assert ("This Loop permits edits in the delivery checkout." in prompt) == writable
        if writable:
            checkout = observed_worktree(store, store.load_session(sid))
            assert checkout and policy["writableRoots"] == [str(checkout)]
        if policy["type"] == "readOnly":
            with adapter.session._launch_guard():
                assert set(json.loads(prompt.split("\n", 1)[1])["automatic_todo_ids"]) == {first, second}
                return {"message": json.dumps({"todo_id": second})}
        return invoke(adapter, prompt, sink, policy, **kwargs)

    monkeypatch.setattr(CodexAppServerAdapter, "start_native_task_turn", choose)
    if provider == "file":
        prepared = service.prepare_continuation(sid, agent_id=agent)
        assert prepared["continuation"]["independent_worktree"] is True
        assert launches == [] and not store.load_session(sid).get("continue_goal")
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    if migrated == "incomplete":
        assert not pump_managed_session_monitors(runtime)
        assert not launches and store.load_turn(sid, prior["turn_id"]) == prior
        assert store.turn_for_client(sid, prior["client_turn_id"] + ".precommit-retry") is None
        return
    if auth:
        from unittest.mock import Mock
        from loopx.capabilities.native_chat.steward_monitor_pump import clear_steward_monitor_check_hints
        from loopx.hosts.errors import CodexChatAgentError

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "_ensure_adapter_locked", Mock(side_effect=CodexChatAgentError(
                "Account owner starting", error_code="model_auth_unavailable", gate=None)))
            assert not pump_managed_session_monitors(runtime)
        refused = store.turn_for_client(sid, prior["client_turn_id"] + ".precommit-retry")
        assert not launches and refused["status"] == "failed" and refused["started_at"] is None
        check = managed_retry.recovery_probe(service, refused["loopx_request"]["actor"],
            choices=prior["loopx_request"]["advancement_choices"])
        operation = prior["client_turn_id"].removeprefix("managed.")
        assert check(operation, prior)  # older automatic choice set predates the marker
        for source in (False, None, 0, "yes"):
            assert not check(operation, {**prior, "_automatic_continuation": source})
        clear_steward_monitor_check_hints(runtime, sid)
        monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)
    accepted, = pump_managed_session_monitors(runtime)
    settled = finish(runtime, accepted)["response"]["native_loopx"]
    assert settled.get("status") == "committed", settled.get("error") or settled.get("reason")
    assert settled["quota_slot_spend_count"] == 1 and settled["receipt"]["lineage"]["todo_id"] == second
    if prior:
        suffix = ".precommit-retry.admission-retry" if auth else ".precommit-retry"
        assert accepted["client_turn_id"] == prior["client_turn_id"] + suffix
        assert store.load_turn(sid, prior["turn_id"]) == prior
        if auth:
            assert store.load_turn(sid, refused["turn_id"]) == refused
        # Re-read the same revision after restart, before the 12h cadence can
        # mask a broken association between the old and new workspace.
        base = prior["client_turn_id"].removeprefix("managed.")
        active = accepted["loopx_request"]["actor"]
        candidate, latest = managed_retry.retry_candidate(store, active, base, prior, None)
        assert candidate is None and latest["turn_id"] == accepted["turn_id"]
        for field in ("goal_instance_id", "agent_id", "workspace_path"):
            changed = {**prior["loopx_request"], "actor": {**actor, field: "foreign"}}
            with pytest.raises(ValueError, match="different original request"):
                managed_retry.retry_candidate(store, active, base, {**prior, "loopx_request": changed}, None)
    checkout = observed_worktree(store, store.load_session(sid))
    assert checkout and str(checkout) == accepted["loopx_request"]["actor"]["workspace_path"]
    assert original.read_text() == "local edit" and str(original.parent) == actor["workspace_path"]
    current = accepted["loopx_request"]["actor"]
    bound = store.load_session(sid)
    previous = {"loopx_request": {"actor": actor}}
    assert continuation.retained_choice_owner(store, bound, current, previous) == actor
    for field in ("goal_instance_id", "agent_id", "session_id", "workspace_path"):
        foreign = {"loopx_request": {"actor": {**actor, field: "unrelated"}}}
        assert continuation.retained_choice_owner(store, bound, current, foreign) == current
    with pytest.raises(ValueError, match="binding"):
        continuation.retained_choice_owner(store, {**bound, "managed_worktree_registration": None}, current, previous)
    assert launches == [(policy, row["upstream_thread_id"]) for policy in ("readOnly", "workspaceWrite")]
    runtime._steward_monitor_next_check.clear()
    assert not pump_managed_session_monitors(runtime)
    assert continuation.continuation_status(runtime, store.load_session(sid))["state"] == "scheduled"
    assert len(launches) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("explicit_repository", [True, False], ids=["repository", "implicit"])
def test_preparation_rechecks_in_own_checkout_and_resumes_original_host(
    steward, tmp_path, monkeypatch, provider, explicit_repository,
):
    store, runtime, *_ = steward
    service, row, agent, _, original, capture = _peer_checkout(steward, tmp_path, monkeypatch, provider)
    sid, repo = row["session_id"], original.parent
    command = [sys.executable, "-c", "from pathlib import Path; assert Path('managed-source.txt').read_text() == 'ready'"]
    # Validation with no declared write contract can still produce accountable progress.
    contract = (["--action-kind", "implement", "--task-domain", "code",
                 "--task-repository", "git:example.invalid/team/project"]
                if explicit_repository else ["--action-kind", "validate"])
    todo = cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--text", "Ship a tested independent change.",
        *contract, "--validation-command-json", json.dumps(command), "--execute")["todo_id"]
    paths = []
    native = continuation.native_command

    def admission(*args, **kwargs):
        paths.append(kwargs["guard_workspace"])
        return native(*args, **kwargs)

    monkeypatch.setattr(continuation, "native_command", admission)
    monkeypatch.chdir(tmp_path)
    before = capture.read_bytes()
    result = service.prepare_continuation(sid, agent_id=agent)
    assert result["continuation"]["independent_worktree"] is True
    current = store.load_session(sid)
    checkout = observed_worktree(store, current)
    assert paths == [repo, checkout]
    assert checkout != repo and checkout.is_relative_to(runtime.codex_home / "worktrees")
    assert (checkout / original.name).read_text() == "ready"
    assert current["managed_workspace_path"] == str(repo)
    assert current["upstream_thread_id"] == row["upstream_thread_id"]
    assert not current.get("continue_goal") and current.get("active_turn_id") is None
    assert "managed_worktree" not in store.public_session(current)
    assert "managed_worktree_registration" not in store.public_session(current)
    assert "managed_worktree_source" not in store.public_session(current)
    with pytest.raises(ValueError, match="worktree"):
        observed_worktree(store, {**current, "managed_worktree_registration": None})
    assert str(checkout) not in json.dumps(result) and before == capture.read_bytes()
    service.prepare_continuation(sid, agent_id=agent)
    assert paths == [repo, checkout, checkout]
    assert git(repo, "worktree", "list", "--porcelain").count("worktree ") == 2
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    # A valid linked checkout at the same path is not this Session's checkout.
    branch = git(checkout, "symbolic-ref", "--short", "HEAD")
    moved = checkout.with_name("original")
    git(repo, "worktree", "move", str(checkout), str(moved))
    git(repo, "worktree", "add", "-b", "other", str(checkout), "HEAD")
    for ref in ("other", branch):
        if ref == branch:
            # Even the expected branch can be attached to a different registration.
            git(moved, "switch", "--detach")
            git(checkout, "switch", branch)
        with pytest.raises(ValueError, match="worktree"):
            service.prepare_continuation(sid, agent_id=agent)
        with pytest.raises(ValueError, match="worktree"):
            service.submit(sid, agent_id=agent, operation_id="substitution", todo_id=todo, _automatic=True)
        assert git(checkout, "symbolic-ref", "--short", "HEAD") == ref
        assert store.load_session(sid).get("active_turn_id") is None
        assert before == capture.read_bytes()
    git(repo, "worktree", "move", str(checkout), str(checkout.with_name("replacement")))
    git(repo, "worktree", "move", str(moved), str(checkout))
    with pytest.raises(ValueError, match="worktree"):
        observed_worktree(store, current)
    git(checkout.with_name("replacement"), "switch", "other")
    git(checkout, "switch", branch)
    git(checkout, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
        "-c", "commit.gpgSign=false", "commit", "--allow-empty", "-m", "progress")
    assert observed_worktree(store, store.load_session(sid)) == checkout
    accepted, created = service.submit(sid, agent_id=agent, operation_id="verify-directory", todo_id=todo, _automatic=True)
    assert created
    finished = finish(runtime, accepted)
    assert finished["status"] == "completed"
    result = finished["response"]["native_loopx"]
    assert result["ok"] is True, result.get("reason")
    assert result["receipt"]["lineage"]["todo_id"] == todo
    assert result["effects"]["state_written"] and result["quota_slot_spend_count"] == 1
    assert original.read_text() == "local edit"
    calls = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert any(r.get("method") == "thread/resume" and r["params"]["cwd"] == str(checkout)
               and r["params"]["threadId"] == row["upstream_thread_id"] for r in calls)
    starts = [r["params"] for r in calls if r.get("method") == "turn/start"]
    assert len(starts) == 1
    assert starts[0]["sandboxPolicy"] == {"type": "workspaceWrite", "writableRoots": [str(checkout)],
        "networkAccess": False, "excludeTmpdirEnvVar": True, "excludeSlashTmp": True}
    # A Workbench refresh first reads the directory by registered Goal, even for
    # an agent whose delivery work now runs in its own linked checkout.
    import http.client
    import threading
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    with ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler) as server:
        server.runtime_controller, server.chat_store, server.verbose = runtime, store, False
        server.registry_path, server.selected_goal_id = runtime.registry_path, row["goal_id"]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        conn = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            for owner in (agent, "peer"):
                conn.request("GET", f"/api/chat/sessions?goal_id={row['goal_id']}&managed_agent_id={owner}")
                reply = conn.getresponse()
                assert reply.status == 200
                sessions = json.loads(reply.read())["sessions"]
                assert any(s["session_id"] == sid for s in sessions) == (owner == agent)
            # Reading one pinned receiver must not enumerate other sessions or open their histories.
            with monkeypatch.context() as local:
                local.setattr(store, "list_sessions", lambda **_: pytest.fail("enumerated the directory"))
                local.setattr(store, "session_snapshot", lambda *_a, **_k: pytest.fail("read history"))
                address = f"/api/chat/sessions?goal_id={row['goal_id']}&managed_agent_id="
                for owner, selected in ((agent, sid), ("peer", sid), (agent, "missing")):
                    conn.request("GET", f"{address}{owner}&session_id={selected}")
                    reply = conn.getresponse()
                    payload = json.loads(reply.read())
                    assert reply.status == 200
                    rows = payload["sessions"]
                    if selected == sid and owner == agent:
                        assert [s["session_id"] for s in rows] == [sid]
                        assert rows[0]["last_activity_at"] == store.load_session(sid)["last_activity_at"]
                        assert not {"messages", "turns"}.intersection(rows[0])
                    else:
                        assert rows == []
                for invalid in ("?session_id=" + sid, "?goal_id=g&managed_agent_id=a&session_id=",
                                f"?goal_id=g&managed_agent_id=a&session_id={sid}&session_id=peer"):
                    conn.request("GET", "/api/chat/sessions" + invalid)
                    reply = conn.getresponse()
                    reply.read()
                    assert reply.status == 400
            # Moving or substituting the checkout must never silently resume in the primary tree.
            checkout.rename(checkout.with_name("moved"))
            checkout.symlink_to(repo, target_is_directory=True)
            with pytest.raises(ValueError, match="worktree"):
                service.admit(service._request(sid, agent, "preview"))
            conn.request("GET", f"/api/chat/sessions?goal_id={row['goal_id']}&managed_agent_id={agent}")
            assert any(s["session_id"] == sid for s in json.loads(conn.getresponse().read())["sessions"])
        finally:
            conn.close()
            server.shutdown()


def test_minimum_interval_defers_even_authorized_repair(monkeypatch):
    from types import SimpleNamespace
    controller = SimpleNamespace(_managed_continuation_checks={})
    actor = {"session_id": "session", "agent_id": "peer", "goal_id": "demo", "workspace_path": "/repo"}
    guard = {"should_run": True, "effective_action": "agent_workspace_repair", "workspace_repair_allowed": True,
             "automation_cadence_readback": {"min_interval_minutes": 720,
                 "eligibility": {"eligible_now": False, "next_eligible_at_ms": 4070908800000}}}
    monkeypatch.setattr(continuation, "native_command", lambda *a, **k: guard)
    service = SimpleNamespace(controller=controller, store=SimpleNamespace())
    assert continuation.check_continuation(service, actor, ()) == (actor, guard)
    status = continuation.continuation_status(controller, actor)
    assert status["state"] == "scheduled" and status["next_eligible_at_ms"] == 4070908800000
    assert not status["independent_worktree"]

@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_nominated_wait_uses_one_fresh_window_without_chat_replay(steward, tmp_path, monkeypatch, provider):
    import time
    from types import SimpleNamespace
    from loopx.capabilities.native_chat import managed_retry

    service, row, _, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider, candidate={
        "result_kind": "wait", "classification": "observation",
        "summary": "Waiting for a receipt.", "next_action": "Check for the receipt.",
    })
    store, runtime, *_ = steward
    sid, agent = row["session_id"], row["managed_agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    _, guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))
    assert guard["selected_todo"]["todo_id"] == todo
    first = continuation.advance_idle_session(service, actor)
    stopped = finish(runtime, first)["response"]["native_loopx"]
    assert stopped["result_kind"] == "wait" and stopped["quota_slot_spend_count"] == 0
    # Keep live Quota admission and move only the host observation clock.
    assert not continuation.advance_idle_session(service, actor)
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 61_000_000_000))
    renewed = continuation.advance_idle_session(service, actor)
    assert renewed["client_turn_id"] == first["client_turn_id"] + ".progress.1"
    assert renewed["loopx_request"]["todo_id"] == todo
    second = finish(runtime, renewed)["response"]["native_loopx"]
    assert second["result_kind"] == "wait" and second["quota_slot_spend_count"] == 0
    # A second consecutive wait now holds even a fresh nomination for five minutes.
    assert continuation.advance_idle_session(service, actor) is None
    monkeypatch.setattr(managed_retry, "time", SimpleNamespace(time_ns=lambda: time.time_ns() + 301_000_000_000))
    # The original stop remains an unspent historical window after the hold.
    third = continuation.advance_idle_session(service, actor)
    assert third["client_turn_id"] == first["client_turn_id"] + ".progress.2"
    finish(runtime, third)
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == stopped


def test_wait_receipt_is_distinct_from_an_empty_queue_and_never_requests_replay(monkeypatch):
    from unittest.mock import Mock

    from loopx.capabilities.native_chat import managed_history

    # This in-memory store has one prior choice and no terminal headers on disk.
    monkeypatch.setattr(managed_history, "managed_history",
                        lambda *_: managed_history.ManagedHistory(attempt_count=1))
    service = Mock()
    service.controller._managed_continuation_checks = {}
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True}
    actor = {"schema_version": "loopx_managed_session_actor_v0", "agent_id": "worker",
             "goal_id": "example", "session_id": "original"}
    task = {"todo_id": "todo_a", "claimed_by": "worker", "task_class": "advancement_task", "status": "open"}
    monkeypatch.setattr(continuation, "native_agent_inventory", continuation_inventory([task, {**task, "todo_id": "todo_b"}]))
    guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": task,
             "action_portfolio": {"selection_policy": {"requires_explicit_turn_binding": True}}}
    monkeypatch.setattr(continuation, "_should_run_guard", lambda *_a, **_kw: guard)
    prior = {
        "schema_version": "loopx_turn_execution_v0", "ok": True, "execution_mode": "isolated-headless",
        "dry_run": False, "replayed": False, "status": "stopped", "result_kind": "wait", "quota_slot_spend_count": 0,
        "effects": {"host_invoked": True, "state_written": False, "quota_spent": False, "scheduler_acknowledged": False},
        "receipt": {
            "schema_version": "loopx_turn_receipt_validation_v0", "turn_key": "wait-1", "ok": True,
            "result_kind": "wait", "status": "stopped",
            "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
            "lineage": {"goal_id": "example", "agent_id": "worker", "todo_id": "todo_b"},
        },
    }
    service.store.turn_for_client.side_effect = lambda _, token: (
        {"status": "completed", "response": {"native_loopx": prior}}
        if token.startswith("managed.advancement.choice.") and not token.endswith(".progress.1") else None)
    assert continuation.advance_idle_session(service, actor) is None
    observed = continuation.continuation_status(service.controller, actor)
    assert observed["state"] == "retained_wait" and "task_read_only" not in observed
    prior["task_read_only"] = True
    assert continuation.advance_idle_session(service, actor) is None
    assert continuation.continuation_status(service.controller, actor)["task_read_only"] is True
    for target, key, value in (
        (prior["receipt"], "ok", False),
        (prior["receipt"], "status", "committed"),
        (prior["effects"], "quota_spent", True),
        (prior, "replayed", True),
    ):
        with monkeypatch.context() as mp:
            mp.setitem(target, key, value)
            assert continuation.advance_idle_session(service, actor) is None
            assert continuation.continuation_status(service.controller, actor)["state"] != "retained_wait"
    prior["receipt"]["lineage"]["agent_id"] = "other"
    assert continuation.advance_idle_session(service, actor) is None
    assert continuation.continuation_status(service.controller, actor)["state"] != "retained_wait"
    service.submit.assert_not_called()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("obstruction", ["missing", "empty", "occupied", "advanced"])
def test_restore_only_the_original_branch_without_adopting_an_occupied_path(
    steward, tmp_path, monkeypatch, provider, obstruction,
):
    from loopx.capabilities.native_chat.managed_worktree import (
        _legacy_branch_matches, admit_idle_request, restore_missing_worktree,
    )
    from loopx.capabilities.native_chat.steward_monitor_pump import pump_managed_session_monitors

    service, row, agent, _, original, capture = _peer_checkout(steward, tmp_path, monkeypatch, provider)
    store, runtime, *_ = steward
    sid, repo = row["session_id"], original.parent
    cli(runtime, "todo", "add", "--goal-id", row["goal_id"], "--role", "agent", "--claimed-by", agent,
        "--priority", "P0", "--task-class", "advancement_task", "--text", "Keep a separate delivery directory.",
        "--action-kind", "implement", "--task-domain", "code", "--task-repository", "git:example.invalid/team/project",
        "--execute")
    # Prepare an older installation's device-based binding, then upgrade through
    # the idle entrypoint. Reading the Session alone must not migrate anything.
    from loopx.capabilities.native_chat import managed_worktree as worktree
    directory_keys = worktree._directory_keys
    with monkeypatch.context() as patch:
        patch.setattr(worktree, "_directory_keys", lambda path: (directory_keys(path)[1],) * 2)
        service.prepare_continuation(sid, agent_id=agent)
    store.update_session(sid, continue_goal=True)
    old = store.load_session(sid)
    checkout = observed_worktree(store, old)
    assert checkout and store.load_session(sid) == old
    branch = git(checkout, "symbolic-ref", "--short", "HEAD")
    head = git(checkout, "rev-parse", "HEAD")
    admit_idle_request(service, sid, agent)
    migrated = store.load_session(sid)
    assert migrated == {**old,
        "managed_worktree_registration": worktree._registration(repo, checkout, branch),
        "managed_worktree_source": worktree._branch_source(repo, branch, head)}
    store.update_session(sid, continue_goal=False)
    bound = store.load_session(sid)
    before = capture.read_bytes()
    git(repo, "worktree", "remove", str(checkout))
    restore_missing_worktree(service, bound)
    assert not checkout.exists()
    store.update_session(sid, continue_goal=True)
    enrolled = store.load_session(sid)
    with pytest.raises(ValueError):
        admit_idle_request(service, sid, "peer")
    assert not checkout.exists() and store.load_session(sid) == enrolled

    # Old Sessions have neither a source digest nor permission to infer one
    # from a name alone. Earlier use and a dated default-ref observation must agree.
    request = service._request(sid, agent, "preview")
    ref = "refs/heads/" + branch
    with monkeypatch.context() as patch:
        previous = {"origin": "native_loopx", "loopx_execution": True, "status": "completed",
                    "loopx_request": request, "created_at": "2000-01-01T00:00:00Z"}
        patch.setattr(store, "previous_reply_turn", lambda _: previous)
        assert not _legacy_branch_matches(service, request, repo, ref, head)
        previous["created_at"] = "2100-01-01T00:00:00Z"
        assert _legacy_branch_matches(service, request, repo, ref, head)
        assert not _legacy_branch_matches(service, request, repo, ref, "0" * 40)

    if obstruction == "advanced":
        # Only a default-branch fast-forward may move the retained ref.
        git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture", "-c", "commit.gpgSign=false",
            "commit", "--allow-empty", "-m", "upstream")
        head = git(repo, "rev-parse", "HEAD")
        git(repo, "update-ref", ref, head)
        with pytest.raises(ValueError, match="branch"):
            restore_missing_worktree(service, enrolled)
        assert not checkout.exists()
        git(repo, "update-ref", "refs/remotes/origin/main", head)

    if obstruction != "missing":
        checkout.mkdir()
    if obstruction == "occupied":
        foreign = checkout / "unfinished"
        foreign.write_text("keep")
        # Neither a caller-selected directory nor a busy fallback may be used.
        with pytest.raises(ValueError):
            store.bind_managed_worktree(enrolled, checkout.with_name("unrelated"),
                enrolled["managed_worktree_registration"], source=enrolled["managed_worktree_source"], restored=True)
        fallback = checkout.with_name(checkout.name + ".recovered")
        fallback.symlink_to(checkout, target_is_directory=True)
        with pytest.raises(ValueError, match="worktree"):
            restore_missing_worktree(service, enrolled)
        assert fallback.is_symlink() and store.load_session(sid) == enrolled
        fallback.unlink()

    # Simulate a slow but healthy checkout without actually sleeping. Timing
    # out the parent here strands a child populating the index under a Git lock.
    run = subprocess.run

    def slow_checkout(command, *args, **kwargs):
        if command[3:5] == ["worktree", "add"] and kwargs.get("timeout") is not None:
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", slow_checkout)
    # Restore as part of the production tick. Keep model scheduling under its usual owner.
    def check_only(owner, actor, **_):
        continuation.check_continuation(owner, actor, (), session=store.load_session(sid))

    monkeypatch.setattr(continuation, "advance_idle_session", check_only)
    pump_managed_session_monitors(runtime)
    current = store.load_session(sid)
    if obstruction == "occupied":
        assert list(checkout.iterdir()) == [foreign] and foreign.read_text() == "keep"
        # A closed window still belongs to this Session after the checkout moves.
        active = service._request(sid, agent, "preview")["actor"]
        prior = {**active, "workspace_path": str(checkout)}
        previous = {"loopx_request": {"actor": prior}}
        assert continuation.retained_choice_owner(store, current, active, previous) == prior
        assert active["workspace_path"] == str(fallback)
        for field in ("goal_instance_id", "session_id", "agent_id", "workspace_path"):
            foreign = {"loopx_request": {"actor": {**prior, field: "unrelated"}}}
            assert continuation.retained_choice_owner(store, current, active, foreign) == active
        with pytest.raises(ValueError, match="binding"):
            continuation.retained_choice_owner(store, {**current, "managed_worktree_registration": None}, active, previous)
        checkout = fallback
    assert observed_worktree(store, current) == checkout
    assert git(checkout, "symbolic-ref", "--short", "HEAD") == branch
    assert git(checkout, "rev-parse", "HEAD") == head
    assert current["upstream_thread_id"] == enrolled["upstream_thread_id"]
    assert original.read_text() == "local edit"
    assert not current.get("active_turn_id")
    assert before == capture.read_bytes()

    if obstruction == "advanced":
        git(repo, "worktree", "remove", str(checkout))
        restore_missing_worktree(service, current)
        current = store.load_session(sid)
        assert observed_worktree(store, current) == checkout
        git(repo, "worktree", "remove", str(checkout))
        git(repo, "update-ref", ref, head + "^")
        with pytest.raises(ValueError, match="branch"):
            restore_missing_worktree(service, current)
        assert not checkout.exists()
        return

    # A replacement at the original path, even on the original branch, is not ours.
    git(repo, "worktree", "remove", str(checkout))
    inode_hold = checkout.with_name(checkout.name + ".inode-hold")
    inode_hold.mkdir()
    admin_hold = repo / ".git" / "worktrees" / (checkout.name + ".inode-hold")
    admin_hold.parent.mkdir(parents=True, exist_ok=True)
    admin_hold.mkdir()
    try:
        git(repo, "worktree", "add", str(checkout), branch)
    finally:
        inode_hold.rmdir()
        admin_hold.rmdir()
    restore_missing_worktree(service, current)
    with pytest.raises(ValueError, match="worktree"):
        observed_worktree(store, current)
    git(checkout, "-c", "user.name=Fixture", "-c", "user.email=fixture", "-c", "commit.gpgSign=false",
        "commit", "--allow-empty", "-m", "local progress")
    local = git(checkout, "rev-parse", "HEAD")
    git(repo, "worktree", "remove", str(checkout))
    with pytest.raises(ValueError, match="branch"):
        restore_missing_worktree(service, current)
    assert not checkout.exists() and git(repo, "rev-parse", branch) == local
    # Even one reflog entry at an already merged commit can be a different branch.
    git(repo, "branch", "-m", branch, "saved-local-work")
    git(repo, "update-ref", "refs/remotes/origin/main", local)
    git(repo, "branch", branch, local)
    assert git(repo, "reflog", "show", "-2", "--format=%H", branch) == local
    with pytest.raises(ValueError, match="original source"):
        restore_missing_worktree(service, current)
    assert not checkout.exists() and git(repo, "rev-parse", branch) == local
    assert store.load_session(sid) == current


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_delivered_steer_rechecks_only_its_own_automatic_wait(steward, tmp_path, monkeypatch, provider):
    service, row, _, todo, _, _ = managed_fixture(steward, tmp_path, monkeypatch, provider, candidate={
        "result_kind": "wait", "classification": "observation",
        "summary": "Answered a question.", "next_action": "Continue the original task.",
    })
    store, runtime, *_ = steward
    sid, agent = row["session_id"], row["managed_agent_id"]
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    first = continuation.advance_idle_session(service, actor)
    done = finish(runtime, first)
    stopped = done["response"]["native_loopx"]
    assert stopped["result_kind"] == "wait" and stopped["quota_slot_spend_count"] == 0
    ingress = "inbox." + "a" * 64
    store.create_ingress_receipt(sid, client_ingress_id=ingress, mode="live_steering",
                                 message="Quick question?", expected_turn_id=first["turn_id"])
    assert not continuation.should_wake_managed_continuation(done, store=store)
    assert continuation.advance_idle_session(service, actor) is None
    store.update_ingress_receipt(sid, ingress, status="delivered", active_turn_id=first["turn_id"])
    assert continuation.should_wake_managed_continuation(done, store=store)
    assert not continuation.should_wake_managed_continuation({**done, "_automatic_continuation": False}, store=store)
    renewed = continuation.advance_idle_session(service, actor)
    assert renewed and renewed["client_turn_id"] == first["client_turn_id"] + ".progress.1"
    assert renewed["loopx_request"]["todo_id"] == todo
    second = finish(runtime, renewed)
    assert second["response"]["native_loopx"]["result_kind"] == "wait"
    assert continuation.advance_idle_session(service, actor) is None
    assert store.load_turn(sid, first["turn_id"])["response"]["native_loopx"] == stopped
