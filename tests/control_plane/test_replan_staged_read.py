"""Captured replan reads separate decision facts from authoring without re-admission."""
from __future__ import annotations

import copy
import json
import shlex
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

from canonical_authority_fixture import managed_module_sqlite_runtime
from loopx.control_plane.effect_runtime import EffectRuntimeRejected, restart_effect_runtime
from loopx.control_plane.quota.turn_envelope import (
    _turn_envelope_result, build_turn_envelope, quota_action_signature_document,
    turn_envelope_action_signature_document, prepare_context_delivery, restore_context_delivery,
)
from tests.control_plane.codex_checkpoint_fixture import reference_metadata_oracle
from test_replan_host_context_projection import _quota_payload
from test_replan_progress_native_cli import (
    AGENT, GOAL, TODO, TURN, call_progress_cli, make_progress_cli_fixture,
)


def json_bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="replan-staged-read-"):
        yield


def without_example(contract, source=None):
    expected = copy.deepcopy(contract)
    if "vision_authoring_ref" in expected and source is not None:
        expected.pop("vision_authoring_ref")
        steps = source["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"]
        step = next(row for row in steps if row.get("kind") == "durable_writeback" and "vision_authoring" in row)
        expected["vision_authoring"] = copy.deepcopy(step["vision_authoring"])
    if "vision_authoring" in expected:
        expected["vision_authoring"].pop("minimal_example", None)
    return expected


def test_staged_packet_budget_and_lossless_authority():
    source = _quota_payload()
    legacy = build_turn_envelope(source)
    source["replan_read_path"] = "/synthetic/decision.json"
    original = copy.deepcopy(source)
    envelope = build_turn_envelope(source, captured_decision_path=source["replan_read_path"])
    packet = envelope["replan_action_packet"]
    assert "--replan-stage review" in packet["review"]
    assert "--replan-stage writeback" in packet["writeback"]
    assert "planning_guidance" not in packet and "stride_control" not in packet
    assert json_bytes(packet) <= 2048
    assert json_bytes(packet) < json_bytes(legacy["replan_action_packet"]) / 2
    assert "settlement_plan" not in envelope["writeback"]
    assert "next_cli_actions" not in envelope["writeback"]
    assert envelope["writeback"]["settlement_read_ref"] == "$.replan_action_packet.writeback"
    for field in ("spend_allowed_now", "spend_after_validation", "spend_policy"):
        assert envelope["writeback"][field] == legacy["writeback"][field]
    for field in ("boundary", "effective_action", "user", "scheduler"):
        assert envelope.get(field) == legacy.get(field)
    assert turn_envelope_action_signature_document(envelope) == quota_action_signature_document(source)
    params = {"payload": source, "source_hash": envelope["action_signature"]["source_decision_hash"]}
    review = _turn_envelope_result("replan_view", **params, stage="review")
    writer = _turn_envelope_result("replan_view", **params, stage="writeback")
    writeback = writer["writeback"]
    assert {key: value for key, value in writeback.items() if key != "next_cli_actions"} == {
        key: value for key, value in legacy["writeback"].items() if key != "next_cli_actions"
    }
    if "settlement_plan" in legacy["writeback"]:
        assert writeback["next_cli_actions"] == legacy["writeback"]["next_cli_actions"]
    else:
        assert writeback["next_cli_actions"] == source["interaction_contract"]["cli_channel"]["next_cli_actions"]
    assert "context_read" not in writer  # No unused instruction to repeat review.
    context = source["autonomous_replan_obligation"]["replan_context"]
    assert review["core_goal"] == context["core_goal"]
    assert review["planning_guidance"] == source["replan_action_packet"]["planning_guidance"]
    assert review["planning_horizon"] == source.get("planning_horizon")
    assert review["uncovered_frontier"] == context["uncovered_frontier"]
    assert review["coverage_count"] == context["coverage_count"]
    assert review["coverage_truncated"] == context["coverage_truncated"]
    assert [row["evidence_ref"] for row in review["evidence"]] == [row["evidence_ref"] for row in context["evidence"]]
    assert {k: v for k, v in writer["writeback_contract"].items() if k not in {"successor_binding_args", "successor_settlement"}} == without_example(source["replan_action_packet"]["writeback_contract"])
    assert writer["allowed_terminal"] == source["replan_action_packet"]["allowed_terminal"]
    assert review["context_id"] == writer["context_id"] == context["context_id"]
    assert json_bytes(review) <= 16384
    assert "guidance" not in review
    assert json_bytes(writer) <= 16384
    assert review["decision_value_review"] == source["replan_action_packet"]["stride_control"]["decision_value_review"]
    control = writer["stride_control"]
    assert control["previous_decision_ref"] == source["replan_action_packet"]["stride_control"]["previous_decision_ref"]
    assert "decision_followthrough" not in control and "decision_value_review" not in control
    assert "explore_basis" not in control
    assert control["minimal_example"] == source["replan_action_packet"]["stride_control"]["minimal_example"]
    assert control["compact_authoring"] == source["replan_action_packet"]["stride_control"]["compact_authoring"]
    assert control["basis_options"] == ["supported_progress", "unexplained_gap", "uncertain_evidence", "useful_new_route", "decision_failure"]
    assert {"basis", "action", "axes", "next_probe"} <= set(control["required_fields"])
    assert source == original


def enable_explore(fixture):
    registry = json.loads(fixture["registry"].read_bytes())
    registry["goals"][0]["explore_graph"] = {"enabled": True}
    fixture["registry"].write_text(json.dumps(registry))


def explore_source(packet):
    sources = packet["interaction_contract"]["agent_channel"]["work_context"]["sources"]
    return next(row for row in sources if row.get("hook_id") == "explore.turn_context")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_pure_replan_does_not_advertise_unavailable_explore_attachment(tmp_path, monkeypatch, provider):
    from test_replan_successor_guard_reentry import _fixture, GOAL as goal, AGENT as agent, TURN as turn
    from loopx.capabilities.explore.result_writeback import prepare_result_attachment

    call, runtime, _ = _fixture(tmp_path, monkeypatch, provider)
    enable_explore({"registry": tmp_path / "registry.json"})
    capture = tmp_path / "capture"
    try:
        entry = call("quota", "should-run", "--codex-app", "--goal-id", goal,
            "--agent-id", agent, "--turn-instance-id", turn, "--decision-output-dir", str(capture))
        entry = read_cli_policy_payload(json.dumps(entry), returncode=0)
        source = json.loads((capture / "decision.json").read_bytes())
        original = explore_source(source)["content"]["graph"]
        graph = explore_source(entry)["content"]["graph"]
        raw_graph = call("explore", "turn-context", "--goal-id", goal, "--agent-id", agent)["graph"]
        assert entry["heartbeat_receipt"]["settlement_identity"]["binding_kind"] == "autonomous_replan"
        assert not entry.get("selected_todo")
        assert graph == original
        assert "result_attachment_template" not in graph and "result_writeback_read" not in graph
        assert "unavailable for this pure replan" in graph["result_writeback_guidance"]
        assert "Read measurement_feedback before repeating a measured route" in graph["result_writeback_guidance"]
        assert "never invent a shared version" in graph["result_writeback_guidance"]
        assert "Capture is optional, not a settlement obligation." in graph["result_writeback_guidance"]
        for key in ("writeback_results", "measurement_feedback", "result_page", "recent_findings",
                    "record_node_template", "record_finding_template", "guidance"):
            assert graph.get(key) == raw_graph.get(key)
        assert json_bytes(raw_graph) - json_bytes(graph) > 2000
        writer_run = subprocess.run(
            shlex.split(_turn_envelope_result("replan_cli_view", payload=entry)["replan_action_packet"]["writeback"]),
            capture_output=True, text=True, check=True)
        writer = json.loads(writer_run.stdout)
        assert all(not row.get("optional_attachments")
            for row in writer["writeback"]["settlement_plan"]["ordered_steps"])
        # Prove the real attachment owner rejects this binding; projection must
        # not suggest a new way around it or change its primary commit behavior.
        attachment = {**raw_graph["result_attachment_template"], "question": "Is the source valid?",
            "applicability": "Synthetic source", "input_revision": "source-v1", "observation": "Reviewed",
            "interpretation": "Unresolved", "status": "tentative", "evidence_refs": ["evidence:source-review"]}
        with pytest.raises(ValueError, match="requires agent, Todo and Turn identity"):
            prepare_result_attachment(attachment, registry_path=tmp_path / "registry.json",
                runtime_root=runtime, goal_id=goal, agent_id=agent, todo_id=None, turn_instance_id=turn)
        # No capture, unknown instructions, ambiguous authoring and unproven
        # identity keep the old payload rather than guessing applicability.
        for mutation in ("capture", "custom", "identity", "attachment"):
            changed = copy.deepcopy(source)
            explore_source(changed)["content"]["graph"] = copy.deepcopy(raw_graph)
            expected = explore_source(changed)["content"]
            if mutation == "capture":
                changed.pop("replan_read_path")
            elif mutation == "custom":
                expected["graph"]["result_writeback_guidance"] += " Preserve a custom obligation."
            elif mutation == "identity":
                changed["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"].pop("binding_kind")
            else:
                step = next(row for row in changed["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"]
                    if row["kind"] == "durable_writeback")
                step["optional_attachments"] = [{"capability_id": "explore", "guidance": "Custom authoring"}]
            projected = _turn_envelope_result("replan_cli_view", payload=changed)
            assert explore_source(projected)["content"] == expected
        assert json.loads((capture / "decision.json").read_bytes()) == source
    finally:
        restart_effect_runtime(wait_for_exit=True)


