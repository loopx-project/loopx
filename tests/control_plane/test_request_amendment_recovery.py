from __future__ import annotations

import json
import shlex
import subprocess
import sys

import pytest

from test_goal_amendment_authority import source_goal as source_goal
from test_goal_amendment_authority import _call as goal_call, _root as goal_root, _basis as goal_basis
from loopx.control_plane.collaboration.peers import request as peer_request
from loopx.control_plane.collaboration.request_control_source import execute_request_control
from loopx.control_plane.collaboration.request_amendment import recover_request_amendment, control_request
from loopx.control_plane.collaboration.inbox import _read, _root, acknowledge
from loopx.cli import main
from loopx.collaboration_mcp import register_collaboration_tools
from loopx.control_plane.projects.registry_codec import source_session_registry_transaction


BRIEF = {"schema_version": "collaboration_brief_v0", "purpose": "Validate this contract",
    "context": "Keep the original Goal constraints", "constraints": ["No remote writes"], "inputs": [],
    "acceptance": ["Independent check passes"], "return_requirement": "Return the check result"}


def _request(f):
    return peer_request(f["runtime"], f["registry"], f["ref"]["goal_id"], "agent-b", "agent-a", "request-check", BRIEF,
        caller_goal_ref=f["ref"])


def _control(f, request_id, operation, parameters=None, *, actor="agent-b", execute=True):
    return execute_request_control(registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
        receiver_agent_id="agent-a", request_id=request_id, actor_agent_id=actor, operation=operation,
        parameters=parameters, execute=execute)


def _basis(view):
    return {"expected_revision": view["revision"], "expected_digest": view["revision_digest"]}


def _inbox(f, capsys, action, *args, actor="agent-a"):
    command = ["--registry", str(f["registry"]), "--runtime-root", str(f["runtime"]), "--format", "json",
        "manager-inbox", action, "--goal-id", f["ref"]["goal_id"], "--agent-id", actor, *args]
    code = main(command)
    return code, json.loads(capsys.readouterr().out)


def _unfinished_requests(f, capsys, actor):
    code, inbox = _inbox(f, capsys, "read", actor=actor)
    assert code == 0, inbox
    return {row["request_id"]: row for row in inbox["unfinished_delegations"]["items"]}


def _proposal(f, tmp_path, capsys):
    delivered = _request(f)
    rid = delivered["request_id"]
    acknowledge(f["runtime"], f["ref"]["goal_id"], "agent-a", rid, "adopt", "Check the current source",
        registry=f["registry"], caller_goal_ref=f["ref"])
    view = _control(f, rid, "inspect", actor="agent-a")["view"]
    source = {"request_id": rid, "request_revision": view["revision"], "request_digest": view["revision_digest"]}
    code, goal = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    assert code == 0
    assert goal_call(f, tmp_path, capsys, "configure", goal_root(goal), agent=None, operation_id="root", execute=True)[0] == 0
    _, goal = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    assert goal_call(f, tmp_path, capsys, "adopt", goal_basis(goal), operation_id="adopt-root", execute=True)[0] == 0
    code, proposed = goal_call(f, tmp_path, capsys, "propose", {**goal_basis(goal), "proposal_id": "request-proposal",
        "template_id": "check", "evidence_refs": ["evidence:request-gap"], "replan_obligation_id": f["obligation"],
        "source_request": source}, operation_id="propose-source", execute=True)
    assert code == 0, proposed
    proposal = proposed["proposal"]
    return rid, {"source_request": source, "proposal_id": proposal["proposal_id"], "proposal_digest": proposal["digest"]}


def test_actual_source_request_correction_cancel_and_same_operation_recovery(source_goal):
    f = source_goal
    delivered = _request(f)
    rid = delivered["request_id"]
    entry_path = next(_root(f["runtime"]).glob("entries/*/" + rid + ".json"))
    original_bytes = entry_path.read_bytes()
    original = json.loads(original_bytes)
    view = _control(f, rid, "inspect")["view"]
    assert entry_path.read_bytes() == original_bytes
    params = {"operation_id": "correct-1", **_basis(view), "brief": {**BRIEF, "context": "The input has changed"},
        "reason": "Read the corrected input"}
    preview = _control(f, rid, "revise", params, execute=False)
    assert preview["planned"] is True and preview["executed"] is False
    assert entry_path.read_bytes() == original_bytes
    applied = _control(f, rid, "revise", params)
    assert applied["view"]["revision"] == 2
    saved = entry_path.read_bytes()
    assert _control(f, rid, "revise", params)["replayed"] is True
    assert entry_path.read_bytes() == saved
    stored = json.loads(saved)
    assert {k: v for k, v in stored.items() if k != "request_control"} == original
    assert _request(f) == {**delivered, "replayed": True}
    assert entry_path.read_bytes() == saved
    with pytest.raises(ValueError, match="basis changed"):
        _control(f, rid, "revise", {**params, "operation_id": "stale-correction"})
    with pytest.raises(ValueError, match="authenticated source"):
        _control(f, rid, "cancel", {"operation_id": "receiver-cancel", **_basis(applied["view"]), "reason": "Cancel"}, actor="agent-a")
    cancelled = _control(f, rid, "cancel", {"operation_id": "source-cancel", **_basis(applied["view"]), "reason": "Stop"})
    assert cancelled["view"]["control_state"] == "cancelled"
    assert cancelled["view"]["terminal_effects"] == []


