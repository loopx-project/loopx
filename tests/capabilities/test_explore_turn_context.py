from __future__ import annotations

import contextlib
import io
import json
import shlex
import subprocess
import sys

import pytest

from loopx.entrypoint import main
from loopx.capabilities.explore.turn_context import (
    explore_turn_context,
    extend_turn_start_dispatch,
)
from loopx.capabilities.explore.result_log import (
    append_explore_result_event,
    build_explore_node_event,
    build_explore_finding_event,
    explore_result_log_path,
)
from loopx.configure_goal import configure_goal
from loopx.chat.goal_configuration_api import _goal_capability_options
from loopx.control_plane.effect_runtime import (
    effect_runtime_result,
    EffectRuntimeRejected,
)
from loopx.control_plane.coordination.goal_storage_initialization import (
    initialize_goal_storage_target,
)
from loopx.explore_graph import compact_explore_graph_policy
from loopx.todos import add_goal_todo


def _run_cli(
    args: list[str],
    *,
    check: bool = False,
    via_subprocess: bool = False,
) -> subprocess.CompletedProcess[str]:
    if via_subprocess:
        return subprocess.run(
            [sys.executable, "-m", "loopx.cli", *args],
            capture_output=True,
            text=True,
            check=check,
        )
    stdout, stderr = io.StringIO(), io.StringIO()
    returncode = 0
    try:
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            returncode = int(main(list(args)))
    except SystemExit as exc:
        returncode = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    if check and returncode != 0:
        raise subprocess.CalledProcessError(returncode, args, output=stdout.getvalue(), stderr=stderr.getvalue())
    return subprocess.CompletedProcess(args=args, returncode=returncode, stdout=stdout.getvalue(), stderr=stderr.getvalue())


def registry(tmp_path, *, graph=False, planning=False, provider="file"):
    path = tmp_path / "registry.json"
    (tmp_path / "goal.md").write_text("# Goal\n\n## Agent Todos\n")
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": "research",
                        "creation_operation_id": "goal-create:research",
                        "status": "active",
                        "repo": str(tmp_path),
                        "state_file": "goal.md",
                        "coordination": {
                            "registered_agents": ["worker"],
                            "storage_target": {
                                "schema_version": "loopx_new_goal_storage_target_v1",
                                "provider": provider,
                                "handoff_mode": "soft_claim",
                            },
                        },
                        "explore_graph": {"enabled": graph},
                        "spawn_policy": {
                            "allowed": False,
                            "explore_harness": {"enabled": planning},
                        },
                    }
                ],
            }
        )
    )
    goal = json.loads(path.read_text(encoding="utf-8"))["goals"][0]
    initialized = initialize_goal_storage_target(
        tmp_path / "runtime",
        goal,
        registry_path=path,
    )
    assert initialized["authority_initialized"] is True
    assert initialized["legacy_fallback_used"] is False
    return path


@pytest.mark.parametrize("command", ["turn-context", "summary", "worker-branch-plan", "graph"])
@pytest.mark.parametrize("damage", ["truncated", "foreign-goal", "invalid-status"])
def test_decision_reads_reject_incomplete_evidence_and_recover(tmp_path, command, damage):
    path = registry(tmp_path, graph=True, planning=True)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    node = build_explore_node_event(
        goal_id="research", agent_id="worker", node_id="route",
        title="Candidate route", status="open",
    )
    finding = build_explore_finding_event(
        goal_id="research", agent_id="worker", node_id="route",
        finding_id="counterexample", title="Counterexample", status="refuted",
        summary="Applies only to the tested inputs.",
    )
    append_explore_result_event(log, node)
    append_explore_result_event(log, finding)
    healthy = log.read_bytes()
    if damage == "truncated":
        damaged = json.dumps(node) + '\n{"event_kind":'
    else:
        altered = {**finding, **({"goal_id": "foreign"} if damage == "foreign-goal"
                                else {"status": "invented"})}
        damaged = json.dumps(node) + "\n" + json.dumps(altered) + "\n"
    log.write_text(damaged)
    args = ["--registry", str(path), "--runtime-root", str(root),
            "--format", "json", "explore", command, "--goal-id", "research"]
    if command in {"turn-context", "worker-branch-plan"}:
        args += ["--agent-id", "worker"]
    output = tmp_path / "graph.json"
    if command == "graph":
        output.write_text("previous export")
        args += ["--graph-format", "json", "--out", str(output)]
    via_subprocess = command == "turn-context" and damage == "truncated"
    rejected = _run_cli(args, via_subprocess=via_subprocess)
    assert rejected.returncode != 0, rejected.stdout
    packet = json.loads(rejected.stdout)
    assert packet["ok"] is False and "Explore result" in packet["error"]
    assert log.read_text() == damaged
    if command == "graph":
        assert output.read_text() == "previous export"
    log.write_bytes(healthy)
    recovered = _run_cli(args, via_subprocess=via_subprocess)
    assert recovered.returncode == 0, recovered.stdout
    assert json.loads(recovered.stdout)["ok"] is True
    assert log.read_bytes() == healthy