def assert_explore_entry_and_writer(source, entry, writer):
    original = explore_source(source)["content"]["graph"]
    graph = explore_source(entry)["content"]["graph"]
    if "settlement_plan" not in writer["writeback"]:
        assert graph == original  # Selection has not yet bound a captured writer.
        return
    assert graph["result_writeback_read"] == entry["replan_action_packet"]["writeback"]
    assert "result_attachment_template" not in graph
    # These obligations apply BEFORE choosing or executing work, not at closeout.
    assert "Read measurement_feedback before repeating a measured route" in graph["result_writeback_guidance"]
    assert "keep its claimed execution through refresh-state" in graph["result_writeback_guidance"]
    assert "Keep raw logs local." in graph["result_writeback_guidance"]
    assert "Capture is optional, not a settlement obligation." in graph["result_writeback_guidance"]
    assert "never invent a shared version" in graph["result_writeback_guidance"]
    assert "Result evidence must name the candidate it actually evaluated" in graph["result_writeback_guidance"]
    for key in ("writeback_results", "measurement_feedback", "recent_findings", "result_page", "guidance"):
        assert graph.get(key) == original.get(key)
    step = next(row for row in writer["writeback"]["settlement_plan"]["ordered_steps"] if row["kind"] == "durable_writeback")
    attachment = next(row for row in step["optional_attachments"] if row["capability_id"] == "explore")
    original_guidance = original.get("result_writeback_guidance")
    if original_guidance is None and isinstance(original.get("result_writeback_guidance_ref"), str):
        node = source
        for part in original["result_writeback_guidance_ref"].removeprefix("$.").split("."):
            if "[" in part and part.endswith("]"):
                key, index = part[:-1].split("[", 1)
                node = node[key][int(index)]
            else:
                node = node[part]
        original_guidance = node
    assert attachment["guidance"] == original_guidance
    assert attachment["attachment_template"] == original["result_attachment_template"]
    resolved_original = dict(original)
    if original_guidance is not None and "result_writeback_guidance" not in resolved_original:
        resolved_original.pop("result_writeback_guidance_ref", None)
        resolved_original["result_writeback_guidance"] = original_guidance
    assert json_bytes(resolved_original) - json_bytes(graph) > 2000


@pytest.mark.parametrize(
    "provider,replan,context_delivery",
    [
        ("file", True, False),
        ("sqlite", True, True),
        ("file", False, True),
        ("sqlite", False, False),
    ],
    ids=["file-replan-off", "sqlite-replan-on", "file-noreplan-on", "sqlite-noreplan-off"],
)
def test_checkpoint_preflight_delivers_the_real_cli_view_and_retains_full_source(tmp_path, monkeypatch, provider, replan, context_delivery):
    """Exercise the production preflight without a model or evaluator.

    A full-source fixture alone missed the original bug: the model must be sent
    the captured reader, while checkpoint selection still sees full context.
    """
    from benchmark.runtime import checkpoint

    fixture = make_progress_cli_fixture(tmp_path, provider, "advanced")
    enable_explore(fixture)
    with fixture["state"].open("a") as stream:
        stream.write("\n## Original additional requirements\nPreserve this final independent stop.\n")
    if not replan:
        fixture["index"].write_text("")
    wake = tmp_path / "wakes" / TURN
    wake.mkdir(parents=True)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({"trigger": "fresh_replan", "destination": str(tmp_path / "checkpoints"),
        "components": [{"id": "code", "source_path": str(tmp_path / "code")}], "point_metadata": {}}))
    executable = Path(sys.executable).with_name("loopx")
    env = {**os.environ, "LOOPX_USAGE_PING": "0", "LOOPX_CLI": str(executable),
        "LOOPX_CHECKPOINT_REQUEST": str(request), "LOOPX_WAKE_LOG_DIR": str(wake.parent),
        "LOOPX_PROJECT": str(fixture["project"]), "LOOPX_RUNTIME_ROOT": str(fixture["runtime"]),
        "LOOPX_REGISTRY": str(fixture["registry"]), "LOOPX_GOAL_ID": GOAL, "LOOPX_AGENT_ID": AGENT,
        "LOOPX_TURN_ENVELOPE": "0"}
    if context_delivery:
        native = tmp_path / "native-context"
        native.mkdir(mode=0o700)
        env.update(LOOPX_CONTEXT_DELIVERY="on", LOOPX_EXECUTION_MODE="heartbeat", LOOPX_CODEX_CONTEXT_DIR=str(native))
    else:
        env["LOOPX_CONTEXT_DELIVERY"] = "off"
    # This boundary has no native session to capture. Stop only the optional
    # artifact operation; real quota, selector and reader remain unmocked.
    monkeypatch.setattr("benchmark.runtime.checkpoint_continuation.restored_capture_gate",
        lambda *a, **k: {"capture_allowed": False, "reason": "synthetic_no_native_capture"})
    run, commands = checkpoint.subprocess.run, []
    def observe(command, **kwargs):
        commands.append(command)
        return run(command, **kwargs)
    monkeypatch.setattr(checkpoint.subprocess, "run", observe)
    receipt = {"turn_id": TURN, "mode": "heartbeat", "stage": "execute"}
    try:
        body = checkpoint.capture_before_replan(env, receipt, "original heartbeat instructions")
        assert len(commands) == 1 and "--turn-envelope" not in commands[0]
        source_path = wake / "checkpoint-start-guard.json"
        raw = source_path.read_bytes()
        source = json.loads(raw)
        assert body.endswith("original heartbeat instructions")
        if context_delivery:
            from loopx.control_plane.turn_driver.codex_context import codex_context_hook

            assert "--prepared-capture-reference" in commands[0] and "--defer-context-presentation" in commands[0]
            assert "--decision-output-root" not in commands[0]
            captured_dir = Path(commands[0][commands[0].index("--decision-output-dir") + 1])
            argv = shlex.split(body.split("```sh\n", 1)[1].split("\n```", 1)[0])
            original = Path(argv[argv.index("--capture-file") + 1])
            assert original == captured_dir / "decision.json" and original.is_relative_to(wake)
            assert original.read_bytes() == raw and str(source_path) not in body
            if replan:
                selection = source["interaction_contract"]["cli_channel"]["selection_command"]
                followup = shlex.split(selection["command_args_template"])
                assert followup[followup.index("--decision-output-root") + 1] == str(captured_dir.parent.resolve())
                assert followup[followup.index("--context-delivery") + 1] == "on"
                assert followup[followup.index("--codex-context-dir") + 1] == str(native)
                assert "--decision-output-dir" not in followup and "--prepared-capture-reference" not in followup
            assert not list(native.iterdir()), "Host preflight must not alter native continuity"
            session_id = "checkpoint-preflight-session"
            codex_context_hook(str(native), {"hook_event_name": "SessionStart", "source": "startup",
                "session_id": session_id, "cwd": str(fixture["project"])})
            env["CODEX_THREAD_ID"] = session_id
            projected = run(argv, cwd=fixture["project"], env=env, capture_output=True, text=True, timeout=60)
            assert projected.returncode == 0, projected.stdout
            presentation = reference_metadata_oracle(json.loads(projected.stdout))
            assert presentation["ok"] and presentation["mode"] == "full"
            assert presentation["target"]["capture_id"] == argv[argv.index("--capture-sha256") + 1]
            view = read_cli_policy_payload(projected.stdout, returncode=projected.returncode)
            assert original.read_bytes() == raw and source_path.read_bytes() == raw
            assert not any(read.get("source") == "goal_state" for read in
                view["interaction_contract"]["agent_channel"]["required_reads"])
            delivered = [row["content"] for row in view["interaction_contract"]["agent_channel"]
                ["work_context"]["sources"] if row.get("source") == "goal_state"]
            if replan:
                # This fixture has no bound work: the staged review owns the
                # original Goal read, not ordinary work-context delivery.
                core = source["autonomous_replan_obligation"]["replan_context"]["core_goal"]
                assert shlex.split(core["read_action"]) == ["cat", "--", str(fixture["state"].resolve())]
            else:
                assert len(delivered) == 1 and delivered[0]["full_source"] is True
                assert delivered[0]["text"] == fixture["state"].read_text()
        else:
            assert "--decision-output-root" in commands[0]
            view_path, = wake.glob("checkpoint-start-*/checkpoint-start-view.json")
            assert str(view_path) in body and str(source_path) not in body
            view = json.loads(view_path.read_bytes())
        assert source["heartbeat_receipt"]["turn_instance_id"] == TURN
        assert source["heartbeat_receipt"] == view["heartbeat_receipt"]
        assert json.dumps(source["quota"], sort_keys=True) == json.dumps(view["quota"], sort_keys=True)
        assert receipt["checkpoint"]["reason"] == "synthetic_no_native_capture"
        selection = view["interaction_contract"]["cli_channel"].get("selection_command")
        if selection:
            assert "--decision-output-root" in selection["command_args_template"]
        selector = checkpoint.effect_runtime_result("runtime.checkpoint_artifacts", {
            "action": "select_replan", "quota": source, "goal_id": GOAL, "agent_id": AGENT,
            "turn_instance_id": TURN}, large_local_snapshot=True)
        assert selector["capture"] is replan
        if not replan:
            assert "result_writeback_read" not in explore_source(view)["content"]["graph"]
            assert "replan_action_packet" not in view
            return
        assert source["autonomous_replan_obligation"]["replan_context"]["context_id"]
        staged_view = view if context_delivery else _turn_envelope_result("replan_cli_view", payload=view)
        assert "replan_context" not in staged_view["autonomous_replan_obligation"]
        packet = staged_view["replan_action_packet"]
        assert "planning_guidance" not in packet
        capture = Path(source["replan_read_path"])
        assert capture.read_bytes() == source_path.read_bytes()
        before = {key: fixture[key].read_bytes() for key in ("registry", "state", "index")}
        for stage in ("review", "writeback"):
            result = run(shlex.split(packet[stage]), cwd=fixture["project"], env=env,
                capture_output=True, text=True, timeout=60, check=True)
            read = json.loads(result.stdout)
            assert read["obligation_id"] == selector["obligation_id"]
            assert read["stage"] == stage
            if stage == "writeback":
                assert_explore_entry_and_writer(source, staged_view, read)
        assert {key: fixture[key].read_bytes() for key in before} == before
        assert capture.read_bytes() == source_path.read_bytes()
        assert len(commands) == 1  # Reads did not re-enter checkpoint preflight.
        if context_delivery:
            selected = shlex.split(selection["route_prefix"]) + followup
            selected[selected.index("{todo_id}")] = TODO
            result = run(selected, cwd=fixture["project"], env=env, capture_output=True, text=True, timeout=60)
            assert result.returncode == 0, result.stdout
            [next_capture] = set(captured_dir.parent.glob("*/decision.json")) - {capture}
            identity = json.loads(next_capture.read_bytes())["heartbeat_receipt"]["settlement_identity"]
            assert (identity["todo_id"], identity["turn_instance_id"]) == (TODO, TURN)
            assert capture.read_bytes() == source_path.read_bytes()
    finally:
        restart_effect_runtime(wait_for_exit=True)