def test_native_inbox_preserves_unconsumed_results_across_corrections(source_goal):
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration.peers import consume_return, read_inbox
    from loopx.control_plane.collaboration.turn_context_observation import read_delegation_turn_context
    from loopx.control_plane.testing.canary_harness import run_json_cli_result

    f = source_goal
    root, registry, goal = f["runtime"], f["registry"], f["ref"]["goal_id"]
    rid = _request(f)["request_id"]
    read_inbox(root, registry, goal, "agent-a", request_id=rid)
    acknowledge(root, goal, "agent-a", rid, "adopt", "Check the original evidence", registry=registry)
    attention = read_inbox(root, registry, goal, "agent-a", attention_only=True, turn_instance_id="before-correction")
    assert attention["items"] == []
    assert attention["open_request_summaries"][0]["request_id"] == rid
    assert attention["open_request_summaries"][0]["request_revision"] == 1
    replan_attention = read_inbox(root, registry, goal, "agent-a", attention_only=True,
                                 summarize_assessed_requests=True)
    assert replan_attention["items"] == []
    assert replan_attention["open_request_summaries"] == attention["open_request_summaries"]
    report(root, goal, "agent-a", rid, "conclusion", "Original checked result", registry=registry)
    view = _control(f, rid, "inspect")["view"]
    revised = _control(f, rid, "revise", {"operation_id": "correct-return", **_basis(view),
        "brief": {**BRIEF, "purpose": "Check the corrected contract"}, "reason": "The requirement changed"})["view"]
    corrected = read_inbox(root, registry, goal, "agent-a", attention_only=True, turn_instance_id="after-correction")
    assert corrected["open_request_summaries"] == []
    assert corrected["items"][0]["request_id"] == rid
    assert corrected["items"][0]["request_revision"] == 2
    assert corrected["items"][0]["brief"]["purpose"] == "Check the corrected contract"
    assert corrected["items"][0]["recorded_decision"] is None
    replan_corrected = read_inbox(root, registry, goal, "agent-a", attention_only=True,
                                 summarize_assessed_requests=True)
    assert replan_corrected["open_request_summaries"] == []
    assert replan_corrected["items"][0]["request_revision"] == 2
    assert replan_corrected["items"][0]["brief"] == corrected["items"][0]["brief"]
    acknowledge(root, goal, "agent-a", rid, "adopt", "Check the corrected evidence", registry=registry,
        request_revision=2, request_revision_digest=revised["revision_digest"])
    result = report(root, goal, "agent-a", rid, "conclusion", "Corrected checked result", registry=registry, request_revision=2)
    newer = [result["result_key"]]
    for update in ("independent-check", "review-complete"):
        newer.append(report(root, goal, "agent-a", rid, "conclusion", f"Corrected result: {update}",
            registry=registry, request_revision=2, update_id=update)["result_key"])
    returned = read_inbox(root, registry, goal, "agent-b",
        turn_instance_id="turn-corrected-results")["peer_returns"]["items"]
    assert {item.get("result_key", "conclusion") for item in returned} == {"conclusion", *newer}
    for key in newer:
        consume_return(root, goal, "agent-b", rid, registry=registry, result_key=key,
            turn_instance_id="turn-corrected-results", disposition="accepted")
    before = {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")}
    # Consecutive native Inbox reads must retain the same original result
    # obligation without executing, re-delivering or consuming anything.
    for _ in range(2):
        code, packet = run_json_cli_result("manager-inbox", "read", "--goal-id", goal,
            "--agent-id", "agent-b",
            registry_path=registry, runtime_root=root)
        assert code == 0, packet
        agenda = packet["unfinished_delegations"]
        assert agenda["outgoing_count"] == 1, agenda
        attention = agenda["return_attention"]
        assert attention["count"] == 1 and attention["omitted_count"] == 0
        assert attention["items"][0]["request_id"] == rid
        assert attention["items"][0]["step"] == "consume_peer_result"
        row = agenda["items"][0]
        assert row["request_id"] == rid and row["request_revision"] == 2
        assert row["purpose"] == "Check the corrected contract"
        assert row["step"] == "consume_peer_result" and row["unconsumed_return_count"] == 1
        old = next(item for item in row["returns"] if item["result_key"] == "conclusion")
        assert old["request_revision"] == 1 and old["consumed"] is False
        assert old in attention["items"][0]["returns"]
    assert {p.relative_to(_root(root)): p.read_bytes() for p in _root(root).rglob("*.json")} == before
    consume_return(root, goal, "agent-b", rid, registry=registry,
        turn_instance_id="turn-corrected-results", disposition="accepted")
    for actor in ("agent-a", "agent-b"):
        agenda = read_delegation_turn_context(root, registry, goal, actor)["unfinished_delegations"]
        assert agenda["items"] == []
        assert agenda["return_attention"] == {"count": 0, "items": [], "omitted_count": 0}


def test_request_control_refuses_wrong_actor_namespace_and_untrusted_effect_facts(source_goal, tmp_path):
    f = source_goal
    rid = _request(f)["request_id"]
    with pytest.raises(ValueError, match="original requester or receiver"):
        _control(f, rid, "inspect", actor="not-the-sender")
    with pytest.raises(ValueError, match="runtime does not match"):
        execute_request_control(registry_path=f["registry"], runtime_root=tmp_path / "unrelated", goal_ref=f["ref"],
            receiver_agent_id="agent-a", request_id=rid, actor_agent_id="agent-b", operation="inspect")
    with pytest.raises(ValueError, match="source-owned"):
        _control(f, rid, "inspect", {"terminal": {"outcome": "committed"}})
    with pytest.raises(ValueError, match="unavailable at this entrypoint"):
        _control(f, rid, "settle", {"reservation_digest": "a" * 64})
    with pytest.raises(ValueError, match="invalid controlled request"):
        _control(f, "../not-a-request", "inspect")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_stateless_quota_opening_prioritizes_peer_return_over_large_write_scope(tmp_path, provider):
    from loopx.capabilities.manager_context.roundtrip import report
    from tests.control_plane.test_quota_settlement_cli import (
        AGENT_ID, GOAL_ID, TODO_ID, _initialize_fixture_authority, _run_cli, _write_fixture,
    )

    project, runtime, registry = _write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    goal = config["goals"][0]
    goal["status"] = "active"
    state = project / goal["state_file"]
    state.write_text(state.read_text().replace("status: active-read-only", "status: active", 1))
    peer = "result-provider"
    goal["coordination"]["registered_agents"].append(peer)
    scope = [f"modules/component-{index:03d}/experiments/artifact-encodings/public-validation/**"
             for index in range(290)]
    goal["coordination"]["write_scope"] = scope
    registry.write_text(json.dumps(config))
    _initialize_fixture_authority(project, runtime, provider=provider)

    rid = peer_request(runtime, registry, GOAL_ID, AGENT_ID, peer, "request-check", BRIEF)["request_id"]
    acknowledge(runtime, GOAL_ID, peer, rid, "adopt", "Check the evidence", registry=registry)
    report(runtime, GOAL_ID, peer, rid, "conclusion", "Evidence checked", registry=registry)
    code, view = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
        "--turn-instance-id", "stateless-peer-open", "--context-delivery", "on",
        "--max-page-output-bytes", "12000", cwd=project, raw_guard=False)
    assert code == 0 and "first_read_command" in view, view

    def read(command):
        words = shlex.split(command)
        code, page = _run_cli(registry, runtime, *words[words.index("quota"):], cwd=project)
        assert code == 0 and page["ok"], page
        return page

    page = read(view["first_read_command"])
    first = page["content"]
    assert not page["eof"] and len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 12000
    assert rid in first and 'return_attention"' in first
    assert "required_reads" in first and "manager-inbox read" in first
    chunks = [first]
    while not page["eof"]:
        page = read(page["next_command"])
        chunks.append(page["content"])
    selections = {item["pointer"]: item["value"] for item in json.loads("".join(chunks))["selections"]}
    agenda = next(value for path, value in selections.items() if path.endswith("/unfinished_delegations")
                  or path.endswith("/unfinished_delegations/return_attention"))
    attention = agenda.get("return_attention", agenda)
    assert attention["count"] == 1 and attention["items"][0]["request_id"] == rid
    assert attention["items"][0]["returns"][0]["result_key"] == "conclusion"
    assert selections["/goal_boundary"]["write_scope"] == scope


