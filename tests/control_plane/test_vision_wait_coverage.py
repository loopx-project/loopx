"""Declared alternate paths must survive local failure, wait, and replan writeback."""

from __future__ import annotations

from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

from collections import Counter
import json
import logging
import shutil
from pathlib import Path

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.goals.goal_vision import normalize_goal_vision_packet
from loopx.control_plane.goals import goal_vision_wait
from loopx.control_plane.goals.goal_vision_read_model import VISION_ACCEPTANCE_GAP_TRIGGER
from loopx.control_plane.scheduler.execution_context import (
    scheduler_execution_context_for_runtime_profile,
)
from loopx.control_plane.testing.quota_fixtures import quota_status_payload
from loopx.control_plane.todos import quota_summary
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.control_plane.work_items.semantic_replan_writeback import (
    ReplanWritebackRejected,
    enforce_open_replan_writeback,
)
from loopx.quota import build_quota_should_run
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_source_fixture,
    isolate_sqlite_runtime,
)

GOAL = "fallback-wait-fixture"
AGENT = "worker"
COORDINATION = {"agent_model": "peer_v1", "registered_agents": [AGENT, "observer"]}
STATE = """# Active Goal State

## Agent Todo

- [ ] [P0] Observe recovery of source A.
  <!-- loopx:todo todo_id=todo_recovery status=open task_class=advancement_task claimed_by=observer -->
- [ ] [P0] Read source A after recovery.
  <!-- loopx:todo todo_id=todo_source_a status=deferred task_class=advancement_task claimed_by=worker resume_when=todo_done:todo_recovery -->
- [ ] [P2] Check source recovery on schedule.
  <!-- loopx:todo todo_id=todo_monitor status=open task_class=continuous_monitor claimed_by=worker cadence=1h next_due_at=2099-01-01T00:00:00+00:00 -->
"""


def vision_run(*, declared: bool = True) -> dict:
    vision = normalize_goal_vision_packet(
        {
            "state": "vision_drift_detected",
            "vision_patch": {
                "acceptance_summary": "Complete the bounded source check.",
                "replan_trigger_summary": "Source A is unavailable.",
            },
            "todo_delta": ["retain:todo_source_a", "create:todo_source_b"],
            "fallback_declarations": (
                [{"declaration_id": "source-b", "target_todo_id": "todo_source_b"}]
                if declared
                else []
            ),
        },
        goal_id=GOAL,
        agent_id=AGENT,
    )
    return {
        "classification": "source_path_checkpoint",
        "agent_id": AGENT,
        "generated_at": "2026-09-01T00:00:00+00:00",
        "agent_vision": vision,
    }


def decision(
    *,
    state: str = STATE,
    runs: list[dict] | None = None,
    profile: str = "outer_controller",
) -> dict:
    parsed = parse_active_state_todos(state, item_limit=None)
    payload = quota_status_payload(
        goal_id=GOAL,
        status="active",
        recommended_action="Wait for source A recovery.",
        agent_todos=parsed["agent_todos"],
        user_todos=parsed.get("user_todos"),
        coordination=COORDINATION,
        latest_runs=runs if runs is not None else [vision_run()],
    )
    return build_quota_should_run(
        payload,
        goal_id=GOAL,
        agent_id=AGENT,
        scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
            profile
        ),
    )


def fallback_state(metadata: str) -> str:
    return (
        STATE
        + f"""
- [ ] [P1] Read authorized source B.
  <!-- loopx:todo todo_id=todo_source_b task_class=advancement_task {metadata} -->
"""
    )