@pytest.mark.parametrize("mode", ["off", "on"])
def test_review_routes_to_selection_before_the_bound_writer(tmp_path, monkeypatch, mode):
    tmp_path = tmp_path.resolve()
    fixture = make_progress_cli_fixture(tmp_path, "sqlite", "advanced")
    captures, native = tmp_path / "captures", tmp_path / "native"
    captures.mkdir(mode=0o700)
    native.mkdir(mode=0o700)
    pinned_cli = str(Path(sys.executable).with_name("loopx"))
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "on")

    def invoke(argv):
        return subprocess.run(argv, cwd=fixture["project"], capture_output=True, text=True, timeout=60)

    try:
        entry = call_progress_cli(fixture, "--cli-bin", pinned_cli, "quota", "should-run",
            "--codex-app", "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", TURN,
            "--context-delivery", mode, "--delta-delivery", "auto" if mode == "on" else "off",
            "--decision-output-root", str(captures),
            "--codex-context-dir", str(native), *(["--defer-context-presentation"] if mode == "on" else []))
        assert entry["interaction_contract"]["cli_channel"]["selection_required"] is True
        assert not entry["interaction_contract"]["cli_channel"].get("settlement_plan")
        review_argv = shlex.split(build_turn_envelope(entry)["replan_action_packet"]["review"])
        review = json.loads(invoke(review_argv).stdout)
        assert review["next"]["selection_required"] is True and "writeback" not in review["next"]
        selection = entry
        for key in review["next"]["selection_command_ref"].removeprefix("$.").split("."):
            selection = selection[key]
        selected = shlex.split(selection["route_prefix"]) + shlex.split(selection["command_args_template"])
        selected[selected.index("{todo_id}")] = TODO
        result = invoke(selected)
        assert result.returncode == 0, result.stdout
        view = json.loads(result.stdout)
        if mode == "on":
            assert view["schema_version"] == "context_capture_navigation_v1"
        else:
            assert view["selected_todo"]["todo_id"] == TODO
            assert view["decision"] == "autonomous_replan_required"

        # Follow the new observation. A recommendation on the initial capture
        # can already name the same Todo without owning this settlement.
        decisions = (json.loads(path.read_bytes()) for path in captures.glob("*/decision.json"))
        bound = next(item for item in decisions if item["interaction_contract"]["cli_channel"].get("settlement_plan"))
        bound_packet = _turn_envelope_result("replan_cli_view", payload=bound)["replan_action_packet"]
        bound_review = json.loads(invoke(shlex.split(bound_packet["review"])).stdout)
        assert bound_review["source_hash"] != review["source_hash"]
        writer = json.loads(invoke(shlex.split(bound_review["next"]["writeback"])).stdout)
        identity = writer["writeback"]["settlement_plan"]["identity"]
        assert (identity["todo_id"], identity["turn_instance_id"]) == (TODO, TURN)
    finally:
        restart_effect_runtime(wait_for_exit=True)