def test_real_request_reservation_goal_commit_and_terminal_linkage(source_goal, tmp_path, capsys, monkeypatch):
    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    before = {p.relative_to(_root(f["runtime"])): p.read_bytes() for p in _root(f["runtime"]).rglob("*.json")}
    # Live stride is unconditional, so governed amendment preview/commit/replay
    # do not depend on machine todo_replan_cadence configuration reads.
    from loopx.capabilities.todo_replan_cadence import machine_defaults

    def unavailable(*_args, **_kwargs):
        raise OSError("synthetic current configuration unavailable")

    with monkeypatch.context() as missing_config:
        missing_config.setattr(machine_defaults, "resolve_todo_replan_cadence_goal", unavailable)
        code, preview = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=False)
        assert code == 0, preview
        assert preview["goal_changed"] is False and preview["terminal_recorded"] is False
    assert {p.relative_to(_root(f["runtime"])): p.read_bytes() for p in _root(f["runtime"]).rglob("*.json")} == before
    code, applied = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)
    assert code == 0, applied
    assert applied["effect"]["outcome"] == "committed"
    assert applied["effect"]["goal_revision"] == 2
    assert applied["request_linked"] is True and applied["request_control"]["active_reservation"] is None
    _, goal = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    assert goal["intent"]["created_todo_ids"] == [applied["effect"]["todo_id"]]
    saved = {p.relative_to(_root(f["runtime"])): p.read_bytes() for p in _root(f["runtime"]).rglob("*.json")}
    # Already committed history remains recoverable even if current proposal
    # configuration is unavailable; it cannot authorize a new effect.
    with monkeypatch.context() as missing_config:
        missing_config.setattr(machine_defaults, "resolve_todo_replan_cadence_goal", unavailable)
        code, replayed = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)
    assert code == 0 and replayed["effect"] == applied["effect"]
    assert {p.relative_to(_root(f["runtime"])): p.read_bytes() for p in _root(f["runtime"]).rglob("*.json")} == saved
    assert goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]["provider_revision"] == goal["provider_revision"]
    assert _control(f, rid, "inspect")["view"]["terminal_effects"][0]["terminal"] == applied["effect"]
    code, page = _inbox(f, capsys, "read", "--attention-only")
    assert code == 0
    item, = page["items"]
    assert item["request_id"] == rid and item["request_revision"] == 1
    advice = item["receiver_followthrough"]
    assert applied["effect"]["todo_id"] in advice["work_link_guidance"]
    assert advice["linked_todos"] == [] and advice["answer_owed"]
    assert not (_root(f["runtime"]) / "links" / f"{rid}.json").exists()


def _recover(f, rid, *, execute=True):
    return recover_request_amendment(registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
        receiver_agent_id="agent-a", request_id=rid, actor_agent_id="agent-b", execute=execute)