@pytest.mark.parametrize("has_active_vision", [False, True])
def test_only_active_vision_needs_wait_projection(monkeypatch, has_active_vision: bool) -> None:
    methods = []
    prepared = []
    original = goal_vision_wait.effect_runtime_result
    project_wires = quota_summary._project_quota_wires

    def counted(method, request, **kwargs):
        methods.append(method)
        return original(method, request, **kwargs)

    def capture_basis(requests, *, error):
        wires = project_wires(requests, error=error)
        prepared.extend(
            "vision_wait_basis" in wire
            for request, wire in zip(requests, wires, strict=True)
            if request["summary_request"].get("consume_display_views")
        )
        return wires

    monkeypatch.setattr(goal_vision_wait, "effect_runtime_result", counted)
    monkeypatch.setattr(quota_summary, "_project_quota_wires", capture_basis)
    decision(runs=[vision_run()] if has_active_vision else [])

    assert methods == (["goal.vision_wait.project"] if has_active_vision else [])
    assert prepared == [has_active_vision]


@pytest.mark.parametrize(
    "gap_kinds,selectable_count",
    [
        ([], 0),
        (["vision_checkpoint_missing"], 0),
        (["vision_successor_required"], 0),
        ([VISION_ACCEPTANCE_GAP_TRIGGER, "vision_checkpoint_missing"], 0),
        ([VISION_ACCEPTANCE_GAP_TRIGGER], 1),
    ],
)
def test_vision_wait_omits_unused_todo_facts(monkeypatch, gap_kinds, selectable_count: int) -> None:
    requests = []
    original = goal_vision_wait.effect_runtime_result

    def capture(method, request, **kwargs):
        requests.append(request)
        return original(method, request, **kwargs)

    monkeypatch.setattr(goal_vision_wait, "effect_runtime_result", capture)
    gaps = [{"kind": kind, "vision_todo_ids": ["todo_0"]} for kind in gap_kinds]
    rows = [{"todo_id": f"todo_{i}", "status": "deferred"} for i in range(64)]
    result = goal_vision_wait.build_goal_vision_wait_state(
        agent_todo_summary=None,
        agent_id=AGENT,
        acceptance_gaps=gaps,
        selectable_advancement_count=selectable_count,
        source_items=rows,
    )

    assert result is None
    header = {"agent_id": AGENT, "acceptance_gaps": gaps, "selectable_advancement_count": selectable_count}
    assert requests == ([header] if VISION_ACCEPTANCE_GAP_TRIGGER in gap_kinds else [])
    assert original("goal.vision_wait.project", header, large_local_snapshot=True) is None


def test_empty_wait_input_still_rejects_boolean_count() -> None:
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeRejected

    with pytest.raises(EffectRuntimeRejected, match="selectable_advancement_count"):
        goal_vision_wait.build_goal_vision_wait_state(
            agent_todo_summary=None, agent_id=AGENT, acceptance_gaps=[], selectable_advancement_count=False,
        )


def _wait_registry(tmp_path: Path, state_file: Path) -> Path:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{
        "id": GOAL, "status": "active", "domain": "engineering",
        "waiting_on": "codex", "state_file": str(state_file), "repo": str(tmp_path),
        "adapter": {"kind": "fixture_connected_delivery_v0", "status": "connected-delivery"},
        "quota": {"compute": 1.0, "window_hours": 24, "slot_minutes": 1},
        "coordination": COORDINATION,
    }]}))
    return registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("peer_open", [True, False], ids=["peer-runnable", "all-settled"])
