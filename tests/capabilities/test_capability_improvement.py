"""Capability improvement: original-owner configuration and actual CLI."""
from copy import deepcopy
import json
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from loopx.capabilities.goal_capability_organization.goal_configuration import configuration_summary
from loopx.chat.goal_configuration_api import (
    CHAT_GOAL_CONFIGURATION_PREVIEW_PATH, GoalConfigurationRequestMixin,
)
from loopx.configure_goal import configure_goal
from loopx.control_plane.agent_context import project_goal_agent_context
from loopx.control_plane.quota.cli_projection import compact_quota_should_run_cli_payload
from loopx.control_plane.quota.live_decision import build_live_quota_should_run_decision
from loopx.control_plane.quota.turn_envelope import build_turn_envelope
from loopx.control_plane.testing.quota_fixtures import quota_status_payload
from loopx.control_plane.work_items.autonomous_replan_obligation import build_autonomous_replan_obligation_payload

POLICY = {"mode": "bounded", "discovery_budget_minutes": 5, "max_trials": 1}
SCOPE = {"goal_id": "example", "agent_id": "coordinator", "todo_id": "todo_example0001"}


@pytest.fixture
def registry(tmp_path):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({
        "schema_version": 1, "common_runtime_root": str(tmp_path / "runtime"),
        "goals": [{"id": "example", "repo": str(tmp_path), "status": "active",
                   "coordination": {"registered_agents": ["coordinator"]}},
                  {"id": "other", "repo": str(tmp_path), "status": "active"}],
    }))
    return path


def cli(registry, *args, success=True):
    route = ["--registry", str(registry)] if registry is not None else []
    result = subprocess.run([sys.executable, "-m", "loopx.cli", *route,
                             "--format", "json", *args], capture_output=True, text=True)
    assert (result.returncode == 0) is success, result.stderr + result.stdout
    return json.loads(result.stdout)


def contribution(result):
    context = result.get("agent_context") or result["interaction_contract"]["agent_context"]
    return next(item for item in context["contributions"] if item["capability_id"] == "goal_capability_organization")


def test_real_cli_preview_apply_readback_off_and_clear(registry):
    command = ["configure-goal", "--goal-id", "example", "--capability-improvement-mode", "bounded"]
    before = registry.read_bytes()
    preview = cli(registry, *command)
    assert preview["after"]["goal_capability_organization"] == POLICY
    assert registry.read_bytes() == before
    applied = cli(registry, *command, "--execute")
    assert applied["written"] is True
    goals = json.loads(registry.read_text())["goals"]
    assert goals[0]["control_plane"]["capability_improvement"] == POLICY
    assert "spawn_policy" not in goals[0]
    assert configuration_summary(goals[1]) is None
    readback = cli(registry, "capability", "inspect", "--goal-id", "example")
    entry = next(item for item in readback["configuration"]["capability_catalog"]["capabilities"]
                 if item["capability_id"] == "goal_capability_organization")
    assert entry["effective_configuration"]["source"] == "goal_override"
    assert entry["current"] == POLICY
    assert entry["configuration_editor"]["editable"] is True
    context_command = ["agent-context", "--goal-id", "example", "--agent-id", "coordinator", "--phase", "before_plan"]
    assert contribution(cli(registry, *context_command))["facts"]["reason_code"] == "no_goal_gap"
    gap = cli(registry, *context_command, "--capability-gap-ref", "example/gap", "--capability-planning-trigger", "replan")
    assert contribution(gap)["facts"]["recommendation"] == "bounded_discovery"
    assert contribution(gap)["facts"]["planning_trigger"] == "replan"
    cli(registry, "configure-goal", "--goal-id", "example", "--capability-improvement-mode", "off", "--execute")
    assert cli(registry, *context_command)["agent_context"] is None
    cli(registry, "configure-goal", "--goal-id", "example", "--clear-capability-improvement-configuration", "--execute")
    assert configuration_summary(json.loads(registry.read_text())["goals"][0]) is None
    assert "control_plane" not in json.loads(registry.read_text())["goals"][0]


