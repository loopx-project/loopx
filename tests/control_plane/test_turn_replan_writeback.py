"""Host outcomes are journal evidence, not implicit edits to task context."""
from __future__ import annotations

import json
import shlex
import sys
from types import SimpleNamespace

import pytest

from test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    SELECTED_REPLAN_TODO_ID,
    TODO_ID,
    _bind_selected_replan_guard,
    _classification_count,
    _configure_selected_todo_replan_fixture,
    _initialize_git_checkout,
    _initialize_fixture_authority,
    _run_cli,
    _run_generated_cli,
    _write_fixture,
)

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


def _todo(registry, runtime):
    rc, payload = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
                           "--todo-id", SELECTED_REPLAN_TODO_ID)
    assert rc == 0, payload
    return payload["todo"]


def _fixture(tmp_path, monkeypatch, provider):
    project, runtime, registry = _write_fixture(tmp_path)
    _configure_selected_todo_replan_fixture(project, registry)
    _initialize_git_checkout(project)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    _initialize_fixture_authority(project, runtime, provider=provider)
    rc, updated = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", SELECTED_REPLAN_TODO_ID, "--agent-id", AGENT_ID,
        "--note", "Retain the original replan context.",
        "--evidence", "fixture:original-task-evidence")
    assert rc == 0, updated
    turn = "replan-writeback-fixture"
    rc, initial = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", turn)
    assert rc == 0 and initial["decision"] == "autonomous_replan_required", initial
    _bind_selected_replan_guard(registry, runtime, project, turn)
    return project, runtime, registry, state, turn


def _runner(root, candidate, *, follow=False, with_stride_decision=False, periodic_choice=None, cite_work=False):
    # Exercise semantic writeback after the existing execution-profile evidence
    # gate; the independent command below checks these actual Host artifacts.
    candidate = {**candidate, "work_evidence": ["artifact:answer.txt" if follow else "artifact:plan.json"],
                 "validation_evidence": ["check:independent-command"]}
    runner = root / ("follow.py" if follow else "host.py")
    runner.write_text(
        "import json, shlex, subprocess\nfrom pathlib import Path\n"
        f"candidate = {candidate!r}\n"
        "def run_dsh_turn(*, workspace, prompt, **kwargs):\n"
        "    root = Path(workspace)\n"
        "    counter = root / 'host-count.txt'\n"
        "    counter.write_text(str(int(counter.read_text()) + 1 if counter.exists() else 1))\n"
        + (
            # Consume the structured authority actually delivered to this Host,
            # including a required captured read; do not manufacture its refs.
            "    request, _ = json.JSONDecoder().raw_decode(prompt.split('Turn request:\\n', 1)[1])\n"
            f"    if {cite_work!r}:\n"
            "        read = request['detail_ref']['replan_action_packet']['review']\n"
            "        follow = json.loads(subprocess.check_output(shlex.split(read), text=True))['decision_followthrough']\n"
            "    route = request['detail_ref']['replan_action_packet']['writeback']\n"
            "    packet = json.loads(subprocess.check_output(shlex.split(route), text=True))\n"
            "    control = packet['stride_control']\n"
            "    vision = json.loads(candidate['agent_vision_json'])\n"
            f"    if {cite_work!r}:\n"
            "        work, = follow['ordinary_work']['evidence']\n"
            "        vision['path_delta']['evidence_refs'] = [work['evidence_ref']]\n"
            "    decision = {**control['minimal_example'], 'basis': 'uncertain_evidence', 'action': 'verify',\n"
            "        'axes': {\n"
            "            'work_slice': {'plan': 'Validate the complete plan.', 'reason': 'The plan is new evidence.'},\n"
            "            'route_distance': {'plan': 'Retain the current task and route.', 'reason': 'The original task remains applicable.'},\n"
            "            'validation_scope': {'plan': 'Check the plan, then consume it.', 'reason': 'An artifact alone does not prove use.'}},\n"
            "        'next_probe': {'scope': 'One plan and its consumer.', 'prediction': 'The retained task can use the plan.',\n"
            "            'minimum_evidence': 'Independent validation and the consumer result.',\n"
            "            'adoption_criterion': 'The original expected result is correct.', 'cost_bound': 'Two bounded fixture operations.'}}\n"
            f"    if {periodic_choice!r} is not None:\n"
            "        offer = packet['writeback_contract']['periodic_review']\n"
            "        vision['periodic_review'] = {k: offer[k] for k in ('reference_context_id', 'reference_obligation_id')}\n"
            f"        vision['periodic_review']['review'] = {periodic_choice!r}\n"
            f"    if {periodic_choice!r} is not False: vision['stride_decision'] = decision\n"
            "    candidate['agent_vision_json'] = json.dumps(vision)\n"
            if with_stride_decision else ""
        )
        + (
            "    plan = json.loads((root / 'plan.json').read_text())\n"
            "    (root / 'answer.txt').write_text(str(sum(plan['inputs'])))\n"
            if follow else
            "    (root / 'plan.json').write_text(json.dumps({'inputs': [17, 25]}))\n"
        )
        + "    return json.dumps(candidate)\n",
        encoding="utf-8",
    )
    return runner