def _cancel(f, rid):
    view = _control(f, rid, "inspect")["view"]
    return _control(f, rid, "cancel", {"operation_id": "cancel-race", **_basis(view), "reason": "Stop this request"})


@pytest.mark.parametrize("winner", ["commit", "abort"])
def test_request_cancellation_competes_for_one_real_goal_terminal_record(source_goal, tmp_path, capsys, monkeypatch, winner):
    from loopx.control_plane.collaboration import request_amendment as io

    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    actual = io._goal
    observations = []

    def race(registry, root, ref, receiver, operation, parameters, **kwargs):
        if operation != "commit" or not kwargs.get("execute"):
            return actual(registry, root, ref, receiver, operation, parameters, **kwargs)
        if winner == "commit":
            response = actual(registry, root, ref, receiver, operation, parameters, **kwargs)
        cancelled = _cancel(f, rid)["view"]
        assert cancelled["control_state"] == "cancellation_pending"
        assert cancelled["active_reservation"] is not None
        for actor in ("agent-a", "agent-b"):
            assert _unfinished_requests(f, capsys, actor)[rid]["step"] == "reconcile_reservation"
        observations.append(_recover(f, rid))
        if winner == "abort":
            response = actual(registry, root, ref, receiver, operation, parameters, **kwargs)
        return response

    monkeypatch.setattr(io, "_goal", race)
    code, result = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)
    assert code == 0, result
    expected = "committed" if winner == "commit" else "aborted"
    assert result["effect"]["outcome"] == expected
    assert observations[0]["effect"] == result["effect"]
    assert result["request_linked"] is True
    assert result["request_control"]["control_state"] == "cancelled"
    for actor in ("agent-a", "agent-b"):
        assert rid not in _unfinished_requests(f, capsys, actor)
    _, goal = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    assert goal["intent"]["goal_revision"] == (2 if winner == "commit" else 1)
    assert len(goal["intent"]["created_todo_ids"]) == (1 if winner == "commit" else 0)


def test_lost_request_linkage_keeps_known_goal_effect_and_recovers_without_reapplying(source_goal, tmp_path, capsys, monkeypatch):
    from loopx.control_plane.collaboration import request_amendment as io

    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    actual = io._execute

    def lose_link(**kwargs):
        if kwargs["operation"] == "settle":
            raise OSError("request linkage unavailable")
        return actual(**kwargs)

    with monkeypatch.context() as unavailable:
        unavailable.setattr(io, "_execute", lose_link)
        code, result = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)
    assert code == 1 and result["request_linked"] is False
    assert result["effect"]["outcome"] == "committed" and result["effect"]["goal_changed"] is True
    assert result["request_control"]["control_state"] == "effect_pending"
    assert result["request_control"]["recovery_operation"] == "read_receipt"
    for actor in ("agent-a", "agent-b"):
        assert _unfinished_requests(f, capsys, actor)[rid]["step"] == "reconcile_reservation"
    _, goal = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    recovered = _recover(f, rid)
    assert recovered["ok"] and recovered["effect"] == result["effect"]
    assert goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]["provider_revision"] == goal["provider_revision"]
    assert _unfinished_requests(f, capsys, "agent-a")[rid]["step"] == "review_request_work"
    assert _unfinished_requests(f, capsys, "agent-b")[rid]["step"] == "await_peer_result"


def test_unknown_goal_outcome_survives_new_process_and_late_commit_after_abort(source_goal, tmp_path, capsys, monkeypatch):
    from loopx.control_plane.collaboration import request_amendment as io

    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    actual = io._goal
    queued = []

    def stop_before_effect(*args, **kwargs):
        if args[4] == "commit" and kwargs.get("execute"):
            queued.append((args, kwargs))
            raise OSError("worker exited before a known Goal outcome")
        return actual(*args, **kwargs)

    with monkeypatch.context() as crashed:
        crashed.setattr(io, "_goal", stop_before_effect)
        code, pending = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)
    assert code == 1 and pending["effect"] is None and pending["recovery_required"] is True
    assert _control(f, rid, "inspect")["view"]["active_reservation"] is not None
    replacement_code, replacement = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="new-identity-cannot-reassign", execute=True)
    assert replacement_code == 1 and "cannot reserve another effect" in str(replacement)
    assert _cancel(f, rid)["view"]["control_state"] == "cancellation_pending"
    cancelled = _recover(f, rid)
    assert cancelled["effect"]["outcome"] == "aborted"
    delayed = actual(*queued[0][0], **queued[0][1])
    assert delayed["request_outcome"] == "aborted" and delayed["goal_changed"] is False
    request_file = tmp_path / "late-commit.json"
    request_file.write_text(json.dumps(commit))
    restarted = subprocess.run([sys.executable, "-m", "loopx.cli", "--registry", str(f["registry"]),
        "--runtime-root", str(f["runtime"]), "--format", "json", "goal-amendment-proposal", "--governed", "commit",
        "--goal-id", f["ref"]["goal_id"], "--goal-instance-id", f["ref"]["goal_instance_id"], "--agent-id", "agent-a",
        "--operation-id", "commit-request", "--request-json", str(request_file), "--execute"],
        cwd=tmp_path, text=True, capture_output=True, timeout=30)
    assert restarted.returncode == 0, restarted.stderr + restarted.stdout
    assert json.loads(restarted.stdout)["effect"] == cancelled["effect"]
    stripped = {key: commit[key] for key in ("proposal_id", "proposal_digest")}
    code, refusal = goal_call(f, tmp_path, capsys, "commit", stripped, operation_id="source-context-cannot-be-dropped", execute=True)
    assert code == 1 and "source context cannot be discarded" in str(refusal)
    assert goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]["intent"]["created_todo_ids"] == []


