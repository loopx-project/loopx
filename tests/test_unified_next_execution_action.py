"""Real-entrypoint File/SQLite parity tests for the unified Core next execution action."""
from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.capabilities.native_chat import (
    managed_goal_continuation as continuation,
    managed_progress as progress,
    managed_retry,
    steward_commands as commands,
)
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat_store import CHAT_TURN_SCHEMA_VERSION
from loopx.cli_commands import turn_run_once
from loopx.cli_commands.turn_decision import resolve_native_next_execution_action
from loopx.configure_goal import configure_goal
from loopx.control_plane.quota.error_codes import QuotaRunIndexConflict
from loopx.control_plane.runtime.time import parse_timestamp
from loopx.control_plane.turn_driver.journal_store import load_turn_journal, turn_journal_path
from loopx.control_plane.turn_driver.loop_controller import NEXT_EXECUTION_ACTION_SCHEMA_VERSION
from loopx.entrypoint import main as cli_main
from test_managed_progress_recovery import _expired_turn
from test_native_steward_managed_mode import original, storage
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli, managed_fixture
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime

steward = steward_fixture


def _raw_cli(runtime: Any, *args: str) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = cli_main(
            [
                "--registry",
                str(runtime.registry_path),
                "--runtime-root",
                str(runtime.coordination_runtime_root),
                "--format",
                "json",
                *args,
            ]
        )
    return code, json.loads(out.getvalue())


def _quota_spends(root: Path, goal_id: str) -> list[dict[str, Any]]:
    index_path = root / "goals" / goal_id / "runs" / "index.jsonl"
    if not index_path.exists():
        return []
    return [
        row
        for line in index_path.read_text(encoding="utf-8").splitlines()
        if (row := json.loads(line)).get("classification") == "quota_slot_spent"
    ]


