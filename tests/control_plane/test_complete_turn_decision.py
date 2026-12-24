"""Candidate complete source through actual producers; no model is invoked."""
import copy
from hashlib import sha256
import json
import subprocess
import sys

import pytest

from tests.control_plane.host_process_fixture import assert_host_task_context

from loopx.control_plane.quota.turn_envelope import (
    _turn_envelope_result, compose_turn_decision,
)
from loopx.control_plane.turn_driver.codex_cli import _prompt
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from tests.control_plane.test_quota_settlement_cli import (
    _run_cli, _spend_run_count, GOAL_ID, AGENT_ID,
)
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, "complete-turn-decision"):
        yield


def _valid_interaction():
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    return _quota_payload()["interaction_contract"]


def _canonical_digest(value):
    # Negative fixtures need the existing JS hash codec, independently of the
    # production validator. Source-preserving IO now legitimately retains 1.0;
    # hashing Python's spelling would reject the fixture before its semantic
    # fault is reached. Native JSON.stringify supplies the number codec only.
    canonical = subprocess.check_output(["node", "-e",
        "let s=''; process.stdin.setEncoding('utf8'); process.stdin.on('data',x=>s+=x); "
        "process.stdin.on('end',()=>process.stdout.write(JSON.stringify(JSON.parse(s))));"],
        input=json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())
    return "sha256:" + sha256(canonical).hexdigest()


def _resign_contract(contract):
    source = {key: value for key, value in contract.items()
              if key not in {"schema_version", "contract_binding"}}
    contract["contract_binding"].pop("content_hash")
    contract["contract_binding"]["source_decision_hash"] = _complete_digest(source)
    contract["contract_binding"]["content_hash"] = _complete_digest(contract)
    return contract, source


def _complete_digest(value, *, include_fractional_tokens=False):
    # Independent negative-fixture oracle: canonical JS values plus the
    # caller's sparse original numeric tokens, sorted by their encoded paths.
    tokens = []

    def visit(item, path):
        if (isinstance(item, float) and (include_fractional_tokens or item.is_integer())
                or type(item) is int and abs(item) > 2**53 - 1):
            tokens.append([path, json.dumps(item, allow_nan=False)])
        elif isinstance(item, dict):
            for key, child in item.items():
                visit(child, [*path, key])
        elif isinstance(item, list):
            for index, child in enumerate(item):
                visit(child, [*path, index])

    visit(value, [])
    tokens.sort(key=lambda entry: json.dumps(entry[0], ensure_ascii=False, separators=(",", ":")))
    return _canonical_digest([value, tokens])


def _source_digest(value):
    binding = value.get("contract_binding", {})
    if value.get("schema_version") == "loopx_turn_envelope_v1" and isinstance(binding.get("content_hash"), str):
        return binding["content_hash"]
    return _canonical_digest(value)


@pytest.mark.parametrize("original,changed", [(1, 1.0), (1.0, 1),
    (2**60, 2**60 + 1), (-0.0, 0), (0, -0.0)])
def test_complete_numeric_integrity_rejects_changes_across_consumers(original, changed):
    from loopx.control_plane.quota.turn_envelope import (
        assert_complete_turn_decision, build_turn_envelope, bind_turn_decision_capture,
    )
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    source["future_evidence"] = {"measurement": original}
    contract = compose_turn_decision(source)
    before = copy.deepcopy(contract)
    assert_complete_turn_decision(contract)
    envelope = build_turn_envelope(contract)
    assert compose_turn_decision(contract) == contract
    tampered = copy.deepcopy(contract)
    tampered["future_evidence"]["measurement"] = changed
    for read in (
        lambda: assert_complete_turn_decision(tampered),
        lambda: compose_turn_decision(tampered),
        lambda: build_turn_envelope(tampered),
        lambda: _turn_envelope_result("host_context", payload=tampered, envelope=envelope),
        lambda: _turn_envelope_result("driver_lineage", payload=tampered, envelope=envelope),
        lambda: _turn_envelope_result("replan_view", payload=tampered,
            source_hash=_source_digest(tampered), stage="review"),
        lambda: bind_turn_decision_capture(tampered, envelope, captured_decision_path="/capture/original.json",
            turn_instance_id="original-turn", turn_key="sha256:" + "a" * 64),
    ):
        with pytest.raises(RuntimeError, match="integrity mismatch"):
            read()
    assert contract == before


@pytest.mark.parametrize("codec", [None, "future_source_codec"])
def test_complete_readers_refuse_an_unsupported_numeric_codec_without_fallback(codec):
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    contract = compose_turn_decision(_quota_payload())
    contract["contract_binding"]["hash_codec"] = codec
    contract, _ = _resign_contract(contract)
    with pytest.raises(RuntimeError, match="unsupported complete Turn decision hash codec"):
        _turn_envelope_result("complete_consumer", payload=contract)


def test_complete_reader_requires_original_numeric_transport_before_validation():
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    source["future_measurement"] = {"value": 1.0}
    contract = compose_turn_decision(source)
    assert _turn_envelope_result("complete_consumer", payload=contract) == {"ok": True}
    # A transport that parsed away the original token cannot certify this
    # contract. Reject it; do not reinterpret the source or admit more work.
    with pytest.raises(RuntimeError, match="integrity mismatch"):
        effect_runtime_result("quota.turn_envelope.evaluate",
            {"operation": "complete_consumer", "payload": contract})


def test_retired_complete_echo_cannot_recreate_a_second_source_view():
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    contract = compose_turn_decision(_quota_payload())
    with pytest.raises(RuntimeError, match="turn envelope operation is unsupported"):
        _turn_envelope_result("validate_complete", payload=contract, envelope=build_turn_envelope(contract))


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_real_replan_reader_rejects_numeric_mutation_and_restores_original_source(tmp_path, monkeypatch, provider):
    from tests.control_plane.test_replan_successor_guard_reentry import _fixture, GOAL, AGENT, TURN

    call, runtime, _ = _fixture(tmp_path, monkeypatch, provider, future_monitor=False)
    guard = call("quota", "should-run", "--codex-app", "--goal-id", GOAL,
        "--agent-id", AGENT, "--turn-instance-id", TURN)
    source = {key: value for key, value in guard.items() if key not in {"schema_version", "contract_binding"}}
    source["future_measurement"] = {"value": 1.0}
    contract = compose_turn_decision(source)
    capture = tmp_path / "numeric-source.json"
    original = json.dumps(contract, ensure_ascii=False, allow_nan=False)
    capture.write_text(original)
    args = ("quota", "replan-view", "--decision-file", str(capture),
        "--source-hash", contract["contract_binding"]["content_hash"], "--replan-stage", "review")
    before = call(*args)
    contract["future_measurement"]["value"] = 1
    capture.write_text(json.dumps(contract, ensure_ascii=False, allow_nan=False))
    refused = call(*args, expected_code=1)
    assert "integrity mismatch" in json.dumps(refused)
    capture.write_text(original)
    assert call(*args) == before
    assert _spend_run_count(runtime) == 0