def test_review_retains_scoped_dependencies_and_unknown_outcomes():
    source = _quota_payload()
    source["replan_read_path"] = "/synthetic/decision.json"
    # These are canonical typed planning facts, never text classified as blockers.
    source["planning_horizon"] = {"items": [
        {"todo_id": "todo-report", "state": "waiting"},
        {"todo_id": "todo-implementation", "state": "runnable"},
    ], "relations": [{"from_todo_id": "todo-report", "to_todo_id": "todo-measurement", "kind": "depends_on"}]}
    context = source["autonomous_replan_obligation"]["replan_context"]
    context["decision_followthrough"] = {"recorded_progress_count": 21,
        "result_counts": {"advanced": 1, "blocked": 20, "unchanged": 0, "no_followup": 0, "exploration_exhausted": 0},
        "observations": [{"todo_id": "todo-report", "result_class": "blocked", "delivery_outcome": None}],
        "execution_and_goal_gain": "unknown"}
    envelope = build_turn_envelope(source)
    review = _turn_envelope_result("replan_view", payload=source, stage="review",
        source_hash=envelope["action_signature"]["source_decision_hash"])
    assert review["planning_horizon"] == source["planning_horizon"]
    assert review["decision_followthrough"]["observation_count"] == 21
    assert review["decision_followthrough"]["result_counts"]["advanced"] == 1
    assert review["decision_followthrough"]["execution_and_goal_gain"] == "unknown"
    assert "recommended_action" not in review  # No hardcoded pivot or automatic wait.


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_real_guard_capture_read_and_writeback_without_another_guard(tmp_path, provider):
    from loopx.control_plane.quota.turn_envelope import project_captured_replan_cli_view

    fixture = make_progress_cli_fixture(tmp_path, provider, "advanced")
    enable_explore(fixture)
    capture = tmp_path / "capture"
    host = ["--codex-app"]
    try:
        initial = call_progress_cli(fixture, "quota", "should-run", *host,
            "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", TURN)
        assert initial["decision"] == "autonomous_replan_required"
        # Exercise the emitted command verbatim even with a hostile ambient
        # PATH entry. The captured reader belongs to the originating checkout.
        pinned_cli = str(Path(sys.executable).with_name("loopx"))
        guard = call_progress_cli(fixture, "--cli-bin", pinned_cli, "quota", "should-run", *host,
            "--context-delivery", "off", "--goal-id", GOAL, "--agent-id", AGENT, "--turn-instance-id", TURN,
            "--todo-id", TODO, "--decision-output-dir", str(capture))
        source_path = capture / "decision.json"
        saved = source_path.read_bytes()
        source = json.loads(saved)
        # Verify the bound Complete Turn before reading its staged view.
        assert guard["schema_version"] == "loopx_turn_envelope_v1"
        assert guard["contract_binding"] == source["contract_binding"]
        assert guard["interaction_contract"]["cli_channel"] == source["interaction_contract"]["cli_channel"]
        entry = project_captured_replan_cli_view(source, captured_decision_path=str(source_path))
        capture_sha256 = json.loads(source_path.with_suffix(".reader.json").read_bytes())["sha256"]
        packet = entry["replan_action_packet"]
        # Unknown old/custom prose, different templates, ambiguous/missing
        # writers and missing capture must remain fully inline.
        for mutation in ("custom", "template", "duplicate", "missing", "capture"):
            changed = copy.deepcopy(source)
            graph = explore_source(changed)["content"]["graph"]
            step = next(row for row in changed["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"]
                if row["kind"] == "durable_writeback")
            attachment = next(row for row in step["optional_attachments"] if row["capability_id"] == "explore")
            if "result_writeback_guidance_ref" in graph and mutation != "capture":
                graph.pop("result_writeback_guidance_ref")
                graph["result_writeback_guidance"] = attachment["guidance"]
            if mutation == "custom":
                graph["result_writeback_guidance"] += " Stop before a new operation."
                attachment["guidance"] = graph["result_writeback_guidance"]
            elif mutation == "template":
                graph["result_attachment_template"]["input_revision"] = "different-revision"
            elif mutation == "duplicate":
                step["optional_attachments"].append(copy.deepcopy(attachment))
            elif mutation == "missing":
                step.pop("optional_attachments")
            else:
                changed.pop("replan_read_path")
            projected = _turn_envelope_result("replan_cli_view", payload=changed)
            assert explore_source(projected)["content"]["graph"] == graph
        entry_writeback = entry["interaction_contract"]["cli_channel"]
        assert entry_writeback["settlement_read_ref"] == "$.replan_action_packet.writeback"
        assert "settlement_plan" not in entry_writeback and "next_cli_actions" not in entry_writeback
        assert entry_writeback["settlement_identity"] == source["heartbeat_receipt"]["settlement_identity"]
        original_files = {key: fixture[key].read_bytes() for key in ("registry", "state", "index")}
        # Executable commands come from the production packet. Deliberately use
        # an absent registry: the reader must never collect state or re-admit.
        trap = tmp_path / "bin"
        trap.mkdir()
        (trap / "loopx").write_text("#!/bin/sh\nexit 73\n")
        (trap / "loopx").chmod(0o700)
        reader_fixture = {**fixture, "registry": tmp_path / "missing-registry.json"}
        def read(stage, expected_code=0, *, bind_capture=False):
            args = shlex.split(packet[stage])
            assert args[:3] == [pinned_cli, "--cli-bin", pinned_cli]
            if bind_capture:
                args.extend(("--capture-sha256", capture_sha256))
            result = subprocess.run([args[0], "--registry", str(reader_fixture["registry"]), *args[1:]],
                cwd=fixture["project"], env={**os.environ, "PATH": str(trap) + os.pathsep + os.environ["PATH"],
                    "LOOPX_USAGE_PING": "0"}, capture_output=True, text=True, timeout=60)
            assert result.returncode == expected_code, (result.stdout, result.stderr)
            return json.loads(result.stdout)
        review, writer = read("review"), read("writeback")
        assert_explore_entry_and_writer(source, entry, writer)
        assert writer["writeback"]["settlement_plan"] == source["interaction_contract"]["cli_channel"]["settlement_plan"]
        assert writer["settlement_command"].endswith(" --settle-turn")
        # The staged reader delivers planning facts from the original admission.
        expected_goal = source["autonomous_replan_obligation"]["replan_context"]["core_goal"]
        assert review["core_goal"] == expected_goal
        assert review["action_portfolio"] == source.get("action_portfolio")
        assert "core_goal" not in entry and "planning_horizon" not in entry
        assert entry.get("action_portfolio") == source.get("action_portfolio")
        assert review["context_id"] == writer["context_id"]
        assert review["obligation_id"] == source["replan_action_packet"]["obligation_id"]
        assert writer["writeback_contract"] == without_example(source["replan_action_packet"]["writeback_contract"], source)
        assert (capture / "decision.json").read_bytes() == saved
        assert {key: fixture[key].read_bytes() for key in original_files} == original_files
        assert not reader_fixture["registry"].exists()
        # Changed bytes cannot masquerade as the admitted observation.
        original_source = copy.deepcopy(source)
        for carrier, field, value in [
            ((), "goal_id", "another-goal"),
            (("agent_identity",), "agent_id", "another-agent"),
            (("heartbeat_receipt",), "turn_instance_id", "another-turn"),
            (("autonomous_replan_obligation", "replan_context"), "core_goal", {"objective": "Changed acceptance"}),
        ]:
            source = copy.deepcopy(original_source)
            target = source
            for key in carrier:
                target = target[key]
            target[field] = value
            (capture / "decision.json").write_text(json.dumps(source))
            rejected = read("review", expected_code=1, bind_capture=True)
            assert rejected["reason"] == "capture digest mismatch; restore the original capture, do not rerun admission"
        source_hash_error = read("review", expected_code=1)
        assert source_hash_error["reason"] == "complete Turn decision content integrity mismatch"
        source_path.write_bytes(saved)
        bound_review = read("review", bind_capture=True)
        writer_args = shlex.split(review["next"]["writeback"])
        assert shlex.split(bound_review.pop("next")["writeback"]) == [
            *writer_args[:-2], "--capture-sha256", capture_sha256, *writer_args[-2:],
        ]
        expected_review = copy.deepcopy({key: value for key, value in review.items() if key != "next"})
        captured_basis = original_source["autonomous_replan_obligation"]["replan_context"]["explore_basis"]
        bound_writer = read("writeback", bind_capture=True)
        explore_basis = bound_writer["stride_control"]["explore_basis"]
        assert explore_basis == {
            "availability": captured_basis["availability"],
            "revision": captured_basis["revision"],
            "read_action": bound_review["capabilities"]["explore"]["read_action"],
        }
        explore_args = shlex.split(explore_basis["read_action"])
        assert explore_args[explore_args.index("--capture-sha256") + 1] == capture_sha256
        assert explore_args[explore_args.index("--replan-stage") + 1] == "explore"
        detail = subprocess.run(explore_args, cwd=fixture["project"], capture_output=True,
            text=True, check=True, timeout=60)
        assert json.loads(detail.stdout)["explore_basis"] == captured_basis
        explore_read = expected_review.get("capabilities", {}).get("explore", {}).pop("read_action", None)
        if explore_read is not None:
            explore_args = shlex.split(explore_read)
            assert shlex.split(bound_review["capabilities"]["explore"].pop("read_action")) == [
                *explore_args[:-2], "--capture-sha256", capture_sha256, *explore_args[-2:],
            ]
        assert bound_review == expected_review
        # A valid next operation still reaches the existing writer and semantic gate.
        vision_path = tmp_path / "staged-vision.json"
        stride = copy.deepcopy(bound_writer["stride_control"]["minimal_example"])
        stride.pop("explore_review")
        vision = {
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "vision_patch_proposed",
            "vision_patch": {"acceptance_summary": "Retain the current validation acceptance and verify the next probe."},
            "path_delta": {
                "outcome": "replan",
                "prior_assumption": "The previous validation probe stalled without fresh evidence.",
                "observed_reality": "An independent validation probe produced current evidence.",
                "retained": ["Original validation acceptance criteria"],
                "evidence_refs": ["evidence-current"],
            },
            "stride_decision": stride,
        }
        refresh = [arg for idx, arg in enumerate(fixture["refresh"])
            if arg != "--vision-unchanged-reason" and (idx == 0 or fixture["refresh"][idx - 1] != "--vision-unchanged-reason")]
        vision_path.write_text(json.dumps(vision))
        refused = call_progress_cli(fixture, *refresh, "--agent-vision-json", str(vision_path), expected_code=1)
        assert refused["appended"] is False
        assert "Explore review requires the delivered evidence revision" in refused["error"]
        stride["explore_review"] = {
            "revision": explore_basis["revision"],
            "disposition": "no_applicable_evidence",
            "considered_refs": [],
            "reason": "No scoped comparison applies to this validation probe.",
        }
        vision_path.write_text(json.dumps(vision))
        result = call_progress_cli(fixture, *refresh, "--agent-vision-json", str(vision_path))
        assert result["autonomous_replan_ack"]["semantic_delta"]["accepted"] is True
    finally:
        restart_effect_runtime(wait_for_exit=True)


def _views(source):
    envelope = build_turn_envelope(source)
    params = {"payload": source, "source_hash": envelope["action_signature"]["source_decision_hash"]}
    return envelope, _turn_envelope_result("replan_view", **params, stage="review"), params


def test_complete_review_indexes_current_requirements_without_changing_historical_index(tmp_path):
    from replan_packet_fixture import populated_replan_source
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    source = populated_replan_source(tmp_path, acceptance=True)
    _, historical, _ = _views(source)
    complete = compose_turn_decision(source)
    _, current, params = _views(complete)
    originals = source["autonomous_replan_obligation"]["replan_context"]["core_goal"][
        "acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert len(current["acceptance_index"]["outcomes"]) == len(originals)
    assert all("requirement_states" not in row for row in historical["acceptance_index"]["outcomes"])
    for row, original in zip(current["acceptance_index"]["outcomes"], originals, strict=True):
        assert row["requirement_count"] == len(original["requirements"])
        assert sorted(key for group in row["requirement_states"] for key in group["requirement_ids"]) == sorted(
            requirement["id"] for requirement in original["requirements"])
        for field in ("owner_agent_id", "work"):
            if field in original:
                assert row[field] == original[field]
        detail = _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref=row["outcome_ref"])
        assert detail["outcome"] == original


def test_complete_review_shares_only_identical_acceptance_gap_hints(tmp_path):
    from replan_packet_fixture import populated_replan_source
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    source = populated_replan_source(tmp_path, acceptance=True)
    outcomes = source["autonomous_replan_obligation"]["replan_context"]["core_goal"][
        "acceptance_contract"]["outcome_requirements"]
    hint = "Verify the exact remaining criterion and preserve each approved outcome condition. " * 6
    gaps = [{
        "kind": "goal_outcome_uncovered", "outcome_id": f"outcome-{i}",
        "requirement_ids": [f"criterion-{i}"], "acceptance_summary": f"Acceptance check {i}",
        "resolution_hint": hint,
    } for i in range(9)]
    outcomes["acceptance_gaps"] = gaps
    original = copy.deepcopy(source)

    _, legacy, _ = _views(source)
    assert legacy["core_goal"]["outcome_requirements_index"]["acceptance_gaps"] == gaps

    complete = compose_turn_decision(source)
    _, review, params = _views(complete)
    index = review["core_goal"]["outcome_requirements_index"]
    assert index["shared_resolution_hint"] == hint
    assert [dict(row, resolution_hint=index["shared_resolution_hint"]) for row in index["acceptance_gaps"]] == gaps
    assert all("resolution_hint" not in row for row in index["acceptance_gaps"])
    assert index["outcome_refs"] == legacy["core_goal"]["outcome_requirements_index"]["outcome_refs"]
    assert json_bytes(legacy["core_goal"]) - json_bytes(review["core_goal"]) > 3 * 1024
    for ref, expected in zip(index["outcome_refs"], outcomes["outcomes"], strict=True):
        assert _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref=ref)["outcome"] == expected
    assert source == original

    for alternative in ("Keep this requirement waiting for its current dependency.", None):
        if alternative is None:
            gaps[-1].pop("resolution_hint")
        else:
            gaps[-1]["resolution_hint"] = alternative
        _, mixed, _ = _views(compose_turn_decision(source))
        mixed_index = mixed["core_goal"]["outcome_requirements_index"]
        assert "shared_resolution_hint" not in mixed_index
        assert mixed_index["acceptance_gaps"] == gaps
