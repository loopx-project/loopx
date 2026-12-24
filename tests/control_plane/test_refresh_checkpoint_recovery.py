"""Real CLI recovery: missing checkpoint must not require another work Turn."""

from copy import deepcopy
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest
from loopx.state_refresh import render_state_refresh_markdown

from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    REPO_ROOT,
    GOAL_ID,
    TODO_ID,
    TURN_ID,
    _initialize_git_checkout,
    _run_cli,
    _write_fixture,
    _spend_run_count,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    with managed_module_sqlite_runtime(tmp_path_factory, "refresh-checkpoint-recovery"):
        yield


def _assert_checkpoint_instructions(rendered: str) -> None:
    assert "checkpoint-context" in rendered
    assert "--checkpoint-read-context" in rendered
    assert "same Goal, Agent, Todo/obligation, Turn, and delivery fields" in rendered
    assert "Remove previously executed state-mutation options" in rendered
    for option in (
        "--next-action", "--next-action-basis", "--autonomous-replan-recorded", "--repair-delta-kind",
        "--usage-json", "--usage-codex-session",
    ):
        assert option in rendered
    assert "even when their values are unchanged" in rendered
    assert "only one valid vision decision" in rendered


@pytest.fixture
def first_refresh():
    return {
        "ok": True, "appended": True, "dry_run": False,
        "refresh_recovery": {"decision": "append", "reason": "first_writeback"},
        "settlement_identity": {"turn_instance_id": TURN_ID},
        "vision_checkpoint": {
            "required": True, "satisfied": False, "decision": "missing_required",
            "required_resolution": ["write_vision_patch"],
        },
        "state_projection_gap": {"recommended_action": "Inspect the remaining scope."},
    }


@pytest.mark.parametrize("missing_baseline", [True, False, None])
def test_first_markdown_explains_checkpoint_without_mutating_payload(
    first_refresh, missing_baseline,
):
    if missing_baseline is not None:
        first_refresh["vision_checkpoint"]["missing_baseline"] = missing_baseline
    before = deepcopy(first_refresh)
    rendered = render_state_refresh_markdown(first_refresh)
    _assert_checkpoint_instructions(rendered)
    assert "writeback succeeded" in rendered
    assert "required vision checkpoint is still unsatisfied" in rendered
    assert "one-spend settlement order" in rendered
    assert "does not certify acceptance or bypass replan, identity, or terminal gates" in rendered
    if missing_baseline is True:
        assert "No persisted vision baseline is available" in rendered
        assert "--vision-unchanged-reason" not in rendered
    else:
        assert "No persisted vision baseline is available" not in rendered
        assert "only if a persisted vision exists and its scope and acceptance still apply" in rendered
    assert rendered.index("vision_checkpoint_required_resolution") < rendered.index("writeback succeeded")
    assert rendered.index("writeback succeeded") < rendered.index("state_projection_gap")
    assert render_state_refresh_markdown(first_refresh) == rendered
    assert first_refresh == before


@pytest.mark.parametrize("field,value", [
    ("ok", False), ("ok", 1), ("appended", False), ("appended", 1),
    ("dry_run", True), ("dry_run", 0), ("dry_run", None),
    ("settlement_identity", None), ("settlement_identity", {}),
    ("settlement_identity", "invalid"), ("refresh_recovery", None),
    ("vision_checkpoint", None), ("vision_checkpoint", "invalid"),
    ("refresh_recovery.reason", "other"), ("refresh_recovery.reason", None),
    ("refresh_recovery.decision", "supplement_checkpoint"),
    ("vision_checkpoint.required", False), ("vision_checkpoint.required", 1),
    ("vision_checkpoint.satisfied", True), ("vision_checkpoint.satisfied", 0),
    ("vision_checkpoint.decision", "not_required"),
])
def test_first_markdown_hint_requires_first_committed_missing_checkpoint(
    first_refresh, field, value,
):
    # Stay within the existing renderer's supported input domain.
    keys = field.split(".")
    target = first_refresh if len(keys) == 1 else first_refresh[keys[0]]
    if value is None:
        target.pop(keys[-1])
    else:
        target[keys[-1]] = value
    rendered = render_state_refresh_markdown(first_refresh)
    assert "Submit a checkpoint-only refresh" not in rendered
    assert "state_projection_gap" in rendered