def _future_producer_contract(contract):
    contract = copy.deepcopy(contract)
    contract["effective_action"] = "future_execution"
    return _resign_contract(contract)


@pytest.mark.parametrize("mutation, error", [
    ("version", "schema_version"),
    ("boolean", "must_attempt"),
    ("notification", "notify"),
    ("contradiction", "quiet"),
    ("read_command", "required read command"),
    ("read_order", "required read ordering"),
])
def test_complete_readers_reject_invalid_interaction_with_valid_integrity(mutation, error):
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    interaction = source["interaction_contract"]
    if mutation == "version":
        interaction["schema_version"] = "future_interaction_version"
    elif mutation == "boolean":
        interaction["agent_channel"]["must_attempt"] = "true"
    elif mutation == "notification":
        interaction["user_channel"]["notify"] = "FUTURE_NOTIFY"
    elif mutation == "contradiction":
        interaction["agent_channel"]["quiet_noop_allowed"] = True
    else:
        read = {"command": "cat -- 'required material.md'", "ordering": "before_work"}
        if mutation == "read_command":
            read.pop("command")
        else:
            read["ordering"] = "after_spend"
        interaction["agent_channel"]["required_reads"] = [read]
    # Obtain a valid current contract, then emulate a producer with different
    # required semantics and correct integrity hashes. Every reader must refuse.
    contract = compose_turn_decision(_quota_payload())
    contract["interaction_contract"] = interaction
    contract, _ = _resign_contract(contract)
    before = copy.deepcopy(source)
    for read in (
        lambda: compose_turn_decision(source),
        lambda: compose_turn_decision(contract),
        lambda: build_turn_envelope(contract),
        lambda: _turn_envelope_result("replan_view", payload=contract,
            source_hash=_source_digest(contract), stage="review"),
    ):
        with pytest.raises(RuntimeError, match=error):
            read()
    assert source == before


def test_current_required_reads_preserve_pending_commands_and_historical_decoding():
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    command = "cat -- 'original material / 原文.md'"
    agent = source["interaction_contract"]["agent_channel"]
    # No fabricated read receipt: a valid unread obligation remains pending,
    # including a historical read that omitted its ordering coordinate.
    agent["required_reads"] = [{"command": command, "reason": "Read before dependent work."}]
    before = copy.deepcopy(source)
    contract = compose_turn_decision(source)
    assert contract["interaction_contract"]["agent_channel"]["required_reads"] == agent["required_reads"]
    assert source == before
    # Explicit old-version decoding is retained. It cannot make the same
    # unsupported instruction a valid new complete source by fallback.
    agent["required_reads"][0]["ordering"] = "after_spend"
    historical = build_turn_envelope(source)
    assert historical["required_reads"][0]["ordering"] == "after_spend"
    with pytest.raises(RuntimeError, match="required read ordering"):
        compose_turn_decision(source)


def test_complete_source_rejects_tampering_and_binding_substitution():
    source = {"ok": True, "goal_id": "fixture", "agent_identity": {"agent_id": "worker"},
              "effective_action": "normal_run",
              "interaction_contract": {**_valid_interaction(), "future_optional": {"value": None}}, "future_evidence": {"original": "unchanged"}}
    before = copy.deepcopy(source)
    result = compose_turn_decision(source)
    assert {k: v for k, v in result.items() if k not in {"schema_version", "contract_binding"}} == before
    assert source == before
    assert compose_turn_decision(result) == result
    tampered = copy.deepcopy(result)
    tampered["future_evidence"]["original"] = "changed"
    with pytest.raises(RuntimeError, match="integrity mismatch"):
        compose_turn_decision(tampered)
    with pytest.raises(RuntimeError, match="host binding"):
        _turn_envelope_result("compose_complete", payload=result, scheduler_execution_args="different")
    with pytest.raises(RuntimeError, match="reserved"):
        compose_turn_decision({**source, "schema_version": "unknown"})


@pytest.mark.parametrize("reference", [None, False, [], "$.user_todo_summary.first_executable_items",
    "$.agent_todo_summary.missing", "$.agent_todo_summary.backlog_items"])
def test_complete_readers_refuse_invalid_diagnostic_references_with_valid_hashes(reference):
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    lane = [{"todo_id": "task", "text": "Preserve the complete requirement. " * 80}]
    source["agent_todo_summary"] = {"schema_version": "todo_summary_v0",
        "first_executable_items": lane, "backlog_items": copy.deepcopy(lane)}
    contract = compose_turn_decision(source)
    assert contract["agent_todo_summary"]["backlog_items_ref"] == "$.agent_todo_summary.first_executable_items"
    contract["agent_todo_summary"]["backlog_items_ref"] = reference
    contract, _ = _resign_contract(contract)
    for read in (lambda: compose_turn_decision(contract), lambda: build_turn_envelope(contract),
        lambda: _turn_envelope_result("replan_view", payload=contract,
            source_hash=_source_digest(contract), stage="review")):
        with pytest.raises(RuntimeError, match="summary lane reference"):
            read()


@pytest.mark.parametrize("case", ["historical", "complete", "future_source", "tampered_source"])
def test_plan_uses_one_complete_source_check_without_weakening_refusal(monkeypatch, case):
    from loopx.control_plane.quota import turn_envelope as transport
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
    from tests.test_turn_envelope import _full_decision

    source = _full_decision()
    contract = compose_turn_decision(source)
    error = None
    if case == "future_source":
        contract["schema_version"] = "future_envelope"
        error = "complete Turn decision"
    elif case == "tampered_source":
        contract["reason"] = "different original facts"
        error = "integrity mismatch"
    planning_source = build_turn_envelope(source) if case == "historical" else contract
    original = copy.deepcopy(planning_source)
    calls = []
    invoke_projection = transport.effect_runtime_projection_result
    invoke_planning = transport.effect_runtime_result

    def observe_projection(method, params, **kwargs):
        if method == "quota.turn_envelope.evaluate":
            calls.append(params["operation"])
            if params["operation"] == "session_plan":
                # Session reuse consumes validated lineage, never the full Goal body.
                assert {"payload", "context", "envelope", "complete_host_request",
                        "source_transport"}.isdisjoint(params)
        return invoke_projection(method, params, **kwargs)

    def observe_planning(method, params, **kwargs):
        if method == "quota.turn_envelope.evaluate":
            assert params["operation"] == "planning_facts"
            assert kwargs.get("large_local_snapshot") is True
            calls.append(params["operation"])
        return invoke_planning(method, params, **kwargs)

    monkeypatch.setattr(transport, "effect_runtime_projection_result", observe_projection)
    monkeypatch.setattr(transport, "effect_runtime_result", observe_planning)

    def plan():
        return build_loopx_turn_plan(planning_source, host="dsh", execution_mode="isolated-headless",
            turn_instance_id="original-turn")

    if error:
        with pytest.raises(RuntimeError, match=error):
            plan()
    else:
        result = plan()
        assert result["route"]["would_invoke_host"] is True
        assert result["transaction"]["turn_instance_id"] == "original-turn"
    expected = ["consumer_version", "driver_lineage"] if case == "historical" else ["planning_facts"]
    if not error:
        expected.append("session_plan")
    assert calls == expected
    assert planning_source == original