def test_bound_periodic_review_defers_only_independent_outcome_detail(tmp_path):
    from replan_packet_fixture import AGENT_ID, GOAL_ID, populated_replan_source
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    source = populated_replan_source(tmp_path, acceptance=True)
    obligation = source["autonomous_replan_obligation"]
    obligation["triggers"] = [{"kind": "periodic_review_due"}]
    contract = obligation["replan_context"]["core_goal"]["acceptance_contract"]
    selected = source["planning_horizon"]["work_items"][0]
    todo_id = selected["todo_id"]
    source["selected_todo"] = selected
    source["agent_id"] = AGENT_ID
    cli = source["interaction_contract"]["cli_channel"]
    cli["selection_required"] = False
    source["heartbeat_receipt"] = {"settlement_identity": {"todo_id": todo_id}}
    work = source["interaction_contract"]["agent_channel"].setdefault("work_context", {})
    navigation = {
        "schema_version": "outcome_context_navigation_v1",
        "goal_id": GOAL_ID, "agent_id": AGENT_ID, "todo_id": todo_id,
        "outcome_revision": contract["outcome_requirements"]["revision"],
        "provider_revision": "provider:fixture:1", "coverage_complete": True,
        "suggested_outcome_ids": ["outcome-0", "outcome-2"], "limitations": [],
    }
    work["sources"] = [{
        "source": "goal_acceptance",
        "content": {
            "status": "loaded", "provider_revision": "provider:fixture:1",
            "decision_read_from_provider": True, "legacy_fallback_used": False,
            "outcome_context": navigation, "goal_acceptance_contract": copy.deepcopy(contract),
        },
    }]
    _, scoped, params = _views(compose_turn_decision(source))
    original_rows = contract["outcome_requirements"]["outcomes"]
    scoped_rows = scoped["acceptance_index"]["outcomes"]
    assert len(scoped_rows) == len(original_rows)
    for row, original in zip(scoped_rows, original_rows, strict=True):
        detail = _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref=row["outcome_ref"])
        assert detail["outcome"] == original
        if row["id"] in navigation["suggested_outcome_ids"]:
            assert row["work"] == original["work"]
            assert [r["id"] for r in original["requirements"]] == row["requirement_states"][0]["requirement_ids"]
        else:
            assert "work" not in row and "requirement_states" not in row
            assert row["requirement_state_counts"] == [{
                "count": len(original["requirements"]), "status": "unverified", "planning_satisfied": False,
                "agent_review": {"conclusion": "unmet", "basis_current": True, "independently_verified": False},
            }]

    navigation["coverage_complete"] = False
    _, broad, _ = _views(compose_turn_decision(source))
    assert scoped["core_goal"] == broad["core_goal"]
    assert scoped["next"] != {"selection_required": True}
    assert [r["outcome_ref"] for r in scoped_rows] == [
        r["outcome_ref"] for r in broad["acceptance_index"]["outcomes"]]
    assert all("requirement_states" in r for r in broad["acceptance_index"]["outcomes"])
    assert json_bytes(scoped) < json_bytes(broad)

    navigation["coverage_complete"] = True
    navigation["provider_revision"] = "provider:fixture:stale"
    _, stale, _ = _views(compose_turn_decision(source))
    assert stale["acceptance_index"]["outcomes"] == broad["acceptance_index"]["outcomes"]
    assert "instruction" not in stale["acceptance_index"]

    navigation["provider_revision"] = "provider:fixture:1"
    obligation["triggers"].append({"kind": "typed_progress_repeat"})
    _, multiple, _ = _views(compose_turn_decision(source))
    assert multiple["acceptance_index"]["outcomes"] == broad["acceptance_index"]["outcomes"]
    assert "instruction" not in multiple["acceptance_index"]

    obligation["triggers"].pop()
    cli["selection_required"] = True
    _, unbound, _ = _views(compose_turn_decision(source))
    assert unbound["acceptance_index"]["outcomes"] == broad["acceptance_index"]["outcomes"]
    assert "instruction" not in unbound["acceptance_index"]

    cli["selection_required"] = False
    alternate = source["planning_horizon"]["core_goal"]["acceptance_contract"]
    alternate["outcome_requirements"]["outcomes"][1]["revision"] = 3
    _, ambiguous, _ = _views(compose_turn_decision(source))
    conflicts = [r for r in ambiguous["acceptance_index"]["outcomes"] if r["id"] == "outcome-1"]
    assert len(conflicts) == 2
    assert all("requirement_states" in r for r in ambiguous["acceptance_index"]["outcomes"])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_agent_gap_replan_reads_only_related_acceptance_detail(tmp_path, monkeypatch, provider):
    from test_replan_successor_guard_reentry import _fixture, GOAL as goal, AGENT as agent
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    peer = "different-agent"
    independent = ["independent", *(f"peer-export-{i}" for i in range(1, 10))]
    work = {"local": agent, "linked": peer, **dict.fromkeys(independent, peer)}
    todos = [
        {
            "todo_id": f"todo_{key}", "schema_version": "todo_item_v0", "role": "agent",
            "status": "blocked", "done": False, "archive_state": "active", "claimed_by": owner,
            "task_class": "advancement_task", "text": f"Validate the {key} export.",
            "source_section": "Agent Todo", "index": index,
            **({"successor_todo_ids": ["todo_linked"]} if key == "local" else {}),
        }
        for index, (key, owner) in enumerate(work.items(), start=1)
    ]
    call, _, _ = _fixture(tmp_path, monkeypatch, provider, later_vision=True,
                          future_monitor=False, initial_todos=todos)
    for key, owner in work.items():
        basis = call("goal-acceptance", "inspect", "--goal-id", goal)
        document = tmp_path / f"{key}.json"
        document.write_text(json.dumps({
            "outcome_id": key, "owner_agent_id": owner, "todo_ids": [f"todo_{key}"],
            "objective": f"Retain the {key} export.",
            "requirements": [{"id": f"{key}-verified-recovery-condition-{i}",
                              "description": f"Keep {key} requirement {i}."}
                             for i in range(20)],
            "source": {"ref": f"request:{key}", "summary": "Synthetic approval request."},
        }))
        call("goal-acceptance", "refine", "--goal-id", goal, "--agent-id", owner, "--execute",
             "--document", str(document), "--operation-id", f"declare-{key}",
             "--expected-provider-revision", basis["provider_revision"])

    capture = tmp_path / "capture"
    pinned_cli = str(Path(sys.executable).with_name("loopx"))
    try:
        call("--cli-bin", pinned_cli, "quota", "should-run", "--goal-id", goal, "--agent-id", agent,
             "--codex-app", "--turn-instance-id", "agent-gap-review", "--context-delivery", "on",
             "--decision-output-dir", str(capture))
        decision = capture / "decision.json"
        original_bytes = decision.read_bytes()
        source = json.loads(original_bytes)
        assert source["effective_action"] == "autonomous_replan_required"
        assert not source.get("selected_todo")
        assert any(t["kind"] == "goal_outcome_uncovered"
                   for t in source["autonomous_replan_obligation"]["triggers"])
        reads = _turn_envelope_result("replan_cli_view", payload=source)["replan_action_packet"]
        def read(command):
            return json.loads(subprocess.check_output(shlex.split(command), text=True))

        review = read(reads["review"])
        rows = {row["id"]: row for row in review["acceptance_index"]["outcomes"]}
        assert set(rows) == set(work)
        assert "requirement_states" in rows["local"] and "requirement_states" in rows["linked"]
        for key in independent:
            assert "work" not in rows[key]
            assert rows[key]["requirement_state_counts"] == [{
                "count": 20, "status": "unverified", "planning_satisfied": False,
            }]
        original = call("goal-acceptance", "inspect", "--goal-id", goal)
        outcome = next(o for o in original["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
                       if o["id"] == "independent")
        detail = review["acceptance_index"]["read_action_template"].replace(
            "{outcome_ref}", rows["independent"]["outcome_ref"])
        assert read(detail)["outcome"] == outcome
        wrong = subprocess.run(shlex.split(detail.replace(rows["independent"]["outcome_ref"], "sha256:" + "0" * 64)),
                               capture_output=True, text=True, check=False)
        assert wrong.returncode != 0
        assert "exact captured outcome reference" in wrong.stdout
        assert read(reads["review"]) == review
        assert decision.read_bytes() == original_bytes

        for mismatch in ("missing_navigation", "stale_provider", "unknown_relations", "mixed_scope", "wrong_turn"):
            changed = {key: copy.deepcopy(value) for key, value in source.items()
                       if key not in ("schema_version", "contract_binding")}
            sources = changed["interaction_contract"]["agent_channel"]["work_context"]["sources"]
            metadata = next(row["content"] for row in sources if row.get("source") == "goal_acceptance")
            if mismatch == "missing_navigation":
                metadata.pop("outcome_context")
            elif mismatch == "stale_provider":
                metadata["outcome_context"]["provider_revision"] = "stale"
            elif mismatch == "unknown_relations":
                metadata["outcome_context"]["coverage_complete"] = False
            elif mismatch == "mixed_scope":
                changed["autonomous_replan_obligation"]["triggers"].append({"kind": "periodic_review_due"})
            else:
                changed["heartbeat_receipt"]["turn_instance_id"] = "different-turn"
            _, broad, _ = _views(compose_turn_decision(changed))
            full_rows = {row["id"]: row for row in broad["acceptance_index"]["outcomes"]}
            assert full_rows["independent"]["outcome_ref"] == rows["independent"]["outcome_ref"]
            assert all("requirement_states" in row for row in full_rows.values()), mismatch
    finally:
        restart_effect_runtime(wait_for_exit=True)


def test_populated_history_and_cumulative_acceptance_have_separate_budgets(tmp_path):
    from replan_packet_fixture import populated_replan_source

    base = populated_replan_source(tmp_path / "base")
    envelope, review, _ = _views(base)
    context = base["autonomous_replan_obligation"]["replan_context"]
    assert context["evidence_count"] == 1500 and len(context["evidence"]) == 24
    assert context["from_full_index"] is True
    assert {row["planning_state"] for row in review["planning_horizon"]["work_items"]} == {"selected", "waiting", "runnable"}
    assert context["coverage_truncated"] and context["evidence_truncated"]
    assert review["decision_followthrough"]["observation_count"] == 21
    assert review["decision_followthrough"]["omitted_observation_count"] == 15
    assert sum(review["decision_followthrough"]["result_counts"].values()) == 21
    assert review["decision_followthrough"]["result_counts"]["advanced"] < 21
    no_planning = copy.deepcopy(base)
    no_planning.pop("planning_horizon")
    no_planning.pop("action_portfolio")
    _, history_review, _ = _views(no_planning)
    # The previously omitted, opt-in advice earns a separate bounded allocation.
    # Keep the full allowance for history and its existing decision evidence.
    history_facts = {key: value for key, value in history_review.items() if key != "decision_value_review"}
    assert json_bytes(history_facts) <= 16 * 1024
    advice = history_review["decision_value_review"]
    assert advice == base["replan_action_packet"]["stride_control"]["decision_value_review"]
    assert 0 < json_bytes(history_review) - json_bytes(history_facts) <= 2600
    assert 0 < json_bytes(review) - json_bytes(history_review) <= 8 * 1024
    assert json_bytes(envelope["replan_action_packet"]) <= 2 * 1024

    large = populated_replan_source(tmp_path / "acceptance", acceptance=True)
    large_envelope, expanded, params = _views(large)
    # Assert the complete emitted envelope too: moving the payload into a second
    # hot carrier would satisfy a packet-only budget while defeating the fix.
    # The Goal itself is replayed each Turn. Only cumulative outcome detail is
    # indexed; it must not become a second 200 KiB inline carrier.
    assert 0 < json_bytes(large_envelope) - json_bytes(envelope) <= 4 * 1024
    assert large_envelope["action"]["core_goal"]["objective"] == base["autonomous_replan_obligation"]["replan_context"]["core_goal"]["objective"]
    assert large_envelope["action"]["planning_horizon"]["core_goal_ref"] == "$.action.core_goal"
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
    authority = extract_turn_authority({"turn_envelope": large_envelope})
    assert not {"core_goal", "planning_horizon", "acceptance_index"} & authority.keys()
    assert authority["replan_action_packet"]["review"]
    assert expanded["core_goal"] == large_envelope["action"]["core_goal"]
    assert large_envelope["action"]["planning_horizon"]["core_goal_ref"] == "$.action.core_goal"
    original = large["autonomous_replan_obligation"]["replan_context"]["core_goal"]
    assert json_bytes(original) > 200 * 1024
    assert expanded["planning_horizon"]["core_goal_ref"] == "$.core_goal"
    index = expanded["acceptance_index"]
    assert len(index["outcomes"]) == 24
    # Cumulative acceptance earns its own index allocation; it cannot spend the
    # generic review allowance by duplicating entire historical reviews.
    assert 0 < json_bytes(expanded) - json_bytes(review) <= 12 * 1024
    originals = original["acceptance_contract"]["outcome_requirements"]["outcomes"]
    for row, outcome in zip(index["outcomes"], originals, strict=True):
        read = _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref=row["outcome_ref"])
        assert read["outcome"] == outcome
        assert row["requirement_count"] == len(outcome["requirements"])
    # A different source revision with the same outcome id must remain visible.
    large["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"][0]["revision"] = 3
    _, revised, params = _views(large)
    same_id = [row for row in revised["acceptance_index"]["outcomes"] if row["id"] == "outcome-0"]
    assert len(same_id) == 2 and same_id[0]["outcome_ref"] != same_id[1]["outcome_ref"]
    with pytest.raises(EffectRuntimeRejected, match="exact captured outcome reference"):
        _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref="missing")