@pytest.mark.parametrize("decision", ["replay", "repair_receipt", "reject"])
def test_recovery_markdown_preserves_routing_and_error_precedence(decision):
    payload = {
        "ok": decision != "reject",
        "refresh_recovery": {"decision": decision, "reason": "original_writeback_preserved"},
        "vision_checkpoint": {"decision": "missing_required", "satisfied": False},
    }
    if decision == "reject":
        payload["error"] = "committed_writeback_payload_conflict"
    rendered = render_state_refresh_markdown(payload)
    assert "missing_required" in rendered
    assert "original writeback preserved" in rendered
    assert "writeback succeeded" not in rendered
    assert "None" not in rendered
    if decision == "reject":
        assert payload["error"] in rendered
        assert "Submit a checkpoint-only refresh" not in rendered
    else:
        _assert_checkpoint_instructions(rendered)
        assert "only if a persisted vision exists and its scope and acceptance still apply" in rendered
    payload["vision_checkpoint"].update(decision="patched", satisfied=True)
    assert "Submit a checkpoint-only refresh" not in render_state_refresh_markdown(payload)


@pytest.mark.parametrize("decision", ["unchanged", "patch"])
def test_same_turn_checkpoint_supplement_with_read_context_is_idempotent(tmp_path: Path, decision: str):
    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    rc, initial = _run_cli(
        registry,
        runtime,
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        "--agent-id",
        AGENT_ID,
        "--vision-summary",
        "Validate the scoped change.",
        "--vision-acceptance",
        "Focused validation passes.",
        "--no-global-sync",
        "--suppress-external-sinks",
        cwd=project,
    )
    assert rc == 0, initial
    binding = (
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
    )
    rc, guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        *binding,
        cwd=project,
    )
    assert rc == 0, guard
    args = (
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        *binding,
        "--classification",
        "validated_change",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
    )
    mutation = ("--next-action", "Verify the scoped delivery evidence.") if decision == "patch" else ()
    if mutation:
        args += ("--progress-scope", "goal")
        # Capture the actual first Markdown stdout, not a JSON-then-replay result.
        result = subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--registry", str(registry),
             "--runtime-root", str(runtime), "--format", "markdown", *args, *mutation],
            cwd=project, capture_output=True, text=True, check=False,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        )
        assert result.returncode == 0, (result.stdout, result.stderr)
        _assert_checkpoint_instructions(result.stdout)
        assert "writeback succeeded" in result.stdout
        rows = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
        first = json.loads(rows.read_text(encoding="utf-8").splitlines()[-1])
    else:
        rc, first = _run_cli(registry, runtime, *args, cwd=project)
        assert rc == 0, first
        assert first["ok"] is True and first["appended"] is True
        assert first["dry_run"] is False
        _assert_checkpoint_instructions(render_state_refresh_markdown(first))
    assert first["refresh_recovery"]["decision"] == "append"
    assert first["refresh_recovery"]["reason"] == "first_writeback"
    assert first["settlement_identity"]["turn_instance_id"] == TURN_ID
    assert first["vision_checkpoint"]["decision"] == "missing_required"
    original_bytes = Path(first["json_path"]).read_bytes()
    state_path = project / ".codex" / "goals" / GOAL_ID / "ACTIVE_GOAL_STATE.md"
    original_state = state_path.read_bytes()
    if mutation:
        assert mutation[1] not in original_state.decode("utf-8")
        assert first["recommended_action_resolution"]["recommended_action_source"] == "agent_lane_step"
        assert first["recommended_action_resolution"]["recommended_action"] == mutation[1]
    supplement = (
        (
            "--vision-unchanged-reason",
            "The accepted scope and evidence remain applicable.",
        )
        if decision == "unchanged"
        else ("--vision-last-patch", "Validation evidence checked.")
    )
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    before_preview = index.read_bytes()
    if mutation:
        rc, rejected = _run_cli(registry, runtime, *args, *mutation, *supplement, cwd=project)
        assert rc == 1, rejected
        assert rejected["refresh_recovery"]["reason"] == "checkpoint_supplement_must_not_repeat_mutations"
        assert index.read_bytes() == before_preview
        assert Path(first["json_path"]).read_bytes() == original_bytes
        assert state_path.read_bytes() == original_state
        assert _spend_run_count(runtime) == 0
    rc, context = _run_cli(registry, runtime, "checkpoint-context", "--goal-id", GOAL_ID, *binding, cwd=project)
    assert rc == 0, context
    supplement += ("--checkpoint-read-context", context["read_context_id"])
    rc, preview = _run_cli(
        registry, runtime, *args, *supplement, "--dry-run", cwd=tmp_path
    )
    assert rc == 0, preview
    assert index.read_bytes() == before_preview
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: _run_cli(registry, runtime, *args, *supplement, cwd=tmp_path),
                range(2),
            )
        )
    assert all(rc == 0 for rc, _ in results), results
    assert sum(result["appended"] for _, result in results) == 1
    repaired = next(result for _, result in results if result["appended"])
    assert repaired["appended"] is True
    assert repaired["refresh_recovery"]["decision"] == "supplement_checkpoint"
    assert repaired["vision_checkpoint"]["satisfied"] is True
    assert repaired["settlement_identity"] == first["settlement_identity"]
    assert repaired["delivery_workspace"] == first["delivery_workspace"]
    assert Path(first["json_path"]).read_bytes() == original_bytes
    assert state_path.read_bytes() == original_state
    after_supplement = index.read_bytes()
    rc, replay = _run_cli(registry, runtime, *args, *supplement, cwd=tmp_path)
    assert rc == 0, replay
    assert replay["appended"] is False
    assert replay["idempotent_replay"] is True
    assert replay["vision_checkpoint"]["satisfied"] is True
    assert index.read_bytes() == after_supplement
    rc, conflict = _run_cli(
        registry,
        runtime,
        *args,
        "--vision-unchanged-reason",
        "A different checkpoint decision.",
        cwd=project,
    )
    assert rc == 1, conflict
    assert conflict["appended"] is False
    assert (
        conflict["refresh_recovery"]["reason"] == "committed_vision_decision_conflict"
    )
    assert _spend_run_count(runtime) == 0
    spend = (
        "quota",
        "spend-slot",
        "--goal-id",
        GOAL_ID,
        *binding,
        "--source",
        "heartbeat",
        "--slots",
        "1",
        "--execute",
    )
    for _ in range(2):
        rc, result = _run_cli(registry, runtime, *spend, cwd=project)
        assert rc == 0, result
    assert _spend_run_count(runtime) == 1