@pytest.mark.parametrize("transfer", ["host_request", "staged_capture"])
@pytest.mark.parametrize("case", ["historical", "complete", "null", "false", "zero",
    "list", "text", "empty_object", "invalid_hash"])
def test_host_transports_preserve_complete_contract_presence(tmp_path, transfer, case):
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from loopx.control_plane.turn_driver.codex_cli import prepare_codex_cli_input
    from loopx.control_plane.turn_driver.decision_capture import stage_turn_decision_capture
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    from loopx.hosts.dsh.turn_host_adapter import DshHostConfig, run_dsh_host
    from tests.test_turn_envelope import _full_decision

    source = _full_decision()
    goal = tmp_path / "goal.md"
    goal.write_text("# Goal\nPreserve the requested artifact, evidence and original stop.\n")
    goal_text = goal.read_text()
    agent = source["interaction_contract"]["agent_channel"]
    goal_read = next(read for read in agent["required_reads"] if read.get("source") == "goal_state")
    agent["work_context"] = {"sources": [{**goal_read, "command": f"cat -- {goal}",
        "content": {"full_source": True, "state_file": str(goal), "text": goal_text,
            "revision": "sha256:" + sha256(goal_text.encode()).hexdigest()}}]}
    agent["required_reads"] = [read for read in agent["required_reads"] if read is not goal_read]
    contract = compose_turn_decision(source)
    historical = case == "historical"
    observation = source if historical else contract
    plan = build_loopx_turn_plan(build_turn_envelope(source) if historical else contract,
        host="codex-cli", execution_mode="isolated-headless", turn_instance_id="original-turn")
    malformed = {"null": None, "false": False, "zero": 0, "list": [],
        "text": "unreadable-contract", "empty_object": {},
        "invalid_hash": {**contract, "reason": "different original facts"}}
    original = copy.deepcopy(plan)
    if transfer == "staged_capture":
        staged = stage_turn_decision_capture(plan, journal_path=tmp_path / "turn" / "journal.json",
            decision=observation, existing_journal=False)
        if case in malformed:
            staged.plan["work_contract"] = malformed[case]
            with pytest.raises(RuntimeError, match="complete Turn decision"):
                build_loopx_turn_host_request(staged.plan)
            assert not staged.path.exists()
            assert plan == original
            return
        request = build_loopx_turn_host_request(staged.plan)
        staged.publish()
        assert json.loads(staged.path.read_text()) == observation
    else:
        request = build_loopx_turn_host_request(plan)
        if case in malformed:
            # The current sender checks its source too. Also exercise receiver
            # rejection when a valid transport is modified after construction.
            with pytest.raises(RuntimeError, match="complete Turn decision"):
                build_loopx_turn_host_request({**plan, "work_contract": malformed[case]})
            request["work_contract"] = malformed[case]

    if case in malformed:
        with pytest.raises(RuntimeError, match="complete Turn decision"):
            prepare_codex_cli_input(request)
        with pytest.raises(ValueError, match="complete Turn contract rejected"):
            extract_turn_authority(request)
        with pytest.raises(BuiltInHostError, match="dsh_turn_authority_rejected"):
            run_dsh_host(request, config=DshHostConfig(workspace=tmp_path,
                dsh_runner=tmp_path / "must-not-load.py"))
        assert request["work_contract"] == malformed[case]
        assert not (tmp_path / ".dsh").exists()
    else:
        prompt, schema = prepare_codex_cli_input(request)
        model_input = json.loads(prompt.split("Turn request:\n", 1)[1])
        assert schema and extract_turn_authority(request)
        assert ("work_contract" in request) is not historical
        assert ("task_context" in model_input) is not historical
        if not historical:
            assert_host_task_context(model_input, contract)
    assert plan == original


@pytest.mark.parametrize("historical_adapter", [False, True])
def test_pending_goal_capture_remains_readable_but_cannot_dispatch_business_work(historical_adapter):
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from loopx.control_plane.turn_driver.codex_cli import prepare_codex_cli_input
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, execution_profile_present
    from tests.test_turn_envelope import _full_decision

    source = _full_decision()
    source["interaction_contract"]["agent_channel"]["required_reads"] = [
        {"source": "goal_state", "command": "cat -- original-goal.md", "ordering": "before_work"}]
    contract = compose_turn_decision(source)
    before = copy.deepcopy(contract)
    plan = build_loopx_turn_plan(
        build_turn_envelope(contract) if historical_adapter else contract,
        host="dsh", execution_mode="isolated-headless", turn_instance_id="original-turn")
    if historical_adapter:
        plan["work_contract"] = contract
    request = build_loopx_turn_host_request(plan)
    assert isinstance(execution_profile_present(request), bool)
    with pytest.raises(RuntimeError, match="Goal source"):
        prepare_codex_cli_input(request)
    with pytest.raises(ValueError, match="complete Turn contract rejected") as rejected:
        extract_turn_authority(request)
    assert "Goal source" in str(rejected.value.__cause__)
    assert contract == before


@pytest.mark.parametrize("action", ["future_execution", "", None, 0])
def test_complete_source_refuses_unknown_required_action_before_capture(action):
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    source["effective_action"] = action
    original = copy.deepcopy(source)
    with pytest.raises(RuntimeError, match="effective_action"):
        compose_turn_decision(source)
    assert source == original


def test_complete_readers_refuse_unknown_action_even_with_valid_integrity():
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    contract, _ = _future_producer_contract(compose_turn_decision(_quota_payload()))
    # A future producer can supply perfectly valid hashes for a semantic value
    # this consumer cannot execute. Integrity alone must not admit that action.
    with pytest.raises(RuntimeError, match="effective_action"):
        compose_turn_decision(contract)
    with pytest.raises(RuntimeError, match="effective_action"):
        build_turn_envelope(contract)
    with pytest.raises(RuntimeError, match="effective_action"):
        _turn_envelope_result("replan_view", payload=contract,
            source_hash=_source_digest(contract), stage="review")


def test_complete_action_validation_preserves_registered_union_and_optional_facts():
    from loopx.control_plane.quota.effective_action import EffectiveAction
    from loopx.control_plane.agents.agent_scope_frontier import AgentScopeFrontierAction
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    for action in {*EffectiveAction, *AgentScopeFrontierAction}:
        source = _quota_payload()
        source["effective_action"] = action.value
        source["future_evidence"] = {"schema_version": "future_optional_evidence",
                                     "effective_action": "uninterpreted evidence", "result": None}
        contract = compose_turn_decision(source)
        assert contract["effective_action"] == action.value
        assert contract["future_evidence"] == source["future_evidence"]
        assert compose_turn_decision(contract) == contract