@pytest.mark.parametrize("kwargs", [
    {"capability_improvement_configuration": {"mode": "auto_install"}},
    {"capability_improvement_configuration": {"enabled": True}},
    {"capability_improvement_configuration": {"max_trials": True}},
    {"capability_improvement_configuration": {"discovery_budget_minutes": 31}},
    {"capability_improvement_configuration": POLICY, "clear_capability_improvement_configuration": True},
])
def test_invalid_intent_cannot_mutate_registry(registry, kwargs):
    before = registry.read_bytes()
    with pytest.raises(ValueError):
        configure_goal(registry_path=registry, goal_id="example", execute=True, **kwargs)
    assert registry.read_bytes() == before


def test_corrupt_policy_is_visible_fail_open_and_clearable(registry):
    payload = json.loads(registry.read_text())
    goal = payload["goals"][0]
    goal["control_plane"] = {"capability_improvement": {**POLICY, "max_trials": 500}}
    registry.write_text(json.dumps(payload))
    assert configuration_summary(goal)["configuration_status"] == "invalid"
    context = project_goal_agent_context(phase="before_plan", scope=SCOPE, goal=goal,
                                        registry_path=registry, runtime_root=registry.parent / "runtime")
    assert context["contributions"] == []
    assert context["failures"][0]["code"] == "context_provider_failed"
    result = configure_goal(registry_path=registry, goal_id="example", execute=True,
                            clear_capability_improvement_configuration=True)
    assert result["written"] is True
    assert configuration_summary(json.loads(registry.read_text())["goals"][0]) is None


def test_direct_options_depend_on_current_inputs_instead_of_catalog_order(registry):
    cli(registry, "configure-goal", "--goal-id", "example", "--capability-improvement-mode",
        "bounded", "--capability-max-trials", "0", "--execute")
    plan = ["agent-context", "--goal-id", "example", "--agent-id", "coordinator",
            "--phase", "before_plan", "--todo-id", SCOPE["todo_id"], "--capability-gap-ref", "example/compare"]

    def inspect(*items):
        args = plan.copy()
        for item in items:
            args.extend(["--capability-candidate-json", json.dumps(item)])
        reply = cli(registry, *args)
        assert reply["read_only"] and reply["agent_context"]["scope"] == SCOPE
        return contribution(reply)

    before = registry.read_bytes()
    source = dict(capability_id="source", configuration_ref="owner/source", enabled=True, applicable=True)
    compare = dict(capability_id="compare", configuration_ref="owner/compare", enabled=True, applicable=True)
    choice = inspect(compare, source)
    assert choice == inspect(source, compare)
    assert choice["facts"]["reason_code"] == "multiple_direct_capabilities"
    assert "capability_id" not in choice["facts"]
    guidance = " ".join(choice["guidance"])
    assert "applicable" in guidance and "verified inputs" in guidance and "independent" in guidance
    # Only the caller can establish that a result is available for this step.
    pending = dict(compare, applicable=False)
    assert inspect(pending, source)["facts"]["capability_id"] == "source"
    failed = dict(source, applicable=False)
    assert inspect(failed, pending)["facts"]["recommendation"] == "continue_current_work"
    independent = dict(source, capability_id="other", configuration_ref="owner/other")
    assert inspect(failed, pending, independent)["facts"]["capability_id"] == "other"
    assert inspect(compare, failed)["facts"]["capability_id"] == "compare"
    assert registry.read_bytes() == before