def _open_pi_session(
    store: Any,
    runtime: Any,
    *,
    goal_id: str,
    agent_id: str,
    workspace: Path,
    responder: Any,
) -> tuple[dict[str, Any], list[str]]:
    prompts: list[str] = []
    session = store.create_session(
        goal_id=goal_id,
        managed_agent_id=agent_id,
        managed_workspace_path=str(workspace),
        agent_id="pi",
        executor_endpoint_id="pi",
        adapter_kind="oar_runtime",
        upstream_thread_id=f"oar-pi-{agent_id}",
        channel_id=f"agent.{agent_id}",
    )
    adapter = object.__new__(OarChatAdapter)
    adapter.runtime_id = "pi"
    adapter.display_name = "Pi"
    adapter.permission_mode = "unrestricted_explicit"
    adapter.session_id = f"oar-pi-{agent_id}"
    adapter.context_generation = "epoch-1"
    adapter.work_dir = workspace
    adapter.healthcheck = lambda: True
    adapter.ensure_started = lambda: None
    adapter.set_launch_guard = lambda *_a, **_kw: None
    adapter.close_session = lambda: None
    adapter.detach_for_shutdown = lambda: None
    adapter.close = lambda: None

    def run_task(prompt: str, *_a: Any, **_kw: Any) -> dict[str, Any]:
        prompts.append(prompt)
        return {"message": json.dumps(responder(prompt, len(prompts)))}

    adapter.start_native_task_turn = run_task
    runtime.adapters[session["session_id"]] = adapter
    return session, prompts


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_and_managed_resume_original_turn_and_pi_vs_codex_capabilities(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from tests.test_loopx_turn_managed_step import _failed_journal

    service, session, owner, todo_id, _obs, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider
    )
    store, runtime, *_ = steward
    goal_id, agent_id = owner["goal_id"], owner["agent_id"]
    _, root = commands.native_goal_source(runtime, goal_id)
    workspace = Path(load_goal_from_registry(runtime.registry_path, goal_id)["repo"]).resolve()

    # 1. Native turn managed-step and turn plan --include-transaction-detail share Core verdict.
    lineage = {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id}
    journal_retryable = _failed_journal(lineage=lineage, kind="provider_capacity", attempt=1)
    jpath = turn_journal_path(root, goal_id=goal_id, turn_key=journal_retryable["turn_key"])
    jpath.parent.mkdir(parents=True, exist_ok=True)
    jpath.write_text(json.dumps(journal_retryable), encoding="utf-8")

    managed_step = cli(
        runtime,
        "turn",
        "managed-step",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-key",
        journal_retryable["turn_key"],
    )
    assert managed_step["disposition"] == "wait"
    assert managed_step["next_execution_action"]["action"] == "resume_original_turn"
    assert managed_step["next_execution_action"]["preserves_turn_identity"] is True
    assert managed_step["next_execution_action"]["reinvoke_host"] is True

    native_resume = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="oar",
        executor_id="pi",
        turn_key=journal_retryable["turn_key"],
        retry_failed=True,
    )
    assert native_resume["action"] == "resume_original_turn"
    assert native_resume["host_capabilities"]["host_id"] == "oar"
    assert native_resume["host_capabilities"]["executor_id"] == "pi"

    journal_exhausted = _failed_journal(lineage=lineage, kind="provider_capacity", attempt=3)
    epath = turn_journal_path(root, goal_id=goal_id, turn_key=journal_exhausted["turn_key"])
    epath.write_text(json.dumps(journal_exhausted), encoding="utf-8")
    exhausted_step = cli(
        runtime,
        "turn",
        "managed-step",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-key",
        journal_exhausted["turn_key"],
    )
    assert exhausted_step["disposition"] == "repair"
    assert exhausted_step["next_execution_action"]["action"] == "hold_boundary"
    assert exhausted_step["next_execution_action"]["boundary_kind"] == "retry_exhausted"

    # 2. Managed pre-start retry distinguishes Codex vs Pi (OAR) execution capabilities.
    service.configure_continuation(session["session_id"], agent_id=agent_id, continue_goal=True)
    pi_agent = "pi-worker"
    reg = json.loads(runtime.registry_path.read_text(encoding="utf-8"))
    reg["goals"][0]["coordination"]["registered_agents"].append(pi_agent)
    runtime.registry_path.write_text(json.dumps(reg), encoding="utf-8")
    pi_session, _ = _open_pi_session(
        store,
        runtime,
        goal_id=goal_id,
        agent_id=pi_agent,
        workspace=workspace,
        responder=lambda *_a: {},
    )
    store.update_session(pi_session["session_id"], continue_goal=True)

    adv_op = "advancement." + "c" * 40
    codex_req = service._request(session["session_id"], agent_id, adv_op, todo_id=todo_id)
    pi_req = service._request(pi_session["session_id"], pi_agent, adv_op, todo_id=todo_id)

    def auth_basis(req: dict[str, Any], sid: str) -> dict[str, Any]:
        return {
            "cooled": True,
            "before_start": True,
            "obligation": None,
            "journal": "absent",
            "prior": {
                "session_id": sid,
                "client_turn_id": f"managed.{adv_op}",
                "origin": "native_loopx",
                "loopx_execution": True,
                "automatic_advancement": True,
                "delta_count": 0,
                "upstream_turn_id": None,
                "status": "failed",
                "error_code": "model_auth_unavailable",
                "started_at": None,
                "first_event_at": None,
                "response": None,
                "loopx_request": req,
            },
        }

    codex_auth = service.admit(codex_req, continuation_retry=auth_basis(codex_req, session["session_id"]))
    pi_auth = service.admit(pi_req, continuation_retry=auth_basis(pi_req, pi_session["session_id"]))
    assert codex_auth["retry_allowed"] is True
    assert codex_auth["next_execution_action"]["action"] == "resume_original_turn"
    assert pi_auth["retry_allowed"] is False
    assert pi_auth["next_execution_action"]["action"] == "hold_boundary"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_active_lease_wait_and_architect_counterexample(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    candidate = {
        "result_kind": "validated_progress",
        "classification": "implementation",
        "summary": "Delivered bounded direct progress after lease expiry.",
        "next_action": "Continue with the remaining verification step.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "path_delta_mode": "unchanged",
        "vision_unchanged_reason": "Current architecture path remains valid.",
        "work_evidence": ["managed-source.txt verified."],
        "validation_evidence": ["Readback passed."],
    }
    service, session, owner, leased_todo, _obs, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider, validator=False, candidate=candidate
    )
    store, runtime, *_ = steward
    sid, goal_id, agent_id = session["session_id"], owner["goal_id"], owner["agent_id"]
    _, root = commands.native_goal_source(runtime, goal_id)
    cli(
        runtime,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--write-scope",
        "**",
        "--boundary-authority-scope",
        "**",
        "--boundary-authority-source",
        "owner-approved-exercise",
        "--boundary-authority-decision-id",
        "fixture-workspace",
        "--execute",
    )
    cli(runtime, "handoff-mode", "set", "--goal-id", goal_id, "--mode", "hard_lease")
    service.configure_continuation(sid, agent_id=agent_id, continue_goal=True)
    actor = service._request(sid, agent_id, "preview")["actor"]

    # 1. Active lease holds both native and managed entrypoints without spending or retrying.
    lease = cli(
        runtime,
        "task-lease",
        "acquire",
        "--goal-id",
        goal_id,
        "--todo-id",
        leased_todo,
        "--owner",
        agent_id,
        "--idempotency-key",
        "managed-session.earlier",
    )["lease"]
    before_bytes = capture.read_bytes()
    for _ in range(2):
        native_verdict = resolve_native_next_execution_action(
            registry_path=runtime.registry_path,
            runtime_root=root,
            goal_id=goal_id,
            agent_id=agent_id,
            host="codex-app-server",
            executor_id="codex",
            turn_instance_id="independent-check",
        )
        plan = cli(
            runtime,
            "turn",
            "plan",
            "--include-transaction-detail",
            "--include-next-execution-action",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--host",
            "codex-cli",
        )
        assert native_verdict["action"] == "wait_for_active_lease"
        assert plan["next_execution_action"]["action"] == "wait_for_active_lease"
        assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before_bytes
    assert _quota_spends(root, goal_id) == []

    # 2. Architect counterexample: 2 pre-dispatch todo_lease_conflict failures never auto-reset,
    # while an independent runnable sibling still advances and a later direct validated_progress
    # turn bridges the chain to .progress.1 once the lease expires.
    row = next(r for r in commands.native_agent_todos(runtime, actor) if r["todo_id"] == leased_todo)
    base = continuation.advancement_turn_id(row)
    for idx, op in enumerate((base, base + ".precommit-retry")):
        req = service._request(sid, agent_id, op, todo_id=leased_todo)
        failed_turn = {
            "schema_version": CHAT_TURN_SCHEMA_VERSION,
            "session_id": sid,
            "turn_id": f"b{idx:031d}",
            "client_turn_id": f"managed.{op}",
            "origin": "native_loopx",
            "loopx_execution": True,
            "_automatic_continuation": True,
            "status": "failed",
            "error_code": "runtime_error",
            "error": "the native steward operation was not committed: todo_lease_conflict: active lease held",
            "created_at": f"2026-01-01T02:3{idx}:00Z",
            "updated_at": f"2026-01-01T02:3{idx}:01Z",
            "started_at": None,
            "first_event_at": None,
            "completed_at": f"2026-01-01T02:3{idx}:01Z",
            "upstream_turn_id": None,
            "delta_count": 0,
            "has_error": True,
            "response": None,
            "loopx_request": req,
        }
        tpath = store._turn_path(sid, failed_turn["turn_id"])
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(json.dumps(failed_turn), encoding="utf-8")
    store.update_session(sid, last_activity_at="2026-01-01T02:31:01Z")

    # Release the old active lease: exhausted retries must NOT reset on their own.
    cli(
        runtime,
        "task-lease",
        "release",
        "--goal-id",
        goal_id,
        "--todo-id",
        leased_todo,
        "--owner",
        agent_id,
        "--expected-version",
        str(lease["version"]),
        "--idempotency-key",
        lease["idempotency_key"],
    )
    assert continuation.advance_idle_session(service, actor) is None
    assert capture.read_bytes() == before_bytes
    assert _quota_spends(root, goal_id) == []

    # An independent sibling Todo still advances while the exhausted Todo stays bounded.
    sibling_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        "Advance independent runnable sibling task.",
        "--claimed-by",
        agent_id,
        "--action-kind",
        "validate",
        "--continuation-policy",
        "same_agent_non_delivery",
        "--execute",
    )["todo_id"]
    sibling_turn = continuation.advance_idle_session(service, actor)
    assert sibling_turn is not None
    assert sibling_turn["loopx_request"]["todo_id"] == sibling_id
    assert finish(runtime, sibling_turn)["response"]["native_loopx"]["status"] == "committed"
    sibling_claim = cli(
        runtime,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        sibling_id,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        "--role",
        "agent",
    )
    cli(
        runtime,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        sibling_id,
        "--role",
        "agent",
        "--agent-id",
        agent_id,
        "--claim-operation-id",
        sibling_claim["claim_operation_id"],
        "--note",
        "Completed sibling in fixture.",
        "--no-follow-up",
    )

    # Direct turn at 03:20 commits validated_progress on leased_todo -> bridges to .progress.1!
    direct_accepted, direct_created = service.submit(
        sid, agent_id=agent_id, operation_id="direct-0320", todo_id=leased_todo, _automatic=False
    )
    assert direct_created
    direct_done = finish(runtime, direct_accepted)
    assert direct_done["response"]["native_loopx"]["result_kind"] == "validated_progress"
    assert len(_quota_spends(root, goal_id)) == 2

    bridged = continuation.advance_idle_session(service, actor)
    assert bridged is not None
    assert bridged["client_turn_id"] == f"managed.{base}.progress.1"
    bridged_done = finish(runtime, bridged)
    assert bridged_done["response"]["native_loopx"]["status"] == "committed"
    assert len(_quota_spends(root, goal_id)) == 3


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_retry_original_settlement_without_duplicate_host_write_or_debit(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    service, turn, failure, capture = _expired_turn(
        steward, tmp_path, monkeypatch, provider, automatic=True
    )
    store, runtime, *_ = steward
    req = turn["loopx_request"]
    actor = req["actor"]
    goal_id, agent_id = actor["goal_id"], actor["agent_id"]
    _, root = commands.native_goal_source(runtime, goal_id)
    turn_key = failure["resume_turn_key"]
    saved_capture = capture.read_bytes()

    native_verdict = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host=req["host"],
        turn_key=turn_key,
    )
    facts = progress._settlement_facts(service, turn, failure, root)
    assert facts is not None
    managed_admit = service.admit(req, progress_settlement=facts)
    for verdict in (native_verdict, managed_admit["next_execution_action"]):
        assert verdict["schema_version"] == NEXT_EXECUTION_ACTION_SCHEMA_VERSION
        assert verdict["action"] == "retry_original_settlement"
        assert verdict["may_invoke_host"] is False
        assert verdict["reinvoke_host"] is False
        assert verdict["preserves_turn_identity"] is True

    # First wake settles remaining writeback+spend without invoking the host; second wake is a no-op.
    assert progress.settle_idle_progress(service, actor) is True
    assert progress.settle_idle_progress(service, actor) is False
    recovered = progress.recovered_progress(store, turn)
    assert recovered is not None and recovered["status"] == "committed"
    assert capture.read_bytes() == saved_capture
    assert len(_quota_spends(root, goal_id)) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_field_researcher_pi_replan_lifecycle_closeout_counterexample(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, _, _, binding, _, _ = steward
    initial_sid, managed = original(steward)
    storage(runtime, provider)
    plan = managed.prepare(binding["binding_id"], session_id=initial_sid)["plan"]
    actor_base = managed.prepare(
        binding["binding_id"], session_id=initial_sid, expected_plan_id=plan["plan_id"], execute=True
    )["actor"]
    goal_id, agent_id = actor_base["goal_id"], actor_base["agent_id"]
    registry, root = commands.native_goal_source(runtime, goal_id)
    workspace = Path(load_goal_from_registry(registry, goal_id)["repo"]).resolve()
    cli(
        runtime,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--write-scope",
        "**",
        "--boundary-authority-scope",
        "**",
        "--boundary-authority-source",
        "owner-approved-exercise",
        "--boundary-authority-decision-id",
        "fixture-pi",
        "--execute",
    )
    (workspace / "field-note.txt").write_text("verified", encoding="utf-8")
    validator = [
        sys.executable,
        "-c",
        "from pathlib import Path; assert Path('field-note.txt').read_text() == 'verified'",
    ]
    cli(
        runtime,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--write-scope",
        "**",
        "--boundary-authority-scope",
        "**",
        "--boundary-authority-source",
        "owner-approved-exercise",
        "--boundary-authority-decision-id",
        "fixture-unknown-pi",
        "--execute",
    )
    todo_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        "Verify field researcher completion and close lifecycle cleanly.",
        "--claimed-by",
        agent_id,
        "--action-kind",
        "validate",
        "--validation-command-json",
        json.dumps(validator),
        "--execute",
    )["todo_id"]

    def pi_responder(prompt: str, call_index: int) -> dict[str, Any]:
        if call_index == 1:
            # 03:47 completion WITH progress_observation (so repeatedAccounting collapses spend rows).
            return {
                "result_kind": "validated_completion",
                "classification": "field_research_complete",
                "summary": "Completed field verification note.",
                "recommended_action": "Close out completed research scope if no successor remains.",
                "next_action": "Await lifecycle closeout check.",
                "delivery_batch_scale": "implementation",
                "delivery_outcome": "outcome_progress",
                "path_delta_mode": "unchanged",
                "vision_unchanged_reason": "Field verification scope is complete.",
                "progress_observation_json": json.dumps(
                    {
                        "schema_version": "typed_progress_observation_v0",
                        "result_class": "advanced",
                        "surface_id": "field_note",
                        "evidence_ids": ["field-note.txt"],
                    }
                ),
                "work_evidence": ["field-note.txt verified."],
                "validation_evidence": ["Independent validator passed."],
            }
        # 03:53 and .review.1 automatic replan with settle_no_followup and NO stride_decision.
        assert "replan" in prompt.lower()
        return {
            "result_kind": "replan_required",
            "classification": "lifecycle_closeout",
            "summary": "No follow-up work remains after verified completion.",
            "recommended_action": "Close completed lifecycle trigger without filler tasks.",
            "next_action": "Stop cleanly after lifecycle closeout.",
            "delivery_batch_scale": "single_surface",
            "delivery_outcome": "outcome_progress",
            "path_delta_mode": "material_replan",
            "vision_unchanged_reason": "",
            "agent_vision_json": json.dumps(
                {
                    "schema_version": "goal_vision_replan_contract_v0",
                    "state": "no_followup",
                    "vision_patch": {"last_patch_summary": "Closed completed field research scope."},
                    "path_delta": {
                        "schema_version": "goal_path_delta_v0",
                        "outcome": "stop",
                        "prior_assumption": "A follow-up verification step might still be needed.",
                        "observed_reality": "All field verification evidence is complete.",
                        "stopped": ["Completed field research lane"],
                        "evidence_refs": ["field-note.txt"],
                    },
                }
            ),
            "replan_successor_json": json.dumps(
                {"schema_version": "turn_replan_successor_v0", "mode": "settle_no_followup"}
            ),
            "work_evidence": ["Lifecycle trigger reviewed."],
            "validation_evidence": ["Checked completion receipts."],
        }

    pi_session, prompts = _open_pi_session(
        store,
        runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=workspace,
        responder=pi_responder,
    )
    sid = pi_session["session_id"]
    service = ManagedSessionTurn(runtime)
    service.configure_continuation(sid, agent_id=agent_id, continue_goal=True)
    actor = service._request(sid, agent_id, "preview")["actor"]

    # Step 1 (03:47): writeback commits Todo=done, then quota_spend fails with QuotaRunIndexConflict.
    def fail_spend(*_a: Any, **_kw: Any) -> dict[str, Any]:
        raise QuotaRunIndexConflict("quota_canonical_source_changed during concurrent spend")

    with monkeypatch.context() as patch:
        patch.setattr(turn_run_once, "spend_quota_slot", fail_spend)
        first_turn = continuation.advance_idle_session(service, actor)
        assert first_turn is not None
        done_0347 = finish(runtime, first_turn)
    res_0347 = done_0347["response"]["native_loopx"]
    assert res_0347["result_kind"] == "quota_spend_failed"
    assert res_0347["effects"]["state_written"] is True
    assert res_0347["effects"]["quota_spent"] is False
    assert len(prompts) == 1
    assert _quota_spends(root, goal_id) == []

    # Step 2 (03:53): automatic replan fails task_postcondition because 03:47's spend is missing.
    guard_before = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    assert guard_before["effective_action"] == "autonomous_replan_required"
    ctx_before = guard_before["autonomous_replan_obligation"]["replan_context"]["context_id"]
    replan_0353 = continuation.advance_idle_session(service, actor)
    assert replan_0353 is not None and replan_0353["client_turn_id"].startswith("managed.replan.")
    done_0353 = finish(runtime, replan_0353)
    res_0353 = done_0353["response"]["native_loopx"]
    assert res_0353["status"] == "failed"
    assert res_0353["result_kind"] == "validation_failed"
    assert res_0353["validation_stage"] == "task_postcondition"
    assert "Lifecycle closeout requires matching writeback and quota spend receipts" in (
        res_0353["validation"]["summary"]
    )
    assert res_0353["validation"]["recovery_kind"] == "replan_required"
    assert len(prompts) == 2

    # Step 3: While 03:47's spend is still missing, basis is unchanged -> zero duplicate replans!
    end_ms = int(parse_timestamp(done_0353["completed_at"]).timestamp() * 1000) + 7_200_000
    obligation_id = guard_before["replan_action_packet"]["obligation_id"]
    assert managed_retry.next_replan_attempt(
        service, actor, guard_before, obligation_id, now_ms=end_ms
    ) == (None, None)
    assert continuation.advance_idle_session(service, actor) is None
    assert len(prompts) == 2

    # Step 4: 03:47 journal recovers to committed (quota_spent=True) WITHOUT re-invoking the host.
    from loopx.cli_commands.turn import handle_turn_command
    from loopx.cli_runtime import _build_selected_parser

    repair_args = _build_selected_parser("turn").parse_args(
        [
            "turn",
            "run-once",
            "--host",
            "oar",
            "--oar-runtime",
            "pi",
            "--iteration-context",
            "fresh",
            "--execute",
            "--retry-failed-turn",
            "--project",
            actor["workspace_path"],
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--resume-turn-key",
            res_0347["resume_turn_key"],
        ]
    )
    repair_args.session_scope = "agent"
    repaired_0347: dict[str, Any] = {}
    assert (
        handle_turn_command(
            repair_args,
            registry_path=registry,
            runtime_root_arg=str(root),
            output_format=lambda *_a, **_kw: "json",
            print_payload=lambda value, *_a: repaired_0347.update(value),
            native_host_runner=lambda *_a, **_kw: pytest.fail("settlement recovery must not reinvoke host"),
            native_task_validator=lambda *_a, **_kw: pytest.fail("settlement recovery must not revalidate"),
            native_session_binding_resolver=lambda _: {
                "schema_version": "loopx_turn_session_binding_v0",
                "goal_id": goal_id,
                "agent_id": agent_id,
            },
        )
        == 0
    )
    assert repaired_0347["status"] == "committed"
    assert len(prompts) == 2
    assert len(_quota_spends(root, goal_id)) == 1

    # Step 5: Replan context_id advances despite repeatedAccounting; .review.1 runs and settles cleanly!
    guard_after = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    ctx_after = guard_after["autonomous_replan_obligation"]["replan_context"]["context_id"]
    assert ctx_after != ctx_before
    cand, due = managed_retry.next_replan_attempt(
        service, actor, guard_after, obligation_id, now_ms=end_ms
    )
    assert cand == replan_0353["client_turn_id"].removeprefix("managed.") + ".review.1"
    assert due is None

    replan_review_1 = continuation.advance_idle_session(service, actor)
    assert replan_review_1 is not None
    assert replan_review_1["client_turn_id"] == replan_0353["client_turn_id"] + ".review.1"
    done_review_1 = finish(runtime, replan_review_1)
    res_review_1 = done_review_1["response"]["native_loopx"]
    assert res_review_1["status"] == "committed"
    assert res_review_1["result_kind"] == "replan_required"
    assert len(prompts) == 3
    assert len(_quota_spends(root, goal_id)) == 2

    # Step 6: Repeated wakeups after closeout are terminal no-ops (0 host calls, 0 spends).
    final_guard = continuation.check_continuation(service, actor, (), session=store.load_session(sid))[1]
    assert final_guard["should_run"] is False
    assert continuation.advance_idle_session(service, actor) is None
    assert len(prompts) == 3
    assert len(_quota_spends(root, goal_id)) == 2
    todos = cli(runtime, "todo", "list", "--goal-id", goal_id)["todos"]
    closed_todo = next(t for t in todos if t["todo_id"] == todo_id)
    assert closed_todo["status"] == "done" and closed_todo.get("no_followup") is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_admit_new_turn_and_preserved_boundaries_across_native_and_managed(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from tests.capabilities.test_managed_delivery_worktree import prepare_peer_repository

    service, session, owner, todo_id, obs, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider
    )
    store, runtime, *_ = steward
    sid, goal_id, agent_id = session["session_id"], owner["goal_id"], owner["agent_id"]
    _, root = commands.native_goal_source(runtime, goal_id)
    service.configure_continuation(sid, agent_id=agent_id, continue_goal=True)
    actor = service._request(sid, agent_id, "preview")["actor"]

    # 1. admit_new_turn
    fresh_native = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-app-server",
        executor_id="codex",
    )
    fresh_plan = cli(
        runtime,
        "turn",
        "plan",
        "--include-transaction-detail",
        "--include-next-execution-action",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "codex-cli",
    )
    assert fresh_native["action"] == "admit_new_turn"
    assert fresh_native["selected_todo_id"] == todo_id
    assert fresh_plan["next_execution_action"]["action"] == "admit_new_turn"

    # 2. Workspace boundary (multi-agent canonical checkout requires independent git worktree).
    prepare_peer_repository(runtime, goal_id, obs)
    delivery_todo = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--claimed-by",
        agent_id,
        "--priority",
        "P0",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "implement",
        "--text",
        "Implement repository change requiring isolated worktree.",
        "--execute",
    )["todo_id"]
    ws_verdict = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="oar",
        executor_id="pi",
        workspace_path=actor["workspace_path"],
    )
    assert ws_verdict["action"] == "hold_boundary"
    assert ws_verdict["boundary_kind"] == "workspace"
    delivery_claim = cli(
        runtime,
        "todo",
        "claim",
        "--goal-id",
        goal_id,
        "--todo-id",
        delivery_todo,
        "--agent-id",
        agent_id,
        "--claimed-by",
        agent_id,
        "--role",
        "agent",
    )
    cli(
        runtime,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--todo-id",
        delivery_todo,
        "--role",
        "agent",
        "--agent-id",
        agent_id,
        "--claim-operation-id",
        delivery_claim["claim_operation_id"],
        "--note",
        "Completed delivery fixture check.",
        "--no-follow-up",
    )
    reg = json.loads(runtime.registry_path.read_text(encoding="utf-8"))
    reg["goals"][0]["coordination"]["registered_agents"].remove("peer")
    runtime.registry_path.write_text(json.dumps(reg), encoding="utf-8")
    obs.write_text("ready", encoding="utf-8")

    # 3. User stop gate boundary.
    user_todo = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "user",
        "--task-class",
        "user_gate",
        "--text",
        "Approve external production boundary.",
        "--execute",
    )["todo_id"]
    stop_verdict = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-app-server",
    )
    assert stop_verdict["action"] == "hold_boundary"
    assert stop_verdict["boundary_kind"] == "stop"
    assert continuation.advance_idle_session(service, actor) is None
    cli(
        runtime,
        "todo",
        "complete",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--todo-id",
        user_todo,
        "--role",
        "user",
        "--decision-outcome",
        "approve",
        "--evidence",
        "Approved boundary check.",
        "--no-follow-up",
    )

    # 4. Compute budget boundary.
    assert configure_goal(
        registry_path=runtime.registry_path,
        goal_id=goal_id,
        quota_compute=0,
        execute=True,
    )["ok"]
    budget_verdict = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-app-server",
    )
    budget_plan = cli(
        runtime,
        "turn",
        "plan",
        "--include-transaction-detail",
        "--include-next-execution-action",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "codex-cli",
    )
    assert budget_verdict["action"] == "hold_boundary"
    assert budget_verdict["boundary_kind"] == "budget"
    assert budget_plan["next_execution_action"]["boundary_kind"] == "budget"
    assert continuation.advance_idle_session(service, actor) is None
    assert configure_goal(
        registry_path=runtime.registry_path,
        goal_id=goal_id,
        quota_compute=10,
        execute=True,
    )["ok"]

    # 5. Cadence interval boundary.
    cli(
        runtime,
        "automation-cadence",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--min-interval-minutes",
        "720",
        "--expected-revision",
        "0",
        "--owner-reference",
        "owner",
        "--execute",
    )
    first_turn = continuation.advance_idle_session(service, actor)
    assert first_turn is not None
    assert finish(runtime, first_turn)["response"]["native_loopx"]["status"] == "committed"
    cadence_verdict = resolve_native_next_execution_action(
        registry_path=runtime.registry_path,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-app-server",
    )
    assert cadence_verdict["action"] == "hold_boundary"
    assert cadence_verdict["boundary_kind"] == "cadence_interval"
    assert isinstance(cadence_verdict.get("next_eligible_at_ms"), int)
    assert continuation.advance_idle_session(service, actor) is None
    assert continuation.continuation_status(runtime, store.load_session(sid))["state"] == "scheduled"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_hold_unknown_effects_prevents_duplicate_execution_writeback_or_debit(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, _, _, binding, _, _ = steward
    initial_sid, managed = original(steward)
    storage(runtime, provider)
    plan = managed.prepare(binding["binding_id"], session_id=initial_sid)["plan"]
    actor_base = managed.prepare(
        binding["binding_id"], session_id=initial_sid, expected_plan_id=plan["plan_id"], execute=True
    )["actor"]
    goal_id, agent_id = actor_base["goal_id"], actor_base["agent_id"]
    registry, root = commands.native_goal_source(runtime, goal_id)
    workspace = Path(load_goal_from_registry(registry, goal_id)["repo"]).resolve()
    cli(
        runtime,
        "configure-goal",
        "--goal-id",
        goal_id,
        "--write-scope",
        "**",
        "--boundary-authority-scope",
        "**",
        "--boundary-authority-source",
        "owner-approved-exercise",
        "--boundary-authority-decision-id",
        "fixture-unknown-pi",
        "--execute",
    )
    cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        goal_id,
        "--role",
        "agent",
        "--text",
        "Check unknown host outcome boundary on Pi.",
        "--claimed-by",
        agent_id,
        "--action-kind",
        "validate",
        "--continuation-policy",
        "same_agent_non_delivery",
        "--execute",
    )

    # Start a real Pi Turn and snapshot its exact in_progress journal mid-host_execute (crash simulation).
    captured_in_progress: dict[str, Any] = {}

    def crash_responder(_prompt: str, call_index: int) -> dict[str, Any]:
        if call_index > 1:
            pytest.fail("unknown effects must never launch the host again")
        journals_dir = root / "goals" / goal_id / "turns"
        jfiles = [p for p in journals_dir.glob("*.json") if p.is_file()]
        assert len(jfiles) == 1
        jp = jfiles[0]
        raw = jp.read_bytes()
        doc = json.loads(raw)
        captured_in_progress["turn_key"] = str(doc["turn_key"])
        captured_in_progress["path"] = jp
        captured_in_progress["bytes"] = raw
        raise RuntimeError("simulated unattributed process termination during host_execute")

    pi_session, prompts = _open_pi_session(
        store,
        runtime,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=workspace,
        responder=crash_responder,
    )
    sid = pi_session["session_id"]
    service = ManagedSessionTurn(runtime)
    service.configure_continuation(sid, agent_id=agent_id, continue_goal=True)
    actor = service._request(sid, agent_id, "preview")["actor"]

    launched = continuation.advance_idle_session(service, actor)
    assert launched is not None
    finish(runtime, launched)
    assert len(prompts) == 1
    prompts.clear()

    turn_key = captured_in_progress["turn_key"]
    jpath = captured_in_progress["path"]
    jpath.write_bytes(captured_in_progress["bytes"])
    unknown_journal = load_turn_journal(jpath)
    assert unknown_journal is not None and unknown_journal["status"] == "in_progress"

    # Both native plan inspection and native execution refuse to replay unknown host effects.
    native_verdict = resolve_native_next_execution_action(
        registry_path=registry,
        runtime_root=root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="oar",
        executor_id="pi",
        turn_key=turn_key,
    )
    rc_step, inspected_step = _raw_cli(
        runtime,
        "turn",
        "managed-step",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--turn-key",
        turn_key,
    )
    assert native_verdict["action"] == "hold_unknown_effects"
    assert native_verdict["reason_code"] == "host_outcome_unknown"
    assert rc_step == 1 and inspected_step["ok"] is False

    rc, run_attempt = _raw_cli(
        runtime,
        "turn",
        "run-once",
        "--project",
        str(workspace),
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "oar",
        "--oar-runtime",
        "pi",
        "--resume-turn-key",
        turn_key,
        "--execute",
    )
    assert rc == 1 and run_attempt["ok"] is False

    # Managed Pi session with unresolved host_invoked=None also holds without re-executing or debiting.
    req = launched["loopx_request"]
    unresolved_turn = {
        "schema_version": CHAT_TURN_SCHEMA_VERSION,
        "session_id": sid,
        "turn_id": launched["turn_id"],
        "client_turn_id": launched["client_turn_id"],
        "origin": "native_loopx",
        "loopx_execution": True,
        "_automatic_continuation": True,
        "status": "completed",
        "error_code": None,
        "has_error": False,
        "created_at": "2026-01-01T04:00:00Z",
        "updated_at": "2026-01-01T04:00:05Z",
        "started_at": "2026-01-01T04:00:01Z",
        "first_event_at": None,
        "completed_at": "2026-01-01T04:00:05Z",
        "upstream_turn_id": None,
        "delta_count": 0,
        "loopx_request": req,
        "response": {
            "native_loopx": {
                "ok": False,
                "schema_version": "loopx_turn_execution_v0",
                "mode": "run_once",
                "effects_scope": "current_invocation",
                "error_code": "stale_goal_authority",
                "resume_turn_key": turn_key,
                "effects": {
                    "host_invoked": None,
                    "state_written": None,
                    "quota_spent": None,
                    "scheduler_acknowledged": None,
                },
            }
        },
    }
    tpath = store._turn_path(sid, unresolved_turn["turn_id"])
    tpath.parent.mkdir(parents=True, exist_ok=True)
    tpath.write_text(json.dumps(unresolved_turn), encoding="utf-8")
    store.update_session(sid, last_activity_at="2026-01-01T04:00:05Z")

    admit_retry = service.admit(
        req,
        continuation_retry={
            "cooled": True,
            "before_start": True,
            "obligation": None,
            "journal": "unknown",
            "prior": {**unresolved_turn, "automatic_advancement": True},
        },
    )
    assert admit_retry["retry_allowed"] is False
    assert admit_retry["next_execution_action"]["action"] == "hold_unknown_effects"

    for _ in range(2):
        assert continuation.advance_idle_session(service, actor) is None
    assert prompts == []
    assert _quota_spends(root, goal_id) == []
    assert load_turn_journal(jpath) == unknown_journal


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_periodic_report_capability_intent_cli_parity_and_ordinary_task_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from loopx.control_plane.turn_driver.loop_controller import decide_loop_disposition
    from tests.capabilities.test_periodic_report_pending_intent import _intent
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_source_fixture,
    )
    from tests.control_plane.test_turn_host_decision_capture import _fixture_module

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    f = _fixture_module()
    project, runtime_dir, workspace, reg_path = f._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / f.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    initialize_canonical_source_fixture(
        runtime_dir, f.GOAL_ID, state_path=state, provider=provider
    )
    goal_id, agent_id = f.GOAL_ID, f.AGENT_ID

    reg_data = json.loads(reg_path.read_text(encoding="utf-8"))
    reg_data["goals"][0].setdefault("control_plane", {})["periodic_report"] = {
        "enabled": True,
        "profile_preset": "weekly-progress",
        "route_ref": "report-route",
        "timezone": "Asia/Shanghai",
    }
    reg_path.write_text(json.dumps(reg_data), encoding="utf-8")

    intent_payload = _intent()
    intent_payload["payload"]["stage_completion"]["agent_id"] = agent_id
    sidecar_dir = runtime_dir / "goals" / goal_id / "post_writeback_hooks"
    sidecar_dir.mkdir(parents=True, exist_ok=True)
    sidecar = sidecar_dir / ("pwh_" + "a" * 64 + ".json")
    sidecar.write_text(
        json.dumps(
            {
                "schema_version": "loopx_post_writeback_capability_hook_receipt_v0",
                "dispatch_id": sidecar.stem,
                "hook_id": "periodic_report.runtime_trigger",
                "capability_id": "periodic-report",
                "source_receipt_id": "pwr_example",
                "status": "intent_recorded",
                "intent": intent_payload,
                "error_code": None,
                "attempt_count": 1,
                "recorded_at": "2026-08-30T09:00:01Z",
            }
        ),
        encoding="utf-8",
    )

    def run_goal_cli(*cli_args: str) -> tuple[int, dict[str, Any]]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli_main(
                [
                    "--registry",
                    str(reg_path),
                    "--runtime-root",
                    str(runtime_dir),
                    "--format",
                    "json",
                    *cli_args,
                ]
            )
        return code, json.loads(out.getvalue())

    # 1. With periodic-report pending, original route, loop disposition, and unified
    # next_execution_action all preserve the capability adapter entrypoint and forbid
    # ordinary host invocation, reinvocation, or spend.
    for plan_flags in (
        ["--include-transaction-detail", "--include-next-execution-action"],
        ["--include-next-execution-action"],
    ):
        rc, plan = run_goal_cli(
            "turn",
            "plan",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--host",
            "codex-cli",
            "--execution-mode",
            "isolated-headless",
            *plan_flags,
        )
        assert rc == 0, plan
        assert plan["route"]["kind"] == "capability_action_required"
        assert plan["route"]["would_invoke_host"] is False
        verdict = plan["next_execution_action"]
        assert verdict["schema_version"] == NEXT_EXECUTION_ACTION_SCHEMA_VERSION
        assert verdict["action"] == "capability_action_required"
        assert verdict["reason_code"] == "governed_capability_intent"
        assert verdict["may_invoke_host"] is False
        assert verdict["reinvoke_host"] is False
        assert verdict["may_spend_quota"] is False
        assert verdict["may_write_state"] is False
        assert verdict["preserves_turn_identity"] is False
        assert verdict["capability_action"]["command"] == plan["capability_action"]["intent"]["command"]
        if "--include-transaction-detail" in plan_flags:
            disposition = decide_loop_disposition(
                turn_receipt=None, quota_decision=plan["work_contract"]
            )
            assert disposition["disposition"] == "capability_action_required"
            assert disposition["launches_host"] is False

    raw_verdict = resolve_native_next_execution_action(
        registry_path=reg_path,
        runtime_root=runtime_dir,
        goal_id=goal_id,
        agent_id=agent_id,
        host="oar",
        executor_id="pi",
    )
    assert raw_verdict["action"] == "capability_action_required"
    assert raw_verdict["may_invoke_host"] is False
    assert raw_verdict["reinvoke_host"] is False
    assert raw_verdict["may_spend_quota"] is False

    monkeypatch.setattr(
        "loopx.cli_commands.turn_run_once.execute_turn_run_once",
        lambda *_a, **_kw: pytest.fail("capability intent must not invoke normal host transaction"),
    )
    rc, run_once = run_goal_cli(
        "turn",
        "run-once",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "codex-cli",
        "--execution-mode",
        "isolated-headless",
        "--project",
        str(workspace),
        "--execute",
    )
    assert rc == 0, run_once
    assert run_once["status"] == "capability_action_required"
    assert run_once["executed"] is False
    assert run_once["effects"]["host_invoked"] is False
    assert _quota_spends(runtime_dir, goal_id) == []

    # 2. Control: without the pending periodic-report intent, the ordinary task on the
    # same Goal still routes to ready_for_host and admits a normal Turn.
    sidecar.unlink()

    rc, ordinary_plan = run_goal_cli(
        "turn",
        "plan",
        "--goal-id",
        goal_id,
        "--agent-id",
        agent_id,
        "--host",
        "codex-cli",
        "--execution-mode",
        "isolated-headless",
        "--include-transaction-detail",
        "--include-next-execution-action",
    )
    assert rc == 0, ordinary_plan
    assert ordinary_plan["route"]["kind"] == "ready_for_host"
    assert ordinary_plan["route"]["would_invoke_host"] is True
    ordinary_verdict = ordinary_plan["next_execution_action"]
    assert ordinary_verdict["action"] == "admit_new_turn"
    assert ordinary_verdict["may_invoke_host"] is True
    assert ordinary_verdict["reinvoke_host"] is True
    assert ordinary_verdict["may_spend_quota"] is True
    assert ordinary_verdict["selected_todo_id"] == f.TODO_ID