def test_reserved_basis_rejection_keeps_independent_goal_work(source_goal, tmp_path, capsys):
    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    _, before = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    code, independent = goal_call(f, tmp_path, capsys, "propose", {**goal_basis(before), "proposal_id": "independent-work",
        "template_id": "check", "evidence_refs": ["evidence:independent-work"], "replan_obligation_id": f["obligation"]},
        operation_id="independent-proposal", execute=True)
    assert code == 0, independent
    code, changed = goal_call(f, tmp_path, capsys, "commit", {"proposal_id": "independent-work",
        "proposal_digest": independent["proposal"]["digest"]}, operation_id="independent-commit", execute=True)
    assert code == 0, changed
    _, canonical = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    code, rejected = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="obsolete-request-commit", execute=True)
    assert code == 0 and rejected["request_linked"] is True, rejected
    assert rejected["effect"]["outcome"] == "rejected" and rejected["effect"]["goal_changed"] is False
    after = goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]
    assert after["intent"] == canonical["intent"] and after["work_items"] == canonical["work_items"]
    assert _control(f, rid, "inspect")["view"]["active_reservation"] is None


def test_correction_before_reservation_refuses_obsolete_source_without_goal_mutation(source_goal, tmp_path, capsys):
    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    current = _control(f, rid, "inspect")["view"]
    _control(f, rid, "revise", {"operation_id": "correction-before-commit", **_basis(current),
        "brief": {**BRIEF, "context": "The source was corrected"}, "reason": "Use new evidence"})
    code, refusal = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)
    assert code == 1 and "basis changed" in str(refusal)
    view = _control(f, rid, "inspect")["view"]
    assert view["active_reservation"] is None and view["terminal_effects"] == []
    assert view["revision"] == 2
    assert goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]["intent"]["created_todo_ids"] == []


def test_receiver_cli_reads_assesses_and_returns_the_correct_revision(source_goal, tmp_path, capsys):
    f = source_goal
    rid = _request(f)["request_id"]
    code, original = _inbox(f, capsys, "read")
    assert code == 0 and "When request_revision is supplied" not in original["followthrough"]
    assert _inbox(f, capsys, "acknowledge", "--request-id", rid, "--decision", "adopt", "--reason", "Original assessment")[0] == 0
    assert _inbox(f, capsys, "report", "--request-id", rid, "--reply-text", "Original result")[0] == 0
    original_decision = (_root(f["runtime"]) / "decisions" / (rid + ".json")).read_bytes()
    original_result = _read(_root(f["runtime"]) / "replies" / rid / "conclusion.json")
    view = _control(f, rid, "inspect")["view"]
    _control(f, rid, "revise", {"operation_id": "correction-2", **_basis(view),
        "brief": {**BRIEF, "context": "Use the corrected source"}, "reason": "Source correction"})
    code, supplied = _inbox(f, capsys, "read")
    assert code == 0, supplied
    item = next(item for item in supplied["items"] if item["request_id"] == rid)
    assert item["request_revision"] == 2 and item["brief"]["context"] == "Use the corrected source"
    assert "When request_revision is supplied" in supplied["followthrough"]
    assert item["recorded_decision"] is None
    assert item["request_read_receipt"]["supplied_revision"] == 2
    assert "request_control" not in item
    assert _control(f, rid, "inspect")["view"]["read_at"] is not None
    code, assessed = _inbox(f, capsys, "acknowledge", "--request-id", rid, "--decision", "adopt", "--reason", "Use the correction",
        "--request-revision", "2", "--request-digest", item["request_revision_digest"])
    assert code == 0 and assessed["request_revision"] == 2, assessed
    code, answer = _inbox(f, capsys, "report", "--request-id", rid, "--reply-text", "Revised result", "--request-revision", "2")
    assert code == 0 and answer["request_revision"] == 2, answer
    assert answer["result_key"] != "conclusion"
    code, historical = _inbox(f, capsys, "report", "--request-id", rid, "--reply-text", "Original result")
    assert code == 0 and historical["request_revision"] == 1 and historical["current_request_revision"] == 2, historical
    assert (_root(f["runtime"]) / "decisions" / (rid + ".json")).read_bytes() == original_decision
    assert _read(_root(f["runtime"]) / "replies" / rid / "conclusion.json") == original_result
    assert all(item["request_id"] != rid for item in _inbox(f, capsys, "read")[1]["items"])
    current = _control(f, rid, "inspect")["view"]
    _control(f, rid, "revise", {"operation_id": "correction-3", **_basis(current),
        "brief": {**BRIEF, "context": "A further correction"}, "reason": "Preserve new context"})
    late = _inbox(f, capsys, "report", "--request-id", rid, "--reply-text", "Later evidence for original work", "--update-id", "old-evidence")
    assert late[0] == 0 and late[1]["request_revision"] == 1
    pending = next(item for item in _inbox(f, capsys, "read")[1]["items"] if item["request_id"] == rid)
    assert pending["request_revision"] == 3 and pending["recorded_decision"] is None
    assert pending["inbox_state"] == "pending"