@pytest.mark.parametrize(
    "mode,graph,planning",
    [("off", False, False), ("evidence", True, False), ("planning", True, True)],
)
def test_mode_preview_apply_and_readback(tmp_path, mode, graph, planning):
    path = registry(tmp_path)
    original = path.read_bytes()
    options = _goal_capability_options(
        "explore_harness", {"mode": mode, "profile": "generic"}
    )
    configure_goal(registry_path=path, goal_id="research", execute=False, **options)
    assert path.read_bytes() == original
    result = configure_goal(
        registry_path=path, goal_id="research", execute=True, **options
    )
    assert result["ok"]
    goal = json.loads(path.read_text())["goals"][0]
    assert goal["explore_graph"]["enabled"] is graph
    assert goal["spawn_policy"]["explore_harness"]["enabled"] is planning
    assert goal["spawn_policy"]["allowed"] is False
    catalog = configure_goal(registry_path=path, goal_id="research", execute=False)[
        "configuration_catalog"
    ]
    features = {f["feature_id"]: f for f in catalog["features"]}
    assert "explore_graph" not in features
    assert features["explore_harness"]["current"]["mode"] == mode


def test_legacy_planning_implies_evidence_and_graph_disable_is_actionable(tmp_path):
    path = registry(tmp_path, planning=True)
    assert compact_explore_graph_policy({"enabled": False}, {"enabled": True}) == {
        "enabled": True
    }
    original = path.read_bytes()
    with pytest.raises(ValueError, match="planning requires its evidence graph"):
        configure_goal(
            registry_path=path,
            goal_id="research",
            explore_graph_enabled=False,
            execute=True,
        )
    assert path.read_bytes() == original
    configure_goal(
        registry_path=path,
        goal_id="research",
        explore_harness_enabled=False,
        execute=True,
    )
    goal = json.loads(path.read_text())["goals"][0]
    assert goal["explore_graph"]["enabled"] is True
    assert goal["spawn_policy"]["explore_harness"]["enabled"] is False


@pytest.mark.parametrize(
    "changes", [{"mode": "unknown"}, {"mode": "off", "planning_enabled": True}]
)
def test_invalid_mode_plan_is_rejected(changes):
    with pytest.raises(EffectRuntimeRejected):
        effect_runtime_result(
            "explore.configuration.plan", {"current": {}, "changes": changes}
        )


def test_disabled_hook_keeps_packet_and_does_not_read_evidence(tmp_path, monkeypatch):
    path = registry(tmp_path)
    original = {"registered_count": 2, "required_reads": [{"command": "existing"}]}

    def unexpected(*args, **kwargs):
        pytest.fail("disabled Explore read evidence")

    monkeypatch.setattr(
        "loopx.capabilities.explore.turn_context.load_explore_result_events_strict", unexpected
    )
    monkeypatch.setattr("loopx.capabilities.explore.turn_context.list_goal_todos", unexpected)
    assert (
        extend_turn_start_dispatch(
            original,
            registry_path=path,
            runtime_root=tmp_path / "runtime",
            goal_id="research",
            agent_id="worker",
            todo_id="todo_missing",
        )
        is original
    )
    assert (
        explore_turn_context(
            registry_path=path,
            runtime_root=tmp_path / "runtime",
            goal_id="research",
            agent_id="worker",
            todo_id="todo_missing",
        )["graph"]
        is None
    )