@pytest.mark.parametrize("mutation", ["version", "content", "binding"])
def test_replan_reader_refuses_invalid_complete_contract_even_with_matching_file_hash(mutation):
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    contract = compose_turn_decision(_quota_payload())
    if mutation == "version":
        contract["schema_version"] = "unsupported-future-version"
    elif mutation == "content":
        contract["replan_action_packet"]["planning_guidance"] = ["Altered obligation"]
    else:
        contract.pop("contract_binding")
    # A caller can truthfully hash the bytes it read without proving that their
    # version or inner source binding is valid. Both checks are required.
    digest = _source_digest(contract)
    with pytest.raises(RuntimeError, match="version|integrity|binding"):
        _turn_envelope_result("replan_view", payload=contract, source_hash=digest, stage="review")


@pytest.mark.parametrize(("binding", "conflicting_plan", "shows_measurements"), [
    ("heartbeat_receipt", False, True),
    ("pending_action_selection", False, False),
    ("heartbeat_receipt", True, False),
])
def test_staged_replan_keeps_measurements_for_the_receipt_bound_todo(binding, conflicting_plan, shows_measurements):
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    todo = "todo_measured_build"
    other_todo = "todo_other_build"
    source["selected_todo"] = {"todo_id": todo, "selection_binding": binding}
    cli = source["interaction_contract"]["cli_channel"]
    cli.pop("settlement_plan", None)
    if conflicting_plan:
        cli["settlement_plan"] = {"identity": {
            "todo_id": other_todo, "goal_id": source["goal_id"], "agent_id": source["agent_identity"]["agent_id"],
        }}
    context = source["autonomous_replan_obligation"]["replan_context"]
    evidence = [
        {"evidence_ref": "proof:latest", "verification_result": {"value": 114}},
        {"evidence_ref": "proof:passing", "verification_result": {"value": 95}},
    ]
    context["todo_meta_goals"] = [
        {"meta_goal": {"todo_id": todo}, "evidence": evidence},
        {"meta_goal": {"todo_id": other_todo}, "evidence": [
            {"evidence_ref": "proof:other", "verification_result": {"value": 88}},
        ]},
    ]
    contract = compose_turn_decision(source)

    view = _turn_envelope_result("replan_view", payload=contract, source_hash=_source_digest(contract), stage="review")

    selected, unrelated = view["todo_meta_goals"]
    expected = evidence if shows_measurements else [{"evidence_ref": row["evidence_ref"]} for row in evidence]
    assert selected["evidence"] == expected
    assert unrelated["evidence"] == [{"evidence_ref": "proof:other"}]


@pytest.mark.parametrize("successor", [False, True])
def test_complete_replan_carries_original_turn_successor_binding_before_capture(successor):
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    plan = {"identity": {"turn_instance_id": "original-turn"},
            "goal_ref": {"goal_instance_id": "original-goal-instance"}}
    source["interaction_contract"]["cli_channel"]["settlement_plan"] = plan
    if successor:
        source["replan_action_packet"]["writeback_contract"] = {
            "successor_command": "loopx todo add --goal-id fixture",
            "successor_host_action": "end_current_heartbeat"}
    before = copy.deepcopy(source)
    contract = compose_turn_decision(source)
    writer = contract["replan_action_packet"]["writeback_contract"]
    assert writer["successor_binding_args"] == (
        "--turn-instance-id original-turn --goal-instance-id original-goal-instance")
    assert "original Turn settlement plan before ending" in writer["successor_settlement"]
    assert "do not run the successor" in writer["successor_settlement"]
    assert "successor_host_action" not in writer
    assert contract["interaction_contract"]["cli_channel"]["settlement_plan"] == plan
    if successor:
        assert writer["successor_command"].endswith(writer["successor_binding_args"])
        assert contract["interaction_contract"]["cli_channel"]["next_cli_actions"] == [writer["successor_command"]]
    assert source == before
    assert compose_turn_decision(contract) == contract


@pytest.mark.parametrize("inactive", ["settlement_only", "capability_intent", "different_context", "unbound"])
def test_complete_composition_preserves_inactive_replan_authoring(inactive):
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    source = _quota_payload()
    source["interaction_contract"]["cli_channel"]["settlement_plan"] = {
        "identity": {"turn_instance_id": "original-turn"}}
    source["replan_action_packet"]["writeback_contract"] = {
        "successor_command": "loopx todo add --goal-id fixture",
        "successor_host_action": "end_current_heartbeat"}
    if inactive == "settlement_only":
        source["replan_action_packet"]["settlement_only"] = True
    elif inactive == "capability_intent":
        source["effective_action"] = "governed_capability_intent"
    elif inactive == "different_context":
        source["autonomous_replan_obligation"]["replan_context"]["obligation_id"] = "different"
    else:
        source["interaction_contract"]["cli_channel"].pop("settlement_plan")
    contract = compose_turn_decision(source)
    assert {k: v for k, v in contract.items() if k not in {"schema_version", "contract_binding"}} == source