def test_real_cli_trial_feedback_keeps_failed_inputs_out_of_retry_advice(registry):
    cli(registry, "configure-goal", "--goal-id", "example",
        "--capability-improvement-mode", "bounded", "--execute")
    command = ["agent-context", "--goal-id", "example", "--agent-id", "coordinator",
               "--phase", "before_plan", "--capability-gap-ref", "example/gap"]
    candidate = {"capability_id": "example-source", "applicable": True, "enabled": False,
                 "configuration_ref": "owner/config-v1", "effect_ref": "experiment/baseline-v1",
                 "rollback_ref": "owner/rollback", "candidate_revision": "revision-v1"}

    def observe(*candidates):
        args = command.copy()
        for item in candidates:
            args.extend(["--capability-candidate-json", json.dumps(item)])
        return cli(registry, *args)

    before = registry.read_bytes()
    first = contribution(observe(candidate))["facts"]
    assert first["recommendation"] == "propose_reversible_trial"
    # The receiver gets only the proposal and the original owner's result.
    # Recheck current applicability and enabled state separately.
    selected = {k: first[k] for k in ("capability_id", "candidate_revision",
                                      "configuration_ref", "effect_ref", "rollback_ref")}
    assert selected["candidate_revision"] == "revision-v1"
    failed = {**selected, "applicable": True, "enabled": False, "trial_feedback": {
        "outcome_ref": "owner/outcome-v1", "trial_basis_digest": first["trial_basis_digest"],
        "status": "failed"}}
    facts = contribution(observe(failed))["facts"]
    assert facts["reason_code"] == "prior_trial_failed"
    assert facts["recommendation"] == "continue_current_work"
    assert facts["outcome_ref"] == "owner/outcome-v1"
    # A catalog row can arrive alongside the same owner's later observation.
    for rows in [(candidate, failed), (failed, candidate)]:
        assert contribution(observe(*rows))["facts"] == facts
    assert contribution(observe({**failed, "configuration_ref": "owner/config-v2"}))["facts"]["reason_code"] == "trial_feedback_stale"
    success = {**candidate, "trial_feedback": {**failed["trial_feedback"], "status": "succeeded"}}
    assert contribution(observe(success))["facts"]["recommendation"] == "inspect_trial_outcome"
    fresh = {**candidate, "candidate_revision": "revision-v2"}
    independent = contribution(observe(failed, fresh))["facts"]
    assert independent["recommendation"] == "propose_reversible_trial"
    assert independent["candidate_revision"] == "revision-v2"
    assert independent["trial_basis_digest"] != first["trial_basis_digest"]
    assert contribution(observe(candidate, failed, fresh))["facts"] == independent
    # Invalid feedback only loses this optional contribution. A fresh original
    # owner read can recover it; neither call changes the registry or admission.
    broken = {**failed, "trial_feedback": {**failed["trial_feedback"], "status": "accepted"}}
    invalid = observe(broken)["agent_context"]
    assert invalid["contributions"] == []
    assert invalid["failures"][0]["code"] == "context_provider_failed"
    assert contribution(observe(candidate))["facts"]["recommendation"] == "propose_reversible_trial"
    assert registry.read_bytes() == before
    cli(registry, "configure-goal", "--goal-id", "example",
        "--capability-improvement-mode", "off", "--execute")
    off_before = registry.read_bytes()
    assert observe(broken)["agent_context"] is None
    assert registry.read_bytes() == off_before


