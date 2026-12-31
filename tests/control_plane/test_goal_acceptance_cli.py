"""One owner contract, actual validation and independent canonical readback."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest
from canonical_authority_fixture import (
    initialize_canonical_authority,
)

from loopx.control_plane.coordination.runtime_shadow import (
    build_todo_runtime_shadow_projection,
)
from loopx.control_plane.testing.canary_harness import (
    run_json_cli_result,
    write_fixture_registry,
)
from tests.control_plane.codex_checkpoint_fixture import read_cli_policy_payload

pytestmark = pytest.mark.usefixtures("shared_module_sqlite_runtime")


@pytest.fixture(params=["file", "sqlite"])
def acceptance_goal(tmp_path, request):
    project = tmp_path / "project"
    project.mkdir()
    state = project / "state.md"
    state.write_text("---\nstatus: active\n---\n# Fixture\n## Agent Todo\n")
    runtime, registry = tmp_path / "runtime", tmp_path / "registry.json"
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry,
        goal_id="goal-acceptance",
        domain="acceptance",
        adapter_kind="generic_project_goal_v0",
        state_file=str(state),
        registered_agents=["agent-a"],
    )
    todo = {
        "schema_version": "todo_item_v0",
        "todo_id": "todo_export",
        "role": "agent",
        "text": "Write the export artifact",
        "status": "open",
        "done": False,
        "task_class": "advancement_task",
        "action_kind": "implement",
        "index": 1,
        "source_section": "Agent Todo",
        "archive_state": "active",
        "claimed_by": "agent-a",
    }
    projection = build_todo_runtime_shadow_projection(
        goal_id="goal-acceptance", todos=[todo], handoff_mode="soft_claim"
    )
    initialize_canonical_authority(
        runtime, "goal-acceptance", projection, state_path=state, provider=request.param
    )
    document = {
        "scope": {"kind": "all_advancement"},
        "objective": "Produce a usable export",
        "non_goals": ["No unrelated code cleanup"],
        "criteria": [
            {
                "id": "export",
                "description": "The exported artifact has the expected content",
                "validation_argv": [
                    sys.executable,
                    "-c",
                    "from pathlib import Path; assert Path('artifact.txt').read_text() == 'accepted'",
                ],
                "validation_timeout_seconds": 5,
            }
        ],
        "bindings": [{"todo_id": "todo_export", "criterion_ids": ["export"]}],
    }
    document_path = tmp_path / "acceptance.json"
    document_path.write_text(json.dumps(document))

    def run(*arguments):
        code, payload = run_json_cli_result(
            *arguments,
            registry_path=registry,
            runtime_root=runtime,
        )
        if arguments[:2] == ("quota", "should-run"):
            payload = read_cli_policy_payload(json.dumps(payload), returncode=code)
        return code, payload

    def cli(*arguments):
        return run("goal-acceptance", *arguments, "--goal-id", "goal-acceptance")

    return project, document_path, cli, run




def test_canonical_todo_wire_preserves_both_acceptance_views_across_revisions(acceptance_goal, monkeypatch):
    from base64 import b64encode
    from random import Random

    from loopx.control_plane import effect_runtime
    from loopx.control_plane.todos.goal_todo_projection import project_todo_read

    project, _, cli, _ = acceptance_goal
    request = {
        "kind": "canonical_fields",
        "source": {"runtime_root": str(project.parent / "runtime"), "goal_id": "goal-acceptance"},
        "observed_at": 1, "evaluated_at": "1970-01-01T00:00:01Z",
    }
    packets = []
    rpc = effect_runtime.effect_runtime_result

    def capture(method, *args, **kwargs):
        reply = rpc(method, *args, **kwargs)
        if method == "todo.read":
            packets.append(reply)
        return reply

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", capture)
    before = project_todo_read(request)["canonical"]
    assert "result_piece" not in packets[-1]
    rng = Random(42)
    expected = {}
    for label, requirements, compressed in [
        ("text", ["核实完整要求🙂" * 35 for _ in range(12)], True),
        ("dense", [b64encode(rng.randbytes(1200)).decode() for _ in range(28)], False),
    ]:
        entries = [{"id": f"{label}-{i}", "description": value} for i, value in enumerate(requirements)]
        document = project / "outcome.json"
        document.write_text(json.dumps({"outcome_id": label, "owner_agent_id": "agent-a",
            "objective": "Verify the exported contents", "requirements": entries,
            "source": {"ref": f"fixture:{label}", "summary": "Preserve the complete input"}}))
        code, result = cli("refine", "--agent-id", "agent-a", "--document", str(document),
            "--expected-provider-revision", before["provider_revision"], "--operation-id", label, "--execute")
        assert code == 0, result
        packets.clear()
        current = project_todo_read(request)
        assert len(packets) == 1
        assert (packets[0].get("result_piece", {}).get("content_encoding") == "gzip") == compressed
        canonical = current["canonical"]
        assert canonical["provider_revision"] != before["provider_revision"]
        contract = canonical["goal_acceptance_contract"]
        assert current["fields"]["agent_todos"]["goal_acceptance_contract"] == contract
        expected[label] = entries
        assert {outcome["id"]: [{"id": item["id"], "description": item["description"]}
            for item in outcome["requirements"]]
            for outcome in contract["outcome_requirements"]["outcomes"]} == expected
        before = canonical


def test_outcome_refinement_retains_legacy_active_goal_admission(acceptance_goal):
    project, _, cli, _ = acceptance_goal
    registry_path = project.parent / "registry.json"
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    registry["goals"][0].pop("status", None)
    registry_path.write_text(json.dumps(registry), encoding="utf-8")
    document = project / "outcome.json"
    document.write_text(json.dumps({"outcome_id": "export", "owner_agent_id": "agent-a",
        "objective": "Produce the export", "requirements": [{"id": "content", "description": "Retain the content"}],
        "source": {"ref": "message:initial", "summary": "The owner requested an export"}}), encoding="utf-8")
    revision = cli("inspect")[1]["provider_revision"]
    args = ("refine", "--agent-id", "agent-a", "--document", str(document),
        "--expected-provider-revision", revision, "--operation-id", "legacy-outcome", "--execute")
    code, result = cli(*args)
    assert code == 0 and result["status"] == "applied", result
    before = cli("inspect")[1]
    for status in ("achieved", "abandoned"):
        registry["goals"][0]["status"] = status
        registry_path.write_text(json.dumps(registry), encoding="utf-8")
        code, denied = cli(*args)
        assert code == 1 and "active Goal" in denied["error"], denied
        assert cli("inspect")[1] == before, "an inactive Goal cannot mutate or bypass admission through replay"

    # Stop is a separate typed owner decision, including in legacy registries.
    registry["goals"][0]["activation"] = {
        "schema_version": "loopx_goal_activation_v1", "state": "stopped",
    }
    for status in ("active", None):
        if status is None:
            registry["goals"][0].pop("status", None)
        else:
            registry["goals"][0]["status"] = status
        registry_path.write_text(json.dumps(registry), encoding="utf-8")
        code, denied = cli(*args)
        assert code == 1 and "active Goal" in denied["error"], denied
        update = project / "stopped-outcome.json"
        update.write_text(json.dumps({"outcome_id": "export",
            "requirements": [{"id": "ordering", "description": "Retain the ordering"}],
            "source": {"ref": "message:later", "summary": "The owner added an ordering requirement"}}), encoding="utf-8")
        code, denied = cli("refine", "--agent-id", "agent-a", "--document", str(update),
            "--expected-provider-revision", before["provider_revision"],
            "--operation-id", "stopped-outcome", "--execute")
        assert code == 1 and "active Goal" in denied["error"], denied
        assert cli("inspect")[1] == before, "Stop rejects both saved operation replay and new refinements"


@pytest.mark.parametrize("prior_activation", [None, "active", "stopped"])
def test_upgrade_retains_pause_then_owner_resume_enables_refinement(acceptance_goal, prior_activation):
    project, _, cli, run = acceptance_goal
    revision = cli("inspect")[1]["provider_revision"]
    registry_path = project.parent / "registry.json"
    registry = json.loads(registry_path.read_bytes())
    goal = registry["goals"][0]
    goal.update(status="paused", activation_state="active")
    if prior_activation is None:
        goal.pop("activation", None)
    else:
        goal["activation"] = {"schema_version": "loopx_goal_activation_v1", "state": prior_activation}
    registry_path.write_text(json.dumps(registry))
    original, state_before = registry_path.read_bytes(), (project / "state.md").read_bytes()
    code, preview = run("authority-archive", "upgrade")
    assert code == 0, preview
    assert registry_path.read_bytes() == original
    code, upgraded = run("authority-archive", "upgrade", "--execute")
    assert code == 0, upgraded
    migrated = json.loads(registry_path.read_bytes())["goals"][0]
    assert "activation_state" not in migrated and migrated.get("activation", {}).get("state") == "stopped", migrated
    rows = upgraded["goal_activation_upgrade"]["results"]
    assert any(Path(row["backup"]).read_bytes() == original for row in rows if row.get("backup"))
    assert migrated["status"] == "active", "registration no longer owns pause"
    document = project / "resumed-outcome.json"
    document.write_text(json.dumps({"outcome_id": "export", "owner_agent_id": "agent-a",
        "objective": "Produce the export", "requirements": [{"id": "content", "description": "Retain content"}],
        "source": {"ref": "message:owner-resume", "summary": "The owner resumed the export"}}))
    assert cli("inspect")[1]["provider_revision"] == revision, "metadata upgrade must preserve the canonical authority revision"
    args = ("refine", "--agent-id", "agent-a", "--document", str(document),
        "--expected-provider-revision", revision, "--operation-id", "resumed-outcome", "--execute")
    assert cli(*args)[0] == 1, "upgrading metadata never resumes work"
    code, resumed = run("goal-lifecycle", "--goal-id", "goal-acceptance", "--operation", "resume",
        "--actor-kind", "owner", "--execute")
    assert code == 0 and resumed["readback"]["verified"], resumed
    assert cli(*args)[0] == 0
    assert (project / "state.md").read_bytes() == state_before
    assert run("goal-lifecycle", "--goal-id", "goal-acceptance", "--operation", "stop",
        "--actor-kind", "owner", "--execute")[0] == 0
    assert cli(*args)[0] == 1, "typed stop also guards operation replay"


def test_outcome_requirement_identity_survives_configure_verify_and_readback(acceptance_goal):
    project, checks_file, cli, _ = acceptance_goal
    requirement_id = "export:content@v1"
    document = project / "outcome.json"
    document.write_text(json.dumps({"outcome_id": "export", "owner_agent_id": "agent-a",
        "objective": "Produce the export", "todo_ids": ["todo_export"],
        "requirements": [{"id": requirement_id, "description": "Retain the content"}],
        "source": {"ref": "message:initial", "summary": "The owner requested an export"}}), encoding="utf-8")
    code, result = cli("refine", "--agent-id", "agent-a", "--document", str(document),
        "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
        "--operation-id", "opaque-requirement", "--execute")
    assert code == 0, result
    checks_file.write_text(json.dumps({"outcome_id": "export", "criteria": [
        {"id": requirement_id, "validation_argv": [sys.executable, "-c", "pass"]}]}), encoding="utf-8")
    code, result = cli("configure", "--document", str(checks_file), "--operation-id", "opaque-check",
        "--expected-provider-revision", cli("inspect")[1]["provider_revision"], "--execute")
    assert code == 0, result
    code, verified = cli("verify", "--agent-id", "agent-a", "--execute")
    assert code == 0 and verified["checks_passed"], verified
    current = cli("inspect")[1]["goal_acceptance_contract"]
    assert current["verification"]["results"][0]["criterion_id"] == requirement_id
    requirement = current["outcome_requirements"]["outcomes"][0]["requirements"][0]
    assert requirement["id"] == requirement_id and requirement["status"] == "accepted"


def test_owner_configure_validation_failure_success_and_disable(acceptance_goal):
    project, document, cli, _ = acceptance_goal
    code, before = cli("inspect")
    assert code == 0 and before["goal_acceptance_contract"] == {}
    revision = before["provider_revision"]
    code, preview = cli(
        "configure",
        "--document",
        str(document),
        "--expected-provider-revision",
        revision,
    )
    assert code == 0 and preview["status"] == "planned"
    assert cli("inspect")[1] == before
    code, configured = cli(
        "configure",
        "--document",
        str(document),
        "--expected-provider-revision",
        revision,
        "--operation-id",
        "configure-acceptance",
        "--execute",
    )
    assert code == 0, configured
    contract = configured["goal_acceptance_contract"]
    assert "enabled" not in contract and contract["tasks"][0]["state"] == "ready"
    assert "validation_argv" not in json.dumps(configured)
    code, failed = cli("verify", "--agent-id", "agent-a", "--execute")
    assert code == 1 and failed["checks_passed"] is False
    assert cli("inspect")[1]["goal_acceptance_contract"]["status"] == "failed"
    (project / "artifact.txt").write_text("accepted")
    code, passed = cli("verify", "--agent-id", "agent-a", "--execute")
    assert code == 0 and passed["checks_passed"] is True, passed
    assert passed["status"] == "applied" and passed["goal_id"] == "goal-acceptance"
    assert all("oracle" not in row for row in passed["goal_acceptance_contract"]["criteria"])
    observed = cli("inspect")[1]
    assert observed["goal_acceptance_contract"]["status"] == "accepted"
    assert "validation_argv" not in json.dumps(observed)
    code, disabled = cli(
        "disable",
        "--expected-provider-revision",
        observed["provider_revision"],
        "--execute",
    )
    assert code == 0 and disabled["goal_acceptance_contract"] == {}


def test_agents_cannot_rewrite_acceptance_and_stale_owner_write_rejects(
    acceptance_goal,
):
    _, document, cli, _ = acceptance_goal
    original = cli("inspect")[1]
    args = (
        "configure",
        "--document",
        str(document),
        "--expected-provider-revision",
        original["provider_revision"],
        "--execute",
    )
    code, error = cli(*args, "--agent-id", "agent-a")
    assert code == 1, error
    assert cli("inspect")[1] == original
    code, configured = cli(*args)
    assert code == 0, configured
    code, error = cli(*args)
    assert code == 1 and "revision" in error["error"], error
    assert cli("inspect")[1]["goal_acceptance_contract"]["revision"] == 1


def test_cli_rejects_claimed_results_and_missing_configuration_basis(acceptance_goal):
    _, document, cli, _ = acceptance_goal
    code, result = cli("configure", "--document", str(document), "--execute")
    assert code == 1 and "expected-provider-revision" in result["error"]
    code, result = cli("verify", "--document", str(document), "--execute")
    assert code == 1 and "configuration arguments" in result["error"]


@pytest.mark.parametrize("change", ["before", "during"])
def test_changed_verifier_cannot_turn_missing_artifact_into_acceptance(
    acceptance_goal, change
):
    project, document_path, cli, _ = acceptance_goal
    verifier = project / "verify.py"
    verifier.write_text(
        "from pathlib import Path\nPath(__file__).write_text('pass\\n')\n"
        if change == "during"
        else "from pathlib import Path\nassert Path('artifact.txt').read_text() == 'accepted'\n"
    )
    document = json.loads(document_path.read_text())
    criterion = document["criteria"][0]
    criterion["validation_argv"] = [sys.executable, "verify.py"]
    criterion["validation_files"] = [
        {
            "path": "verify.py",
            "sha256": hashlib.sha256(verifier.read_bytes()).hexdigest(),
        }
    ]
    document_path.write_text(json.dumps(document))
    basis = cli("inspect")[1]["provider_revision"]
    code, configured = cli(
        "configure",
        "--document",
        str(document_path),
        "--expected-provider-revision",
        basis,
        "--execute",
    )
    assert code == 0, configured
    if change == "before":
        verifier.write_text("pass\n")
    code, result = cli("verify", "--execute")
    assert code == 1 and result["checks_passed"] is False, result
    assert cli("inspect")[1]["goal_acceptance_contract"]["status"] == "failed"


def test_passing_artifact_check_does_not_hide_unconfirmed_work(acceptance_goal):
    project, document_path, cli, _ = acceptance_goal
    document = json.loads(document_path.read_text())
    document["bindings"] = []
    document_path.write_text(json.dumps(document))
    (project / "artifact.txt").write_text("accepted")
    basis = cli("inspect")[1]["provider_revision"]
    code, result = cli(
        "configure",
        "--document",
        str(document_path),
        "--expected-provider-revision",
        basis,
        "--execute",
    )
    assert code == 0, result
    code, result = cli("verify", "--execute")
    assert (
        code == 1
        and result["checks_passed"] is True
        and result["acceptance_ready"] is False
    )
    assert result["goal_acceptance_contract"]["status"] == "held"


def test_bound_todo_completes_only_after_its_criteria_actually_run(acceptance_goal):
    """The completion plan names criteria; this proves the host runs them.

    Only real execution separates the two attempts below: the configuration,
    the binding and the command are identical, and just the artifact differs.
    """
    project, document, cli, run = acceptance_goal
    code, configured = cli(
        "configure",
        "--document",
        str(document),
        "--expected-provider-revision",
        cli("inspect")[1]["provider_revision"],
        "--execute",
    )
    assert code == 0 and configured["goal_acceptance_contract"]["tasks"] == [
        {
            "todo_id": "todo_export",
            "state": "ready",
            "criterion_ids": ["export"],
            "reason": "The owner confirmed this work's current acceptance association.",
            "reason_code": "goal_acceptance_ready",
            "applicable": True,
        }
    ], configured
    complete = (
        "todo",
        "complete",
        "--todo-id",
        "todo_export",
        "--goal-id",
        "goal-acceptance",
        "--agent-id",
        "agent-a",
    )
    code, refused = run(*complete)
    assert code == 1 and refused["reason_code"] == "goal_acceptance_validation_rejected", refused
    assert refused["goal_acceptance_validation_failure"]["criterion_id"] == "export"
    assert refused["goal_acceptance_validation_failure"]["validation_status"] == "command_failed"
    assert "configured criterion" in refused["reason"]
    assert "validation_argv" not in json.dumps(refused)

    (project / "artifact.txt").write_text("accepted")
    code, completed = run(*complete)
    assert code == 0 and completed["changed"] is True, completed
    evidence = completed["goal_acceptance_completion"]
    assert evidence["results"] == [
        {"criterion_id": "export", "exit_code": 0, "passed": True}
    ]
    assert evidence["contract_digest"] == configured["goal_acceptance_contract"]["digest"]
    assert evidence["source_binding"]["todo_id"] == "todo_export"
    assert "validation_argv" not in json.dumps(completed)
    # Todo criteria passing is not an independent judgment that the Goal is met.
    assert cli("inspect")[1]["goal_acceptance_contract"]["status"] == "unverified"


def _configure(cli, document):
    code, configured = cli(
        "configure",
        "--document",
        str(document),
        "--expected-provider-revision",
        cli("inspect")[1]["provider_revision"],
        "--execute",
    )
    assert code == 0, configured
    return configured


@pytest.mark.parametrize(
    "escape",
    [
        pytest.param((), id="supersede"),
        pytest.param(("--task-class", "blocker"), id="task_class"),
        pytest.param(
            ("--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z"),
            id="deferred",
        ),
    ],
)
def test_bound_work_cannot_be_closed_by_editing_its_way_out_of_the_gate(
    acceptance_goal, escape
):
    """Acceptance binds work, so neither a second terminal verb nor a field the
    guarded party may rewrite can close it without the criteria running.

    `supersede` reaches the same `done: true` write as `complete`; `task_class`
    and `status` are inputs to the old applicability test. Each row closes the
    Todo terminally in the absence of `artifact.txt` if the gate is keyed on the
    command name or on the Todo's current shape.
    """
    _, document, cli, run = acceptance_goal
    _configure(cli, document)
    common = ("--todo-id", "todo_export", "--goal-id", "goal-acceptance", "--agent-id", "agent-a")
    if escape:
        code, updated = run("todo", "update", *common, *escape)
        assert code == 0, updated
        terminal = ("todo", "complete", *common)
    else:
        terminal = ("todo", "supersede", *common, "--reason", "pivot")
    code, refused = run(*terminal)
    assert code == 1, refused
    if escape and "--resume-when" in escape:
        # Completion checks the unsatisfied dependency before artifact validation.
        # Removing that wait must still leave the acceptance binding in force.
        assert refused["reason_code"] == "todo_dependency_pending", refused
        code, resumed = run(
            "todo", "update", *common, "--status", "open", "--clear-resume-when"
        )
        assert code == 0, resumed
        code, refused = run(*terminal)
        assert code == 1, refused
        assert refused["reason_code"] == "goal_acceptance_validation_rejected", refused
    else:
        assert refused["reason_code"] in {
            "goal_acceptance_validation_required",
            "goal_acceptance_stale",
        }, refused
    assert "validation_argv" not in json.dumps(refused)
    # The refusal must be a refusal, not a report: the work stays open.
    contract = cli("inspect")[1]["goal_acceptance_contract"]
    assert contract["status"] != "accepted"
    assert contract["verification"] is None


def test_real_cli_stale_binding_is_projected_for_agent_replan(acceptance_goal):
    _, document, cli, run = acceptance_goal
    basis = cli("inspect")[1]["provider_revision"]
    code, configured = cli(
        "configure", "--document", str(document),
        "--expected-provider-revision", basis, "--execute",
    )
    assert code == 0, configured
    code, updated = run(
        "todo", "update", "--todo-id", "todo_export", "--goal-id", "goal-acceptance",
        "--agent-id", "agent-a", "--text", "Write the export artifact and checksum",
    )
    assert code == 0, updated
    assert cli("inspect")[1]["goal_acceptance_contract"]["tasks"][0]["state"] == "stale"
    code, projected = run("quota", "should-run", "--goal-id", "goal-acceptance", "--agent-id", "agent-a")
    assert code == 0, projected
    assert projected["goal_frontier_projection"]["acceptance_gaps"][0]["kind"] == "goal_acceptance_stale"
    assert "autonomous_replan_obligation" in projected, sorted(projected)
    obligation = projected["autonomous_replan_obligation"]
    assert obligation["triggers"][0]["kind"] == "goal_acceptance_stale"
    assert obligation["triggers"][0]["vision_todo_ids"] == ["todo_export"]
    assert len(obligation["triggers"][0]["frontier_revision"]) == 64


def test_preview_discloses_the_criteria_the_real_call_will_run(acceptance_goal):
    """A preview that hid this showed an unconditional close the real call gates."""
    project, document, cli, run = acceptance_goal
    configured = _configure(cli, document)
    common = ("--todo-id", "todo_export", "--goal-id", "goal-acceptance", "--agent-id", "agent-a")
    code, preview = run("todo", "complete", *common, "--dry-run")
    assert code == 0, preview
    assert preview["goal_acceptance_pending"] == {
        "contract_revision": configured["goal_acceptance_contract"]["revision"],
        "contract_digest": configured["goal_acceptance_contract"]["digest"],
        "criterion_ids": ["export"],
    }
    assert "validation_argv" not in json.dumps(preview)
    assert cli("inspect")[1]["goal_acceptance_contract"]["verification"] is None

    # A previous pass still cannot make supersede run the bound checks.
    (project / "artifact.txt").write_text("accepted")
    code, checked = cli("verify", "--execute")
    assert code == 0 and checked["checks_passed"], checked
    before = cli("inspect")[1]
    for flags in (("--dry-run",), ()):
        code, refused = run("todo", "supersede", *common, "--reason", "covered", *flags)
        assert code == 1 and refused["reason_code"] == "goal_acceptance_validation_required", refused
        assert "goal_acceptance_pending" not in refused and "validation_argv" not in json.dumps(refused)
    after = cli("inspect")[1]
    assert after["provider_revision"] == before["provider_revision"]
    assert after["goal_acceptance_contract"] == before["goal_acceptance_contract"]


def test_unbound_work_projects_recovery_without_changing_acceptance(acceptance_goal):
    _, document_path, cli, run = acceptance_goal
    code, monitor = run(
        "todo", "add", "--goal-id", "goal-acceptance", "--role", "agent",
        "--text", "Observe the public release", "--task-class", "continuous_monitor",
        "--action-kind", "monitor", "--claimed-by", "agent-a",
        "--target-key", "release:acceptance-recovery", "--cadence", "30m",
        "--next-due-at", "2000-01-01T00:00:00+00:00", "--watch-only",
    )
    assert code == 0, monitor
    document = json.loads(document_path.read_text())
    document["bindings"] = []
    document_path.write_text(json.dumps(document))
    _configure(cli, document_path)
    before = cli("inspect")[1]
    code, quota = run("quota", "should-run", "--goal-id", "goal-acceptance", "--agent-id", "agent-a")
    assert code == 0, quota
    assert quota["decision"] == "autonomous_replan_required", quota
    assert quota.get("selected_todo") is None
    assert quota.get("agent_lane_next_action") is None
    packet = quota["autonomous_replan_obligation"]
    assert any(trigger["kind"] == "goal_acceptance_unbound" for trigger in packet["triggers"])
    code, refused = run("todo", "complete", "--goal-id", "goal-acceptance", "--todo-id", "todo_export", "--agent-id", "agent-a")
    assert code == 1 and refused["reason_code"] == "goal_acceptance_unbound", refused
    assert cli("inspect")[1] == before


def test_owner_scope_correction_restores_independent_work_through_real_cli(acceptance_goal):
    project, document_path, cli, run = acceptance_goal
    from loopx.control_plane.goals.goal_frontier.acceptance import acceptance_gaps_from_held_goal_binding

    document = json.loads(document_path.read_text())
    _configure(cli, document_path)
    code, added = run("todo", "add", "--goal-id", "goal-acceptance", "--role", "agent",
                      "--text", "Review independent public sources", "--claimed-by", "agent-a")
    assert code == 0, added
    code, listed = run("todo", "list", "--goal-id", "goal-acceptance", "--role", "agent")
    assert code == 0, listed
    independent = next(row for row in listed["todos"] if row["todo_id"] != "todo_export")
    todo_id = independent["todo_id"]
    assert independent["goal_acceptance_guard"]["state"] == "unbound"
    claim = ("todo", "claim", "--goal-id", "goal-acceptance", "--todo-id", todo_id,
             "--agent-id", "agent-a", "--claimed-by", "agent-a")
    refused_code, refused = run(*claim)
    assert refused_code == 1 and "goal_acceptance_unbound" in json.dumps(refused), refused
    document["scope"] = {"kind": "selected_work", "todo_ids": ["todo_export"]}
    document_path.write_text(json.dumps(document))
    configured = _configure(cli, document_path)
    contract = configured["goal_acceptance_contract"]
    assert contract["scope"] == document["scope"]
    code, claimed = run(*claim)
    assert code == 0, claimed
    after = run("todo", "list", "--goal-id", "goal-acceptance", "--role", "agent")[1]
    recovered = next(row for row in after["todos"] if row["todo_id"] == todo_id)
    assert "goal_acceptance_guard" not in recovered
    assert acceptance_gaps_from_held_goal_binding(
        {"goal_acceptance_contract": contract}, after["todos"], agent_id="agent-a") == []
    # The scoped work's real validator still fails with no artifact; narrowing
    # the scope does not confer acceptance or manufacture validation receipts.
    code, verified = cli("verify", "--execute")
    assert code == 1 and verified["checks_passed"] is False
    (project / "artifact.txt").write_text("accepted")
    assert cli("verify", "--execute")[0] == 0


def test_goal_only_checks_keep_local_work_free_and_outcome_unmet(acceptance_goal):
    project, checks_file, cli, run = acceptance_goal
    outcome_file = project / "goal-outcome.json"
    description = "The external work commitment is fulfilled"
    for outcome_id in ("campaign", "independent"):
        outcome_file.write_text(json.dumps({"outcome_id": outcome_id, "owner_agent_id": "agent-a",
            "objective": f"Complete the authorized {outcome_id} work", "requirements": [
                {"id": "commitment", "description": description}],
            "source": {"ref": f"owner:{outcome_id}", "summary": "The owner retained a Goal-wide commitment"}}))
        code, refined = cli("refine", "--agent-id", "agent-a", "--document", str(outcome_file),
            "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
            "--operation-id", f"goal-only-{outcome_id}", "--execute")
        assert code == 0, refined
    default_contract = cli("inspect")[1]["goal_acceptance_contract"]
    assert default_contract.get("verification") is None
    assert {gap["outcome_id"] for gap in default_contract["outcome_requirements"]["acceptance_gaps"]} == {
        "campaign", "independent"}

    command = [sys.executable, "-c",
        "from pathlib import Path; assert Path('commitment.txt').read_text() == 'fulfilled'"]
    checks_file.write_text(json.dumps({"scope": {"kind": "goal"}, "objective": "Verify the Goal artifact",
        "non_goals": [], "bindings": [], "criteria": [
            {"id": "commitment", "description": description, "validation_argv": command}]}))
    code, configured = cli("configure", "--document", str(checks_file),
        "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
        "--operation-id", "standalone-goal-check", "--execute")
    assert code == 0, configured
    artifact = project / "commitment.txt"
    artifact.write_text("fulfilled")
    code, passed = cli("verify", "--agent-id", "agent-a", "--execute")
    assert code == 0 and passed["checks_passed"] is True, passed
    current = cli("inspect")[1]["goal_acceptance_contract"]
    assert current["status"] == "accepted"
    outcomes = current["outcome_requirements"]["outcomes"]
    assert {outcome["id"]: outcome["requirements"][0]["status"] for outcome in outcomes} == {
        "campaign": "unverified", "independent": "unverified"}
    artifact.unlink()

    checks_file.write_text(json.dumps({"outcome_id": "campaign", "scope": {"kind": "goal"},
        "criteria": [{"id": "commitment", "validation_argv": command}]}))
    code, configured = cli("configure", "--document", str(checks_file),
        "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
        "--operation-id", "goal-only-configure", "--execute")
    assert code == 0, configured
    contract = configured["goal_acceptance_contract"]
    assert contract["scope"] == {"kind": "goal"}
    assert contract["tasks"] == [] and contract["held_todo_ids"] == []
    assert contract["status"] == "stale"
    assert contract["outcome_requirements"]["acceptance_gaps"][0]["kind"] == "goal_outcome_uncovered"
    code, failed = cli("verify", "--agent-id", "agent-a", "--execute")
    assert code == 1 and failed["checks_passed"] is False, failed
    assert cli("inspect")[1]["goal_acceptance_contract"]["status"] == "failed"
    code, completed = run("todo", "complete", "--goal-id", "goal-acceptance",
        "--todo-id", "todo_export", "--agent-id", "agent-a")
    assert code == 0, completed
    code, quota = run("quota", "should-run", "--goal-id", "goal-acceptance", "--agent-id", "agent-a")
    assert code == 0, quota
    assert quota["decision"] == "autonomous_replan_required", quota
    assert quota["goal_frontier_projection"].get("terminal_state") is None
    artifact.write_text("fulfilled")
    code, passed = cli("verify", "--agent-id", "agent-a", "--execute")
    assert code == 0 and passed["checks_passed"] is True, passed
    current = cli("inspect")[1]["goal_acceptance_contract"]
    assert current["status"] == "accepted"
    outcomes = current["outcome_requirements"]["outcomes"]
    assert {outcome["id"]: outcome["requirements"][0]["status"] for outcome in outcomes} == {
        "campaign": "accepted", "independent": "unverified"}
    assert {gap["outcome_id"] for gap in current["outcome_requirements"]["acceptance_gaps"]} == {"independent"}


def test_replanning_does_not_recommend_an_incumbent_after_its_gate_fails(acceptance_goal):
    _, document, cli, _ = acceptance_goal

    def submit(operation, **payload):
        document.write_text(json.dumps(payload))
        code, result = cli("bootstrap-tree" if operation == "create" else "evaluate-tree",
            "--document", str(document), "--operation-id", operation, "--agent-id", "agent-a",
            "--expected-provider-revision", cli("inspect")[1]["provider_revision"], "--execute")
        assert code == 0, result
        tree = cli("inspect")[1]["goal_acceptance_contract"]["acceptance_tree"]
        assert tree == result["goal_acceptance_contract"]["acceptance_tree"]
        return tree

    submit("create", objective="Keep correct output fast", gates=[{"id": "check", "title": "Correct"}],
           metrics=[{"id": "speed", "metric": "latency", "unit": "ms", "higher_is_better": False}])
    passed = [{"gate_id": "check", "passed": True}]
    for turn, (candidate, value) in enumerate([("A", 12), ("B", 12.2), ("C", 12.1)], 1):
        stalled = submit(candidate, candidate_ref=candidate, gate_results=passed,
            metric_readings=[{"metric_id": "speed", "value": value, "candidate_ref": candidate, "turn_index": turn}])
    assert stalled["turn_guidance"]["stalled_metrics"][0]["best_candidate_ref"] == "A"
    failed = submit("fail", candidate_ref="A", gate_results=[{"gate_id": "check", "passed": False}])
    assert failed["milestone_status"] == "blocked_m1_prerequisite"
    peer = submit("peer", candidate_ref="B", gate_results=passed)
    assert "A" not in peer["gates"][0]["verified_candidate_refs"]
    assert peer["milestone_status"] == "gates_verified"
    assert "turn_guidance" not in peer
    assert peer["metrics"][0]["ratchet"] == stalled["metrics"][0]["ratchet"]
    restored = submit("restore", candidate_ref="A", gate_results=passed)
    assert restored["turn_guidance"]["stalled_metrics"][0]["best_candidate_ref"] == "A"


def test_run_tree_retries_failed_gate_before_repeating_dependent_measurement(acceptance_goal):
    project, document, acceptance, _ = acceptance_goal
    gate = "gate.correct"
    dependent = "metric.speed"
    independent = "metric.size"

    def metric(name, prerequisite):
        return {"id": name, "title": name, "metric": name, "unit": "units", "higher_is_better": True,
                "prerequisite_gate_ids": [prerequisite], "measure_argv": [sys.executable, "-c",
                    f"from pathlib import Path; Path('{name}').open('a').write('x'); print(Path('score').read_text())"]}

    def apply(operation, action="run-tree", candidate="trial", **options):
        code, before = acceptance("inspect")
        assert code == 0, before
        document.write_text(json.dumps(options))
        code, result = acceptance(action, "--document", str(document), "--agent-id", "agent-a",
            "--expected-provider-revision", before["provider_revision"], "--operation-id", operation, "--execute",
            *(["--candidate-ref", candidate] if action == "run-tree" else []))
        assert code == 0, result
        code, after = acceptance("inspect")
        assert code == 0 and after["provider_revision"] == result["provider_revision"]
        tree = after["goal_acceptance_contract"]["acceptance_tree"]
        assert tree == result["goal_acceptance_contract"]["acceptance_tree"]
        return tree, next(row for row in tree["metrics"] if row["id"] == dependent)

    def counts():
        return tuple(len((project / name).read_text()) for name in ("checks", dependent, independent))

    apply("create", "bootstrap-tree", objective="Keep valid exports fast.",
          gates=[{"id": gate, "title": "Export is correct", "check_argv": [sys.executable, "-c",
                 "from pathlib import Path; Path('checks').open('a').write('x'); print(Path('correct').read_text())"],
                  "threshold": {"operator": ">=", "value": 1, "unit": "checks"}},
                 {"id": "gate.format", "title": "Valid format", "check_argv": [sys.executable, "-c", "pass"]}],
          metrics=[metric(dependent, gate), metric(independent, "gate.format")])
    (project / "correct").write_text("1")
    (project / "score").write_text("10")
    _, baseline = apply("baseline", candidate="original")
    assert baseline["ratchet"]["best_value"] == 10
    (project / "score").write_text("50")
    (project / "correct").write_text("0")
    failed, diagnostic = apply("failed")
    assert failed["turn_guidance"]["recommended_action"] == "repair_prerequisite_gates_before_metric_optimization"
    assert diagnostic["history"][-1]["status"] == "diagnostic_only"
    assert diagnostic["ratchet"]["best_candidate_ref"] == "original"
    first = counts()
    blocked, retry = apply("retry")
    assert blocked["turn_guidance"] == failed["turn_guidance"]
    assert counts() == (first[0] + 1, first[1], first[2] + 1)
    assert retry == diagnostic
    apply("explicit", metric_ids=[dependent])
    assert counts() == (first[0] + 2, first[1] + 1, first[2] + 1)
    apply("different", candidate="other")
    assert counts() == (first[0] + 3, first[1] + 2, first[2] + 2)
    (project / "correct").write_text("1")
    repaired, promoted = apply("repair", candidate="other")
    assert counts() == (first[0] + 4, first[1] + 3, first[2] + 3)
    assert repaired["milestone_status"] == "ratchet_promoted"
    assert promoted["ratchet"]["best_candidate_ref"] == "other"
    assert promoted["ratchet"]["best_value"] == 50


@pytest.mark.parametrize("changed", ["check.py", "policy.json", "during"])
def test_run_tree_keeps_explicit_baseline_gate_inputs_fixed(acceptance_goal, changed):
    project, document, cli, _ = acceptance_goal
    script = ("from pathlib import Path\nimport sys, json, runpy\n"
              "Path('ran').write_text('checked')\n"
              "minimum = json.loads(Path(sys.argv[2]).read_text())['minimum']\n"
              "assert runpy.run_path('implementation.py')['score'] >= minimum\n")
    files = {"check.py": script, "policy.json": '{"minimum": 5}'}
    for name, value in files.items():
        (project / name).write_text(value)
    pins = [{"path": name, "sha256": hashlib.sha256(value.encode()).hexdigest()} for name, value in files.items()]
    (project / "implementation.py").write_text("score = 1")
    document.write_text(json.dumps({"objective": "Validate output against a fixed minimum.",
        "gates": [{"id": "correct", "title": "Check score",
                   "validation_files": pins, "check_argv": [sys.executable, "check.py", "--config", "policy.json"]}]}))
    revision = cli("inspect")[1]["provider_revision"]
    code, boot = cli("bootstrap-tree", "--document", str(document), "--agent-id", "agent-a",
                     "--expected-provider-revision", revision, "--operation-id", "setup", "--execute")
    assert code == 0, boot

    def run(op, revision):
        return cli("run-tree", "--candidate-ref", op,
                   "--agent-id", "agent-a", "--expected-provider-revision", revision,
                   "--operation-id", op, "--execute")

    code, rejected = run("original", boot["provider_revision"])
    assert code == 0, rejected
    original = rejected["goal_acceptance_contract"]["acceptance_tree"]
    assert original["gates"][0]["verdict"] == "failed"
    (project / "ran").unlink()
    if changed == "during":
        (project / "implementation.py").write_text("from pathlib import Path\nPath('policy.json').write_text('{}')\nscore = 5")
    else:
        (project / changed).write_text("pass\n" if changed == "check.py" else '{"minimum": 0}')
    code, drift = run("drift", rejected["provider_revision"])
    assert code == 1, drift
    assert "baseline" in str(drift)
    assert (project / "ran").exists() == (changed == "during")
    current = cli("inspect")[1]
    assert current["provider_revision"] == rejected["provider_revision"]
    assert current["goal_acceptance_contract"]["acceptance_tree"] == original
    for name, value in files.items():
        (project / name).write_text(value)
    (project / "implementation.py").write_text("score = 5")
    code, fixed = run("fixed", current["provider_revision"])
    assert code == 0, fixed
    assert fixed["goal_acceptance_contract"]["acceptance_tree"]["gates"][0]["verdict"] == "passed"
    document.write_text(json.dumps({"update_gates": [{"id": "correct", "validation_files": []}]}))
    code, attempted = cli("evolve-tree", "--document", str(document), "--agent-id", "agent-a",
                          "--expected-provider-revision", fixed["provider_revision"], "--operation-id", "unpin", "--execute")
    assert code == 0, attempted
    held = cli("inspect")[1]["goal_acceptance_contract"]["acceptance_tree"]
    assert held["pending_owner_gate"]["violations"][0]["code"] == "gate_check_rewritten"
    assert held["gates"] == fixed["goal_acceptance_contract"]["acceptance_tree"]["gates"]
    assert held["gates"][0]["validation_files"] == pins


def test_run_tree_requires_same_measurement_files_in_both_arms(acceptance_goal):
    project, document, cli, _ = acceptance_goal
    baseline = project.parent / "baseline"
    baseline.mkdir()
    script = "from pathlib import Path\nprint(Path('scale').read_text())\n"
    files = {"measure.py": script, "scale": "10"}
    for root in (project, baseline):
        for name, value in files.items():
            (root / name).write_text(value)
    pins = [{"path": k, "sha256": hashlib.sha256(v.encode()).hexdigest()} for k, v in files.items()]
    document.write_text(json.dumps({"objective": "Keep the measurement method fixed.",
        "metrics": [{"id": "speed", "metric": "latency", "unit": "ms", "higher_is_better": False,
                     "measure_argv": [sys.executable, "measure.py"], "validation_files": pins}]}))
    revision = cli("inspect")[1]["provider_revision"]
    code, boot = cli("bootstrap-tree", "--document", str(document), "--agent-id", "agent-a",
                     "--expected-provider-revision", revision, "--operation-id", "setup", "--execute")
    assert code == 0, boot

    def run(op):
        return cli("run-tree", "--candidate-ref", op, "--baseline-cwd", str(baseline),
                   "--agent-id", "agent-a", "--expected-provider-revision", boot["provider_revision"],
                   "--operation-id", op, "--execute")

    # Inspect can add setup guidance absent from the bootstrap receipt.
    # Compare the complete readback before and after every refused run.
    code, initial = cli("inspect")
    assert code == 0 and initial["provider_revision"] == boot["provider_revision"]
    original = initial["goal_acceptance_contract"]["acceptance_tree"]
    assert original["digest"] == boot["goal_acceptance_contract"]["acceptance_tree"]["digest"]
    assert original["metrics"][0]["validation_files"] == pins

    # Matching programs in both arms can still differ from the pinned evaluator.
    for op, roots, name, value, reason in [
        ("baseline", (baseline,), "scale", "20", "declared baseline"),
        ("candidate", (project,), "measure.py", "print(1)", "measurement program differs"),
        ("both", (project, baseline), "measure.py", "print(1)", "declared baseline"),
    ]:
        for root in roots:
            (root / name).write_text(value)
        code, drift = run(op)
        assert code == 1, drift
        assert reason in drift["error"], drift
        current = cli("inspect")[1]
        assert current["provider_revision"] == boot["provider_revision"]
        assert current["goal_acceptance_contract"]["acceptance_tree"] == original
        for root in roots:
            (root / name).write_text(files[name])
    code, accepted = run("unchanged")
    assert code == 0, accepted
    metric = accepted["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]
    assert metric["validation_files"] == pins
    assert metric["history"][-1]["candidate_ref"] == "unchanged"


@pytest.mark.parametrize("paired", [False, True])
def test_run_tree_rechecks_files_on_provider_retry_and_preserves_replay(acceptance_goal, monkeypatch, paired):
    from loopx.capabilities.machine_configuration.verify_tree_packs import run_goal_acceptance_tree
    from loopx.control_plane.goals import acceptance

    project, document, cli, run = acceptance_goal
    baseline = project.parent / "baseline"
    baseline.mkdir()
    for root in (project, baseline):
        (root / "policy").write_text("strict")
    policy = (baseline if paired else project) / "policy"
    pins = [{"path": "policy", "sha256": hashlib.sha256(b"strict").hexdigest()}]
    value = "Path('output').read_text()" if paired else "1"
    argv = [sys.executable, "-c", f"from pathlib import Path; assert Path('policy').read_text() == 'strict'; print({value})"]
    gate = {"id": "check", "title": "Check", "validation_files": pins, "check_argv": argv}
    metric = {"id": "time", "metric": "time", "higher_is_better": False, "unit": "ms",
              "validation_files": pins, "measure_argv": argv}
    if paired:
        # Same relative path, deliberately distinct candidate and baseline versions.
        (project / "output").write_text("1")
        (baseline / "output").write_text("3")
        gate["snapshot_inputs"] = metric["snapshot_inputs"] = ["output"]
    document.write_text(json.dumps({"objective": "Check the policy.", "gates": [gate],
                                    "metrics": [metric] if paired else []}))
    code, boot = cli("bootstrap-tree", "--document", str(document), "--agent-id", "agent-a",
                     "--expected-provider-revision", cli("inspect")[1]["provider_revision"],
                     "--operation-id", "start", "--execute")
    assert code == 0, boot
    commit = acceptance.mutate_goal_acceptance_tree
    attempts = []

    def interleave(**kwargs):
        assert kwargs["tree_operation"] == "run_commit"
        assert kwargs["document"]["gate_results"][0]["passed"] is True
        if paired:
            assert kwargs["document"]["metric_readings"][0]["runner_strategy"] == "paired_abba"
        attempts.append(kwargs)
        if len(attempts) == 1:
            code, peer = run("todo", "add", "--goal-id", "goal-acceptance", "--role", "agent",
                             "--text", "Unrelated revision")
            assert code == 0, peer
        elif len(attempts) == 2:
            policy.write_text("changed")
        return commit(**kwargs)

    monkeypatch.setattr(acceptance, "mutate_goal_acceptance_tree", interleave)
    with pytest.raises(acceptance.GoalAcceptanceRejected) as rejected:
        run_goal_acceptance_tree(registry_path=project.parent / "registry.json",
            runtime_root=project.parent / "runtime", goal_id="goal-acceptance", agent_id="agent-a",
            options={"baseline_workspace_root": str(baseline)} if paired else {},
            operation_id="sample", expected_provider_revision=boot["provider_revision"])
    assert "declared baseline" in rejected.value.payload["error_detail"]
    assert len(attempts) == 2
    current = cli("inspect")[1]
    assert current["provider_revision"] == attempts[1]["expected_provider_revision"]
    assert current["goal_acceptance_contract"]["acceptance_tree"] == boot["goal_acceptance_contract"]["acceptance_tree"]
    policy.write_text("strict")
    if paired:
        for root, original in ((project, "1"), (baseline, "3")):
            (root / "output").write_text("2")
            with pytest.raises(acceptance.GoalAcceptanceRejected) as changed:
                commit(**attempts[1])
            assert "snapshot" in changed.value.payload["error_detail"]
            (root / "output").write_text(original)
    applied = commit(**attempts[1])
    policy.write_text("later")
    replay = commit(**attempts[1])
    assert replay["status"] == "replayed"
    assert cli("inspect")[1]["provider_revision"] == applied["provider_revision"]
    receipt = replay["tree_execution_receipt"]
    assert receipt == applied["tree_execution_receipt"]
    if paired:
        tree = boot["goal_acceptance_contract"]["acceptance_tree"]
        assert (receipt["source_tree_digest"], receipt["source_tree_revision"]) == (tree["digest"], tree["revision"])
        assert receipt["input_snapshots"] == [
            {"metric_id": "time", "sha256": attempts[1]["document"]["metric_readings"][0]["snapshot_sha256"]},
            {"gate_id": "check", "sha256": attempts[1]["document"]["gate_results"][0]["snapshot_sha256"]}]
        assert str(project) not in json.dumps(receipt)
    else:
        assert "input_snapshots" not in receipt


def test_run_tree_snapshot_metric_needs_current_gate_for_reused_candidate(acceptance_goal):
    project, document, cli, _ = acceptance_goal
    output = project / "output"
    output.write_text("correct 10")
    script = "from pathlib import Path\nprint(Path('output').read_text().split()[1])\n"
    (project / "measure.py").write_text(script)
    check = "from pathlib import Path; assert Path('output').read_text().split()[0] == 'correct'"
    gate = {"id": "correct", "title": "Check output", "check_argv": [sys.executable, "-c", check]}
    metric = {"id": "speed", "metric": "latency", "unit": "ms", "higher_is_better": False,
              "validation_files": [{"path": "measure.py", "sha256": hashlib.sha256(script.encode()).hexdigest()}],
              "measure_argv": [sys.executable, "measure.py"], "snapshot_inputs": ["output"]}

    def apply(op, **options):
        document.write_text(json.dumps(options))
        code, result = cli("bootstrap-tree" if op == "create" else "run-tree",
            "--document", str(document), "--agent-id", "agent-a", "--operation-id", op,
            "--expected-provider-revision", cli("inspect")[1]["provider_revision"], "--execute")
        assert code == 0, result
        return result["goal_acceptance_contract"]["acceptance_tree"]["metrics"][0]

    apply("create", objective="Keep correct output fast", gates=[gate], metrics=[metric])
    first = apply("original", candidate_ref="worktree")
    assert first["ratchet"]["best_value"] == 10
    output.write_text("wrong 1")
    stale = apply("filtered", candidate_ref="worktree", gate_ids=[], metric_ids=["speed"])
    assert stale["ratchet"]["best_value"] == 10
    assert stale["history"][-1]["status"] == "diagnostic_only"
    assert stale["history"][-1]["failing_gate_ids"] == ["correct"]
    output.write_text("correct 2")
    repaired = apply("fresh", candidate_ref="worktree")
    assert repaired["ratchet"]["best_value"] == 2


def test_snapshot_checkpoint_identity_follows_content_not_workspace_name(acceptance_goal):
    project, document, cli, _ = acceptance_goal
    output = project / "output"
    script = "from pathlib import Path\nprint(Path('output').read_text())\n"
    (project / "measure.py").write_text(script)
    files = {"validation_files": [{"path": "measure.py", "sha256": hashlib.sha256(script.encode()).hexdigest()}],
             "snapshot_inputs": ["output"]}
    gate = {"id": "correct", "title": "Correct", **files,
            "check_argv": [sys.executable, "-c", "from pathlib import Path; assert int(Path('output').read_text()) > 0"]}
    metric = {"id": "speed", "metric": "latency", "unit": "ms", "higher_is_better": False,
              **files, "measure_argv": [sys.executable, "measure.py"]}

    def submit(op, verb="run-tree", **options):
        document.write_text(json.dumps(options))
        return cli(verb, "--document", str(document), "--agent-id", "agent-a", "--operation-id", op,
                   "--expected-provider-revision", cli("inspect")[1]["provider_revision"], "--execute")

    def run(op, value):
        output.write_text(str(value))
        code, result = submit(op, candidate_ref="worktree")
        assert code == 0, result
        tree = result["goal_acceptance_contract"]["acceptance_tree"]
        receipt = result["tree_execution_receipt"]
        assert receipt["candidate_ref"] == "worktree"
        assert receipt["snapshot_candidate_ref"] == tree["metrics"][0]["history"][-1]["candidate_ref"]
        assert receipt["snapshot_candidate_ref"] in tree["gates"][0]["verified_candidate_refs"]
        return tree

    assert submit("create", "bootstrap-tree", objective="Keep correct output fast", gates=[gate], metrics=[metric])[0] == 0
    first = run("first", 10)
    best = first["metrics"][0]["ratchet"]["best_candidate_ref"]
    before = cli("inspect")[1]["provider_revision"]
    passes = {"gate_results": [{"gate_id": "correct", "passed": True}]}
    score = {"metric_readings": [{"metric_id": "speed", "candidate_ref": "worktree", "value": 1}]}
    for index, payload in enumerate([passes, score, {**passes, **score}]):
        code, refused = submit(f"manual-{index}", "evaluate-tree", candidate_ref="worktree", **payload)
        assert code == 1 and "run-tree" in json.dumps(refused)
        assert cli("inspect")[1]["provider_revision"] == before
    slower = run("slower", 20)
    assert slower["metrics"][0]["ratchet"]["best_value"] == 10
    assert slower["metrics"][0]["history"][-1]["candidate_ref"] != best
    restored = run("restored", 10)
    assert restored["metrics"][0]["history"][-1]["candidate_ref"] == best
