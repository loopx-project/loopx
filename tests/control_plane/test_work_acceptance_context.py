"""Selected work retains the complete Goal basis without a second task inventory."""
from __future__ import annotations

from copy import deepcopy
import contextlib
import io
import json
import shlex
import subprocess
import sys

import pytest

from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from test_goal_acceptance_cli import acceptance_goal as acceptance_goal
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.goals.acceptance import inspect_goal_acceptance
from loopx.control_plane.testing.canary_harness import run_json_cli_result, write_fixture_registry
from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
from loopx.control_plane.turn_driver.decision_capture import read_context_capture_file
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.work_items.context_readback import _source_content
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="work-acceptance-context-"):
        yield


def _recording_host(tmp_path):
    runner = tmp_path / "runner.py"
    runner.write_text("import json\nfrom pathlib import Path\n"
        "def run_dsh_turn(*, prompt, workspace, **kwargs):\n"
        "    Path(workspace, 'received.txt').write_text(prompt)\n"
        "    return json.dumps({'result_kind':'wait','summary':'Protocol input recorded.'})\n")
    return [sys.executable, "-m", "loopx.hosts.dsh", "--workspace", str(tmp_path),
        "--dsh-home", str(tmp_path / "host-home"), "--dsh-runner", str(runner)]


@pytest.mark.parametrize("provider,checks", [("file", False), ("sqlite", True)])
def test_selected_acceptance_read_keeps_global_requirements_and_exact_binding(
    tmp_path, monkeypatch, provider, checks,
):
    goal, selected = "acceptance-context", "todo_selected"
    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    body = "Retain every accepted export guarantee. " * 30 + "Stop before publication."
    state.write_text("---\nstatus: active\n---\n# Goal\n## Objective\nDeliver a compatible export.\n")
    write_fixture_registry(project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id=goal, domain="software", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a", "agent-b"], quota_allowed_slots=None)
    todos = [{"schema_version": "todo_item_v0", "todo_id": selected, "role": "agent",
        "text": body, "status": "open", "done": False, "task_class": "advancement_task",
        "action_kind": "implement", "index": 1, "source_section": "Agent Todo",
        "archive_state": "active", "claimed_by": "agent-a"}]
    todos += [{**todos[0], "todo_id": f"todo_peer_{index}", "text": "Independent peer work.",
        "index": index + 2, "claimed_by": "agent-b"} for index in range(32)]
    initialize_canonical_authority(runtime, goal,
        build_todo_runtime_shadow_projection(goal_id=goal, todos=todos, handoff_mode="soft_claim"),
        state_path=state, provider=provider)

    def cli(*arguments):
        code, result = run_json_cli_result(*arguments, registry_path=registry, runtime_root=runtime)
        assert code == 0, result
        return result

    # Two owners' cumulative outcomes remain Goal requirements. Selection must
    # not silently narrow those requirements or their work/evidence references.
    for agent, todo in (("agent-a", selected), ("agent-b", "todo_peer_0")):
        document = tmp_path / f"{agent}.json"
        document.write_text(json.dumps({"outcome_id": f"export-{agent}", "owner_agent_id": agent,
            "objective": f"Deliver the accepted {agent} export.", "todo_ids": [todo],
            "requirements": [{"id": "content", "description": "Retain the complete export content."},
                {"id": "recovery", "description": "Retain cancellation and recovery at the requirement tail."}],
            "source": {"ref": f"message:{agent}", "summary": "The owner requested a compatible export."}}))
        before = cli("goal-acceptance", "inspect", "--goal-id", goal)
        cli("goal-acceptance", "refine", "--goal-id", goal, "--agent-id", agent,
            "--document", str(document), "--expected-provider-revision", before["provider_revision"],
            "--operation-id", f"outcome-{agent}", "--execute")
    if checks:
        document = tmp_path / "checks.json"
        document.write_text(json.dumps({"scope": {"kind": "selected_work", "todo_ids": [selected]},
            "objective": "Deliver a compatible export.", "non_goals": ["No publication."],
            "criteria": [{"id": "content", "description": "Retain the complete export content.",
                "validation_argv": [sys.executable, "-c", "pass"], "validation_timeout_seconds": 5}],
            "bindings": [{"todo_id": selected, "criterion_ids": ["content"]}]}))
        before = cli("goal-acceptance", "inspect", "--goal-id", goal)
        cli("goal-acceptance", "configure", "--goal-id", goal, "--document", str(document),
            "--expected-provider-revision", before["provider_revision"],
            "--operation-id", "configure-export", "--execute")

    full = inspect_goal_acceptance(registry_path=registry, runtime_root=str(runtime), goal_id=goal)
    read = {"source": "goal_acceptance"}
    exact = _source_content(read, registry_path=registry, runtime_root=runtime,
        goal_id=goal, todo_id=selected)
    # The canonical acceptance owner, rather than another prose/role filter,
    # determines which binding belongs to this selected work.
    assert [row["todo_id"] for row in exact["tasks"]] == [selected]
    assert exact["tasks"] == [row for row in full["tasks"] if row["todo_id"] == selected]
    assert exact == {**full, "tasks": exact["tasks"]}
    assert "todo" not in exact and "completion_requirements" not in exact
    assert exact["goal_acceptance_contract"]["outcome_requirements"] == full["goal_acceptance_contract"]["outcome_requirements"]
    if checks:
        assert exact["contract"]["non_goals"] == ["No publication."]
        assert exact["tasks"][0]["state"] == "ready"
    else:
        assert exact["tasks"][0]["state"] == "unbound"
    # A Todo-less planning read still observes the whole existing inventory.
    assert _source_content(read, registry_path=registry, runtime_root=runtime,
        goal_id=goal, todo_id=None) == full
    missing = _source_content(read, registry_path=registry, runtime_root=runtime,
        goal_id=goal, todo_id="todo_missing")
    assert missing == {**full, "tasks": []}, "missing work must not fall back to another binding"

    selected_guard = (
        "quota", "should-run", "--goal-id", goal, "--agent-id", "agent-a",
        "--todo-id", selected, "--runtime-profile", "generic_cli", "--turn-instance-id", "export-context-turn",
        "--context-delivery", "off", "--delta-delivery", "off",
    )
    packet = cli(*selected_guard)
    channel = packet["interaction_contract"]["agent_channel"]
    assert channel["delivery_allowed"] is True and channel["work_context"]["complete"] is True
    # The public canonical reader retains its full format metadata. Host context
    # needs the same complete scoped records and source proof, not the dictionary.
    users = cli("todo", "list", "--goal-id", goal, "--role", "user",
        "--status", "open", "--agent-id", "agent-a")
    proof = deepcopy(users["authority_read"])
    assert proof["todo_read_model"].pop("contract_fields")
    assert channel["work_context"]["user_todos"] == {
        "source": users["source"], "authority_read": proof, "todos": users["todos"],
    }
    observed = next(row["content"] for row in channel["work_context"]["sources"]
        if row.get("source") == "goal_acceptance")
    # Verify complete Goal requirements and the selected binding in either
    # presentation. A repeated navigation block must match its owning read.
    assert {name: value for name, value in observed.items() if name != "outcome_context"} == exact
    if "outcome_context" in observed:
        scoped = inspect_goal_acceptance(
            registry_path=registry, runtime_root=str(runtime), goal_id=goal,
            todo_id=selected, include_work_details=False, context_agent_id="agent-a",
        )
        assert observed["outcome_context"] == scoped["outcome_context"]
    goal_source = next(row for row in channel["work_context"]["sources"] if row["source"] == "goal_state")
    assert "Deliver a compatible export." in goal_source["content"]["text"]
    assert all(row.get("source") != "goal_state" for row in channel["required_reads"])
    assert channel["work_context"]["selected_todo_text_verified"] is True
    request = build_loopx_turn_host_request(build_loopx_turn_plan(packet,
        host="codex-cli", execution_mode="isolated-headless", turn_instance_id="export-context-turn"))
    before = {p: p.read_bytes() for p in runtime.rglob("*") if p.is_file()}
    command = _recording_host(tmp_path)
    result = subprocess.run(command,
        input=json.dumps(request), capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    prompt = (tmp_path / "received.txt").read_text()
    authority = json.loads(prompt.split("Turn request:\n", 1)[1].split("\n\nWhen finished", 1)[0])
    work_context = authority["task_context"]["interaction_contract"]["agent_channel"]["work_context"]
    assert work_context == channel["work_context"]
    changed = deepcopy(request)
    changed_context = changed["work_contract"]["interaction_contract"]["agent_channel"]["work_context"]
    acceptance = next(row["content"] for row in changed_context["sources"]
        if row.get("source") == "goal_acceptance")
    acceptance["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][-1]["requirements"][-1]["description"] = "Omit recovery."
    rejected = subprocess.run(command, input=json.dumps(changed), capture_output=True, text=True, timeout=30)
    assert rejected.returncode != 0 and "complete Turn contract rejected" in rejected.stderr
    assert (tmp_path / "received.txt").read_text() == prompt
    assert {p: p.read_bytes() for p in runtime.rglob("*") if p.is_file()} == before

    # A failed exact acceptance read is still a pending obligation, never an
    # empty/successful basis. Exercise the real CLI with only that IO fault.
    from loopx.cli import main
    from loopx.control_plane.work_items import context_readback

    attempted_acceptance_reads = []

    def unavailable(**kwargs):
        attempted_acceptance_reads.append(kwargs["todo_id"])
        raise OSError("acceptance source unavailable")

    planner_sources = []
    runtime_result = context_readback.effect_runtime_result

    def observe_planner_source(method, params, **options):
        if method == "work_item.context.plan":
            planner_sources.append(params["packet"])
        return runtime_result(method, params, **options)

    with monkeypatch.context() as fault:
        fault.setattr(context_readback, "inspect_goal_acceptance", unavailable)
        fault.setattr(context_readback, "effect_runtime_result", observe_planner_source)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                *selected_guard])
        failure = json.loads(output.getvalue())
        failed = failure["interaction_contract"]["agent_channel"]
        assert attempted_acceptance_reads == [selected], failure.get("effective_action")
        assert code == 0 and failed["delivery_allowed"] is False
        assert failed["work_context"]["complete"] is False
        assert any(row.get("source") == "goal_acceptance" for row in failed["required_reads"])
    assert planner_sources
    for source in planner_sources:
        assert set(source) == {"selected_todo", "task_orchestration_contract", "effective_action", "interaction_contract"}
        assert set(source["interaction_contract"]["cli_channel"]) <= {"selection_required"}
        assert set(source["task_orchestration_contract"]) <= {"schema_version", "mode", "primary_todo_id"}
    recovered = cli(*selected_guard)
    recovered_context = recovered["interaction_contract"]["agent_channel"]["work_context"]
    assert recovered_context["complete"] is True
    assert recovered_context["selected_todo_text_verified"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_acceptance_observation_does_not_transport_the_large_selected_body(tmp_path, provider):
    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    state.write_text("---\nstatus: active\n---\n# Goal\n## Objective\nRetain complete work requirements.\n")
    write_fixture_registry(project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id="large-acceptance-context", domain="software", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a"], quota_allowed_slots=None)
    todo = {"schema_version": "todo_item_v0", "todo_id": "todo_large", "role": "agent",
        "text": "Retain this complete requirement. " * 100_000 + "Do not omit this tail.",
        "status": "open", "done": False, "task_class": "advancement_task", "action_kind": "implement",
        "index": 1, "source_section": "Agent Todo", "archive_state": "active", "claimed_by": "agent-a"}
    # The observation must omit unused bodies even if the wire can hold them.
    assert len(todo["text"].encode()) > 2 * 1024 * 1024
    initialize_canonical_authority(runtime, "large-acceptance-context",
        build_todo_runtime_shadow_projection(goal_id="large-acceptance-context", todos=[todo], handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    basis = _source_content({"source": "goal_acceptance"}, registry_path=registry,
        runtime_root=runtime, goal_id="large-acceptance-context", todo_id="todo_large")
    assert basis["status"] == "loaded" and [row["todo_id"] for row in basis["tasks"]] == ["todo_large"]
    assert "todo" not in basis and "completion_requirements" not in basis


@pytest.mark.parametrize("change", ["work_added", "work_changed", "timer_wait", "checks_removed"])
def test_captured_acceptance_does_not_replace_current_work_admission(acceptance_goal, tmp_path, change):
    project, document, acceptance_cli, run = acceptance_goal
    goal, agent, selected = "goal-acceptance", "agent-a", "todo_export"

    def cli(*arguments):
        code, result = run(*arguments)
        assert code == 0, result
        return result

    def configure(*arguments):
        code, result = acceptance_cli(*arguments)
        assert code == 0, result
        return result

    requirements = tmp_path / "requirements.json"
    requirements.write_text(json.dumps({"outcome_id": "export", "owner_agent_id": agent,
        "objective": "Retain the complete export", "todo_ids": [selected], "requirements": [
            {"id": "content", "description": "Retain every original section."},
            {"id": "recovery", "description": "Stop before publication; preserve the recovery tail."}],
        "source": {"ref": "message:original", "summary": "The owner requested a complete export."}}))
    configure("refine", "--agent-id", agent, "--document", str(requirements),
        "--expected-provider-revision", configure("inspect")["provider_revision"],
        "--operation-id", "original-requirements", "--execute")
    configure("configure", "--document", str(document),
        "--expected-provider-revision", configure("inspect")["provider_revision"],
        "--operation-id", "original-checks", "--execute")
    original = configure("inspect")["goal_acceptance_contract"]["outcome_requirements"]
    capture = tmp_path / "decision"
    guard = ("quota", "should-run", "--goal-id", goal, "--agent-id", agent, "--codex-app")
    first = cli(*guard, "--todo-id", selected, "--turn-instance-id", "original-delivery",
        "--decision-output-dir", str(capture))
    first = read_cli_policy_payload(json.dumps(first), returncode=0)
    saved = (capture / "decision.json").read_bytes()
    full = json.loads(saved)
    from loopx.control_plane.quota.turn_envelope import build_turn_envelope
    first_envelope = build_turn_envelope(first, captured_decision_path=str(capture / "decision.json"))
    assert first["schema_version"] == "loopx_turn_envelope_v1"
    assert first == full
    basis = next(row["content"] for row in first_envelope["work_context"]["sources"]
        if row.get("source") == "goal_acceptance")
    assert first["interaction_contract"]["agent_channel"]["delivery_allowed"] is True
    assert basis["tasks"][0]["state"] == "ready"
    assert basis["goal_acceptance_contract"]["outcome_requirements"] == original
    request = build_loopx_turn_host_request(build_loopx_turn_plan(first,
        host="codex-cli", execution_mode="isolated-headless", turn_instance_id="original-delivery"))
    result = subprocess.run(_recording_host(project), input=json.dumps(request),
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
    prompt = (project / "received.txt").read_text()
    authority = json.loads(prompt.split("Turn request:\n", 1)[1].split("\n\nWhen finished", 1)[0])
    assert authority["schema_version"] == "loopx_turn_model_context_v0"
    assert authority["source_schema_version"] == "loopx_turn_host_request_v1"
    assert (authority["task_context"]["interaction_contract"]["agent_channel"]["work_context"]
            == first["interaction_contract"]["agent_channel"]["work_context"])

    # Finish the original synthetic work before attempting another managed
    # Turn. An unsettled receipt is its own legitimate recovery boundary.
    (project / "artifact.txt").write_text("accepted")
    check = json.loads(document.read_text())["criteria"][0]["validation_argv"]
    subprocess.run(check, cwd=project, check=True)
    identity = ("--goal-id", goal, "--agent-id", agent, "--todo-id", selected,
        "--turn-instance-id", "original-delivery")
    cli("refresh-state", *identity, "--classification", "validated_progress",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--no-global-sync", "--suppress-external-sinks")
    for appended in (True, False):
        spent = cli("quota", "spend-slot", *identity, "--slots", "1", "--source", "heartbeat", "--execute")
        assert spent["appended"] is appended

    target = selected
    if change == "work_added":
        target = cli("todo", "add", "--goal-id", goal, "--role", "agent", "--claimed-by", agent,
            "--text", "Deliver a newly requested export", "--task-class", "advancement_task",
            "--action-kind", "implement")["todo_id"]
    elif change == "work_changed":
        cli("todo", "update", "--goal-id", goal, "--todo-id", selected, "--agent-id", agent,
            "--text", "Deliver the export and a newly required checksum")
    elif change == "timer_wait":
        cli("todo", "update", "--goal-id", goal, "--todo-id", selected, "--agent-id", agent,
            "--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z")
    else:
        configure("clear-checks", "--expected-provider-revision", configure("inspect")["provider_revision"],
            "--operation-id", "remove-checks", "--execute")

    # A capture is an immutable observation. Reading its detail cannot admit
    # changed work, remove a wait or silently rebind the owner's checks.
    code, current = run(*guard, "--todo-id", target, "--turn-instance-id", "current-delivery",
                        "--decision-output-dir", str(tmp_path / "current-decision"),
                        "--context-delivery", "on", "--delta-delivery", "auto")
    assert code == (0 if change == "checks_removed" else 1), current
    if code == 0:
        current = read_cli_policy_payload(json.dumps(current), returncode=0)
    else:
        assert current["error_code"] == "quota_action_selection_rejected"
        assert current["heartbeat_receipt"]["status"] == "not_committed"
        # The refusal is authoritative. Its saved detail is an oracle for the
        # original observation, never permission to run the rejected work.
        detail = current["captured_decision"]
        current = read_context_capture_file(detail["path"], detail["sha256"], private=True)[2]
    channel = current["interaction_contract"]["agent_channel"]
    assert channel["delivery_allowed"] is (change == "checks_removed")
    if change != "checks_removed":
        assert current["error_code"] == "quota_action_selection_rejected"
    cold = configure("inspect")
    # Work status and its derived fingerprint may change; every original
    # objective, requirement, source and work link must remain intact.
    # When all remaining linked advancement work is deferred (timer_wait),
    # outcome observation intentionally emits a goal_outcome_uncovered gap
    # so replanning reviews whether unmet requirements can proceed independently.
    requirements_now = cold["goal_acceptance_contract"]["outcome_requirements"]
    assert {k: v for k, v in requirements_now.items() if k not in {"outcomes", "acceptance_gaps"}} == {
        k: v for k, v in original.items() if k not in {"outcomes", "acceptance_gaps"}}
    if change == "timer_wait":
        gap, = requirements_now["acceptance_gaps"]
        assert gap["kind"] == "goal_outcome_uncovered"
        assert gap["source"] == "goal_acceptance_contract"
        assert gap["agent_id"] == agent
        assert gap["outcome_id"] == "export"
        assert gap["requirement_ids"] == ["content", "recovery"]
        assert isinstance(gap["frontier_revision"], str) and gap["frontier_revision"]
    else:
        assert requirements_now["acceptance_gaps"] == original["acceptance_gaps"] == []
    old_outcome, = original["outcomes"]
    new_outcome, = requirements_now["outcomes"]
    assert {k: v for k, v in new_outcome.items() if k not in {"work", "basis_digest"}} == {
        k: v for k, v in old_outcome.items() if k not in {"work", "basis_digest"}}
    assert (new_outcome["basis_digest"] != old_outcome["basis_digest"]) is (
        change in {"work_changed", "timer_wait"})
    assert new_outcome["work"] == [
        {**old_outcome["work"][0], "status": "deferred" if change == "timer_wait" else "open"}]
    if change == "work_added":
        assert {row["todo_id"]: row["state"] for row in cold["goal_acceptance_contract"]["tasks"]} == {
            selected: "ready", target: "unbound"}
    if change == "work_changed":
        assert cold["goal_acceptance_contract"]["tasks"][0]["state"] == "stale"
    if change == "checks_removed":
        assert current["interaction_contract"]["user_channel"]["action_required"] is False
    # The unselected normal/replan/wait view follows the same current owner,
    # including all cumulative requirements whenever execution needs a read.
    inspection = cli(*guard[:-1])
    current_context = inspection["interaction_contract"]["agent_channel"].get("work_context", {})
    for source in current_context.get("sources", []):
        if source.get("source") == "goal_acceptance":
            assert source["content"]["goal_acceptance_contract"] == cold["goal_acceptance_contract"]
    before_read = {p: p.read_bytes() for p in capture.rglob("*") if p.is_file()}
    detail = subprocess.run(shlex.split(first_envelope["detail_ref"]["full_decision"]),
        capture_output=True, check=True).stdout
    assert detail == saved and json.loads(detail) == full
    assert {p: p.read_bytes() for p in capture.rglob("*") if p.is_file()} == before_read
    assert configure("inspect") == cold
    assert (project / "received.txt").read_text() == prompt


def test_attach_work_context_reuses_request_runtime_revision_across_calls(tmp_path, monkeypatch):
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.work_items.context_readback import attach_work_context

    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    state.write_text("# Goal\n## Objective\nVerify scoped runtime fingerprint reuse.\n")
    write_fixture_registry(
        project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id="goal-a", domain="software", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a"], quota_allowed_slots=None,
    )

    fingerprint_calls = 0
    rpc_methods: list[str] = []
    real_fingerprint = effect_runtime._runtime_fingerprint
    real_request = effect_runtime.effect_runtime_request

    def spy_fingerprint():
        nonlocal fingerprint_calls
        fingerprint_calls += 1
        return real_fingerprint()

    def spy_request(method, params, **kwargs):
        rpc_methods.append(method)
        return real_request(method, params, **kwargs)

    monkeypatch.setattr(effect_runtime, "_runtime_fingerprint", spy_fingerprint)
    monkeypatch.setattr(effect_runtime, "effect_runtime_request", spy_request)

    base_payload = {
        "goal_id": "goal-a",
        "effective_action": "normal_run",
        "agent_identity": {"agent_id": "agent-a"},
        "selected_todo": {"todo_id": "todo_a", "text": "Work"},
        "interaction_contract": {
            "cli_channel": {"selection_required": False},
            "agent_channel": {
                "required_reads": [{"source": "goal_state", "command": "cat state.md"}],
            },
        },
    }

    attach_work_context(
        deepcopy(base_payload),
        registry_path=registry,
        runtime_root=runtime,
        hook_dispatch=None,
    )
    first_call_count = len(rpc_methods)
    assert first_call_count >= 2
    assert rpc_methods[0] == "work_item.context.plan"
    assert rpc_methods[-1] == "work_item.context.project"
    assert fingerprint_calls == 1

    attach_work_context(
        deepcopy(base_payload),
        registry_path=registry,
        runtime_root=runtime,
        hook_dispatch=None,
    )
    assert len(rpc_methods) == first_call_count * 2
    assert fingerprint_calls == 2


@pytest.mark.parametrize("with_tree", [False, True])
def test_standalone_tree_reaches_selected_work_and_periodic_review(acceptance_goal, with_tree):
    from loopx.control_plane.work_items.progress_observation import build_replan_context

    project, _, acceptance, run = acceptance_goal
    goal, agent = "goal-acceptance", "agent-a"

    def guard(turn):
        code, packet = run("quota", "should-run", "--goal-id", goal, "--agent-id", agent,
            "--todo-id", "todo_export", "--runtime-profile", "generic_cli", "--turn-instance-id", turn,
            "--context-delivery", "off", "--delta-delivery", "off")
        assert code == 0, packet
        channel = packet["interaction_contract"]["agent_channel"]
        assert channel["delivery_allowed"] and channel["work_context"]["complete"]
        return [source["content"]["goal_acceptance_contract"] for source in channel["work_context"]["sources"]
                if source["source"] == "goal_acceptance"]

    def review(contract):
        return build_replan_context({"obligation_id": "replan-tree", "agent_id": agent,
            "triggers": [{"kind": "periodic_review_due", "agent_id": agent}]},
            goal_id=goal, agent_id=agent, newest_first_runs=[], goal_acceptance_contract=contract)

    if not with_tree:
        assert guard("without-tree") == []
        return
    code, before = acceptance("inspect")
    assert code == 0, before
    document = project / "tree.json"
    document.write_text(json.dumps({"objective": "Deliver a correct export."}))
    code, created = acceptance("bootstrap-tree", "--document", str(document), "--agent-id", agent, "--expected-provider-revision",
        before["provider_revision"], "--operation-id", "bootstrap-independent-tree", "--execute")
    assert code == 0, created
    contract = created["goal_acceptance_contract"]
    assert "acceptance_tree" in contract and not {"criteria", "goal_objective", "outcome_requirements"} & contract.keys()
    assert guard("with-tree") == [contract]
    current = review(contract)
    assert current["core_goal"]["acceptance_contract"] == contract
    assert current["context_id"] != review(None)["context_id"]
    code, after = acceptance("inspect")
    assert code == 0 and after["provider_revision"] == created["provider_revision"]