def test_outcome_catalog_leads_to_a_read_only_checkpoint_comparison(registry):
    before = registry.read_bytes()
    page = 1
    while page is not None:
        result = cli(registry, "capability", "list", "--outcomes", str(page))
        assert result["read_only"] and not result["execution_authorized"]
        candidates = [row for row in result["capabilities"] if row["id"] == "explore"]
        if candidates:
            break
        assert result["next_page"] is None or result["next_page"] > page
        page = result["next_page"]
    [candidate] = candidates
    assert candidate["provider_ready"]
    assert all(term in candidate["user_value"].lower() for term in ("checkpoint", "cost"))
    detail = cli(registry, "capability", "show", candidate["id"])["capability"]
    [entry] = [row for row in detail["commands"]
               if shlex.split(row["command"])[:3] == ["loopx", "explore", "counterfactual-eval"]]
    assert "read-only" in entry["write_boundary"]
    sample = "examples/explore-checkpoint-pair.example.json"
    assert sample in entry["purpose"] and "missing_pair_counts" in entry["purpose"]
    document = (Path(__file__).resolve().parents[2] / sample).read_bytes()
    path = registry.parent / "paired observations.json"
    path.write_bytes(document)
    args = [str(path) if arg == "<pairs.json>" else arg for arg in shlex.split(entry["command"])[1:]]
    assert args[args.index("--format") + 1] == "json"
    report = cli(registry, *args)
    assert report["estimand_summary"]["mean_tau_b"] == 2
    costs = report["complete_marginal_costs"]
    assert costs["observed_delta_sums"]["wall_seconds"] == -3
    assert costs["missing_pair_counts"]["total_tokens"] == 1
    assert costs["observed_pair_counts"]["total_tokens"] == 0
    assert costs["observed_pair_counts"]["recovery_events"] == 1
    assert costs["observed_delta_sums"]["recovery_events"] == 0
    assert path.read_bytes() == document

    # An input requesting audit mode cannot weaken the advertised strict comparison.
    mismatched = json.loads(document)
    mismatched["strict_identification"] = False
    mismatched["pairs"][0]["treatment"]["input_revision"] = "suite:v2"
    path.write_text(json.dumps(mismatched))
    assert "input_revision_mismatch" in cli(registry, *args, success=False)["error"]
    assert registry.read_bytes() == before


def test_discovery_binds_feedback_to_the_relevant_goal_setting(registry):
    configure = ["configure-goal", "--goal-id", "example", "--execute"]
    cli(registry, *configure, "--capability-improvement-mode", "bounded", "--explore-mode", "evidence")
    plan = ["agent-context", "--goal-id", "example", "--agent-id", "coordinator", "--phase", "before_plan",
            "--todo-id", SCOPE["todo_id"], "--capability-gap-ref", "example/branch"]
    guidance = " ".join(contribution(cli(registry, *plan))["guidance"])
    template = "capability inspect --goal-id <goal> --setting <setting-id> --format json"
    assert template in guidance
    assert "effective_configuration.effective_revision" in guidance and "configuration_ref" in guidance

    # The product id and its setting id differ. Planning is disabled in both evidence and off.
    show = cli(registry, "capability", "show", "explore")["capability"]
    lookup, = [shlex.split(c["command"]) for c in show["commands"] if "--setting" in c["command"]]
    setting = lookup[lookup.index("--setting") + 1]
    assert setting == "explore_harness"
    inspect = shlex.split(template.replace("<goal>", "example").replace("<setting-id>", setting))

    def observe(**extra):
        before = registry.read_bytes()
        result = cli(registry, *inspect)
        assert result["read_only"] and not result["execution_authorized"]
        row, = result["settings"]
        effective = row["effective_configuration"]
        assert effective["configuration"]["mode"] in ("off", "evidence")
        candidate = dict(capability_id=show["id"], applicable=True, enabled=False,
                         configuration_ref=effective["effective_revision"], effect_ref="example/branch",
                         rollback_ref="example/restore", **extra)
        reply = cli(registry, *plan, "--capability-candidate-json", json.dumps(candidate))
        assert reply["read_only"] and registry.read_bytes() == before
        return contribution(reply)["facts"]

    proposal = observe()
    assert proposal["recommendation"] == "propose_reversible_trial"
    feedback = dict(status="no_evidence", trial_basis_digest=proposal["trial_basis_digest"],
                    outcome_ref="example/negative")
    cli(registry, *configure, "--capability-discovery-budget-minutes", "6")
    assert observe(trial_feedback=feedback)["reason_code"] == "prior_trial_no_evidence"
    cli(registry, *configure, "--explore-mode", "off")
    assert observe(trial_feedback=feedback)["reason_code"] == "trial_feedback_stale"