def test_cli_lane_closeout_preserves_peer_frontier(
    tmp_path: Path, monkeypatch, capsys, peer_open: bool, provider: str,
) -> None:
    from loopx.control_plane import effect_runtime

    monkeypatch.chdir(tmp_path)
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    peer_status = "open" if peer_open else "done no_followup=true completion_continuation=no_followup"
    state_file.write_text(f"""# Active Goal State

## User Todo

## Agent Todo

- [x] [P1] Validate worker result.
  <!-- loopx:todo todo_id=todo_worker status=done no_followup=true completion_continuation=no_followup task_class=advancement_task claimed_by=worker -->
- [{' ' if peer_open else 'x'}] [P1] Validate peer result.
  <!-- loopx:todo todo_id=todo_peer status={peer_status} task_class=advancement_task claimed_by=observer -->
""")
    registry = _wait_registry(tmp_path, state_file)
    runtime = tmp_path / "runtime"
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state_file, provider=provider)
    scope = ["--format", "json", "--registry", str(registry), "--runtime-root", str(runtime)]
    refresh = [*scope, "refresh-state", "--goal-id", GOAL, "--agent-id", AGENT,
               "--progress-scope", "agent_lane", "--no-global-sync", "--suppress-external-sinks"]
    calls: Counter[str] = Counter()
    original = effect_runtime.effect_runtime_request

    def counted(method, params, **kwargs):
        calls[method] += 1
        return original(method, params, **kwargs)

    def guard(agent: str) -> dict:
        with monkeypatch.context() as spy:
            spy.setattr(effect_runtime, "effect_runtime_request", counted)
            assert cli_main([
                *scope, "quota", "should-run", "--verbose", "--goal-id", GOAL, "--agent-id", agent,
                "--host-surface", "generic_cli", "--scheduler-owner", "goal_runtime",
                "--execution-mode", "interactive", "--context-delivery", "off",
            ]) == 0
        result = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
        assert result["status_health_ok"] and result["quota"]["spent_slots"] == 0
        assert not result["goal_frontier_projection"].get("vision_wait_state")
        return result

    assert cli_main([*refresh, "--delivery-outcome", "surface_only", "--vision-state", "vision_closed",
                     "--vision-acceptance", "Worker result has passed."]) == 0
    capsys.readouterr()
    stage = guard(AGENT)
    assert stage["effective_action"] == "autonomous_replan_required"
    assert [gap["kind"] for gap in stage["goal_frontier_projection"]["acceptance_gaps"]] == [
        "vision_successor_required"
    ]

    # Settle only the worker's strategy with evidence tied to this replan.
    packet = tmp_path / "worker.json"
    packet.write_text(json.dumps({
        "state": "no_followup", "vision_patch": {"acceptance_summary": "Worker result has passed."},
        "path_delta": {
            "outcome": "stop", "prior_assumption": "The worker may need a successor.",
            "observed_reality": "The accepted worker result covers the worker scope.",
            "stopped": ["Repeat the worker check."], "evidence_refs": ["todo_worker"],
        },
    }))
    assert cli_main([
        *refresh, "--delivery-outcome", "outcome_progress", "--agent-vision-json", str(packet),
        "--progress-result-class", "no_followup", "--progress-surface-id", "worker",
        "--progress-work-item-id", stage["replan_action_packet"]["obligation_id"],
        "--progress-coverage-scope-id", "worker", "--progress-coverage-complete",
        "--progress-probe-kind", "closeout-review", "--progress-hypothesis-id", "worker-complete",
        "--progress-evidence-id", "todo_worker",
    ]) == 0
    capsys.readouterr()
    for _ in range(2):
        worker, peer = guard(AGENT), guard("observer")
        assert worker["should_run"] is False
        assert peer["should_run"] is peer_open
        for result in (worker, peer):
            frontier = result["goal_frontier_projection"]
            assert not frontier["replan_required"]
            if peer_open:
                assert not frontier.get("terminal_state")
            else:
                assert frontier["terminal_state"]["source"] == "validated_goal_closure"
                assert result["effective_action"] == "terminal_no_followup"
        if peer_open:
            assert worker["effective_action"] == "reassignment_required"
            assert peer["effective_action"] == "normal_run"
            assert peer["selected_todo"]["todo_id"] == "todo_peer"
    logging.getLogger(__name__).info(
        "Five guard reads provider=%s peer_open=%s requests=%d vision_wait=%d",
        provider, peer_open, calls.total(), calls["goal.vision_wait.project"],
    )
    assert calls["goal.vision_wait.project"] == 0