@pytest.mark.parametrize("planning", [False, True])
def test_enabled_hook_and_read_preserve_evidence_and_authority(tmp_path, planning):
    path = registry(tmp_path, graph=True, planning=planning)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    for i in range(5):
        append_explore_result_event(
            log,
            build_explore_node_event(
                goal_id="research",
                title=f"Route {i}",
                node_id=f"route-{i}",
                status="dead_end" if i == 4 else "exploring",
            ),
        )
    append_explore_result_event(
        log,
        build_explore_finding_event(
            goal_id="research",
            title="Route falsified by controlled experiment",
            node_id="route-4",
            status="refuted",
        ),
    )
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    packet = extend_turn_start_dispatch(
        {}, registry_path=path, runtime_root=root, goal_id="research", agent_id="worker"
    )
    assert packet["registered_count"] == 1
    read = packet["required_reads"][0]
    assert read["ordering"] == "before_work"
    assert "turn-context" in shlex.split(read["command"])
    result = explore_turn_context(
        registry_path=path, runtime_root=root, goal_id="research", agent_id="worker"
    )
    assert result["graph_enabled"] and result["harness_enabled"] is planning
    assert len(result["graph"]["recent_nodes"]) == 3
    assert result["graph"]["omitted_nodes"] == 2
    assert result["graph"]["recent_findings"][0]["status"] == "refuted"
    assert result["graph"]["recent_findings"][0]["title"] == (
        "Route falsified by controlled experiment"
    )
    if planning:
        assert result["harness"]["orchestration_gate"]["state"] == "analysis_only"
    else:
        assert result["harness"] is None
    assert not result["boundary"]["starts_agents"]
    for p, content in before.items():
        assert p.read_bytes() == content
    with pytest.raises(ValueError, match="not registered"):
        explore_turn_context(
            registry_path=path,
            runtime_root=root,
            goal_id="research",
            agent_id="stranger",
        )


def test_public_goal_editor_retains_registered_profiles(tmp_path):
    from loopx.capabilities.configuration_inspection import project_goal_configuration

    path = registry(tmp_path)
    raw = configure_goal(registry_path=path, goal_id="research", execute=False)
    projected = project_goal_configuration(raw)
    catalog = projected["capability_catalog"]["capabilities"]
    harness = next(c for c in catalog if c["capability_id"] == "explore_harness")
    profile = next(
        f for f in harness["configuration_editor"]["fields"] if f["key"] == "profile"
    )
    assert "generic" in profile["options"]
    assert "adaptive-resilient" in profile["options"]


def test_hook_cli_preserves_linked_evidence_beyond_recent_window(tmp_path):
    path = registry(tmp_path, planning=True)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    add_goal_todo(
        registry_path=path, runtime_root_arg=str(root), goal_id="research",
        role="agent", text="Test the route under changed input conditions",
        task_class="advancement_task", claimed_by="worker",
        explore_result_node_refs=["route-old", "route-missing"],
    )
    for i in range(8):
        node_id = "route-old" if i == 0 else f"route-{i}"
        append_explore_result_event(log, build_explore_node_event(
            goal_id="research", node_id=node_id, title=f"Hypothesis {i}",
            status="resolved" if i == 0 else "exploring",
        ))
        event = build_explore_finding_event(
            goal_id="research", node_id=node_id, title=f"Result {i}",
            status="refuted" if i == 0 else "confirmed",
            recorded_at=f"2026-01-01T00:00:{i:02d}+00:00",
        )
        # Deterministic ordering: unrelated newer results crowd the recent view.
        append_explore_result_event(log, event)
    hook = extend_turn_start_dispatch(
        {}, registry_path=path, runtime_root=root, goal_id="research", agent_id="worker"
    )
    command = shlex.split(hook["required_reads"][0]["command"])
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    result = _run_cli(command[1:], check=True)
    packet = json.loads(result.stdout)
    assert "Result 0" not in str(packet["graph"]["recent_findings"])
    branch = packet["harness"]["selected_branches"][0]
    audit = branch["typed_evidence_audit"]
    assert audit["findings"][0]["finding"] == "Result 0"
    assert audit["findings"][0]["status"] == "refuted"
    assert "linked_finding_refuted" in audit["hazards"]
    assert audit["unknown_node_refs"] == ["route-missing"]
    assert audit["score_delta"] == 0
    assert branch["todo_id"]
    assert len(packet["harness"]["frontier"]) == 3
    assert packet["harness"]["omitted_frontier"] == 4
    assert packet["harness"]["orchestration_gate"]["state"] == "analysis_only"
    assert not packet["boundary"]["starts_agents"]
    for p, content in before.items():
        assert p.read_bytes() == content

    # Reopening the same hypothesis updates the next read; old refutation remains
    # scoped evidence and does not make the candidate ineligible.
    append_explore_result_event(log, build_explore_node_event(
        goal_id="research", node_id="route-old", title="Changed conditions",
        status="exploring",
    ))
    reopened = explore_turn_context(
        registry_path=path, runtime_root=root, goal_id="research", agent_id="worker"
    )["harness"]["selected_branches"][0]
    assert reopened["todo_id"] == branch["todo_id"]
    assert reopened["typed_evidence_audit"]["score_delta"] == 0
    assert reopened["typed_evidence_audit"]["nodes"][0]["status"] == "exploring"
    assert reopened["typed_evidence_audit"]["findings"][0]["status"] == "refuted"