def test_real_cli_trial_feedback_follows_selected_todo(registry):
    command = ["agent-context", "--goal-id", "example", "--agent-id", "coordinator"]
    plan = [*command, "--phase", "before_plan", "--capability-gap-ref", "example/gap"]
    task = ["--todo-id", SCOPE["todo_id"]]
    candidate = {"capability_id": "example-source", "applicable": True, "enabled": False,
                 "configuration_ref": "owner/config", "effect_ref": "experiment/baseline",
                 "rollback_ref": "owner/rollback"}

    def observe(*scope, item=candidate):
        return cli(registry, *plan, *scope, "--capability-candidate-json", json.dumps(item))

    assert observe(*task)["agent_context"] is None
    cli(registry, "configure-goal", "--goal-id", "example",
        "--capability-improvement-mode", "bounded", "--execute")
    before = registry.read_bytes()
    scoped = observe(*task)
    assert scoped["read_only"] and not scoped["host_receipts_observed"]
    assert scoped["agent_context"]["scope"] == SCOPE
    assert scoped["agent_context"]["authority"] == "guidance_only"
    first = contribution(scoped)["facts"]
    assert first["recommendation"] == "propose_reversible_trial"
    failed = {**candidate, "trial_feedback": {
        "outcome_ref": "owner/outcome", "trial_basis_digest": first["trial_basis_digest"],
        "status": "failed"}}
    assert contribution(observe(*task, item=failed))["facts"]["reason_code"] == "prior_trial_failed"
    for other in ([], ["--todo-id", "todo_example0002"]):
        facts = contribution(observe(*other, item=failed))["facts"]
        assert facts["trial_basis_digest"] != first["trial_basis_digest"]
        assert facts["reason_code"] == "trial_feedback_stale"
        assert facts["recommendation"] == "inspect_trial_outcome"

    for phase in ("before_delegate", "after_delegate_result"):
        error = cli(registry, *command, "--phase", phase, *task, success=False)
        assert "before_plan" in error["error"]
    for invalid in ("", "invalid id", "x" * 161):
        error = cli(registry, *plan, "--todo-id", invalid, success=False)
        assert "context identifier" in error["error"]
    assert registry.read_bytes() == before


class SettingsHandler(GoalConfigurationRequestMixin):
    def __init__(self, registry, body):
        self.path = CHAT_GOAL_CONFIGURATION_PREVIEW_PATH
        self.server = SimpleNamespace(registry_path=registry, runtime_root_override=None)
        self.body, self.responses = body, []

    def _read_json(self):
        return self.body

    def _send_json(self, payload, *, status=200):
        self.responses.append({"http_status": status, **payload})

    def _send_error(self, message, *, status, error_code, **kwargs):
        self.responses.append({"http_status": status, "error_code": error_code, "error": message})


def test_dashboard_original_owner_cas_and_shared_cli_readback(registry):
    body = {"goal_id": "example", "capability_id": "goal_capability_organization", "configuration": POLICY}
    before = registry.read_bytes()
    handler = SettingsHandler(registry, body)
    handler._goal_configuration_update(execute=False)
    preview = handler.responses.pop()
    assert preview["http_status"] == 201
    assert registry.read_bytes() == before
    configure_goal(registry_path=registry, goal_id="example", capability_improvement_configuration={**POLICY, "max_trials": 0}, execute=True)
    handler.body = {**body, "expected_plan_revision": preview["plan_revision"]}
    handler._goal_configuration_update(execute=True)
    assert handler.responses.pop()["http_status"] == 409
    handler.body = body
    handler._goal_configuration_update(execute=False)
    fresh = handler.responses.pop()
    handler.body["expected_plan_revision"] = fresh["plan_revision"]
    handler._goal_configuration_update(execute=True)
    receipt = handler.responses.pop()
    assert receipt["http_status"] == 200
    assert receipt["readback_verified"] is True
    assert receipt["goal_configuration"] == POLICY
    assert cli(registry, "configure-goal", "--goal-id", "example")["after"]["goal_capability_organization"] == POLICY