def test_summary_acceptance_uses_lossless_captured_index_after_cli_compaction(tmp_path):
    from replan_packet_fixture import populated_replan_source
    from loopx.control_plane.quota.cli_projection import compact_quota_should_run_cli_payload

    source = populated_replan_source(tmp_path, acceptance=True)
    contract = source["autonomous_replan_obligation"]["replan_context"]["core_goal"]["acceptance_contract"]
    summary = {"goal_acceptance_contract": copy.deepcopy(contract), "total": 7,
               "completed": 2, "selected_todo_id": "todo_independent"}
    source["agent_todo_summary"] = summary
    original = copy.deepcopy(source)
    projected = _turn_envelope_result("replan_cli_view", payload=source)
    cli = compact_quota_should_run_cli_payload(projected)
    delivered = cli["agent_todo_summary"]
    assert {key: delivered[key] for key in ("total", "completed", "selected_todo_id")} == {
        key: summary[key] for key in ("total", "completed", "selected_todo_id")}
    assert delivered["goal_acceptance_contract"] == {}
    index = delivered["outcome_requirements_index"]
    assert {key: value for key, value in index.items() if key != "outcome_refs"} == {
        key: value for key, value in contract["outcome_requirements"].items() if key != "outcomes"}
    _, review, params = _views(source)
    assert index["outcome_refs"] == [row["outcome_ref"] for row in review["acceptance_index"]["outcomes"]]
    for ref, outcome in zip(index["outcome_refs"], contract["outcome_requirements"]["outcomes"], strict=True):
        assert _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref=ref)["outcome"] == outcome
    assert json_bytes(summary) - json_bytes(delivered) > 200 * 1024
    assert source == original
    # Same IDs are insufficient: changed facts and existing indices stay inline.
    changed = copy.deepcopy(source)
    changed["agent_todo_summary"]["goal_acceptance_contract"]["outcome_requirements"]["revision"] += 1
    assert _turn_envelope_result("replan_cli_view", payload=changed)["agent_todo_summary"] == changed["agent_todo_summary"]
    changed = copy.deepcopy(source)
    changed["agent_todo_summary"]["outcome_requirements_index"] = {"revision": "other"}
    assert _turn_envelope_result("replan_cli_view", payload=changed)["agent_todo_summary"] == changed["agent_todo_summary"]
    source.pop("replan_read_path")
    assert _turn_envelope_result("replan_cli_view", payload=source) == source


def test_large_acceptance_is_not_repeated_in_cli_or_envelope_work_context(tmp_path):
    from replan_packet_fixture import populated_replan_source

    source = populated_replan_source(tmp_path, acceptance=True)
    contract = source["autonomous_replan_obligation"]["replan_context"]["core_goal"]["acceptance_contract"]
    other = copy.deepcopy(contract)
    other["outcome_requirements"]["revision"] += 1
    sources = [{"source": "goal_acceptance", "content": {"status": "loaded", "provider_revision": "fixture:1",
        "goal_acceptance_contract": value}} for value in (contract, other)]
    work = {"complete": True, "sources": sources}
    source["interaction_contract"]["agent_channel"]["work_context"] = work
    original = copy.deepcopy(source)
    cli = _turn_envelope_result("replan_cli_view", payload=source)
    envelope = build_turn_envelope(source)
    for delivered in (cli["interaction_contract"]["agent_channel"]["work_context"], envelope["work_context"]):
        matched, different = delivered["sources"]
        assert matched["content"] == {"status": "loaded", "provider_revision": "fixture:1",
            "context_read": cli["replan_action_packet"]["review"]}
        assert different == sources[1]  # Another revision is not covered by this reader.
        assert json_bytes(work) - json_bytes(delivered) > 200 * 1024
    assert source == original
    _, review, params = _views(source)
    rows = review["acceptance_index"]["outcomes"]
    for row, outcome in zip(rows, contract["outcome_requirements"]["outcomes"], strict=True):
        assert _turn_envelope_result("replan_view", **params, stage="acceptance", outcome_ref=row["outcome_ref"])["outcome"] == outcome
    # The ordinary quota owner can reference its identical inline acceptance.
    # Index it before deferring that source so the horizon cannot dangle.
    horizon_core = source["planning_horizon"]["core_goal"]
    horizon_core.pop("acceptance_contract")
    horizon_core["acceptance_contract_ref"] = "$.interaction_contract.agent_channel.work_context.sources[0].content.goal_acceptance_contract"
    ref_entry = build_turn_envelope(source)
    assert ref_entry["action"]["planning_horizon"]["core_goal_ref"] == "$.action.core_goal"
    horizon_core["acceptance_contract_ref"] = "$.interaction_contract.agent_channel.work_context.sources[9].content.goal_acceptance_contract"
    with pytest.raises(EffectRuntimeRejected, match="complete inline work context"):
        build_turn_envelope(source)