def test_legacy_planning_does_not_grant_existing_sink_publication(tmp_path):
    from loopx.capabilities.explore.activation import (
        sync_explore_graph_after_material_refresh,
    )

    path = registry(tmp_path, planning=True)
    observed = []

    def syncer(**kwargs):
        observed.append(kwargs["external_sink_delivery_authorized"])
        return {"ok": True, "status": "not_configured"}

    sync_explore_graph_after_material_refresh(
        registry_path=path, goal_id="research", syncer=syncer
    )
    assert observed == [False]


def test_real_quota_delivers_replayable_context_without_admitting_unhealthy_goal(
    tmp_path,
):
    path = registry(tmp_path, graph=True)
    prefix = [
        "--format",
        "json",
        "--registry",
        str(path),
    ]
    packet_run = _run_cli(
        prefix
        + [
            "quota",
            "should-run",
            "--goal-id",
            "research",
            "--agent-id",
            "worker",
            "--turn-instance-id",
            "fixture-turn",
        ],
        via_subprocess=True,
    )
    packet = json.loads(packet_run.stdout)
    assert packet["ok"] is False  # This fixture deliberately has no healthy adapter.
    channel = packet["interaction_contract"]["agent_channel"]
    assert packet["should_run"] is False
    assert channel["delivery_allowed"] is False
    assert "required_reads" not in packet
    source = next(
        r for r in channel["work_context"]["sources"]
        if r["kind"] == "explore_turn_context"
    )
    assert not any(r.get("kind") == "explore_turn_context" for r in channel["required_reads"])
    read = _run_cli(shlex.split(source["command"])[1:], check=True)
    result = json.loads(read.stdout)
    # The CLI adds its route receipt; the registered reader returns the same
    # canonical context without transport diagnostics.
    assert result.pop("source_runtime_route")["routed_to_source_registry"] is False
    assert result == source["content"]
    assert result["graph_enabled"] is True
    assert result["harness"] is None


@pytest.mark.parametrize("authorized", [True, False])
def test_disabled_activation_preserves_caller_authorization_observation(tmp_path, authorized):
    from loopx.capabilities.explore.activation import sync_explore_graph_after_material_refresh

    path = registry(tmp_path)

    def unexpected(**kwargs):
        pytest.fail("disabled activation invoked a sink")

    result = sync_explore_graph_after_material_refresh(
        registry_path=path, goal_id="research", syncer=unexpected,
        external_sink_delivery_authorized=authorized,
    )
    assert result["status"] == "disabled"
    assert result["external_sink_delivery_authorized"] is authorized
    assert result["delivery_postcondition"]["required"] is False


