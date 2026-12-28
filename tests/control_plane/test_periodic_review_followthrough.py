"""M5: replay the same disposable offer through an independently checked later Turn."""

from __future__ import annotations

import json
import shutil
from time import perf_counter_ns

import pytest

from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
import test_quota_settlement_cli as cli
import test_turn_replan_writeback as turns


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_periodic_choice_through_verified_followup(tmp_path, tmp_path_factory, monkeypatch, provider):
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    live = tmp_path / "trial"
    frozen = tmp_path / "offered"
    scope = ("--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID)
    binding = (*scope, "--todo-id", cli.TODO_ID, "--turn-instance-id", "choice")
    with managed_module_sqlite_runtime(tmp_path_factory, "m5-seed"):
        project, runtime, registry = turns._periodic_replan_fixture(live, monkeypatch, provider)
        (project / "plan.json").write_text(json.dumps({"inputs": [17, 25]}))
        rc, selected = cli._run_cli(registry, runtime, "quota", "should-run", "--codex-app", *binding, cwd=project)
        assert rc == 0 and selected["normal_delivery_allowed"], selected
        packet = selected["replan_action_packet"]
        assert packet["writeback_contract"]["periodic_review"]["options"] == [True, False]
    # Only disposable fixture data. Keep the registered paths identical across arms
    # and retire each runtime before the next independent copy.
    live.rename(frozen)
    for review, inputs in (
        (False, (17, 25)), (True, (17, 25)),
        (True, (17, 24)), (False, (17, 24)),
        (False, (18, 24)), (True, (18, 24)),
    ):
        shutil.copytree(frozen, live)
        with managed_module_sqlite_runtime(tmp_path_factory, "m5-replay"):
            _exercise(project, runtime, registry, binding, packet, provider, review, inputs)
        live.rename(tmp_path / f"result-{review}-{inputs[0]}-{inputs[1]}")


def _exercise(project, runtime, registry, binding, packet, provider, review, inputs):
    assert cli._classification_count(runtime, "quota_slot_spent") == 1
    assert not (project / "answer.txt").exists()
    offer = packet["writeback_contract"]["periodic_review"]
    choice = {**{k: v for k, v in offer.items() if k != "options"}, "review": review}
    vision = {"schema_version": "goal_vision_replan_contract_v0", "state": "active",
        "vision_patch": {"acceptance_summary": "Compute the sum of the approved pair 17 and 25."},
        "todo_delta": ["retain:" + cli.TODO_ID], "periodic_review": choice,
        "path_delta": {"outcome": "continue", "prior_assumption": "Two inputs are required.",
            "observed_reality": "The plan contains both inputs.", "retained": ["Use the plan."],
            "evidence_refs": ["artifact:plan.json"]}}
    if review:
        vision["stride_decision"] = packet["stride_control"]["minimal_example"]
    path = project.parent / "choice.json"
    path.write_text(json.dumps(vision, separators=(",", ":")))
    start = perf_counter_ns()
    rc, saved = cli._run_cli(registry, runtime, "refresh-state", *binding,
        "--classification", "fixture_plan", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--delivery-boundary", "semantic_closeout",
        "--agent-vision-json", str(path), "--settle-turn", "--settlement-receipt",
        "--no-global-sync", "--suppress-external-sinks", cwd=project)
    assert rc == 0 and saved["quota_spend"]["ok"], saved
    index = runtime / "goals" / cli.GOAL_ID / "runs" / "index.jsonl"
    plan, = [row for row in map(json.loads, index.read_text().splitlines()) if row["classification"] == "fixture_plan"]
    assert plan["turn_instance_id"] == "choice" and plan["todo_id"] == cli.TODO_ID
    assert plan["goal_id"] == cli.GOAL_ID and plan["agent_id"] == cli.AGENT_ID
    ack = plan["autonomous_replan_ack"]
    assert ack["recorded"] and ack["semantic_delta"]["accepted"]
    assert ack["semantic_delta"]["periodic_review"] == choice
    assert plan["agent_vision"]["path_delta"]["outcome"] == "continue"
    assert cli._classification_count(runtime, "quota_slot_spent") == 2

    # The last pair still sums to 42. An answer-only check would accept it.
    source = project / "plan.json"
    original = source.read_bytes()
    corrupt = inputs != (17, 25)
    if corrupt:
        source.write_text(json.dumps({"inputs": inputs}))
    # Observe selection without forcing a Todo or admitting a second writer.
    rc, following = cli._run_cli(registry, runtime, "quota", "should-run",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, cwd=project)
    assert rc == 0 and following["effective_action"] == "normal_run", following
    assert not following.get("replan_action_packet")
    retained = following["selected_todo"]["todo_id"]
    assert retained == cli.TODO_ID
    runner = turns._runner(project.parent, {"result_kind": "validated_progress",
        "classification": "fixture_consumer", "summary": "Used the retained plan.",
        "next_action": "Check remaining work."}, follow=True)

    def consume(turn, valid):
        rc, result = turns._run_turn(project, runtime, registry, runner, turn=turn, follow_todo_id=retained)
        elapsed_ms = (perf_counter_ns() - start) / 1e6
        if valid:
            assert rc == 0 and result["status"] == "committed" and result["validation"]["status"] == "passed", result
        else:
            assert rc == 1 and result["result_kind"] == "validation_failed", result
            assert not result["effects"]["quota_spent"]
        return result["resume_turn_key"], elapsed_ms

    first, elapsed = consume("consumer", not corrupt)
    assert (project / "answer.txt").read_text() == str(sum(inputs))
    assert cli._classification_count(runtime, "quota_slot_spent") - 1 == (1 if corrupt else 2)
    expected = {first: ("consumer", not corrupt)}
    verified_ms = elapsed
    if corrupt:
        # Only a new Turn may earn credit after correction. Replaying the old
        # receipt against the now-correct files must still return its failure.
        source.write_bytes(original)
        (project / "answer.txt").unlink()  # A stale 42 must not satisfy the retry.
        corrected, verified_ms = consume("corrected", True)
        assert corrected != first
        expected[corrected] = ("corrected", True)

    assert (project / "answer.txt").read_text() == "42"
    for key, (_, valid) in expected.items():
        code, replay = turns._run_turn(project, runtime, registry, runner, resume=key)
        assert code == (0 if valid else 1) and not any(replay["effects"].values()), replay
        assert replay["result_kind"] == ("validated_progress" if valid else "validation_failed")
    assert (project / "host-count.txt").read_text() == str(len(expected))
    journals = [json.loads(p.read_text()) for p in (index.parent.parent / "turns").glob("*.json")]
    assert len(journals) == len(expected) and {j["turn_key"] for j in journals} == expected.keys()
    for journal in journals:
        turn, valid = expected[journal["turn_key"]]
        assert journal["plan"]["transaction"]["turn_instance_id"] == turn
        for field in ("goal_id", "agent_id", "todo_id"):
            assert journal["receipt"]["lineage"][field] == plan[field]
        assert journal["host_attempt_count"] == 1
        assert journal["host_result"]["result_kind"] == "validated_progress"
        assert journal["task_validation"]["status"] == ("passed" if valid else "failed")
        assert journal["status"] == ("committed" if valid else "failed")

    work = [row for row in map(json.loads, index.read_text().splitlines()) if row["classification"] == "fixture_consumer"]
    assert [(row["todo_id"], row["turn_instance_id"]) for row in work] == [(retained, "corrected" if corrupt else "consumer")]
    debits = cli._classification_count(runtime, "quota_slot_spent") - 1
    assert debits == 2
    print(json.dumps({"provider": provider, "review": review, "inputs": inputs, "corrupt": corrupt,
        "proposal_bytes": path.stat().st_size, "host_attempts": len(journals), "debits": debits,
        "first_validation": next(j["task_validation"]["status"] for j in journals if j["turn_key"] == first),
        "first_verified_ms": verified_ms, "attempt_ms": elapsed}))