def test_unknown_request_effect_does_not_block_a_new_independent_request(source_goal, tmp_path, capsys, monkeypatch):
    from loopx.control_plane.collaboration import request_amendment as io

    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    original = io._goal

    def lost(*args, **kwargs):
        if args[4] == "commit" and kwargs.get("execute"):
            raise OSError("Effect outcome is unknown")
        return original(*args, **kwargs)

    with monkeypatch.context() as changed:
        changed.setattr(io, "_goal", lost)
        code, pending = goal_call(f, tmp_path, capsys, "commit", commit,
            operation_id="pending-request-effect", execute=True)
        assert code == 1 and pending["effect"] is None, pending
    second = peer_request(f["runtime"], f["registry"], f["ref"]["goal_id"], "agent-b", "agent-a",
        "independent-request", BRIEF, caller_goal_ref=f["ref"])["request_id"]
    assert second != rid
    acknowledge(f["runtime"], f["ref"]["goal_id"], "agent-a", second, "adopt", "Independent request",
        registry=f["registry"], caller_goal_ref=f["ref"])
    basis = _control(f, second, "inspect")["view"]
    source = {"request_id": second, "request_revision": basis["revision"], "request_digest": basis["revision_digest"]}
    current = goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]
    code, proposed = goal_call(f, tmp_path, capsys, "propose", {**goal_basis(current), "proposal_id": "independent-proposal",
        "template_id": "check", "evidence_refs": ["evidence:independent-request"], "replan_obligation_id": f["obligation"],
        "source_request": source}, operation_id="propose-independent", execute=True)
    assert code == 0, proposed
    code, result = goal_call(f, tmp_path, capsys, "commit", {"source_request": source,
        "proposal_id": proposed["proposal"]["proposal_id"], "proposal_digest": proposed["proposal"]["digest"]},
        operation_id="commit-independent", execute=True)
    assert code == 0 and result["effect"]["outcome"] == "committed", result
    assert _control(f, rid, "inspect")["view"]["active_reservation"] is not None
    assert _control(f, second, "inspect")["view"]["active_reservation"] is None


def test_bound_mcp_consumers_keep_revision_and_return_relations(source_goal):
    f = source_goal
    rid = _request(f)["request_id"]

    class Server:
        def __init__(self):
            self.tools = {}

        def tool(self, **_kwargs):
            def register(function):
                self.tools[function.__name__] = function
                return function
            return register

    requester, receiver = Server(), Server()
    for server, actor in [(requester, "agent-b"), (receiver, "agent-a")]:
        register_collaboration_tools(server, f["runtime"], f["registry"], f["ref"]["goal_id"], actor, f["state"].parent)
    view = requester.tools["control_peer_request"](rid, "agent-a", "inspect")["view"]
    requester.tools["control_peer_request"](rid, "agent-a", "revise", {"operation_id": "mcp-revision", **_basis(view),
        "brief": {**BRIEF, "context": "MCP current source"}, "reason": "Source corrected"}, execute=True)
    current = receiver.tools["read_context"]()["items"][0]
    assert current["request_revision"] == 2
    receiver.tools["assess_request"](rid, "adopt", "Assess revision two", request_revision=2, request_digest=current["request_revision_digest"])
    receiver.tools["return_result"](rid, "Result for revision two", request_revision=2)
    result = requester.tools["read_context"]()["peer_returns"]["items"][0]
    assert result["request_revision"] == 2 and result["current_request_revision"] == 2
    assert result["brief"]["context"] == "MCP current source" and result["text"] == "Result for revision two"


@pytest.mark.parametrize("unavailable", ["assessment", "receiver"])
def test_source_can_settle_cancellation_without_reusing_lost_receiver_authority(source_goal, tmp_path, capsys, monkeypatch, unavailable):
    from loopx.control_plane.collaboration import request_amendment as io

    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    actual = io._goal

    def stop_before_effect(*args, **kwargs):
        if args[4] == "commit" and kwargs.get("execute"):
            raise OSError("unknown effect")
        return actual(*args, **kwargs)

    with monkeypatch.context() as stopped:
        stopped.setattr(io, "_goal", stop_before_effect)
        assert goal_call(f, tmp_path, capsys, "commit", commit, operation_id="commit-request", execute=True)[0] == 1
    if unavailable == "assessment":
        (_root(f["runtime"]) / "decisions" / (rid + ".json")).write_text("{unavailable")
        assert _control(f, rid, "inspect")["view"]["assessment_readback"] == "unavailable"
    else:
        with source_session_registry_transaction(f["registry"], operation="test_remove_receiver") as transaction:
            data = transaction.payload_copy()
            data["goals"][0]["coordination"]["registered_agents"] = ["agent-b"]
            transaction.commit(data)
    assert _cancel(f, rid)["view"]["control_state"] == "cancellation_pending"
    recovered = _recover(f, rid)
    assert recovered["request_linked"] is True and recovered["effect"]["outcome"] == "aborted", recovered
    assert recovered["request_control"]["control_state"] == "cancelled"
    assert goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]["intent"]["created_todo_ids"] == []