def test_real_cli_recent_context_includes_revisited_old_node(tmp_path):
    path = registry(tmp_path, graph=True)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    for i in range(5):
        append_explore_result_event(log, build_explore_node_event(
            goal_id="research", title=f"Route {i}", node_id=f"route-{i}",
            status="exploring", recorded_at=f"2026-01-0{i + 1}T00:00:00Z",
        ))
    append_explore_result_event(log, build_explore_node_event(
        goal_id="research", title="Route 0", node_id="route-0", status="blocked",
        blocked_reason="Required observation is unavailable",
        recorded_at="2026-02-01T00:00:00Z",
    ))
    before = log.read_bytes()
    prefix = ["--format", "json", "--registry", str(path), "--runtime-root", str(root), "explore"]
    result = _run_cli(prefix + ["turn-context", "--goal-id", "research", "--agent-id", "worker"], check=True)
    graph = json.loads(result.stdout)["graph"]
    assert [row["node_id"] for row in graph["recent_nodes"]] == ["route-0", "route-4", "route-3"]
    assert graph["recent_nodes"][0]["blocked_reason"] == "Required observation is unavailable"
    assert graph["omitted_nodes"] == 2
    summary = _run_cli(prefix + ["summary", "--goal-id", "research"], check=True)
    canonical = json.loads(summary.stdout)
    assert canonical["ok"] is True
    assert [row["node_id"] for row in canonical["nodes"]] == [f"route-{i}" for i in range(5)]
    assert log.read_bytes() == before


def test_cli_recent_evidence_orders_instants_across_timezone_offsets(tmp_path):
    path = registry(tmp_path, graph=True)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    # Written in time order, but their ISO strings sort in the opposite order.
    timestamps = ["2026-01-02T08:00:00+08:00", "2026-01-02T00:01:00Z",
                  "2026-01-01T19:02:00-05:00", "2026-01-02T00:03:00.000001Z"]
    for index, timestamp in enumerate(timestamps):
        append_explore_result_event(log, build_explore_node_event(
            goal_id="research", node_id=f"route-{index}", title=f"Route {index}",
            status="exploring", recorded_at=timestamp,
        ))
        append_explore_result_event(log, build_explore_finding_event(
            goal_id="research", node_id=f"route-{index}", finding_id=f"result-{index}",
            title=f"Observation {index}", recorded_at=timestamp, tags=["writeback-result"],
            supersedes="result-0" if index == 3 else None,
        ))
    before = log.read_bytes()
    prefix = ["--format", "json", "--registry", str(path), "--runtime-root", str(root), "explore"]
    def read(command):
        result = _run_cli(prefix + command, check=True)
        return json.loads(result.stdout)

    summary = read(["summary", "--goal-id", "research", "--finding-limit", "1"])
    assert [row["node_id"] for row in summary["nodes"]] == [f"route-{i}" for i in range(4)]
    assert [row["finding_id"] for row in summary["findings"]] == ["result-3"]
    assert summary["findings"][0]["supersedes"] == "result-0"
    full = read(["summary", "--goal-id", "research", "--finding-limit", "10"])
    assert [row["finding_id"] for row in full["findings"]] == [f"result-{i}" for i in reversed(range(4))]
    assert full["counts"]["finding_count"] == 4  # Corrections retain historical evidence.
    context = read(["turn-context", "--goal-id", "research", "--agent-id", "worker"])["graph"]
    assert [row["node_id"] for row in context["recent_nodes"]] == ["route-3", "route-2", "route-1"]
    assert [row["finding_id"] for row in context["writeback_results"]] == ["result-3", "result-2", "result-1"]
    assert log.read_bytes() == before