def test_staged_entry_replays_goal_and_changed_horizon_with_existing_delta_owner(tmp_path):
    from loopx.control_plane.quota.turn_envelope import project_captured_replan_cli_view
    from replan_packet_fixture import populated_replan_source

    source = populated_replan_source(tmp_path, acceptance=True)
    source["measurements"] = [1.0, -0.0, 9007199254740993]
    entry = project_captured_replan_cli_view(source)
    assert json.dumps(entry["measurements"]) == json.dumps(source["measurements"])
    assert entry["action_portfolio"] == source["action_portfolio"]
    scope = {"goal_id": source["goal_id"], "agent_id": source["agent_identity"]["agent_id"],
        "session_id": "synthetic-session", "context_epoch": "one"}
    full = prepare_context_delivery(entry, scope=scope, capture_id="entry-a", surface="quota_packet")
    for changed in (False, True):
        current = copy.deepcopy(source)
        if changed:
            current["planning_horizon"]["work_items"][0].update(priority="P0", successor_todo_ids=["todo-new-dependency"])
        value = project_captured_replan_cli_view(current)
        candidate = prepare_context_delivery(value, scope=scope, capture_id="entry-b", surface="quota_packet",
            baseline=full, retained={"complete": True, "target": full["target"]})
        # Even without native delta, the entry has one immutable reader rather
        # than a second planning body. A changed dependency changes that reader's
        # source hash, so retention cannot silently reuse the preceding facts.
        assert "core_goal" not in value and "planning_horizon" not in value
        _, review, _ = _views(current)
        assert review["core_goal"]["objective"] == current["autonomous_replan_obligation"]["replan_context"]["core_goal"]["objective"]
        if changed:
            assert value["replan_action_packet"]["review"] != entry["replan_action_packet"]["review"]
            assert review["planning_horizon"]["work_items"][0]["successor_todo_ids"] == ["todo-new-dependency"]
        recovery = prepare_context_delivery(value, scope=scope, capture_id="entry-b", surface="quota_packet")
        assert restore_context_delivery(candidate, baseline=full, current=recovery)["context"] == value
        assert restore_context_delivery(candidate, baseline=None, current=recovery)["context"] == value
        reset = prepare_context_delivery(value, scope={**scope, "context_epoch": "two"}, capture_id="entry-b",
            surface="quota_packet", baseline=full, retained={"complete": True, "target": full["target"]})
        assert reset["mode"] == "full" and reset["context"] == value
    # Feature absent, settlement-only and a higher-priority governed intent do
    # not enter the staged replan lens merely because an old packet is present.
    for patch in ({"replan_read_path": None}, {"ok": False},
                  {"effective_action": "governed_capability_intent"},
                  {"replan_action_packet": {**source["replan_action_packet"], "settlement_only": True}}):
        legacy = {**source, **patch}
        assert project_captured_replan_cli_view(legacy) == legacy


def test_native_reader_keeps_its_installation_across_acceptance_and_writeback(tmp_path, monkeypatch):
    from loopx.command_invocation import current_loopx_cli_argv
    from loopx.control_plane.quota.turn_envelope import bind_turn_decision_capture
    from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt

    release_root = Path(__file__).resolve().parents[2]
    release_cli = release_root / "scripts" / "loopx"
    stale_root = tmp_path / "stale-system-module"
    stale_package = stale_root / "loopx"
    stale_package.mkdir(parents=True)
    (stale_package / "__init__.py").write_text("")
    (stale_package / "entrypoint.py").write_text(
        "raise SystemExit('stale system LoopX must not handle captured readers')\n"
    )
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(release_root))
    monkeypatch.setenv("PYTHONPATH", str(stale_root))

    source = _quota_payload()
    outcome = {"id": "original-outcome", "objective": "Deliver the original accepted artifact.",
        "requirements": [{"id": "original-stop", "description": "Stop before publication."}]}
    source["autonomous_replan_obligation"]["replan_context"]["core_goal"]["acceptance_contract"] = {
        "outcome_requirements": {"revision": 1, "outcomes": [outcome]}}
    capture = tmp_path / "native.json"
    write_decision_capture(capture, source)
    original = capture.read_bytes()
    envelope = build_turn_envelope(source)
    args = {"captured_decision_path": str(capture), "turn_instance_id": "original-native-turn", "turn_key": "sha256:" + "0" * 64}
    legacy = bind_turn_decision_capture(source, envelope, **args)
    assert "read autonomous_replan_obligation.replan_context" in render_prompt(extract_turn_authority({"turn_envelope": legacy}))
    reader_argv = current_loopx_cli_argv()
    assert reader_argv == [str(release_cli), "--cli-bin", str(release_cli)]
    bound = bind_turn_decision_capture(source, envelope, **args, reader_argv=reader_argv)
    authority = extract_turn_authority({"turn_envelope": bound})
    trap = tmp_path / "bin"
    trap.mkdir()
    (trap / "loopx").write_text("#!/bin/sh\nexit 73\n")
    (trap / "loopx").chmod(0o700)
    monkeypatch.setenv("PATH", str(trap) + os.pathsep + os.environ["PATH"])
    def read(command):
        result = subprocess.run(shlex.split(command), cwd=tmp_path, capture_output=True, text=True, check=True)
        return json.loads(result.stdout)
    review = read(authority["replan_action_packet"]["review"])
    assert review["decision_value_review"] == source["replan_action_packet"]["stride_control"]["decision_value_review"]
    index = review["acceptance_index"]
    acceptance = read(index["read_action_template"].replace("{outcome_ref}", index["outcomes"][0]["outcome_ref"]))
    assert acceptance["outcome"] == outcome
    assert read(review["next"]["writeback"])["context_id"] == review["context_id"]
    assert bind_turn_decision_capture(source, bound, **args)["detail_ref"] == bound["detail_ref"]
    assert bound["action_signature"] == envelope["action_signature"]
    assert capture.read_bytes() == original and not (tmp_path / "registry.json").exists()


def test_explore_uses_its_own_incremental_budget_and_real_result_log(tmp_path):
    from replan_packet_fixture import populated_explore_context, populated_replan_source

    explore = populated_explore_context(tmp_path)
    assert explore["ok"] and explore["graph_enabled"]
    base = populated_replan_source(tmp_path / "base")
    enabled = populated_replan_source(tmp_path / "enabled", explore_context=explore)
    base_envelope, base_review, _ = _views(base)
    envelope, review, params = _views(enabled)
    assert "capabilities" not in base_review
    # Optional capability context must not inflate the shared hot packet.
    assert json_bytes(envelope["replan_action_packet"]) - json_bytes(base_envelope["replan_action_packet"]) <= 128
    assert 0 < json_bytes(review) - json_bytes(base_review) <= 768
    detail = _turn_envelope_result("replan_view", **params, stage="explore")
    basis = enabled["autonomous_replan_obligation"]["replan_context"]["explore_basis"]
    assert detail["explore_basis"] == basis
    assert basis["availability"] == "available" and basis["finding_refs"]
    assert basis["result_page"]["total"] > len(basis["finding_refs"])
    assert json_bytes(detail) <= 8 * 1024
    # Execute the capability reader through the shipped CLI as well as its TS owner.
    captured = tmp_path / "explore-decision.json"
    enabled["replan_read_path"] = str(captured)
    captured.write_text(json.dumps(enabled))
    _, cli_review, _ = _views(enabled)
    command = shlex.split(cli_review["capabilities"]["explore"]["read_action"])
    reader_fixture = {"registry": tmp_path / "absent.json", "runtime": tmp_path / "absent-runtime", "project": tmp_path}
    cli_detail = call_progress_cli(reader_fixture, *command[3:])
    assert cli_detail["explore_basis"] == basis
    assert {row["status"] for row in basis["finding_refs"]} >= {"confirmed", "refuted"}
    writer_command = shlex.split(cli_review["next"]["writeback"])
    writer = call_progress_cli(reader_fixture, *writer_command[3:])
    assert writer["stride_control"]["reference_context_id"] == review["context_id"]
    control = writer["stride_control"]
    example = control["minimal_example"]
    assert set(control["required_fields"]) <= example.keys()
    assert set(example["previous_review"]) == {
        "reference_decision_ref", "adoption", "information_gain", "goal_gain", "evidence_refs", "lesson",
    }
    assert example["previous_review"]["reference_decision_ref"] == control["previous_decision_ref"]
    assert example["previous_review"]["adoption"] == "unknown"
    assert example["previous_review"]["information_gain"] == "new_evidence"
    assert example["previous_review"]["goal_gain"] == "unknown"
    assert example["previous_review"]["evidence_refs"]
    assert set(example["explore_review"]) >= {"revision", "disposition", "considered_refs", "reason"}
    assert example["explore_review"]["revision"] == basis["revision"]
    basis_ref = control["explore_basis"]
    assert set(basis_ref) == {"availability", "revision", "read_action"}
    assert basis_ref["availability"] == basis["availability"]
    assert basis_ref["revision"] == basis["revision"]
    explore_args = shlex.split(basis_ref["read_action"])
    assert explore_args[explore_args.index("quota"):] == command[command.index("quota"):]
    assert example["explore_review"]["considered_refs"] == []
    assert json_bytes(writer) <= 16 * 1024


def test_historical_replan_reader_keeps_unicode_capture_hash(tmp_path):
    from hashlib import sha256

    source = {
        "ok": True, "goal_id": "fixture-goal", "agent_id": "fixture-agent",
        "replan_action_packet": {"obligation_id": "fixture-replan"},
        "autonomous_replan_obligation": {"replan_context": {
            "obligation_id": "fixture-replan",
            "core_goal": {"future_fields": {
                "\U00010000": "Supplementary", "\ue000": "BMP", "a\u00e9": "Prefix", "a": "ASCII",
            }},
        }},
    }
    capture = tmp_path / "decision.json"
    original = json.dumps(source, ensure_ascii=False, indent=2).encode()
    capture.write_bytes(original)
    # Python sorts Unicode code points, independently of JS's UTF-16 default.
    canonical = json.dumps(source, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    digest = f"sha256:{sha256(canonical).hexdigest()}"
    result = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--format", "json", "quota", "replan-view",
        "--decision-file", str(capture), "--source-hash", digest, "--replan-stage", "review"],
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout
    review = json.loads(result.stdout)
    assert review["source_hash"] == digest
    assert review["core_goal"] == source["autonomous_replan_obligation"]["replan_context"]["core_goal"]
    writer = shlex.split(review["next"]["writeback"])
    assert writer[writer.index("--source-hash") + 1] == digest
    assert capture.read_bytes() == original