def test_checkpoint_only_recovery_bypasses_open_todo_completion_validation(
    tmp_path: Path,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    _initialize_git_checkout(project)
    state_path = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state_text = state_path.read_text(encoding="utf-8")
    selected_marker = (
        f"todo_id={TODO_ID} status=open claimed_by={AGENT_ID} "
        "task_class=advancement_task action_kind=validate "
        "-->"
    )
    assert selected_marker in state_text
    turn_id = "turn-checkpoint-open-validator"
    binding = (
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        turn_id,
    )
    rc, guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        *binding,
        cwd=project,
    )
    assert rc == 0, guard
    assert guard["decision"] == "run"
    assert guard["selected_todo"]["todo_id"] == TODO_ID

    delivery = (
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        *binding,
        "--classification",
        "validated_progress",
        "--progress-scope",
        "goal",
        "--delivery-batch-scale",
        "implementation",
        "--delivery-outcome",
        "outcome_progress",
        "--delivery-workspace-path",
        str(project),
        "--progress-result-class",
        "advanced",
        "--progress-surface-id",
        "surface:checkpoint-recovery",
        "--progress-probe-kind",
        "probe:checkpoint-recovery",
        "--progress-evidence-id",
        "evidence:checkpoint-recovery",
        "--no-global-sync",
        "--suppress-external-sinks",
    )
    mutations = (
        "--next-action",
        "Inspect the remaining checkpoint recovery scope.",
    )
    rc, first = _run_cli(registry, runtime, *delivery, *mutations, cwd=project)
    assert rc == 0, first
    assert first["appended"] is True
    assert first["vision_checkpoint"]["decision"] == "missing_required"

    checkpoint = first["vision_checkpoint"]
    assert checkpoint["missing_baseline"] is True
    assert checkpoint["required_resolution"] == ["write_vision_patch"]
    instructions = render_state_refresh_markdown(first)
    _assert_checkpoint_instructions(instructions)
    assert "No persisted vision baseline is available" in instructions
    assert "--vision-unchanged-reason" not in instructions

    # A controller may install completion validation before checkpoint repair.
    # The supplement repairs the existing receipt while the Todo remains open.
    rc, current = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, cwd=project)
    assert rc == 0, current
    rc, updated = _run_cli(registry, runtime, "todo", "update", "--goal-id", GOAL_ID,
        "--todo-id", TODO_ID, "--agent-id", AGENT_ID, "--validation-command", "pytest",
        "--update-operation-id", "fixture-checkpoint-validation",
        "--update-expected-provider-revision", str(current["authority_read"]["provider_revision"]),
        "--execute", cwd=project)
    assert rc == 0 and updated["ok"], updated

    vision = (
        "--vision-summary",
        "Continue the accepted checkpoint recovery scope.",
        "--vision-acceptance",
        "The exact recovery preserves validation and identity fences.",
    )
    rc, rejected = _run_cli(
        registry, runtime, *delivery, *mutations, *vision, cwd=project
    )
    assert rc == 1, rejected
    assert (
        rejected["refresh_recovery"]["reason"]
        == "checkpoint_supplement_must_not_repeat_mutations"
    )

    wrong_binding = list(delivery)
    wrong_todo_index = wrong_binding.index(TODO_ID)
    wrong_binding[wrong_todo_index] = "todo_chain_000000000001"
    rc, wrong_identity = _run_cli(
        registry, runtime, *wrong_binding, *vision, cwd=project
    )
    assert rc == 1, wrong_identity
    assert "settlement binding does not match" in wrong_identity["error"]

    rc, context = _run_cli(registry, runtime, "checkpoint-context", "--goal-id", GOAL_ID, *binding, cwd=project)
    assert rc == 0, context
    rc, repaired = _run_cli(registry, runtime, *delivery, *vision,
        "--checkpoint-read-context", context["read_context_id"], cwd=project)
    assert rc == 0, repaired
    assert repaired["appended"] is True
    assert repaired["refresh_recovery"]["decision"] == "supplement_checkpoint"
    assert repaired["vision_checkpoint"]["satisfied"] is True
    assert repaired["settlement_identity"] == first["settlement_identity"]

    rc, conflict = _run_cli(
        registry,
        runtime,
        *delivery,
        "--vision-summary",
        "Choose a conflicting recovery path.",
        cwd=project,
    )
    assert rc == 1, conflict
    assert (
        conflict["refresh_recovery"]["reason"]
        == "committed_vision_decision_conflict"
    )
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("delivery_outcome", ["outcome_progress", "outcome_gap"])
def test_material_closeout_distinguishes_progress_from_blocked_wait(
    tmp_path: Path, provider: str, delivery_outcome: str,
) -> None:
    project, runtime, registry = _write_fixture(tmp_path, provider=provider)
    binding = (
        "--agent-id", AGENT_ID,
        "--todo-id", TODO_ID,
        "--turn-instance-id", "turn-invalid-material-path",
    )
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    rc, captured = _run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, *binding, "--context-delivery", "on", "--delta-delivery", "off",
        "--decision-output-root", str(captures), "--codex-context-root", str(captures),
        cwd=project,
    )
    assert rc == 0 and captured["ok"], captured
    reader = shlex.split(captured["recovery"]["command"])
    identity_pointer = "/heartbeat_receipt/settlement_identity"
    authoring_pointer = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/1/vision_authoring"
    rc, page = _run_cli(
        registry, runtime, *reader[reader.index("quota"):], "--select", identity_pointer,
        "--select", authoring_pointer, cwd=project,
    )
    assert rc == 0 and page["eof"], page
    assert len(page["content"].encode()) == page["total_bytes"]
    selected = {row["pointer"]: row["value"] for row in json.loads(page["content"])["selections"]}
    authoring = selected[authoring_pointer]
    assert authoring["path_delta"]["open_progress_outcomes"] == ["continue", "no_change", "replan"]
    assert "wait" in authoring["path_delta"]["outcomes"]
    assert "resume_when" in authoring["rule"]
    assert "path_delta.reentry_condition" in authoring["rule"]
    retained_todo = authoring["fields"]["todo_delta"]["retain_existing"].replace(
        "todo_<id>", selected[identity_pointer]["todo_id"],
    )
    assert retained_todo == f"retain:{TODO_ID}"
    dependency = "Resume once the external condition changes."

    def vision(outcome: str, name: str) -> Path:
        path = tmp_path / name
        path.write_text(json.dumps({
            "schema_version": "goal_vision_replan_contract_v0",
            "state": "vision_patch_proposed",
            "vision_patch": {
                "acceptance_summary": "The observed result and remaining route are verified.",
                "advancement_policy": "as_needed",
            },
            "todo_delta": [retained_todo],
            "path_delta": {
                "schema_version": "goal_path_delta_v0",
                "outcome": outcome,
                "prior_assumption": "The active work required an immediate decision.",
                "observed_reality": "The external condition has not changed yet.",
                "retained": ["Preserve the verified route and evidence."],
                "evidence_refs": ["evidence:material-path"],
                "reentry_condition": dependency,
            },
        }), encoding="utf-8")
        return path

    def persisted_vision(receipt: dict) -> dict:
        path = receipt.get("json_path")
        if path is None:
            readback = shlex.split(receipt["result_details"]["command"])
            rc, detail = _run_cli(
                registry, runtime, *readback[readback.index("quota"):], "--select", "/json_path", cwd=project,
            )
            assert rc == 0 and detail["eof"], detail
            [entry] = json.loads(detail["content"])["selections"]
            path = entry["value"]
        return json.loads(Path(path).read_text())["agent_vision"]

    wait_packet = vision("wait", "wait.json")
    delivery = (
        "refresh-state", "--goal-id", GOAL_ID, *binding,
        "--classification", "verified_wait",
        "--delivery-batch-scale", "single_surface",
        "--delivery-boundary", "semantic_closeout",
        "--delivery-outcome", delivery_outcome,
        "--agent-vision-json", str(wait_packet),
        "--no-global-sync", "--suppress-external-sinks",
    )
    if delivery_outcome == "outcome_gap":
        delivery += (
            "--progress-result-class", "blocked", "--progress-work-item-id", TODO_ID,
            "--progress-blocker-id", "blocker:external-condition",
            "--progress-evidence-id", "evidence:material-path", "--settle-turn", "--settlement-receipt",
        )
    rc, first = _run_cli(registry, runtime, *delivery, cwd=project)
    assert rc == 0 and first["appended"] is True, first
    assert first["settlement_identity"] == selected[identity_pointer]
    assert _spend_run_count(runtime) == 0
    if delivery_outcome == "outcome_gap":
        assert first["vision_checkpoint"]["satisfied"] is True
        assert first["settlement_progress"]["closeout_kind"] == "typed_blocked_writeback_no_spend"
        path = persisted_vision(first)["path_delta"]
        assert path["outcome"] == "wait"
        assert path["reentry_condition"] == dependency
        rc, replay = _run_cli(registry, runtime, *delivery, cwd=project)
        assert rc == 0 and replay["idempotent_replay"] and not replay["appended"], replay
        assert replay["settlement_result"] == first["settlement_result"]
        assert _spend_run_count(runtime) == 0
        return

    assert first["vision_checkpoint"]["decision"] == "missing_required"
    assert first["vision_checkpoint"]["satisfied"] is False
    assert first["vision_checkpoint"]["unqualified_components"] == [
        "path_outcome_valid"
    ]

    rc, context = _run_cli(
        registry, runtime, "checkpoint-context", "--goal-id", GOAL_ID,
        *binding, cwd=project,
    )
    assert rc == 0, context
    corrected = list(delivery)
    corrected[corrected.index(str(wait_packet))] = str(vision("no_change", "corrected.json"))
    corrected += ["--checkpoint-read-context", context["read_context_id"], "--settle-turn", "--settlement-receipt"]
    rc, repaired = _run_cli(registry, runtime, *corrected, cwd=project)
    assert rc == 0 and repaired["appended"] is True, repaired
    assert repaired["refresh_recovery"]["decision"] == "supplement_checkpoint"
    assert repaired["vision_checkpoint"]["decision"] == "patched"
    assert repaired["vision_checkpoint"]["satisfied"] is True
    assert repaired["settlement_identity"] == first["settlement_identity"]
    assert repaired["settlement_progress"]["state"] == "settled"
    stored = persisted_vision(repaired)
    assert stored["todo_delta"] == [f"retain:{TODO_ID}"]
    path = stored["path_delta"]
    assert path["outcome"] == "no_change"
    assert path["reentry_condition"] == dependency
    rc, replay = _run_cli(registry, runtime, *corrected, cwd=project)
    assert rc == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert replay["settlement_result"] == repaired["settlement_result"]
    assert _spend_run_count(runtime) == 1

    resume_when = "resume_at:2099-01-01T00:00:00Z"
    rc, deferred = _run_cli(
        registry, runtime, "todo", "update", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--todo-id", TODO_ID, "--status", "deferred", "--resume-when", resume_when, cwd=project,
    )
    assert rc == 0 and deferred["ok"], deferred
    rc, waiting = _run_cli(
        registry, runtime, "quota", "should-run", "--codex-app", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--turn-instance-id", "turn-after-material-closeout", cwd=project,
    )
    assert rc == 0 and waiting["effective_action"] == "agent_scope_wait", waiting
    assert waiting["vision_wait_state"]["selected_todo_id"] == TODO_ID
    assert waiting["vision_wait_state"]["resume_when"] == resume_when
    assert waiting["interaction_contract"]["agent_channel"]["must_attempt"] is False
    assert "settlement_identity" not in waiting["heartbeat_receipt"]
    assert _spend_run_count(runtime) == 1