def test_linked_evidence_hazards_survive_detail_caps(tmp_path):
    from loopx.capabilities.explore.result_log import build_explore_edge_event
    from loopx.capabilities.explore.todo_evidence import build_todo_typed_evidence_audit

    path = registry(tmp_path, planning=True)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    todo = {"explore_result_node_refs": ["route"]}
    add_goal_todo(
        registry_path=path, runtime_root_arg=str(root), goal_id="research",
        role="agent", text="Test changed conditions", task_class="advancement_task",
        claimed_by="worker", **todo,
    )
    append_explore_result_event(log, build_explore_node_event(
        goal_id="research", node_id="route", title="Route", status="exploring",
    ))
    for i in range(25):
        append_explore_result_event(log, build_explore_finding_event(
            goal_id="research", node_id="route", title=f"Result {i}",
            status="refuted" if i == 0 else "confirmed",
            recorded_at=f"2026-01-01T00:00:{i:02d}+00:00",
        ))
        append_explore_result_event(log, build_explore_node_event(
            goal_id="research", node_id=f"input-{i}", title=f"Input {i}",
        ))
        append_explore_result_event(log, build_explore_edge_event(
            goal_id="research", from_node=f"input-{i}", to_node="route",
            edge_type="refutes" if i == 0 else "supports",
            recorded_at=f"2026-01-01T00:00:{i:02d}+00:00",
        ))
    hook = extend_turn_start_dispatch(
        {}, registry_path=path, runtime_root=root, goal_id="research", agent_id="worker"
    )
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    command = shlex.split(hook["required_reads"][0]["command"])
    result = _run_cli(command[1:], check=True)
    packet = json.loads(result.stdout)
    audit = packet["harness"]["selected_branches"][0]["typed_evidence_audit"]
    assert "linked_finding_refuted" in audit["hazards"]
    assert "refute_edge_present" in audit["hazards"]
    assert len(audit["findings"]) == len(audit["relevant_edges"]) == 3
    assert audit["omitted_audit_findings"] == audit["omitted_audit_edges"] == 22
    assert audit["score_delta"] == 0
    assert packet["harness"]["orchestration_gate"]["state"] == "analysis_only"
    assert {p: p.read_bytes() for p in before} == before

    # Audit classifications must not depend on the detail ordering or its cap.
    projection = {
        "nodes": [{"node_id": "route"}],
        "findings": [
            {"node_id": "route", "status": "confirmed"} for _ in range(24)
        ] + [{"node_id": "route", "status": "refuted"}],
        "edges": [
            {"to_node": "route", "edge_type": "supports"} for _ in range(24)
        ] + [{"to_node": "route", "edge_type": "refutes"}],
    }
    full = build_todo_typed_evidence_audit(todo, projection)
    assert full["status_counts"]["findings"] == {"confirmed": 24, "refuted": 1}
    assert full["status_counts"]["edges"] == {"refutes": 1, "supports": 24}
    assert len(full["findings"]) == len(full["relevant_edges"]) == 24
    assert full["hazards"] == ["linked_finding_refuted", "refute_edge_present"]
    assert build_todo_typed_evidence_audit({}, projection) is None


@pytest.mark.parametrize("counts,omitted", [(None, 1), ({"confirmed": 25}, 22)])
def test_turn_context_audit_count_compatibility(counts, omitted):
    audit = {"findings": [{"status": "confirmed"}] * 4}
    if counts is not None:
        audit["status_counts"] = {"findings": counts}
    packet = effect_runtime_result("explore.turn_context", {
        "goal_id": "research", "agent_id": "worker", "route": ["loopx"],
        "harness_gate": {"enabled": True}, "graph_enabled": False,
        "projection": {}, "plan": {"selected_branches": [{"typed_evidence_audit": audit}]},
    })
    result = packet["harness"]["selected_branches"][0]["typed_evidence_audit"]
    assert result["omitted_audit_findings"] == omitted
    assert len(result["findings"]) == 3


def test_turn_context_preserves_wait_conditions_and_total_omissions():
    from loopx.capabilities.explore.todo_branch_plan import build_explore_todo_branch_plan

    plan = build_explore_todo_branch_plan(
        goal_id="research", agent_id="worker", width=3,
        orchestration={"explore_harness": {"enabled": True}},
        todos=[{
            "todo_id": f"todo_waiting_{index}", "text": "Use the prepared artifact",
            "status": "open", "task_class": "advancement_task", "priority": "P0",
            "resume_when": "todo_done:todo_prepare", "resume_ready": False,
        } for index in range(12)],
    )
    packet = effect_runtime_result("explore.turn_context", {
        "goal_id": "research", "agent_id": "worker", "route": ["loopx"],
        "harness_gate": {"enabled": True}, "graph_enabled": False,
        "projection": {}, "plan": plan,
    })
    context = packet["harness"]
    assert context["selected_branches"] == []
    assert len(context["rejected_candidates"]) == 3
    assert context["omitted_rejected_candidates"] == 9
    for row in context["rejected_candidates"]:
        assert row["actionable_open"] is False
        assert row["resume_ready"] is False
        assert row["resume_when"] == "todo_done:todo_prepare"
    assert "todo-branch-plan" in context["plan_command"]