@pytest.mark.parametrize(
    "extra_count,reverse", [(0, False), (8, False), (40, False), (40, True)]
)
@pytest.mark.parametrize("declared", [False, True])
def test_cli_wait_coverage_is_independent_of_display_size(
    tmp_path: Path, capsys, extra_count: int, reverse: bool, declared: bool
) -> None:
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    extra = "".join(
        f"\n- [ ] [P1] Unrelated external wait {i}.\n  <!-- loopx:todo todo_id=todo_unrelated_{i} status=deferred task_class=advancement_task claimed_by=worker resume_when=todo_done:todo_recovery -->\n"
        for i in range(extra_count)
    )

    def state(metadata: str | None) -> str:
        b = fallback_state(metadata)[len(STATE) :] if metadata else ""
        return STATE + (b + extra if reverse else extra + b)

    state_file.write_text(state(None))
    registry = _wait_registry(tmp_path, state_file)
    runtime = tmp_path / "runtime"
    runs = runtime / "goals" / GOAL / "runs"
    runs.mkdir(parents=True)
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state_file)
    if not declared:
        assert (
            cli_main(
                [
                    "--format",
                    "json",
                    "--registry",
                    str(registry),
                    "--runtime-root",
                    str(runtime),
                    "refresh-state",
                    "--goal-id",
                    GOAL,
                    "--agent-id",
                    AGENT,
                    "--progress-scope",
                    "agent_lane",
                    "--delivery-outcome",
                    "surface_only",
                    "--vision-state",
                    "vision_drift_detected",
                    "--vision-acceptance",
                    "Complete both bounded source checks.",
                    "--vision-replan-trigger",
                    "Both source checks still require evidence.",
                    "--vision-todo-delta",
                    "retain:todo_source_a",
                    "--vision-todo-delta",
                    "create:todo_source_b",
                    "--suppress-external-sinks",
                ]
            )
            == 0
        )
        authored = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
        assert authored["ok"] is True
    else:
        run = vision_run(declared=declared)
        json_path = runs / "source-checkpoint.json"
        markdown_path = runs / "source-checkpoint.md"
        json_path.write_text(json.dumps(run) + "\n")
        markdown_path.write_text("# Source checkpoint\n")
        (runs / "index.jsonl").write_text(
            json.dumps(
                {
                    **run,
                    "json_path": str(json_path),
                    "markdown_path": str(markdown_path),
                }
            )
            + "\n"
        )
    args = [
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime),
        "quota",
        "should-run",
        "--verbose",
        "--goal-id",
        GOAL,
        "--agent-id",
        AGENT,
        "--host-surface",
        "generic_cli",
        "--scheduler-owner",
        "goal_runtime",
        "--execution-mode",
        "interactive",
    ]
    assert cli_main(args) == 0
    missing = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
    assert missing["effective_action"] == "autonomous_replan_required"
    runtime_revision = 0

    def reload_source_authority() -> None:
        nonlocal runtime, runtime_revision
        next_runtime = tmp_path / f"runtime-source-{runtime_revision}"
        shutil.copytree(runtime / "goals" / GOAL / "runs", next_runtime / "goals" / GOAL / "runs")
        runtime = next_runtime
        runtime_revision += 1
        initialize_canonical_source_fixture(runtime, GOAL, state_path=state_file)
        args[args.index("--runtime-root") + 1] = str(runtime)

    state_file.write_text(state("status=open claimed_by=worker"))
    reload_source_authority()
    assert cli_main(args) == 0
    continued = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
    assert continued["selected_todo"]["todo_id"] == "todo_source_b"
    state_file.write_text(
        state("status=deferred claimed_by=worker resume_when=todo_done:todo_recovery")
    )
    reload_source_authority()
    assert cli_main(args) == 0
    waiting = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
    assert waiting["execution_obligation"]["must_attempt_work"] is False
    assert (
        waiting["scheduler_hint"]["goal_runtime_continuation"]["disposition"] == "defer"
    )

    if extra_count == 0 and not declared:
        # A scoped wait still holds for the old Todo. The incoming request
        # supplies an independent planning input without a new vision requirement.
        from loopx.control_plane.collaboration.peers import request

        scope = args[:args.index("quota")]
        held_request = request(
            runtime, registry, GOAL, "observer", AGENT, "await-second-artifact",
            {"schema_version": "collaboration_brief_v0", "purpose": "Inspect a separate artifact",
             "context": "The second artifact will arrive later", "constraints": [], "inputs": [],
             "acceptance": ["Review both artifacts"], "return_requirement": "Report the findings"},
        )
        held_subject = ["--goal-id", GOAL, "--agent-id", AGENT, "--request-id", held_request["request_id"]]
        assert cli_main([*scope, "manager-inbox", "acknowledge", *held_subject,
                         "--decision", "adopt", "--reason", "Review both artifacts"]) == 0
        capsys.readouterr()
        assert cli_main([*scope, "manager-inbox", "report", *held_subject, "--phase", "conclusion",
                         "--reply-text", "The first artifact has been checked.",
                         "--remaining-work", "Check the second artifact",
                         "--resume-when", "The requester sends the second artifact"]) == 0
        capsys.readouterr()
        assert cli_main(args) == 0
        after_partial = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
        assert after_partial["execution_obligation"]["must_attempt_work"] is False
        assert after_partial["scheduler_hint"]["goal_runtime_continuation"]["disposition"] == "defer"

        receipt = request(
            runtime, registry, GOAL, "observer", AGENT, "inspect-evidence",
            {"schema_version": "collaboration_brief_v0", "purpose": "Inspect existing measurements",
             "context": "Independent evidence", "constraints": [], "inputs": [], "acceptance": ["Trace the source"],
             "return_requirement": "Return findings to the requester"})
        assert cli_main(args) == 0
        replanned = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
        assert replanned["effective_action"] == "autonomous_replan_required"
        assert any(t.get("frontier_revision") == f"{receipt['request_id']}:1"
                   for t in replanned["autonomous_replan_obligation"]["triggers"])
        assert cli_main([*scope, "todo", "add", "--goal-id", GOAL, "--role", "agent",
                         "--claimed-by", AGENT, "--priority", "P1", "--action-kind", "verify",
                         "--text", "Inspect the independent measurements."]) == 0
        todo_id = json.loads(capsys.readouterr().out)["todo_id"]
        assert cli_main([*scope, "manager-inbox", "link", "--goal-id", GOAL, "--agent-id", AGENT,
                         "--request-id", receipt["request_id"], "--related-todo-id", todo_id]) == 0
        capsys.readouterr()
        assert cli_main(args) == 0
        selected = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
        assert selected["selected_todo"]["todo_id"] == todo_id