def test_source_correction_aborts_unknown_effect_and_next_revision_can_continue(source_goal, tmp_path, capsys, monkeypatch):
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration import request_amendment as io
    from loopx.control_plane.collaboration.peers import consume_return, read_inbox

    f = source_goal
    rid, commit = _proposal(f, tmp_path, capsys)
    root, registry, goal_id = f["runtime"], f["registry"], f["ref"]["goal_id"]
    report(root, goal_id, "agent-a", rid, "conclusion", "Result from the original revision", registry=registry)
    actual = io._goal

    def unknown(*args, **kwargs):
        if args[4] == "commit" and kwargs.get("execute"):
            raise OSError("unknown original effect")
        if args[4] == "abort_request" and kwargs.get("execute"):
            view = _control(f, rid, "inspect")["view"]
            assert view["revision"] == 2 and view["recovery_operation"] == "abort_request"
            for actor in ("agent-a", "agent-b"):
                row = _unfinished_requests(f, capsys, actor)[rid]
                assert row["step"] == "reconcile_reservation"
                assert row["request_revision"] == 2
            code, packet = _inbox(f, capsys, "read", actor="agent-b")
            assert code == 0, packet
            attention = packet["unfinished_delegations"]["return_attention"]
            assert attention["count"] == 1
            old_return, = attention["items"]
            assert old_return["request_id"] == rid
            assert old_return["request_revision"] == 2
            assert old_return["step"] == "consume_peer_result"
            assert old_return["returns"] == [{"result_key": "conclusion", "request_revision": 1,
                "status": "delivered", "consumed": False}]
            returned, = read_inbox(root, registry, goal_id, "agent-b",
                turn_instance_id="turn-prior-revision-result")["peer_returns"]["items"]
            assert returned["request_id"] == rid and returned["request_revision"] == 1
            assert returned["text"] == "Result from the original revision"
            consume_return(root, goal_id, "agent-b", rid, registry=registry,
                turn_instance_id="turn-prior-revision-result", disposition="accepted")
            assert _control(f, rid, "inspect")["view"]["active_reservation"] == view["active_reservation"]
            code, packet = _inbox(f, capsys, "read", actor="agent-b")
            assert code == 0, packet
            agenda = packet["unfinished_delegations"]
            assert agenda["items"][0]["step"] == "reconcile_reservation"
            assert agenda["return_attention"] == {"count": 0, "items": [], "omitted_count": 0}
        return actual(*args, **kwargs)

    with monkeypatch.context() as stopped:
        stopped.setattr(io, "_goal", unknown)
        assert goal_call(f, tmp_path, capsys, "commit", commit, operation_id="old-effect", execute=True)[0] == 1
        current = _control(f, rid, "inspect")["view"]
        corrected = control_request(registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
            receiver_agent_id="agent-a", request_id=rid, actor_agent_id="agent-b", operation="revise", execute=True,
            parameters={"operation_id": "correct-unknown", **_basis(current), "brief": {**BRIEF, "context": "Continue from corrected source"}, "reason": "Use the new input"})
    assert corrected["ok"] and corrected["view"]["control_state"] == "open", corrected
    assert corrected["view"]["cancellation"] is None
    assert corrected["effect_recovery"]["effect"]["outcome"] == "aborted"
    revised = corrected["view"]
    assert _unfinished_requests(f, capsys, "agent-a")[rid]["step"] == "assess_request"
    assert _unfinished_requests(f, capsys, "agent-b")[rid]["step"] == "await_peer_result"
    assert _inbox(f, capsys, "acknowledge", "--request-id", rid, "--decision", "adopt", "--reason", "Use revision two",
        "--request-revision", "2", "--request-digest", revised["revision_digest"])[0] == 0
    _, current_goal = goal_call(f, tmp_path, capsys, "inspect", agent=None)
    source = {"request_id": rid, "request_revision": 2, "request_digest": revised["revision_digest"]}
    code, proposal = goal_call(f, tmp_path, capsys, "propose", {**goal_basis(current_goal), "source_request": source,
        "proposal_id": "corrected-proposal", "template_id": "check", "evidence_refs": ["evidence:corrected-source"],
        "replan_obligation_id": f["obligation"]}, operation_id="propose-correction", execute=True)
    assert code == 0, proposal
    new_commit = {"source_request": source, "proposal_id": "corrected-proposal", "proposal_digest": proposal["proposal"]["digest"]}
    code, applied = goal_call(f, tmp_path, capsys, "commit", new_commit, operation_id="new-effect", execute=True)
    assert code == 0 and applied["effect"]["outcome"] == "committed", applied
    old = goal_call(f, tmp_path, capsys, "commit", commit, operation_id="old-effect", execute=True)[1]
    assert old["effect"]["outcome"] == "aborted"
    assert len(goal_call(f, tmp_path, capsys, "inspect", agent=None)[1]["intent"]["created_todo_ids"]) == 1


def test_turn_agenda_follows_current_request_revision_and_cancellation(source_goal):
    from loopx.capabilities.manager_context.roundtrip import report
    from loopx.control_plane.collaboration.turn_context_observation import read_delegation_turn_context

    f = source_goal
    rid = _request(f)["request_id"]
    acknowledge(f["runtime"], f["ref"]["goal_id"], "agent-a", rid, "adopt", "Inspect original version",
        registry=f["registry"], caller_goal_ref=f["ref"])
    report(f["runtime"], f["ref"]["goal_id"], "agent-a", rid, "conclusion", "Original findings",
        registry=f["registry"], caller_goal_ref=f["ref"])
    before = _control(f, rid, "inspect")["view"]
    revised = _control(f, rid, "revise", {"operation_id": "agenda-revision", **_basis(before),
        "brief": {**BRIEF, "purpose": "Inspect the corrected current contract"}, "reason": "Updated input"})["view"]

    def agenda(agent):
        return read_delegation_turn_context(f["runtime"], f["registry"], f["ref"]["goal_id"], agent)["unfinished_delegations"]

    current = agenda("agent-a")["items"][0]
    assert current["request_id"] == rid and current["request_revision"] == 2
    assert current["purpose"] == "Inspect the corrected current contract"
    assert current["step"] == "assess_request"
    assert current["receipt_state"] == "pending"  # The old answer does not settle revised work.
    assert current["returns"] == [{"result_key": "conclusion", "request_revision": 1,
        "status": "queued", "consumed": False}]
    assert current["pending_return_count"] == current["unconsumed_return_count"] == 1
    outgoing = agenda("agent-b")["items"][0]
    assert outgoing["step"] == "consume_peer_result"
    assert outgoing["request_revision"] == 2 and outgoing["receipt_state"] == "pending"
    assert outgoing["returns"] == current["returns"]
    _control(f, rid, "cancel", {"operation_id": "agenda-cancel", **_basis(revised), "reason": "Stop current request"})
    assert agenda("agent-a")["items"] == []
    assert agenda("agent-b")["items"] == []