def test_replan_reader_rejects_replaced_entries_and_recovers_original(tmp_path):
    source = _quota_payload()
    original = tmp_path / "decision.json"
    original.write_text(json.dumps(source), encoding="utf-8")
    digest = build_turn_envelope(source)["action_signature"]["source_decision_hash"]
    command = [str(Path(sys.executable).with_name("loopx")), "--format", "json", "quota", "replan-view",
               "--decision-file", str(original), "--source-hash", digest, "--replan-stage", "review"]

    def read():
        result = subprocess.run(command, capture_output=True, text=True, timeout=15)
        return result.returncode, json.loads(result.stdout)

    code, review = read()
    assert code == 0 and review["ok"]
    saved = original.rename(tmp_path / "saved.json")
    original.symlink_to(saved)
    code, rejected = read()
    assert code == 1 and rejected["ok"] is False
    original.unlink()
    if hasattr(os, "mkfifo"):
        os.mkfifo(original)
        code, rejected = read()
        assert code == 1 and rejected["ok"] is False
        original.unlink()
    saved.rename(original)
    assert read() == (0, review)


@pytest.mark.parametrize(
    "provider,wide",
    [("file", "m"), ("sqlite", "汉")],
    ids=["file-ascii", "sqlite-cjk"],
)
def test_measurement_groups_keep_bounded_replan_detail_and_reachable_remainder(tmp_path, provider, wide):
    from loopx.capabilities.explore.result_log import (
        append_explore_result_event, build_explore_finding_event, build_explore_node_event,
        explore_result_log_path,
    )
    fixture = make_progress_cli_fixture(tmp_path, provider, "advanced")
    enable_explore(fixture)
    log = explore_result_log_path(fixture["runtime"], GOAL)
    append_explore_result_event(log, build_explore_node_event(goal_id=GOAL, agent_id=AGENT,
        node_id="question-measurement", node_kind="question", title="Does this candidate improve the outcome?"))
    measurements = [dict(metric=f"metric-{i}-" + wide * 68, unit=wide * 40, value=2 * i + (1 if candidate == "a" else 2),
        higher_is_better=True, comparison_scope="validation:" + "s" * 110,
        input_revision=wide * 160, evaluation_ref="evaluator:" + "e" * 118,
        candidate_ref=f"candidate:{candidate}-" + "c" * 115, evidence_ref=f"result:{i}-{candidate}-" + "r" * 113,
        ) for i in range(5) for candidate in (("a", "b") if i < 3 else ("a",))]
    append_explore_result_event(log, build_explore_finding_event(goal_id=GOAL, agent_id=AGENT,
        node_id="question-measurement", finding_id="finding-measurements", title="Five distinct measurements",
        summary="Retain the full scoped observations.", evidence_refs=[r["evidence_ref"] for r in measurements],
        measurements=measurements, tags=["writeback-result"]))
    captured = tmp_path / "captured"
    try:
        call_progress_cli(fixture, "quota", "should-run", "--codex-app", "--goal-id", GOAL,
            "--agent-id", AGENT, "--todo-id", TODO, "--turn-instance-id", TURN,
            "--decision-output-dir", str(captured), "--context-delivery", "on", "--delta-delivery", "off")
        original = (captured / "decision.json").read_bytes()
        source = json.loads(original)
        graph = explore_source(source)["content"]["graph"]
        assert len(graph["measurement_feedback"]) == 3
        assert graph["measurement_feedback_page"]["remaining"] == 2
        assert graph["result_page"]["next_command"] is None
        envelope = build_turn_envelope(source, captured_decision_path=str(captured / "decision.json"))
        command = shlex.split(envelope["replan_action_packet"]["review"])
        review = call_progress_cli(fixture, *command[command.index("quota"):])
        command = shlex.split(review["capabilities"]["explore"]["read_action"])
        detail = call_progress_cli(fixture, *command[command.index("quota"):])
        basis = detail["explore_basis"]
        print(json.dumps({"provider": provider, "detail_bytes": json_bytes(detail),
            "omitted": basis.get("omitted_measurement_feedback"),
            "measurement_page": basis.get("measurement_feedback_page")}), flush=True)
        assert json_bytes(detail) <= 8 * 1024
        assert basis["measurement_feedback"][0]["best"]["value"] == 2
        assert basis["measurement_feedback"][0]["latest"]["value"] == 2
        page = basis["measurement_feedback_page"]
        assert page["revision"] == graph["measurement_feedback_page"]["revision"]
        command = page["next_command"]
        remainder = call_progress_cli(fixture, *command[command.index("explore"):])["graph"]
        assert len(remainder["measurement_feedback"]) == 2
        assert {r["metric"] for r in graph["measurement_feedback"] + remainder["measurement_feedback"]} == {r["metric"] for r in measurements}
        assert (captured / "decision.json").read_bytes() == original
        # Full provenance stays on the original node reader; the summary does
        # not silently turn its shorter points into a new evidence source.
        node_command = basis["result_page"]["node_command_template"]
        node_command = ["question-measurement" if item == "<node-id>" else item for item in node_command]
        complete = call_progress_cli(fixture, *node_command[node_command.index("explore"):])["graph"]
        assert complete["measurement_feedback"][0]["latest"]["measurement"]["evidence_ref"] in {r["evidence_ref"] for r in measurements}
        append_explore_result_event(log, build_explore_finding_event(goal_id=GOAL, agent_id=AGENT,
            node_id="question-measurement", finding_id="finding-changed", title="Changed evidence",
            summary="Restart the source-bound read.", evidence_refs=["result:changed"], tags=["writeback-result"]))
        stale = call_progress_cli(fixture, *command[command.index("explore"):], expected_code=1)
        assert "Explore evidence changed" in json.dumps(stale)
    finally:
        restart_effect_runtime()


@pytest.mark.parametrize("stride_format", ["v3", "v2"])
def test_native_first_read_discovers_and_settles_compact_stride_v3_and_v2(
    tmp_path: Path, stride_format: str,
) -> None:
    fixture = make_progress_cli_fixture(tmp_path, "sqlite", "advanced")
    captured = tmp_path / "captured"
    try:
        nav = call_progress_cli(
            fixture, "quota", "should-run", "--codex-app", "--goal-id", GOAL,
            "--agent-id", AGENT, "--todo-id", TODO, "--turn-instance-id", TURN,
            "--include-detail", "vision", "--decision-output-dir", str(captured),
            "--context-delivery", "on", "--delta-delivery", "off",
        )
        assert nav.get("schema_version") == "context_capture_navigation_v1", nav
        pages = bytearray()
        page_count = 0
        cmd = shlex.split(nav["first_read_command"])
        while True:
            page = call_progress_cli(fixture, *cmd[cmd.index("quota"):])
            assert page["offset"] == len(pages)
            pages.extend(page["content"].encode("utf-8"))
            page_count += 1
            if page["eof"]:
                break
            cmd = shlex.split(page["next_command"])
        selected = {row["pointer"]: row["value"] for row in json.loads(pages)["selections"]}
        compact_authoring = selected["/replan_action_packet/stride_control/compact_authoring"]
        assert "/replan_action_packet/stride_control/minimal_example" not in selected
        assert "/replan_action_packet/stride_control/required_fields" not in selected
        assert compact_authoring["schema_version"] == "stride_decision_v3"
        assert "strategy_version" not in compact_authoring["required_fields"]
        assert compact_authoring["axis_limit"] == 160
        assert compact_authoring["required_probe_fields"] == ["scope", "minimum_evidence"]

        if stride_format == "v3":
            stride_decision = copy.deepcopy(compact_authoring["minimal_example"])
        else:
            detail_cmd = shlex.split(
                nav["recovery"]["command"] + " --select /replan_action_packet/stride_control/minimal_example"
            )
            detail_page = call_progress_cli(fixture, *detail_cmd[detail_cmd.index("quota"):])
            v2_example = json.loads(detail_page["content"])["selections"][0]["value"]
            assert v2_example["schema_version"] == "stride_decision_v2"
            stride_decision = copy.deepcopy(v2_example)
        vision_file = tmp_path / "vision.json"
        vision_file.write_text(
            json.dumps({
                "schema_version": "goal_vision_replan_contract_v0",
                "state": "vision_patch_proposed",
                "vision_patch": {
                    "acceptance_summary": f"Native first-read settlement using {stride_format}.",
                },
                "path_delta": {
                    "outcome": "continue",
                    "prior_assumption": "Initial bounded path stays valid.",
                    "observed_reality": "Observed progress confirms continuation.",
                    "retained": ["Keep bounded active path."],
                    "evidence_refs": ["evidence:first-read-stride"],
                },
                "todo_delta": [f"retain:{TODO}"],
                "stride_decision": stride_decision,
            }),
            encoding="utf-8",
        )
        actions = selected["/interaction_contract/cli_channel/next_cli_actions"]
        refresh_cmd = shlex.split(
            actions[0].replace(
                "<path-to-evidence-linked-goal-vision-replan-contract-v0.json>",
                str(vision_file),
            )
        )
        refreshed = call_progress_cli(fixture, *refresh_cmd[refresh_cmd.index("refresh-state"):])
        assert refreshed["ok"] is True, refreshed
        persisted_stride = refreshed["agent_vision"]["stride_decision"]
        assert persisted_stride["schema_version"] == (
            "stride_decision_v3" if stride_format == "v3" else "stride_decision_v2"
        )
        assert persisted_stride["strategy_version"] == "evidence_conditioned_v1"
        spend_cmd = shlex.split(actions[1])
        spent = call_progress_cli(fixture, *spend_cmd[spend_cmd.index("quota"):])
        assert spent["ok"] is True, spent
    finally:
        restart_effect_runtime()