@pytest.mark.parametrize(
    "metadata",
    [
        "status=open claimed_by=observer",
        "status=open claimed_by=worker excluded_agents=worker",
        "status=deferred claimed_by=worker",
        "status=done claimed_by=worker no_followup=true",
    ],
)
def test_uncovered_causal_todo_does_not_borrow_source_a_wait(metadata: str) -> None:
    result = decision(state=fallback_state(metadata), runs=[vision_run(declared=False)])
    assert (result.get("selected_todo") or {}).get("todo_id") != "todo_source_b"
    assert result["goal_frontier_projection"].get("vision_wait_state") is None
    assert result["effective_action"] == "autonomous_replan_required"


def test_missing_link_does_not_borrow_an_unrelated_blocker() -> None:
    state = (
        STATE
        + """
- [ ] [P1] Await unrelated owner input.
  <!-- loopx:todo todo_id=todo_unrelated_blocker status=blocked task_class=blocker claimed_by=worker reason=Await%20input -->
"""
    )
    result = decision(state=state, runs=[vision_run(declared=False)])
    assert result["goal_frontier_projection"].get("vision_wait_state") is None
    assert result["goal_frontier_projection"]["acceptance_gaps"]


@pytest.mark.parametrize("declared", [False, True])
def test_explicit_terminal_vision_keeps_existing_lifecycle_semantics(
    declared: bool,
) -> None:
    run = vision_run(declared=declared)
    run["agent_vision"]["state"] = "no_followup"
    assert not decision(runs=[run])["goal_frontier_projection"]["acceptance_gaps"]