@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("first_attempt_fails", [False, True])
def test_real_turn_preview_reaches_complete_codex_input(tmp_path, monkeypatch, provider, first_attempt_fails):
    from tests.control_plane.test_turn_host_decision_capture import _fixture_module
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
    from tests.control_plane.canonical_authority_fixture import initialize_canonical_authority
    from loopx.cli_commands import turn_run_once
    from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan

    prepare_request = turn_run_once.prepare_turn_host_request

    class SignatureOnlyEnvelope(dict):
        def get(self, key, default=None):
            if key in {"action", "task_orchestration_contract", "writeback",
                       "effective_action", "replan_action_packet"}:
                raise AssertionError("complete execution read the historical adapter: " + key)
            return super().get(key, default)

    def require_complete_execution(*args, **kwargs):
        project, argv, validator, envelope = prepare_request(*args, **kwargs)
        # Keep the real adapter for source/signature verification, but forbid
        # CLI execution policy from reading its obsolete field layout. The
        # persisted plan, native host, provider and settlement remain real.
        if "work_contract" in args[1]:
            envelope = SignatureOnlyEnvelope(envelope)
        return project, argv, validator, envelope

    monkeypatch.setattr(turn_run_once, "prepare_turn_host_request", require_complete_execution)
    f = _fixture_module()
    project, runtime, workspace, registry = f._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / f.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(), state_path=state, item_limit=None)
    initialize_canonical_authority(runtime, f.GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=f.GOAL_ID, handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"]), state_path=state, provider=provider)
    # Add acceptance through the real authority API, so native execution and
    # failed-turn recovery exercise sharing rather than a hand-built contract.
    prefix = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json"]
    document = tmp_path / "acceptance.json"
    document.write_text(json.dumps({"outcome_id": "complete-input", "owner_agent_id": f.AGENT_ID,
        "objective": "Deliver the complete requested artifact", "todo_ids": [f.TODO_ID],
        "requirements": [{"id": "complete", "description": "Preserve the original content and tail constraint."}],
        "source": {"ref": "message:owner", "summary": "Original artifact requirement"}}))
    code, inspected = f._run_cli([*prefix, "goal-acceptance", "inspect", "--goal-id", f.GOAL_ID])
    assert code == 0, inspected
    code, refined = f._run_cli([*prefix, "goal-acceptance", "refine", "--goal-id", f.GOAL_ID,
        "--agent-id", f.AGENT_ID, "--document", str(document), "--expected-provider-revision",
        inspected["provider_revision"], "--operation-id", "original-acceptance", "--execute"])
    assert code == 0, refined
    code, inspected = f._run_cli([*prefix, "goal-acceptance", "inspect", "--goal-id", f.GOAL_ID])
    assert code == 0, inspected
    expected_acceptance = inspected["goal_acceptance_contract"]
    args = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "turn", "plan", "--goal-id", f.GOAL_ID, "--agent-id", f.AGENT_ID,
        "--turn-instance-id", "complete-source", "--host", "codex-cli",
        "--execution-mode", "isolated-headless", "--include-transaction-detail"]
    code, plan = f._run_cli(args)
    assert code == 0, plan
    assert "work_contract" in plan, json.dumps(plan)
    contract = plan["work_contract"]
    assert contract["schema_version"] == "loopx_turn_envelope_v1"
    request = build_loopx_turn_host_request(plan)
    prompt = _prompt(request)
    actual = json.loads(prompt.split("Turn request:\n", 1)[1])
    assert_host_task_context(actual, contract)
    assert "turn_envelope" not in actual and "turn_authority" not in actual
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
    structured = render_prompt(extract_turn_authority(request))
    structured_input, _ = json.JSONDecoder().raw_decode(structured.split("Turn request:\n", 1)[1])
    assert structured_input == actual
    assert "_model_input" not in structured_input
    tampered = copy.deepcopy(request)
    tampered["work_contract"]["reason"] = "different facts"
    with pytest.raises(RuntimeError, match="integrity mismatch"):
        _prompt(tampered)
    with pytest.raises(ValueError, match="complete Turn contract rejected"):
        extract_turn_authority(tampered)
    from loopx.hosts.dsh.turn_host_adapter import DshHostConfig, run_dsh_host
    from loopx.control_plane.turn_driver.host_failure import BuiltInHostError
    with pytest.raises(BuiltInHostError, match="dsh_turn_authority_rejected"):
        run_dsh_host(tampered, config=DshHostConfig(workspace=workspace,
            dsh_runner=tmp_path / "must-not-load.py"))

    assert not (workspace / ".dsh").exists()
    assert not list(runtime.rglob("decisions/*.json"))
    assert f._quota_spend_count(runtime) == 0

    # An old journal must not inherit a new admission's complete source.
    from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
    historical = {key: value for key, value in contract.items()
                  if key not in {"schema_version", "contract_binding"}}
    historical_envelope = _turn_envelope_result("build", payload=historical,
        scheduler_execution_args=contract["contract_binding"]["scheduler_execution_args"])
    historical_plan = build_loopx_turn_plan(historical_envelope, host="codex-cli",
        execution_mode="isolated-headless", turn_instance_id="historical-turn")
    historical_journal = tmp_path / "historical" / "journal.json"
    prepared = prepare_turn_decision_capture(historical_plan, journal_path=historical_journal,
        decision=historical, existing_journal=False)
    restored = prepare_turn_decision_capture({**prepared, "work_contract": contract},
        journal_path=historical_journal, decision=None, existing_journal=True)
    assert "work_contract" not in restored
    assert "work_contract" not in build_loopx_turn_host_request(restored)

    executable = f._write_fake_codex(tmp_path)
    script = executable.read_text().replace("#!/usr/bin/env python3", "#!" + sys.executable)
    script = script.replace(
        'turn_key = re.search(r\'"turn_key":"([^"]+)"\', prompt).group(1)',
        'pathlib.Path("received.txt").write_text(prompt)\nturn_key = re.search(r\'"turn_key":"([^"]+)"\', prompt).group(1)',
    )
    if first_attempt_fails:
        script = script.replace("marker = pathlib.Path(",
            'failed = pathlib.Path("failed-once")\n'
            'if not failed.exists():\n'
            '    failed.touch()\n'
            '    _send({"method": "turn/completed", "params": {"threadId": thread_id, "turn": {"id": "turn-1", "status": "failed", "items": [], "error": {"message": "server overloaded", "codexErrorInfo": "serverOverloaded"}}}})\n'
            '    for _ in sys.stdin:\n'
            '        pass\n'
            '    raise SystemExit(0)\n'
            'marker = pathlib.Path(')
    executable.write_text(script)
    run_args = f._base_argv(registry=registry, runtime=runtime, workspace=workspace,
        codex_bin=executable, model=None, timeout_seconds=20,
        expected_marker=f._marker_value(1), turn_instance_id="complete-execution")
    from loopx.cli_commands import turn as native_turn
    real_compose = native_turn.compose_turn_decision
    def future_action(payload, **kwargs):
        return real_compose({**payload, "effective_action": "future_execution"}, **kwargs)
    with monkeypatch.context() as patch:
        # Fault only the producer's semantic value. Admission, provider,
        # composition, CLI refusal and capture/host boundaries remain real.
        patch.setattr(native_turn, "compose_turn_decision", future_action)
        code, refused = f._run_cli([*run_args, "--execute"])
    assert code == 1 and "effective_action" in json.dumps(refused), refused
    assert not (workspace / "received.txt").exists()
    assert not list(runtime.rglob("decisions/*.json"))
    assert f._quota_spend_count(runtime) == 0
    # Preserve the historical decoder's existing route, but refuse the same
    # unknown execution semantics in a validly hashed complete contract before
    # either native host can load a runner or produce a captured execution.
    future_contract, future_source = _future_producer_contract(contract)
    legacy_envelope = _turn_envelope_result("build", payload=future_source,
        scheduler_execution_args=contract["contract_binding"]["scheduler_execution_args"])
    legacy_plan = build_loopx_turn_plan(legacy_envelope, host="codex-cli",
        execution_mode="isolated-headless", turn_instance_id="future-source")
    assert legacy_plan["route"]["would_invoke_host"] is True
    with pytest.raises(RuntimeError, match="effective_action"):
        build_loopx_turn_host_request({**legacy_plan, "work_contract": future_contract})
    future_request = {**request, "work_contract": future_contract,
        "source_decision_hash": future_contract["contract_binding"]["source_decision_hash"]}
    with pytest.raises(RuntimeError, match="effective_action"):
        _prompt(future_request)
    with pytest.raises(ValueError, match="complete Turn contract rejected"):
        extract_turn_authority(future_request)
    with pytest.raises(BuiltInHostError, match="dsh_turn_authority_rejected"):
        run_dsh_host(future_request, config=DshHostConfig(workspace=workspace,
            dsh_runner=tmp_path / "must-not-load.py"))

    invalid_interaction = copy.deepcopy(request)
    invalid_interaction["work_contract"]["interaction_contract"]["schema_version"] = "future_interaction_version"
    invalid_interaction["work_contract"], _ = _resign_contract(invalid_interaction["work_contract"])
    with pytest.raises(RuntimeError, match="interaction_contract.schema_version"):
        _prompt(invalid_interaction)
    with pytest.raises(ValueError, match="complete Turn contract rejected"):
        extract_turn_authority(invalid_interaction)
    with pytest.raises(BuiltInHostError, match="dsh_turn_authority_rejected"):
        run_dsh_host(invalid_interaction, config=DshHostConfig(workspace=workspace,
            dsh_runner=tmp_path / "must-not-load.py"))
    assert not (workspace / "received.txt").exists()
    assert not (workspace / ".dsh").exists()
    assert f._quota_spend_count(runtime) == 0

    code, executed = f._run_cli([*run_args, "--execute"])
    if first_attempt_fails:
        assert code == 1 and executed["status"] == "failed", executed
        assert f._quota_spend_count(runtime) == 0
    else:
        assert code == 0 and executed["status"] == "committed", executed
    observed = json.loads((workspace / "received.txt").read_text().split("Turn request:\n", 1)[1])
    assert observed["schema_version"] == "loopx_turn_model_context_v0"
    assert "turn_envelope" not in observed
    saved = list(runtime.rglob("decisions/*.json"))
    assert len(saved) == 1
    saved_bytes = saved[0].read_bytes()
    original_source = json.loads(saved_bytes)
    acceptance_sources = original_source["interaction_contract"]["agent_channel"]["work_context"]["sources"]
    acceptance_index = next(i for i, row in enumerate(acceptance_sources) if row["source"] == "goal_acceptance")
    assert acceptance_sources[acceptance_index]["content"]["goal_acceptance_contract"] == expected_acceptance
    assert original_source["agent_todo_summary"]["goal_acceptance_contract_ref"] == (
        f"$.interaction_contract.agent_channel.work_context.sources[{acceptance_index}].content.goal_acceptance_contract")
    if observed.get("detail_ref", {}).get("offloaded_pointers"):
        assert "/interaction_contract/agent_channel/work_context/sources" in observed["detail_ref"]["offloaded_pointers"]
        assert "/agent_todo_summary" in observed["detail_ref"]["offloaded_pointers"]
    assert_host_task_context(observed, original_source)
    journal = json.loads((saved[0].parent.parent / saved[0].name).read_text())
    # Native journal persistence must preserve the captured source's number
    # types and precision, not merely Python's permissive 1 == 1.0 equality.
    assert json.dumps(journal["plan"]["work_contract"], sort_keys=True) == json.dumps(
        original_source, sort_keys=True)
    replay_args = list(run_args)
    index = replay_args.index("--turn-instance-id")
    del replay_args[index:index + 2]
    if first_attempt_fails:
        retry_args = [*replay_args, "--resume-turn-key", observed["turn_key"], "--retry-failed-turn", "--execute"]
        received = (workspace / "received.txt").read_bytes()
        for corrupt in (True, False):
            if corrupt:
                saved[0].write_text(json.dumps({**original_source, "reason": "tampered source"}))
            else:
                saved[0].unlink()
            code, rejected = f._run_cli(retry_args)
            assert code == 1, rejected
            assert (workspace / "received.txt").read_bytes() == received
            assert f._quota_spend_count(runtime) == 0
            saved[0].write_bytes(saved_bytes)
            import os as _os
            if _os.name == "posix":
                saved[0].chmod(0o600)
        code, recovered = f._run_cli(retry_args)
        assert code == 0 and recovered["status"] == "committed", recovered
        restored = json.loads((workspace / "received.txt").read_text().split("Turn request:\n", 1)[1])
        assert_host_task_context(restored, original_source)
        assert restored["task_context"] == observed["task_context"]
    code, replay = f._run_cli([*replay_args, "--resume-turn-key", observed["turn_key"], "--execute"])
    assert code == 0 and replay["replayed"] is True, replay
    assert saved[0].read_bytes() == saved_bytes
    assert f._quota_spend_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("prior_todo_binding", [False, True])