@pytest.mark.parametrize("kind", ["findings", "edges"])
def test_turn_context_rejects_negative_evidence_count(kind):
    with pytest.raises(EffectRuntimeRejected, match=f"Explore {kind} count must be nonnegative") as rejected:
        effect_runtime_result("explore.turn_context", {
            "goal_id": "research", "agent_id": "worker", "route": ["loopx"],
            "harness_gate": {"enabled": True}, "graph_enabled": False,
            "projection": {}, "plan": {"selected_branches": [{
                "typed_evidence_audit": {"status_counts": {kind: {"unknown": -1}}},
            }]},
        })
    assert rejected.value.error_kind == "request_rejected"
    assert rejected.value.diagnostic_code == "invalid_request"


def test_many_durable_refs_keep_bounded_audit_and_full_cold_read(tmp_path):
    path = registry(tmp_path, planning=True)
    refs = [f"unknown-{i}" for i in range(40)]
    add_goal_todo(registry_path=path, goal_id="research", role="agent",
                  text="Inspect unresolved evidence", claimed_by="worker",
                  explore_result_node_refs=refs)
    packet = explore_turn_context(registry_path=path, runtime_root=tmp_path / "runtime",
                                  goal_id="research", agent_id="worker")
    audit = packet["harness"]["selected_branches"][0]["typed_evidence_audit"]
    for field in ("requested_node_refs", "unknown_node_refs"):
        assert audit[field] == refs[:8]
        assert audit[f"omitted_{field}"] == 32
    assert "unknown_result_node_ref" in audit["hazards"]
    # Follow the actual full-audit command carried by the compact packet.
    command = packet["harness"]["plan_command"]
    result = _run_cli(command[1:], check=True)
    full = json.loads(result.stdout)["selected_branches"][0]["typed_evidence_audit"]
    assert full["requested_node_refs"] == full["unknown_node_refs"] == refs
    assert full["score_delta"] == 0

def test_optional_finding_digests_bind_full_scoped_evidence_without_changing_default_view(tmp_path):
    path = registry(tmp_path, graph=True, planning=True)
    root = tmp_path / "runtime"
    log = explore_result_log_path(root, "research")
    append_explore_result_event(log, build_explore_node_event(
        goal_id="research", agent_id="worker", node_id="route",
        title="Candidate route", status="open"))
    append_explore_result_event(log, build_explore_finding_event(
        goal_id="research", agent_id="worker", node_id="route",
        finding_id="counterexample", title="Scoped result", status="refuted", summary="Inputs A only."))
    args = dict(registry_path=path, runtime_root=root, goal_id="research", agent_id="worker")
    ordinary = explore_turn_context(**args)
    with pytest.raises(ValueError, match="explicit boolean"):
        explore_turn_context(**args, include_finding_digests="false")
    assert explore_turn_context(**args, include_finding_digests=False) == ordinary
    qualified = explore_turn_context(**args, include_finding_digests=True)
    first = qualified["graph"]["recent_findings"][0]["source_sha256"]
    assert len(first) == 64 and "source_sha256" not in ordinary["graph"]["recent_findings"][0]
    append_explore_result_event(log, build_explore_finding_event(
        goal_id="research", agent_id="worker", node_id="route", finding_id="counterexample",
        title="Scoped result", status="refuted", summary="Different input scope; same title/status."))
    assert explore_turn_context(**args, include_finding_digests=True)["graph"]["recent_findings"][0]["source_sha256"] != first


def test_replan_explore_read_reports_unavailable_source_without_empty_evidence(monkeypatch, tmp_path):
    from loopx.capabilities.explore import turn_context

    calls = []
    def unavailable(**kwargs):
        calls.append(kwargs)
        raise OSError("synthetic unavailable participant")

    monkeypatch.setattr(turn_context, "explore_turn_context", unavailable)
    assert turn_context.read_replan_explore_context(source_status={}, goal_id="goal-a", agent_id="agent-a") is None
    assert calls == []
    result = turn_context.read_replan_explore_context(
        source_status={"registry": str(tmp_path / "registry.json"), "runtime_root": str(tmp_path / "runtime")},
        goal_id="goal-a", agent_id="agent-a")
    assert result == {"ok": False, "goal_id": "goal-a", "agent_id": "agent-a"}
    assert len(calls) == 1 and calls[0]["include_finding_digests"] is True