def test_real_wait_clears_readback_and_writeback_obligation_without_declaration() -> (
    None
):
    state = fallback_state(
        "status=deferred claimed_by=worker resume_when=todo_done:todo_recovery"
    )
    assert (
        enforce_open_replan_writeback(
            newest_first_runs=[vision_run(declared=False)],
            state_text=state,
            agent_id=AGENT,
            goal_id=GOAL,
            registry_goal={"coordination": COORDINATION},
        )
        is None
    )


def test_empty_writeback_cannot_settle_uncovered_acceptance() -> None:
    with pytest.raises(ReplanWritebackRejected):
        enforce_open_replan_writeback(
            newest_first_runs=[vision_run(declared=False)],
            state_text=STATE,
            agent_id=AGENT,
            goal_id=GOAL,
            registry_goal={"coordination": COORDINATION},
        )


def test_single_authorized_path_may_wait_without_inventing_an_alternative() -> None:
    run = vision_run(declared=False)
    run["agent_vision"]["todo_delta"] = ["retain:todo_source_a"]
    result = decision(runs=[run])
    assert result["execution_obligation"]["must_attempt_work"] is False
    assert (
        result["goal_frontier_projection"]["vision_wait_state"]["selected_todo_id"]
        == "todo_source_a"
    )


@pytest.mark.parametrize("archived", [False, True])
def test_completed_predecessor_needs_a_real_waiting_successor(archived: bool) -> None:
    run = vision_run(declared=False)
    run["agent_vision"]["todo_delta"] = ["retain:todo_old_route"]
    source = fallback_state(
        "status=deferred claimed_by=worker resume_when=todo_done:todo_recovery"
    )
    if archived:
        source += "\n## Completed Work Archive\n"
    source += """
- [x] [P1] Replaced source route.
  <!-- loopx:todo todo_id=todo_old_route status=done task_class=advancement_task claimed_by=worker successor_todo_ids=todo_source_b -->
"""
    parsed = parse_active_state_todos(
        source, item_limit=None, goal={"latest_runs": [run]}
    )
    proof = parsed["agent_todos"]["vision_wait_states"][0]
    assert proof["selected_todo_id"] == "todo_source_b"
    assert enforce_open_replan_writeback(
        newest_first_runs=[run], state_text=source, agent_id=AGENT, goal_id=GOAL,
        registry_goal={"coordination": COORDINATION},
    ) is None
    # Finishing a predecessor alone does not close an open acceptance.
    without_successor = source.replace(" successor_todo_ids=todo_source_b", "")
    unproven = parse_active_state_todos(
        without_successor, item_limit=None, goal={"latest_runs": [run]}
    )
    assert not unproven["agent_todos"].get("vision_wait_states")