def test_native_replan_complete_input_retains_verified_material_readers(tmp_path, monkeypatch, provider, prior_todo_binding):
    from tests.control_plane.test_turn_replan_writeback import _fixture
    from tests.control_plane.test_quota_settlement_cli import _classification_count, SELECTED_REPLAN_TODO_ID
    project, runtime, registry, _state, _prior_turn = _fixture(tmp_path, monkeypatch, provider)
    configuration = json.loads(registry.read_text())
    configuration["goals"][0]["explore_graph"] = {"enabled": True}
    registry.write_text(json.dumps(configuration))
    turn = _prior_turn if prior_todo_binding else "complete-replan-readers"
    executable = tmp_path / "replan-host"
    executable.write_text("#!" + sys.executable + '''
import json, os, pathlib, shlex, subprocess, sys
args = sys.argv[1:]
if "--version" in args:
    print("codex-cli 0.169.1", flush=True)
    raise SystemExit(0)
if "app-server" in args and "--help" in args:
    print("Usage: codex app-server [OPTIONS]", flush=True)
    raise SystemExit(0)
def _send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()
thread_id = "session-fixture-replan"
for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method, req_id, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "initialize":
        _send({"id": req_id, "result": {"userAgent": "codex-cli/0.169.1"}})
    elif method in ("thread/start", "thread/resume"):
        thread_id = params.get("threadId") or thread_id
        _send({"id": req_id, "result": {"thread": {"id": thread_id, "cwd": params.get("cwd") or os.getcwd(), "turns": []}, "model": params.get("model") or "fixture-model", "approvalPolicy": "never", "sandbox": {"type": "readOnly"}}})
    elif method == "turn/start":
        prompt = "".join(p.get("text", "") for p in (params.get("input") or []) if isinstance(p, dict))
        _send({"id": req_id, "result": {"turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
        _send({"method": "turn/started", "params": {"threadId": thread_id, "turn": {"id": "turn-1", "status": "inProgress", "items": [], "error": None}}})
        root = pathlib.Path.cwd()
        (root / "received.txt").write_text(prompt)
        request = json.loads(prompt.split("Turn request:\\n", 1)[1])
        packet = request["detail_ref"]["replan_action_packet"]
        for stage in ("review", "writeback"):
            read = subprocess.run(shlex.split(packet[stage]), text=True, capture_output=True, check=True)
            (root / (stage + ".json")).write_text(read.stdout)
        result = {"schema_version":"loopx_turn_result_v0", "turn_key":request["turn_key"],
            "result_kind":"wait", "completed_phases":["host_execute","typed_result"],
            "summary":"Original material readers verified; no task outcome claimed."}
        _send({"method": "item/completed", "params": {"threadId": thread_id, "turnId": "turn-1", "item": {"id": "msg-1", "type": "agentMessage", "phase": "final_answer", "text": json.dumps(result)}}})
        _send({"method": "turn/completed", "params": {"threadId": thread_id, "turn": {"id": "turn-1", "status": "completed", "items": [], "error": None}}})
    elif req_id is not None:
        _send({"id": req_id, "result": {}})
''')
    executable.chmod(0o700)
    code, result = _run_cli(registry, runtime, "turn", "run-once", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--turn-instance-id", turn, "--host", "codex-cli",
        "--execution-mode", "isolated-headless", "--project", str(project),
        "--codex-bin", str(executable), "--timeout-seconds", "20", "--no-global-sync", "--execute", cwd=project)
    assert code == 0, json.dumps(result, indent=2)
    prompt = (project / "received.txt").read_text()
    request = json.loads(prompt.split("Turn request:\n", 1)[1])
    source = request["task_context"]
    assert request["schema_version"] == "loopx_turn_model_context_v0"
    assert "schema_version" not in source and "contract_binding" not in source
    assert "turn_envelope" not in request and "turn_authority" not in request
    identity = result["receipt"]["lineage"]
    if prior_todo_binding:
        assert identity["todo_id"] == SELECTED_REPLAN_TODO_ID
        assert not identity.get("replan_obligation_id")
    else:
        assert not identity["todo_id"]
        assert identity["replan_obligation_id"] == source["autonomous_replan_obligation"]["obligation_id"]
    graph = next(row["content"]["graph"] for row in
        source["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if row.get("hook_id") == "explore.turn_context")
    assert ("result_attachment_template" in graph) is prior_todo_binding
    assert ("unavailable for this pure replan" in graph["result_writeback_guidance"]) is not prior_todo_binding
    assert "Read measurement_feedback before repeating a measured route" in graph["result_writeback_guidance"]
    assert graph["record_finding_template"] and graph["record_node_template"]
    context = source["autonomous_replan_obligation"]["replan_context"]
    review = json.loads((project / "review.json").read_text())
    writeback = json.loads((project / "writeback.json").read_text())
    assert review["context_id"] == writeback["context_id"] == context["context_id"]
    # The native outer controller owns settlement; its model input has no
    # inline settlement owner to reference. Preserve all authoring here.
    contract = source["replan_action_packet"]["writeback_contract"]
    steps = source["interaction_contract"].get("cli_channel", {}).get("settlement_plan", {}).get("ordered_steps", [])
    assert not any("vision_authoring" in step for step in steps)
    assert "vision_authoring_ref" not in contract
    if "vision_authoring" in contract:
        assert writeback["writeback_contract"]["vision_authoring"] == {
            key: value for key, value in contract["vision_authoring"].items() if key != "minimal_example"}
    assert review["source_hash"] == writeback["source_hash"] == request["source_decision_hash"]
    assert "Read detail_ref.replan_action_packet.review" in prompt
    assert "before reading detail_ref.replan_action_packet.writeback" in prompt
    assert "Never re-enter quota admission" in prompt and "Do not execute writeback commands" in prompt
    from pathlib import Path
    import shlex
    import subprocess
    captured = Path(request["detail_ref"]["captured_decision"]["path"])
    original = captured.read_bytes()
    assert_host_task_context(request, json.loads(original))
    captured.write_text(json.dumps({**json.loads(original), "reason": "Changed original facts"}))
    rejected = subprocess.run(shlex.split(request["detail_ref"]["replan_action_packet"]["review"]),
        capture_output=True, text=True)
    assert rejected.returncode != 0
    captured.write_bytes(original)
    assert _classification_count(runtime, "quota_slot_spent") == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("prior_todo_binding", [False, True])
def test_real_structured_host_reads_same_complete_replan_source(tmp_path, monkeypatch, provider, prior_todo_binding):
    from tests.control_plane.test_turn_replan_writeback import _fixture, _runner, _run_turn
    project, runtime, registry, _state, prior_turn = _fixture(tmp_path, monkeypatch, provider)
    runner = _runner(tmp_path, {"result_kind": "wait", "summary": "Original evidence read; no outcome claimed."})
    script = runner.read_text().replace("import json\n", "import json, shlex, subprocess\n")
    script = script.replace("    return json.dumps(candidate)",
        "    candidate.pop('work_evidence', None)\n    candidate.pop('validation_evidence', None)\n    return json.dumps(candidate)")
    script = script.replace("    counter = root / 'host-count.txt'", """    (root / "received.txt").write_text(prompt)
    request, _ = json.JSONDecoder().raw_decode(prompt.split("Turn request:\n", 1)[1])
    for stage in ("review", "writeback"):
        result = subprocess.run(shlex.split(request["detail_ref"]["replan_action_packet"][stage]),
            text=True, capture_output=True, check=True)
        (root / (stage + ".json")).write_text(result.stdout)
    counter = root / 'host-count.txt'""")
    # The runner is a separate Python module; preserve its literal newline escape.
    script = script.replace('split("Turn request:\n",', 'split("Turn request:\\n",')
    runner.write_text(script)
    turn = prior_turn if prior_todo_binding else "structured-complete-replan"
    rc, result = _run_turn(project, runtime, registry, runner, turn=turn)
    if not prior_todo_binding:
        # Structured DSH still has Todo-scoped sessions: an obligation-only
        # replan remains blocked rather than inventing a Todo or widening scope.
        assert rc == 1 and result["error"] == "LoopX Turn route is not host executable"
        assert not (project / "received.txt").exists()
        assert _spend_run_count(runtime) == 0
        return
    assert rc == 0, json.dumps(result, indent=2)
    prompt = (project / "received.txt").read_text()
    request, _ = json.JSONDecoder().raw_decode(prompt.split("Turn request:\n", 1)[1])
    source = request["task_context"]
    assert request["schema_version"] == "loopx_turn_model_context_v0"
    assert "schema_version" not in source and "contract_binding" not in source
    assert "turn_envelope" not in request and "turn_authority" not in request
    saved = list(runtime.rglob("decisions/*.json"))
    assert len(saved) == 1
    assert_host_task_context(request, json.loads(saved[0].read_text()))
    for stage in ("review", "writeback"):
        material = json.loads((project / (stage + ".json")).read_text())
        assert material["ok"] is True
        assert material["source_hash"] == request["source_decision_hash"]
    assert "before reading detail_ref.replan_action_packet.writeback" in prompt
    assert "Do not write LoopX state" not in prompt
    assert "aligned with loopx quota mode" in prompt
    assert "outer Turn executor" in prompt
    assert _spend_run_count(runtime) == 0


def test_python_c1_bridge_deduplicates_outcome_requirements_with_transport_packing():
    from loopx.control_plane.quota.turn_envelope import (
        assert_complete_turn_decision,
        build_turn_envelope,
        complete_turn_host_source,
        compose_turn_decision,
        prepare_context_delivery,
        projected_host_model_input,
    )
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    requirements = {
        "schema_version": "loopx_goal_outcomes_v0",
        "revision": 4,
        "current_lifetime": True,
        "outcomes": [
            {
                "id": f"out-{idx}",
                "owner_agent_id": AGENT_ID,
                "objective": f"Verify outcome {idx} cleanly without duplicating requirements " + ("x" * 180),
                "revision": 2,
                "todo_ids": [f"t-{idx}"],
                "sources": [{"ref": f"docs/{idx}.md", "summary": "S" * 900}],
                "requirements": [{
                    "id": f"r-{idx}",
                    "description": "Independent check " + ("y" * 180),
                    "status": "unverified",
                    "planning_satisfied": False,
                }],
                "basis_digest": "sha256:" + (f"{idx}" * 64)[:64],
                "work": "complete",
            }
            for idx in range(20)
        ],
    }
    source = _quota_payload()
    source["effective_action"] = "normal_run"
    source["normal_delivery_allowed"] = True
    source.pop("replan_action_packet", None)
    source.pop("autonomous_replan_obligation", None)
    source["interaction_contract"]["mode"] = "bounded_delivery"
    wc = source["interaction_contract"]["agent_channel"].setdefault(
        "work_context",
        {
            "complete": True,
            "selected_todo_ref": "selected_todo",
            "instruction": "Read full task requirements.",
            "selected_todo_text_verified": True,
            "sources": [],
        },
    )
    wc["sources"] = list(wc.get("sources") or []) + [{
        "source": "goal_acceptance",
        "content": {
            "ok": True,
            "status": "loaded",
            "goal_acceptance_contract": {
                "checks": ["pytest"],
                "goal_objective": {"schema_version": "goal_objective_revision_v0", "objective": "Deliver Z", "agent_adoption": {"adopted": True}},
                "outcome_requirements": copy.deepcopy(requirements),
            },
        },
    }]
    wc_idx = len(wc["sources"]) - 1
    source["planning_horizon"] = {
        **(source.get("planning_horizon") or {}),
        "core_goal": {
            "goal_id": GOAL_ID,
            "objective": "Deliver Z",
            "acceptance_contract": {
                "checks": ["pytest"],
                "goal_objective": {"schema_version": "goal_objective_revision_v0", "objective": "Deliver Z", "adoptions": []},
                "outcome_requirements": copy.deepcopy(requirements),
            },
        },
    }
    source["agent_todo_summary"] = {
        "schema_version": "todo_summary_v0",
        "open_count": 1,
        "all_open_count": 1,
        "open": [],
        "goal_acceptance_contract": {
            "checks": ["pytest"],
            "goal_objective": {"schema_version": "goal_objective_revision_v0", "objective": "Deliver Z", "agent_adoption": {"adopted": False}},
            "outcome_requirements": copy.deepcopy(requirements),
        },
    }
    fallback = {
        "schema_version": "blocked_priority_fallback_v0",
        "kind": "blocked_priority_fallback",
        "notify_user": False,
        "reason": "Blocked fallback mirror " + ("z" * 160),
        "blocked_items": [{"todo_id": "t-blocked", "reason": "waiting"}],
    }
    source["blocked_priority_fallback"] = copy.deepcopy(fallback)
    source["heartbeat_recommendation"] = {
        **(source.get("heartbeat_recommendation") or {}),
        "blocked_priority_fallback": copy.deepcopy(fallback),
    }

    composed = compose_turn_decision(source)
    expected_ref = (
        f"$.interaction_contract.agent_channel.work_context.sources[{wc_idx}]"
        ".content.goal_acceptance_contract.outcome_requirements"
    )
    assert composed["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements_ref"] == expected_ref
    assert "outcome_requirements" not in composed["planning_horizon"]["core_goal"]["acceptance_contract"]
    assert composed["agent_todo_summary"]["goal_acceptance_contract"]["outcome_requirements_ref"] == expected_ref
    assert "outcome_requirements" not in composed["agent_todo_summary"]["goal_acceptance_contract"]
    assert composed["heartbeat_recommendation"]["blocked_priority_fallback"] == fallback
    assert composed["blocked_priority_fallback"] == fallback
    assert_complete_turn_decision(composed)
    envelope = build_turn_envelope(composed)

    host_request = {
        "schema_version": "loopx_turn_host_request_v1",
        "turn_key": "sha256:" + ("a" * 64),
        "source_decision_hash": envelope["action_signature"]["source_decision_hash"],
        "work_contract": composed,
    }
    checked = complete_turn_host_source(host_request, include_model_context=True)
    model_input = projected_host_model_input(host_request, checked)
    assert model_input["schema_version"] == "loopx_turn_model_context_v0"
    assert model_input["task_context"]["agent_todo_summary"]["goal_acceptance_contract"]["outcome_requirements_ref"] == expected_ref

    prog = prepare_context_delivery(
        composed,
        scope={
            "goal_id": GOAL_ID,
            "agent_id": composed["agent_identity"]["agent_id"],
            "session_id": "py-c1-session",
            "context_epoch": "ep-1",
        },
        capture_id="c1" * 32,
        surface="complete_turn",
        native_projection={
            "path": "/tmp/py-c1/decision.json",
            "sha256": "b" * 64,
            "command_template": "loopx quota context-read --select <pointer>",
            "progressive_enabled": True,
            "initial_read_output_bytes": 24000,
        },
        include_initial_read_plan=True,
    )
    pointers = prog["context"]["context_details"]["unread_context_index"]["pointers"]
    assert any(p.startswith(f"/interaction_contract/agent_channel/work_context/sources/{wc_idx}/") for p in pointers)
    assert not any(p.startswith("/planning_horizon/") or p.startswith("/agent_todo_summary/") for p in pointers)


@pytest.mark.parametrize("same_adoption", [True, False])
def test_signed_projection_keeps_requirements_that_differ_beyond_js_precision(same_adoption):
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope, compose_turn_decision
    from tests.control_plane.test_replan_host_context_projection import _quota_payload

    contract = {
        "goal_objective": {"agent_adoption": {"adopted": True}},
        "outcome_requirements": {
            "schema_version": "loopx_goal_outcomes_v0",
            "outcomes": [{
                "id": "measurement",
                "requirements": [{
                    "description": "Retain the exact source measurement for independent verification.",
                    "measurement": 2**53,
                }],
            }],
        },
    }
    horizon = copy.deepcopy(contract)
    horizon["outcome_requirements"]["outcomes"][0]["requirements"][0]["measurement"] += 1
    if not same_adoption:
        horizon["goal_objective"]["agent_adoption"]["adopted"] = False

    source = _quota_payload()
    source["effective_action"] = "normal_run"
    source["normal_delivery_allowed"] = True
    source.pop("replan_action_packet", None)
    source.pop("autonomous_replan_obligation", None)
    source["interaction_contract"]["mode"] = "bounded_delivery"
    source["interaction_contract"]["agent_channel"]["work_context"] = {
        "complete": True,
        "sources": [{
            "source": "goal_acceptance",
            "content": {"status": "loaded", "goal_acceptance_contract": contract},
        }],
    }
    source["planning_horizon"] = {"core_goal": {"goal_id": GOAL_ID, "acceptance_contract": horizon}}

    composed = compose_turn_decision(source)
    assert composed["planning_horizon"]["core_goal"]["acceptance_contract"] == horizon

    envelope = build_turn_envelope(composed)
    action_goal = envelope["action"]["planning_horizon"]["core_goal"]
    assert "acceptance_contract_ref" not in action_goal
    assert "outcome_requirements_ref" not in action_goal["acceptance_contract"]
    assert "outcome_requirements" in action_goal["acceptance_contract"]
    assert action_goal["acceptance_contract"]["goal_objective"] == horizon["goal_objective"]
    assert envelope["action_signature"]["matches"] is True
