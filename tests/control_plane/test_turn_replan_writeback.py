"""Host outcomes are journal evidence, not implicit edits to task context."""
from __future__ import annotations

import json
import sys

import pytest

from canonical_authority_fixture import (
    isolate_sqlite_runtime,
)
from test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    SELECTED_REPLAN_TODO_ID,
    _bind_selected_replan_guard,
    _classification_count,
    _configure_selected_todo_replan_fixture,
    _initialize_git_checkout,
    _initialize_fixture_authority,
    _run_cli,
    _write_fixture,
)


def _todo(registry, runtime):
    rc, payload = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
                           "--todo-id", SELECTED_REPLAN_TODO_ID)
    assert rc == 0, payload
    return payload["todo"]


def _fixture(tmp_path, monkeypatch, provider):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    _configure_selected_todo_replan_fixture(project, registry)
    _initialize_git_checkout(project)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    _initialize_fixture_authority(project, runtime, provider=provider)
    rc, updated = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", SELECTED_REPLAN_TODO_ID, "--agent-id", AGENT_ID,
        "--note", "Retain the original review context.",
        "--evidence", "fixture:original-task-evidence")
    assert rc == 0, updated
    turn = "replan-writeback-fixture"
    rc, initial = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", turn)
    assert rc == 0 and initial["decision"] == "autonomous_replan_required", initial
    _bind_selected_replan_guard(registry, runtime, project, turn)
    return project, runtime, registry, state, turn


def _runner(root, candidate, *, follow=False, reviewed=False):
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
            "    plan = json.loads((root / 'plan.json').read_text())\n"
            "    (root / 'answer.txt').write_text(str(sum(plan['inputs'])))\n"
            if follow else
            "    (root / 'plan.json').write_text(json.dumps({'inputs': [17, 25]}))\n"
        )
        + (
            # Consume the structured authority actually delivered to this Host,
            # including a required captured read; do not manufacture its refs.
            "    request, _ = json.JSONDecoder().raw_decode(prompt.split('Turn request:\\n', 1)[1])\n"
            "    route = request['detail_ref']['replan_action_packet']['writeback']\n"
            "    packet = json.loads(subprocess.check_output(shlex.split(route), text=True))\n"
            "    control = packet['stride_control']\n"
            "    vision = json.loads(candidate['agent_vision_json'])\n"
            "    decision = {**control['minimal_example'], 'basis': 'uncertain_evidence', 'action': 'verify',\n"
            "        'axes': {\n"
            "            'work_slice': {'plan': 'Validate the complete plan.', 'reason': 'The plan is new evidence.'},\n"
            "            'route_distance': {'plan': 'Retain the current task and route.', 'reason': 'The original task remains applicable.'},\n"
            "            'validation_scope': {'plan': 'Check the plan, then consume it.', 'reason': 'An artifact alone does not prove use.'}},\n"
            "        'next_probe': {'scope': 'One plan and its consumer.', 'prediction': 'The retained task can use the plan.',\n"
            "            'minimum_evidence': 'Independent validation and the consumer result.',\n"
            "            'adoption_criterion': 'The original expected result is correct.', 'cost_bound': 'Two bounded fixture operations.'}}\n"
            "    vision['stride_decision'] = decision\n"
            "    candidate['agent_vision_json'] = json.dumps(vision)\n"
            if reviewed else ""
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
@pytest.mark.parametrize("reviewed", [False, True])
def test_replan_retains_context_and_requires_shared_authoring(tmp_path, monkeypatch, provider, reviewed):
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
    runner = _runner(tmp_path, candidate, reviewed=reviewed)
    rc, accepted = _run_turn(project, runtime, registry, runner, turn=turn)
    if not reviewed:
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