def test_invalid_supplement_leaves_original_writeback_intact(tmp_path: Path):
    project, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    binding = (
        "--agent-id",
        AGENT_ID,
        "--todo-id",
        TODO_ID,
        "--turn-instance-id",
        TURN_ID,
    )
    rc, guard = _run_cli(
        registry,
        runtime,
        "quota",
        "should-run",
        "--codex-app",
        "--goal-id",
        GOAL_ID,
        *binding,
        cwd=project,
    )
    assert rc == 0, guard
    args = (
        "refresh-state",
        "--goal-id",
        GOAL_ID,
        *binding,
        "--delivery-outcome",
        "outcome_progress",
        "--no-global-sync",
        "--suppress-external-sinks",
    )
    rc, first = _run_cli(registry, runtime, *args, cwd=project)
    assert rc == 0, first
    index = runtime / "goals" / GOAL_ID / "runs" / "index.jsonl"
    before = index.read_bytes()
    rc, rejected = _run_cli(
        registry,
        runtime,
        *args,
        "--vision-unchanged-reason",
        "No baseline exists.",
        cwd=project,
    )
    assert rc == 1, rejected
    assert "existing vision" in rejected["error"]
    assert index.read_bytes() == before
    rc, bad_patch = _run_cli(
        registry, runtime, *args, "--vision-summary", "x" * 421, cwd=project
    )
    assert rc == 1, bad_patch
    assert index.read_bytes() == before
    assert _spend_run_count(runtime) == 0