def test_interrupted_receiver_projection_exports_and_replays(source_goal, tmp_path, monkeypatch):
    from loopx.control_plane.collaboration import inbox
    from scripts.convert_peer_mailbox import convert

    f = source_goal
    rid = _request(f)["request_id"]
    owner = _root(f["runtime"])
    path, = (owner / "entries").glob(f"*/{rid}.json")
    view = _control(f, rid, "inspect")["view"]
    _control(f, rid, "revise", {"operation_id": "previous-revision", **_basis(view),
        "brief": {**BRIEF, "context": "Previous revision"}, "reason": "First revision"})
    old = path.read_bytes()
    view = _control(f, rid, "inspect")["view"]
    write = inbox._write_file

    def interrupt(target, value):
        if target == path:
            raise OSError("projection write interrupted")
        write(target, value)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(inbox, "_write_file", interrupt)
        with pytest.raises(OSError, match="projection write interrupted"):
            _control(f, rid, "revise", {"operation_id": "revise-before-interrupt", **_basis(view),
                "brief": {**BRIEF, "context": "New evidence"}, "reason": "Update request"})
    latest = _read(path)
    assert latest["request_control"]["revisions"][-1]["revision"] == 3 and path.read_bytes() == old
    output = tmp_path / "file-export"
    assert convert(owner, output, "file") == (1, 0)
    assert json.loads((output / path.relative_to(owner)).read_bytes()) == latest
    assert path.read_bytes() == old
    assert _request(f)["replayed"] and json.loads(path.read_bytes()) == latest

    conflicting = json.loads(old)
    conflicting["agent_id"] = "another-agent"
    path.write_text(json.dumps(conflicting))
    blocked = tmp_path / "conflict-export"
    with pytest.raises(ValueError, match="conflicting receiver projection"):
        convert(owner, blocked, "file")
    assert not blocked.exists()
    conflicting = json.loads(old)
    conflicting["request_control"]["revisions"][-1]["reason"] = "Different history"
    path.write_text(json.dumps(conflicting))
    with pytest.raises(ValueError, match="conflicting request control"):
        convert(owner, blocked, "file")
    assert not blocked.exists()


def test_request_amendment_entrypoints_share_one_effect_runtime_scope(source_goal, monkeypatch):
    from loopx.control_plane import effect_runtime

    f = source_goal
    rid = _request(f)["request_id"]
    before = _control(f, rid, "inspect")["view"]
    fail_rid = _request(f)["request_id"]
    fail_before = _control(f, fail_rid, "inspect")["view"]

    real_fp = effect_runtime._runtime_fingerprint
    real_req_fp = effect_runtime._runtime_fingerprint_for_request
    counts = {"fp": 0, "rpc": 0}
    fail_on_rpc = None

    def spy_fp():
        counts["fp"] += 1
        return real_fp()

    def spy_req_fp():
        counts["rpc"] += 1
        if fail_on_rpc is not None and counts["rpc"] == fail_on_rpc:
            raise RuntimeError("injected rpc failure")
        return real_req_fp()

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", spy_fp)
    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint_for_request", spy_req_fp)

    revised = control_request(
        registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
        receiver_agent_id="agent-a", request_id=rid, actor_agent_id="agent-b",
        operation="revise",
        parameters={
            "operation_id": "scope-revise", **_basis(before),
            "brief": {**BRIEF, "purpose": "Revised scope check"}, "reason": "Scoped check",
        },
        execute=True,
    )
    assert revised["ok"] is True
    assert counts["rpc"] >= 2
    assert counts["fp"] == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    counts["fp"] = 0
    counts["rpc"] = 0
    cancelled = control_request(
        registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
        receiver_agent_id="agent-a", request_id=rid, actor_agent_id="agent-b",
        operation="cancel",
        parameters={
            "operation_id": "scope-cancel", **_basis(revised["view"]),
            "reason": "Scoped cancel check",
        },
        execute=True,
    )
    assert cancelled["ok"] is True
    assert counts["rpc"] >= 3
    assert counts["fp"] == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    counts["fp"] = 0
    counts["rpc"] = 0
    recovered = recover_request_amendment(
        registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
        receiver_agent_id="agent-a", request_id=rid, actor_agent_id="agent-b", execute=False,
    )
    assert recovered["view"]["request_id"] == rid
    assert counts["rpc"] >= 1
    assert counts["fp"] == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    counts["fp"] = 0
    counts["rpc"] = 0
    fail_on_rpc = 2
    with pytest.raises(RuntimeError, match="injected rpc failure"):
        control_request(
            registry_path=f["registry"], runtime_root=f["runtime"], goal_ref=f["ref"],
            receiver_agent_id="agent-a", request_id=fail_rid, actor_agent_id="agent-b",
            operation="revise",
            parameters={
                "operation_id": "scope-fail-revise", **_basis(fail_before),
                "brief": {**BRIEF, "purpose": "Injected failure check"}, "reason": "Scoped fail",
            },
            execute=True,
        )
    assert counts["rpc"] == 2
    assert counts["fp"] == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