def _run_turn(project, runtime, registry, runner, *, turn=None, resume=None, follow_todo_id=None):
    validator = (
        "from pathlib import Path; assert Path('answer.txt').read_text() == '42'"
        if follow_todo_id else
        "import json; from pathlib import Path; "
        "assert json.loads(Path('plan.json').read_text()) == {'inputs': [17, 25]}"
    )
    return _run_cli(registry, runtime, "turn", "run-once", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--host", "dsh", "--execution-mode", "isolated-headless",
        "--project", str(project), "--dsh-runner", str(runner),
        "--dsh-home", str(project.parent / "dsh-home"),
        "--validation-command-json", json.dumps([sys.executable, "-c", validator]),
        "--no-global-sync", "--execute",
        *(["--todo-id", follow_todo_id] if follow_todo_id else []),
        *(["--turn-instance-id", turn] if turn else []),
        *(["--resume-turn-key", resume] if resume else []), cwd=project)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("kind", ["repair_required", "replan_required"])
def test_semantic_refusal_preserves_task_context(tmp_path, monkeypatch, provider, kind):
    project, runtime, registry, state, turn = _fixture(tmp_path, monkeypatch, provider)
    before, state_bytes = _todo(registry, runtime), state.read_bytes()
    candidate = {"result_kind": kind, "classification": "fixture_missing_semantic_delta",
                 "summary": "A host diagnostic must not replace task context.",
                 "next_action": "Inspect the missing semantic result."}
    runner = _runner(tmp_path, candidate)
    rc, refused = _run_turn(project, runtime, registry, runner, turn=turn)
    assert rc == 1 and "requires a typed semantic delta" in refused["error"], refused
    assert _todo(registry, runtime) == before
    assert state.read_bytes() == state_bytes
    assert _classification_count(runtime, "quota_slot_spent") == 0
    [journal_path] = (runtime / "goals" / GOAL_ID / "turns").glob("*.json")
    journal = json.loads(journal_path.read_text())
    assert journal["task_validation"]["status"] == "passed"
    assert journal["host_result"]["summary"] == candidate["summary"]
    assert journal["host_result"]["next_action"] == candidate["next_action"]
    # Recover the same journal without a second Host attempt or task mutation.
    rc, _retry = _run_turn(project, runtime, registry, runner, resume=journal["turn_key"])
    assert rc == 1
    assert (project / "host-count.txt").read_text() == "1"
    assert _todo(registry, runtime) == before
    assert _classification_count(runtime, "quota_slot_spent") == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("with_stride_decision", [False, True])