@pytest.mark.parametrize("replan", [None, "typed_progress_repeat", "periodic_review_due"])
def test_live_quota_context_uses_original_goal_intent_not_parallel_configuration(registry, replan, monkeypatch):
    # A different registry may resolve the very same Goal ID with improvement off.
    other = registry.with_name("other.json")
    off = registry.read_bytes()
    other.write_bytes(off)
    configure_goal(registry_path=registry, goal_id="example", execute=True,
                   capability_improvement_configuration=POLICY)
    obligation = build_autonomous_replan_obligation_payload(
        schema_version="autonomous_replan_obligation_v0", stall_threshold=2, trigger_count=1,
        triggers=[{"kind": replan, "latest_generated_at": "2026-08-13T01:02:00Z",
                   **({"run_count": 6} if replan == "periodic_review_due"
                      else {"progress_fingerprint": "repeat-example"})}],
        guidance_actions=["create_successor"], todo_actions=[],
        stop_condition="stop on owner-only authority", recommended_action="bounded replan",
        agent_id="coordinator", include_agent_id=True,
    ) if replan else None
    replan_extra = {"autonomous_replan_obligation": obligation} if obligation else {}
    status = quota_status_payload(goal_id="example", status="active", recommended_action="Inspect sources",
        item_extra=replan_extra, project_asset_extra=replan_extra,
        coordination={"registered_agents": ["coordinator"]}, agent_todo_items=[{
            "todo_id": "todo_example0001", "index": 1, "text": "Inspect sources", "status": "open",
            "priority": "P1", "role": "agent", "task_class": "advancement_task",
        }])
    before = registry.read_bytes()
    result = build_live_quota_should_run_decision(deepcopy(status), goal_id="example", agent_id="coordinator",
        available_capabilities=["shell"], include_scheduler_detail=False, codex_app_current_rrule=None,
        registry_path=registry, runtime_root=registry.parent / "runtime", scheduler_execution_context={
            "host_surface": "generic_cli", "scheduler_owner": "agent_cli_loop", "execution_mode": "interactive",
        })
    for packet in (result, compact_quota_should_run_cli_payload(result), build_turn_envelope(result)):
        facts = contribution(packet)["facts"]
        assert facts["reason_code"] == "no_goal_gap"
        assert facts["recommendation"] == "continue_current_work"
        assert facts["planning_trigger"] == ("replan" if replan else "before_plan")
    # A replan exposes an optional read. Only the caller can identify a missing method.
    guidance = contribution(result)["guidance"]
    commands = [line for line in guidance if "agent-context" in line.split()]
    if replan:
        assert result["replan_action_packet"]["obligation_id"] == obligation["obligation_id"]
        [command] = commands
        assert "--registry" in guidance[0] and "--runtime-root" in guidance[0]
        assert str(registry.parent) not in " ".join(guidance)
        values = {"<goal>": SCOPE["goal_id"], "<agent>": SCOPE["agent_id"],
                  "<todo>": SCOPE["todo_id"], "<gap-ref>": "evidence:unit-lineage"}
        args = [values.get(token, token) for token in shlex.split(command)]
        assert args[0] == "<turn-cli>"
        monkeypatch.setenv("LOOPX_REGISTRY", str(other))
        assert cli(None, *args[1:])["agent_context"] is None
        response = cli(registry, "--runtime-root", str(registry.parent / "runtime"), *args[1:])
        assert other.read_bytes() == off
        assert response["read_only"] and not response["host_receipts_observed"]
        assert response["agent_context"]["scope"] == SCOPE
        followup = contribution(response)
        assert followup["facts"]["planning_trigger"] == "replan"
        assert followup["facts"]["gap_ref"] == values["<gap-ref>"]
        assert followup["facts"]["recommendation"] == "bounded_discovery"
        discovery = " ".join(followup["guidance"])
        assert "capability list --outcomes" in discovery
        assert "--registry" in discovery and "--runtime-root" in discovery
    else:
        assert not commands and "--registry" not in " ".join(guidance)
    assert registry.read_bytes() == before