def test_monitor_and_excluded_blocker_cannot_cover_causal_work() -> None:
    for metadata in [
        "status=open task_class=continuous_monitor claimed_by=worker cadence=1h next_due_at=2099-01-01T00:00:00+00:00",
        "status=blocked task_class=blocker claimed_by=worker excluded_agents=worker reason=External%20wait",
    ]:
        source = (
            STATE
            + f"\n- [ ] [P1] Source B observation.\n  <!-- loopx:todo todo_id=todo_source_b {metadata} -->\n"
        )
        result = decision(state=source, runs=[vision_run(declared=False)])
        assert not result["goal_frontier_projection"].get("vision_wait_state")
        assert result["goal_frontier_projection"]["acceptance_gaps"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("priority", ["P0", "P2"])
def test_cli_current_agent_wait_preserves_canonical_blocker_priority(
    tmp_path: Path, capsys, provider: str, priority: str,
) -> None:
    state_file = tmp_path / "ACTIVE_GOAL_STATE.md"
    state_file.write_text(
        f"# Active Goal State\n\n## Agent Todo\n\n"
        f"- [ ] [{priority}] Await authorized source recovery.\n"
        "  <!-- loopx:todo todo_id=todo_source_a status=blocked "
        "task_class=blocker claimed_by=worker -->\n"
    )
    registry = _wait_registry(tmp_path, state_file)
    runtime = tmp_path / "runtime"
    initialize_canonical_source_fixture(runtime, GOAL, state_path=state_file, provider=provider)
    runs = runtime / "goals" / GOAL / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    run = vision_run(declared=False)
    run["agent_vision"]["todo_delta"] = ["retain:todo_source_a"]
    json_path, markdown_path = runs / "checkpoint.json", runs / "checkpoint.md"
    json_path.write_text(json.dumps(run))
    markdown_path.write_text("# Source checkpoint\n")
    (runs / "index.jsonl").write_text(json.dumps({
        **run, "json_path": str(json_path), "markdown_path": str(markdown_path),
    }) + "\n")

    assert cli_main([
        "--format", "json", "--registry", str(registry), "--runtime-root", str(runtime),
        "quota", "should-run", "--verbose", "--goal-id", GOAL, "--agent-id", AGENT,
        "--host-surface", "generic_cli", "--scheduler-owner", "goal_runtime",
        "--execution-mode", "interactive",
    ]) == 0
    result = read_cli_policy_payload(capsys.readouterr().out, returncode=0)
    wait = result["goal_frontier_projection"]["vision_wait_state"]
    assert wait["reason_code"] == "current_agent_blocker"
    assert wait["selected_todo_id"] == "todo_source_a"
    assert wait["selected_todo_priority"] == priority
    assert wait["automatic_resume"] is False


@pytest.mark.parametrize(
    "contract_kind",
    ["goal_outcome_uncovered", "goal_acceptance_stale", "goal_acceptance_unbound"],
)
def test_coexisting_goal_acceptance_triggers_keep_vision_parked_past_hourly_recheck(
    monkeypatch, contract_kind: str,
) -> None:
    import loopx.control_plane.goals.goal_frontier as goal_frontier_mod
    import loopx.control_plane.goals.goal_frontier.ack_policy as ack_policy_mod

    clock_state = f"""# Active Goal State

## Agent Todo

- [ ] [P0] Resume scheduled campaign after quota window.
  <!-- loopx:todo todo_id=todo_source_a status=deferred task_class=advancement_task claimed_by={AGENT} resume_when=resume_at:2099-01-01T00:00:00Z -->
- [ ] [P1] Held contract task awaiting owner scope review.
  <!-- loopx:todo todo_id=todo_held_contract status=blocked task_class=advancement_task claimed_by={AGENT} resume_when=resume_at:2099-01-02T00:00:00Z -->
"""
    run = vision_run(declared=False)
    run["agent_vision"]["vision_patch"]["advancement_policy"] = "as_needed"
    run["agent_vision"]["vision_patch"]["replan_trigger_summary"] = ""
    run["agent_vision"]["todo_delta"] = ["retain:todo_source_a"]

    def build_decision(frontier_rev: str, ack_run: dict | None) -> dict:
        parsed = parse_active_state_todos(
            clock_state,
            item_limit=None,
            goal={"latest_runs": [*( [ack_run] if ack_run else [] ), run]},
        )
        if contract_kind == "goal_outcome_uncovered":
            parsed["agent_todos"]["goal_acceptance_contract"] = {
                "outcome_requirements": {
                    "acceptance_gaps": [
                        {
                            "kind": "goal_outcome_uncovered",
                            "source": "goal_acceptance_contract",
                            "agent_id": AGENT,
                            "outcome_id": "outcome-a",
                            "requirement_ids": ["req-1"],
                            "frontier_revision": frontier_rev,
                            "replan_trigger_summary": "All remaining advancement work linked to outcome outcome-a is waiting.",
                            "acceptance_summary": "Deliver outcome A.",
                            "vision_todo_ids": [],
                        }
                    ]
                }
            }
        else:
            hold_state = "stale" if contract_kind == "goal_acceptance_stale" else "unbound"
            parsed["agent_todos"]["goal_acceptance_contract"] = {
                "digest": frontier_rev,
                "revision": 3,
                "criteria": [{"id": "check-1", "command": ["true"]}],
                "tasks": [{"todo_id": "todo_held_contract", "state": hold_state, "applicable": True}],
            }
        runs_list = [*( [ack_run] if ack_run else [] ), run]
        payload = quota_status_payload(
            goal_id=GOAL,
            status="active",
            recommended_action="Wait for scheduled window.",
            agent_todos=parsed["agent_todos"],
            user_todos=parsed.get("user_todos"),
            coordination=COORDINATION,
            latest_runs=runs_list,
        )
        return build_quota_should_run(
            payload,
            goal_id=GOAL,
            agent_id=AGENT,
            scheduler_execution_context=scheduler_execution_context_for_runtime_profile(
                "antigravity_app"
            ),
        )

    monkeypatch.setattr(goal_frontier_mod, "now_utc_iso", lambda: "2026-09-01T02:30:00Z")
    monkeypatch.setattr(ack_policy_mod, "now_utc_iso", lambda: "2026-09-01T02:30:00Z")

    rev_a = "a" * 64
    unacked = build_decision(rev_a, ack_run=None)
    unacked_frontier = unacked["goal_frontier_projection"]
    assert unacked_frontier["vision_wait_state"]["state"] == "waiting"
    assert [g["kind"] for g in unacked_frontier["acceptance_gaps"]] == [contract_kind]
    assert unacked_frontier["replan_required"] is True
    assert unacked["should_run"] is True

    observed_rev = unacked_frontier["acceptance_gaps"][0]["frontier_revision"]
    obligation_id = unacked["autonomous_replan_obligation"]["obligation_id"]
    ack_run = {
        "classification": "bounded_replan_progress",
        "agent_id": AGENT,
        "generated_at": "2026-09-01T00:05:00+00:00",
        "autonomous_replan_ack": {
            "schema_version": "autonomous_replan_ack_v0",
            "recorded": True,
            "agent_id": AGENT,
            "generated_at": "2026-09-01T00:05:00+00:00",
            "semantic_delta": {
                "schema_version": "replan_semantic_delta_v0",
                "accepted": True,
                "obligation_id": obligation_id,
                "trigger_kinds": [contract_kind],
                "trigger_checkpoints": [{"kind": contract_kind, "frontier_revision": observed_rev}],
                "outcomes": ["new_concrete_blocker"],
                "satisfying_outcomes": ["new_concrete_blocker"],
            },
        },
    }
    acked_after_2h = build_decision(rev_a, ack_run=ack_run)
    acked_frontier = acked_after_2h["goal_frontier_projection"]
    assert acked_frontier["vision_wait_state"]["state"] == "waiting"
    assert acked_frontier["replan_required"] is False
    assert "vision_recheck_deadline" not in acked_frontier
    assert acked_after_2h["should_run"] is False
    assert acked_after_2h["effective_action"] == "agent_scope_wait"

    changed_basis = build_decision("b" * 64, ack_run=ack_run)
    assert changed_basis["goal_frontier_projection"]["replan_required"] is True
    assert changed_basis["should_run"] is True