def test_replan_retains_context_and_requires_shared_authoring(tmp_path, monkeypatch, provider, with_stride_decision):
    project, runtime, registry, _state, turn = _fixture(tmp_path, monkeypatch, provider)
    before = _todo(registry, runtime)
    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
        "vision_patch": {"acceptance_summary": "Validate the plan, then execute the retained task."},
        "todo_delta": ["retain:" + SELECTED_REPLAN_TODO_ID],
        "path_delta": {"outcome": "replan", "prior_assumption": "A plan was not yet verified.",
            "observed_reality": "The plan passed independent validation.",
            "changed": ["Use the verified plan for the next task step."],
            "evidence_refs": ["fixture:validated-plan"]}}
    candidate = {"result_kind": "replan_required", "classification": "fixture_verified_plan",
        "summary": "A verified plan is ready.", "next_action": "Execute the verified plan.",
        "path_delta_mode": "material_replan", "agent_vision_json": json.dumps(vision)}
    runner = _runner(tmp_path, candidate, with_stride_decision=with_stride_decision)
    rc, accepted = _run_turn(project, runtime, registry, runner, turn=turn)
    if not with_stride_decision:
        assert rc == 1 and "stride_decision" in accepted["error"], accepted
        assert _todo(registry, runtime) == before
        assert _classification_count(runtime, "quota_slot_spent") == 0
        return
    assert rc == 0 and accepted["status"] == "committed", accepted
    assert _todo(registry, runtime) == before
    rc, replay = _run_turn(project, runtime, registry, runner, resume=accepted["resume_turn_key"])
    assert rc == 0 and not any(replay["effects"].values()), replay
    assert _classification_count(runtime, "quota_slot_spent") == 1
    follow = _runner(tmp_path, {"result_kind": "validated_progress",
        "classification": "fixture_executed_plan", "summary": "The retained task consumed the plan.",
        "next_action": "Assess remaining accepted work."}, follow=True)
    # This is a readback of the prior replan. The next DSH invocation below
    # owns the next admission, so the observer does not open a Codex Turn.
    rc, guard = _run_cli(registry, runtime, "quota", "should-run",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    assert rc == 0 and guard.get("autonomous_replan_obligation") is None, guard
    assert guard["should_run"] is True, guard
    # This scripted host explicitly chooses the retained task to consume its
    # plan. Quota's recommendation alone does not authorize a new selection.
    retained = guard["selected_todo"]["todo_id"]
    assert retained == SELECTED_REPLAN_TODO_ID
    rc, result = _run_turn(project, runtime, registry, follow, turn=turn + "-next", follow_todo_id=retained)
    assert rc == 0 and result["status"] == "committed", result
    assert result["validation"]["status"] == "passed"
    assert (project / "answer.txt").read_text() == "42"
    assert (project / "host-count.txt").read_text() == "2"
    assert _classification_count(runtime, "quota_slot_spent") == 2
    assert _todo(registry, runtime) == before


def _periodic_replan_fixture(tmp_path, monkeypatch, provider, *, hard=False):
    project, runtime, registry = _write_fixture(tmp_path)
    _initialize_git_checkout(project)
    data = json.loads(registry.read_text())
    data["goals"][0]["quota"]["allowed_slots"] = 12
    registry.write_text(json.dumps(data))
    _initialize_fixture_authority(project, runtime, provider=provider,
                                  handoff_mode="hard_lease" if hard else "soft_claim")
    claim = ("todo", "claim", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
             "--claimed-by", AGENT_ID, "--todo-id", TODO_ID)
    if hard:
        rc, claimed = _run_cli(registry, runtime, *claim, cwd=project)
        assert rc == 0, claimed
    rc, configured = _run_cli(registry, runtime, "configure-goal", "--goal-id", GOAL_ID,
        "--execution-replan-after-turns", "1", "--execute")
    assert rc == 0, configured
    first = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "initial")
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *first, cwd=project)
    assert rc == 0 and guard["selected_todo"]["todo_id"] == TODO_ID, guard
    lease_args = ()
    if hard:
        proof = guard["execution_preparation"]["lease_proof"]
        lease_args = ("--task-lease-expected-version", str(proof["expected_version"]),
                      "--task-lease-idempotency-key", proof["idempotency_key"])
    rc, settled = _run_cli(registry, runtime, "refresh-state", *first, "--todo-id", TODO_ID, *lease_args,
        "--classification", "validated_progress", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--delivery-boundary", "in_flight_continuation",
        "--no-global-sync", "--suppress-external-sinks", "--settle-turn", "--settlement-receipt", cwd=project)
    assert rc == 0 and _classification_count(runtime, "quota_slot_spent") == 1, settled
    if hard:
        rc, released = _run_cli(registry, runtime, "task-lease", "release", "--goal-id", GOAL_ID,
            "--owner", AGENT_ID, "--todo-id", TODO_ID, "--expected-version", str(proof["expected_version"]),
            "--idempotency-key", proof["idempotency_key"], cwd=project)
        assert rc == 0, released
    return project, runtime, registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(("entry", "blocked"), [
    ("quota", None), ("turn", None), ("new", None), ("review", None), ("turn-continue", None), ("turn-review", None),
    ("continue", None), ("continue", "bound"), ("continue", "sibling"),
])
def test_periodic_replan_and_selected_work_share_one_effect(tmp_path, monkeypatch, provider, entry, blocked):
    project, runtime, registry = _periodic_replan_fixture(tmp_path, monkeypatch, provider)
    turn = "cadence-delivery"
    scope = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    rc, preview = _run_cli(registry, runtime, "quota", "should-run", *scope, cwd=project)
    assert rc == 0 and preview["effective_action"] == "autonomous_replan_required", preview
    assert not preview["normal_delivery_allowed"]
    packet = preview["replan_action_packet"]
    assert "periodic_review" not in packet["writeback_contract"]
    chosen = TODO_ID
    if entry == "new":
        rc, unbound = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *scope,
                               "--turn-instance-id", turn, cwd=project)
        assert rc == 0 and unbound["interaction_contract"]["cli_channel"]["selection_required"]
        assert not unbound["heartbeat_receipt"].get("settlement_identity")
        rc, added = _run_cli(registry, runtime, "todo", "add", "--goal-id", GOAL_ID, "--role", "agent",
            "--claimed-by", AGENT_ID, "--text", "Compute the sum of both inputs",
            "--task-class", "advancement_task", "--action-kind", "validate", "--target-key", "sum",
            "--replan-obligation-id", packet["obligation_id"], cwd=project)
        assert rc == 0 and added["todo_id"] != TODO_ID, added
        chosen = added["todo_id"]
    binding = (*scope, "--todo-id", chosen, "--turn-instance-id", turn)
    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
        "vision_patch": {"acceptance_summary": "Validate the sum of both inputs."},
        "todo_delta": ["retain:" + chosen],
        "path_delta": {"outcome": "continue", "prior_assumption": "The retained task can compute the sum.",
            "observed_reality": "The sum passed independent validation.", "retained": ["Use both inputs."],
            "evidence_refs": ["artifact:answer.txt"]}}
    if entry in {"continue", "turn-continue"}:
        vision["state"] = packet["writeback_contract"]["vision_authoring"]["minimal_example"]["state"]
    (project / "plan.json").write_text(json.dumps({"inputs": [17, 25]}))
    if entry in {"turn", "turn-continue", "turn-review"}:
        from loopx.capabilities.native_chat.managed_goal_continuation import _bound_continuation_decision

        managed = _bound_continuation_decision(
            SimpleNamespace(registry_path=registry, coordination_runtime_root=runtime),
            actor={"agent_id": AGENT_ID, "goal_id": GOAL_ID, "workspace_path": project},
            session={"agent_id": AGENT_ID}, todo_id=chosen, turn_instance_id=turn, allowed_reply_routes=[])
        # This Todo has no declared validator. Only the scripted CLI supplies its own.
        assert managed and not managed["normal_delivery_allowed"]
        assert managed["error_code"] == "quota_action_selection_deferred"
        assert managed["action_selection_qualification"]["reason"] == "autonomous_replan"
        assert not managed["should_run"]
        runner = _runner(tmp_path, {"result_kind": "validated_progress", "classification": "fixture_sum",
            "summary": "The retained task computed the sum.", "next_action": "Check remaining acceptance.",
            "path_delta_mode": "unchanged", "agent_vision_json": json.dumps(vision)}, follow=True, with_stride_decision=True,
            periodic_choice={"turn-review": True, "turn-continue": False}.get(entry))
        rc, result = _run_turn(project, runtime, registry, runner, turn=turn, follow_todo_id=chosen)
        assert rc == 0 and result["status"] == "committed", result
        assert result["validation"]["status"] == "passed" and result["result_kind"] == "validated_progress"
        rc, replay = _run_turn(project, runtime, registry, runner, resume=result["resume_turn_key"])
        assert rc == 0 and not any(replay["effects"].values()), replay
        assert (project / "host-count.txt").read_text() == "1"
    else:
        guard = ("quota", "should-run", "--codex-app", *binding)
        rc, selected = _run_cli(registry, runtime, *guard, cwd=project)
        assert rc == 0 and selected["effective_action"] == "normal_run", selected
        channel = selected["interaction_contract"]["agent_channel"]
        assert channel["delivery_allowed"] is True
        assert "selected_todo" in {source["source"] for source in channel["work_context"]["sources"]}
        assert selected["replan_action_packet"]["obligation_id"] == packet["obligation_id"]
        identity = selected["heartbeat_receipt"]["settlement_identity"]
        rc, retry = _run_cli(registry, runtime, *guard, cwd=project)
        assert rc == 0 and retry["normal_delivery_allowed"] is True, retry
        assert retry["heartbeat_receipt"]["settlement_identity"] == identity
        path = tmp_path / "replan.json"
        path.write_text(json.dumps(vision))
        refresh = ("refresh-state", *binding, "--classification", "fixture_sum",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--delivery-boundary", "semantic_closeout", "--agent-vision-json", str(path),
            "--no-global-sync", "--suppress-external-sinks", "--settle-turn", "--settlement-receipt")
        rc, refused = _run_cli(registry, runtime, *refresh, cwd=project)
        assert rc == 1 and "stride_decision" in str(refused), refused
        assert _classification_count(runtime, "quota_slot_spent") == 1
        if entry in {"continue", "review"}:
            contract = selected["replan_action_packet"]["writeback_contract"]["periodic_review"]
            assert contract["options"] == [True, False]
            vision["periodic_review"] = {k: v for k, v in contract.items() if k != "options"}
            vision["periodic_review"]["review"] = entry == "review"
        if entry == "continue":
            stale = {**vision["periodic_review"], "reference_context_id": "replan-context-" + "0" * 24}
            path.write_text(json.dumps({**vision, "periodic_review": stale}))
            rc, refused = _run_cli(registry, runtime, *refresh, cwd=project)
            assert rc == 1 and "periodic_review" in str(refused), refused
            assert refused["replan_transition"]["host_action"] == "read_current_replan_context"
            assert refused["replan_transition"]["reason_code"] == "stride_review_basis_mismatch"
            assert _classification_count(runtime, "quota_slot_spent") == 1
        if entry != "continue":
            vision["stride_decision"] = selected["replan_action_packet"]["stride_control"]["minimal_example"]
        path.write_text(json.dumps(vision))
        inputs = json.loads((project / "plan.json").read_text())["inputs"]
        (project / "answer.txt").write_text(str(sum(inputs)))
        assert (project / "answer.txt").read_text() == "42"
        if blocked:
            def block(todo_id):
                rc, changed = _run_cli(registry, runtime, "todo", "update", *scope, "--todo-id", todo_id,
                    "--status", "blocked", "--reason", "Waiting for independent input", cwd=project)
                assert rc == 0, changed

            def assert_refused():
                rc, refused = _run_cli(registry, runtime, *refresh, cwd=project)
                assert rc == 1 and "periodic_review" in str(refused), refused
                assert _classification_count(runtime, "fixture_sum") == 0
                assert _classification_count(runtime, "quota_slot_spent") == 1

            if blocked == "bound":
                block(chosen)
                assert_refused()
            rc, sibling = _run_cli(registry, runtime, "todo", "add", "--goal-id", GOAL_ID, "--role", "agent",
                "--claimed-by", AGENT_ID, "--text", "Check a separate result", "--task-class", "advancement_task",
                "--action-kind", "validate", "--target-key", "separate-result", cwd=project)
            assert rc == 0 and sibling["todo_id"] != chosen, str(sibling)
            if blocked == "bound":
                assert_refused()
                return
            block(sibling["todo_id"])
        rc, settled = _run_cli(registry, runtime, *refresh, cwd=project)
        assert rc == 0, settled
        rc, replay = _run_cli(registry, runtime, *guard, cwd=project)
        assert rc == 0 and not replay["normal_delivery_allowed"], replay
    assert (project / "answer.txt").read_text() == "42"
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    rows = [json.loads(line) for line in index.read_text().splitlines()]
    work, = [row for row in rows if row["classification"] == "fixture_sum"]
    assert work["todo_id"] == chosen and work["turn_instance_id"] == turn
    assert work["autonomous_replan_ack"]["semantic_delta"]["obligation_id"] == packet["obligation_id"]
    delta = work["autonomous_replan_ack"]["semantic_delta"]
    if entry in {"continue", "review"}:
        assert delta["periodic_review"] == vision["periodic_review"]
    elif entry in {"turn-continue", "turn-review"}:
        assert delta["periodic_review"]["review"] is (entry == "turn-review")
    else:
        assert "periodic_review" not in delta
    if entry in {"continue", "turn-continue"}:
        assert work["agent_vision"].get("stride_decision") is None
        assert work["agent_vision"]["state"] == "vision_patch_proposed"
    else:
        assert work["agent_vision"]["stride_decision"]["reference_obligation_id"] == packet["obligation_id"]
    assert _classification_count(runtime, "quota_slot_spent") == 2

    # Hold work and route fixed. Only the explicit decision to reassess varies.
    # A legacy stride leaves intent unknown. Observe the next unhinted guard too.
    if entry in {"turn", "turn-continue", "turn-review", "continue", "review"} and blocked is None:
        assert work["agent_vision"]["path_delta"]["outcome"] == "continue"
        rc, following = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", *scope,
                                 "--turn-instance-id", "after-cadence", cwd=project)
        assert rc == 0 and following["effective_action"] == "normal_run", following
        assert following["selected_todo"]["todo_id"] == chosen
        assert not following.get("replan_action_packet")
        assert _classification_count(runtime, "quota_slot_spent") == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_periodic_review_of_same_todo_cannot_borrow_sibling_delivery(tmp_path, monkeypatch, provider):
    project, runtime, registry = _periodic_replan_fixture(tmp_path, monkeypatch, provider)

    def cli(*args):
        return _run_cli(registry, runtime, *args, cwd=project)

    rc, added = cli("todo", "add", "--goal-id", GOAL_ID, "--role", "agent", "--claimed-by", AGENT_ID,
        "--text", "Check the separate product", "--task-class", "advancement_task",
        "--action-kind", "validate", "--target-key", "product")
    assert rc == 0, added
    sibling = added["todo_id"]
    path = tmp_path / "review.json"
    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
        "vision_patch": {"acceptance_summary": "Check the sum and product."},
        "todo_delta": ["retain:" + TODO_ID, "retain:" + sibling],
        "path_delta": {"outcome": "continue", "prior_assumption": "Check both operations.",
            "observed_reality": "The sum still needs verification.", "retained": ["Check the sum."],
            "evidence_refs": ["artifact:inputs"]}}

    for i, todo in enumerate((TODO_ID, TODO_ID, sibling, TODO_ID)):
        binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", todo,
                   "--turn-instance-id", f"operation-{i}")
        rc, selected = cli("quota", "should-run", "--codex-app", *binding)
        assert rc == 0 and selected["normal_delivery_allowed"], selected
        settle = ("refresh-state", *binding, "--classification", "fixture_operation",
            "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
            "--no-global-sync", "--suppress-external-sinks", "--settle-turn", "--settlement-receipt")
        if i in (1, 2):
            assert not selected.get("replan_action_packet")
            rc, result = cli(*settle, "--delivery-boundary", "in_flight_continuation")
        else:
            packet = selected["replan_action_packet"]
            vision["stride_decision"] = stride = packet["stride_control"]["minimal_example"]
            commit = (*settle, "--delivery-boundary", "semantic_closeout", "--agent-vision-json", str(path))
            if i == 3:
                follow = selected["autonomous_replan_obligation"]["replan_context"]["decision_followthrough"]
                refs = {row["todo_id"]: row["evidence_ref"] for row in follow["ordinary_work"]["evidence"]}
                assert set(refs) == {TODO_ID, sibling}
                review = stride["previous_review"]
                review["evidence_refs"] = [refs[sibling]]
                path.write_text(json.dumps(vision))
                rc, refused = cli(*commit)
                assert rc == 1 and "retaining" in str(refused), refused
                assert _classification_count(runtime, "quota_slot_spent") == 4
                assert _classification_count(runtime, "fixture_operation") == 3
                review["evidence_refs"] = [refs[TODO_ID]]
                # Older callers supply a full stride without an explicit periodic choice.
                # Even a valid citation cannot quietly drop part of the acceptance scope.
                changed = {**vision, "vision_patch": {"acceptance_summary": "Check only the sum."}}
                path.write_text(json.dumps(changed))
                rc, refused = cli(*commit)
                assert rc == 1 and "changes durable fields acceptance_summary" in str(refused), refused
                assert _classification_count(runtime, "quota_slot_spent") == 4
                assert _classification_count(runtime, "fixture_operation") == 3
            path.write_text(json.dumps(vision))
            rc, result = cli(*commit)
        assert rc == 0, result
        assert _classification_count(runtime, "quota_slot_spent") == i + 2
        if i == 0:
            rc, configured = cli("configure-goal", "--goal-id", GOAL_ID,
                "--execution-replan-after-turns", "2", "--execute")
            assert rc == 0, configured


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("entry", ["release", "continue", "review"])
def test_periodic_replan_work_requires_live_claim_on_original_binding(tmp_path, monkeypatch, provider, entry):
    project, runtime, registry = _periodic_replan_fixture(tmp_path, monkeypatch, provider, hard=True)
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID)
    guard = ("quota", "should-run", "--codex-app", *binding, "--turn-instance-id", "claim-replan")
    rc, pending = _run_cli(registry, runtime, *guard, cwd=project)
    assert rc == 0 and not pending["normal_delivery_allowed"], pending
    assert pending["execution_preparation"]["state"] == "claim_required"
    rc, claim = _run_cli(registry, runtime, "todo", "claim", *binding, "--claimed-by", AGENT_ID, cwd=project)
    assert rc == 0, claim
    capture = tmp_path / "snapshot"
    rc, ready = _run_cli(registry, runtime, *guard, "--decision-output-dir", str(capture), cwd=project)
    assert rc == 0 and ready["normal_delivery_allowed"], ready
    assert ready["execution_preparation"]["state"] == "ready"
    assert ready["heartbeat_receipt"]["settlement_identity"] == pending["heartbeat_receipt"]["settlement_identity"]
    assert ready["replan_action_packet"]["obligation_id"] == pending["replan_action_packet"]["obligation_id"]
    assert _classification_count(runtime, "quota_slot_spent") == 1
    proof = ready["execution_preparation"]["lease_proof"]
    if entry != "release":
        decision = capture / "decision.json"
        source = json.loads(decision.read_text())
        assert source["heartbeat_receipt"]["closeout_required"] is True
        rc, writer = _run_cli(registry, runtime, "quota", "replan-view", "--decision-file", str(decision),
            "--source-hash", source["contract_binding"]["content_hash"], "--replan-stage", "writeback", cwd=project)
        assert rc == 0, writer
        offer = writer["writeback_contract"]["periodic_review"]
        vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
            "vision_patch": {"acceptance_summary": "Check the sum."}, "todo_delta": ["retain:" + TODO_ID],
            "path_delta": {"outcome": "continue", "prior_assumption": "Both inputs are available.",
                "observed_reality": "Verified the sum.", "retained": ["Check the sum."],
                "evidence_refs": ["artifact:answer.txt"]},
            "periodic_review": {**{k: v for k, v in offer.items() if k != "options"}, "review": entry == "review"}}
        if entry == "review":
            vision["stride_decision"] = writer["stride_control"]["minimal_example"]
        (project / "answer.txt").write_text(str(17 + 25))
        path = tmp_path / "vision.json"
        path.write_text(json.dumps(vision))
        values = {"<validated_progress>": "fixture_sum", "<scale>": "implementation", "<outcome>": "outcome_progress"}
        refresh = [values.get(x, x) for x in shlex.split(writer["settlement_command"])]
        refresh += ["--agent-vision-json", str(path),
            "--delivery-boundary", "semantic_closeout", "--settlement-receipt", "--no-global-sync",
            "--suppress-external-sinks"]
        assert "--task-lease-idempotency-key=" + proof["idempotency_key"] in refresh
        version = refresh.index("--task-lease-expected-version") + 1
        assert refresh[version] == str(proof["expected_version"])
        stale = refresh.copy()
        stale[version] = str(proof["expected_version"] + 1)
        rc, refused = _run_generated_cli(shlex.join(stale), registry_path=registry, cwd=project)
        assert rc == 1 and not refused["ok"], refused
        assert _classification_count(runtime, "quota_slot_spent") == 1
        for _ in range(2):
            rc, result = _run_generated_cli(shlex.join(refresh), registry_path=registry, cwd=project)
            assert rc == 0 and result["settlement_progress"]["state"] == "settled", result
            assert _classification_count(runtime, "quota_slot_spent") == 2
        return
    rc, released = _run_cli(registry, runtime, "task-lease", "release", "--goal-id", GOAL_ID,
        "--owner", AGENT_ID, "--todo-id", TODO_ID, "--expected-version", str(proof["expected_version"]),
        "--idempotency-key", proof["idempotency_key"], cwd=project)
    assert rc == 0, released
    rc, lost = _run_cli(registry, runtime, *guard, cwd=project)
    assert rc == 1 and lost["decision"] == "skip" and not lost.get("normal_delivery_allowed"), lost
    assert lost["error_code"] == "heartbeat_receipt_identity_conflict"
    assert _classification_count(runtime, "quota_slot_spent") == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_repeated_periodic_continuation_needs_subsequent_work(tmp_path, monkeypatch, provider):
    """Alternate periodic and ordinary delivery. Renaming an artifact must not buy another skip."""
    project, runtime, registry = _periodic_replan_fixture(tmp_path, monkeypatch, provider)
    scope = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID)
    path = tmp_path / "vision.json"
    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
        "vision_patch": {"acceptance_summary": "Check the sum."}, "todo_delta": ["retain:" + TODO_ID],
        "path_delta": {"outcome": "continue", "prior_assumption": "Both inputs are available.",
            "observed_reality": "Read both inputs.", "retained": ["Check the sum."],
            "evidence_refs": ["artifact:inputs"]}}
    (project / "plan.json").write_text(json.dumps({"inputs": [17, 25]}))
    # Each native guard owns its own settlement. Let the managed runner bind the last Turn.
    for i in range(5):
        turn = f"cadence-{i}"
        if i == 4:
            runner = _runner(tmp_path, {"result_kind": "validated_progress", "classification": "fixture_repeat",
                "summary": "Sum checked.", "next_action": "Check remaining inputs.", "path_delta_mode": "unchanged",
                "agent_vision_json": json.dumps(vision)}, follow=True, with_stride_decision=True, periodic_choice=False,
                cite_work=True)
            rc, result = _run_turn(project, runtime, registry, runner, turn=turn, follow_todo_id=TODO_ID)
            assert rc == 0 and result["status"] == "committed", result
            rc, replay = _run_turn(project, runtime, registry, runner, resume=result["resume_turn_key"])
            assert rc == 0 and not any(replay["effects"].values()), replay
            assert (project / "host-count.txt").read_text() == "1"
            assert _classification_count(runtime, "quota_slot_spent") == i + 2
            continue
        binding = (*scope, "--turn-instance-id", turn)
        guard = ("quota", "should-run", "--codex-app", *binding)
        rc, selected = _run_cli(registry, runtime, *guard, cwd=project)
        assert rc == 0 and selected["normal_delivery_allowed"], selected
        refresh = ("refresh-state", *binding, "--delivery-batch-scale", "implementation",
            "--delivery-outcome", "outcome_progress", "--no-global-sync", "--suppress-external-sinks",
            "--settle-turn", "--settlement-receipt")
        if i % 2:
            assert not selected.get("replan_action_packet")
            inputs = json.loads((project / "plan.json").read_text())["inputs"]
            assert sum(inputs) == 42
            progress = ("--progress-result-class", "advanced", "--progress-work-item-id", TODO_ID,
                        "--progress-surface-id", "sum", "--progress-evidence-id", "artifact:inputs") if i == 1 else ()
            rc, result = _run_cli(registry, runtime, *refresh, *progress, "--classification", "validated_progress",
                "--delivery-boundary", "in_flight_continuation", cwd=project)
            assert rc == 0, result
            continue

        offer = selected["replan_action_packet"]["writeback_contract"]["periodic_review"]
        vision["periodic_review"] = {**{k: v for k, v in offer.items() if k != "options"}, "review": False}
        commit = (*refresh, "--classification", "fixture_repeat", "--delivery-boundary", "semantic_closeout",
                  "--agent-vision-json", str(path))
        if i == 2:
            # Descriptive plan entries may coexist with a retained binding.
            # They cannot turn the same task into new work.
            vision["todo_delta"].append("Check subsequent inputs.")
            follow = selected["autonomous_replan_obligation"]["replan_context"]["decision_followthrough"]
            work, = follow["observations"]
            for ref in (f"artifact:renamed-{i}", *follow["previous_decision"]["path_delta"]["evidence_refs"]):
                vision["path_delta"]["evidence_refs"] = [ref]
                path.write_text(json.dumps(vision))
                rc, refused = _run_cli(registry, runtime, *commit, cwd=project)
                assert rc == 1 and "periodic_review" in str(refused), refused
                assert _classification_count(runtime, "quota_slot_spent") == i + 1
            vision["path_delta"]["evidence_refs"] = [work["evidence_ref"]]
            # A combined work Turn does not pass the standalone replan flag.
            # Even with genuine progress, continuation cannot rewrite acceptance.
            changed = {**vision, "vision_patch": {"acceptance_summary": "Check only the first input."}}
            path.write_text(json.dumps(changed))
            rc, refused = _run_cli(registry, runtime, *commit, cwd=project)
            assert rc == 1 and "changes durable fields acceptance_summary" in str(refused), refused
            assert _classification_count(runtime, "quota_slot_spent") == i + 1
            # A prior artifact label reused in the observation is not its canonical work receipt.
            stride = selected["replan_action_packet"]["stride_control"]["minimal_example"]
            review = stride["previous_review"]
            assert review["evidence_refs"] == [work["evidence_ref"]]
            review["evidence_refs"] = ["artifact:inputs"]
            path.write_text(json.dumps({**vision, "stride_decision": stride,
                "periodic_review": {**vision["periodic_review"], "review": True}}))
            rc, refused = _run_cli(registry, runtime, *commit, cwd=project)
            assert rc == 1 and "bound Todo" in str(refused), refused
            assert _classification_count(runtime, "quota_slot_spent") == i + 1
        path.write_text(json.dumps(vision))
        rc, result = _run_cli(registry, runtime, *commit, cwd=project)
        assert rc == 0, result
        assert _classification_count(runtime, "quota_slot_spent") == i + 2
