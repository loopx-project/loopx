"""Real write/read/replan paths at the bounded vision authoring limits."""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from canonical_authority_fixture import managed_module_sqlite_runtime
from loopx.cli import main as cli_main
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.testing.canary_harness import import_fixture_authority


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="vision-budget-cli-"):
        yield


@pytest.fixture(scope="module", autouse=True)
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _run_loopx_cli_in_process(
    argv: list[str], *, cwd: Path, check: bool
) -> subprocess.CompletedProcess[str]:
    out, err = io.StringIO(), io.StringIO()
    prev_cwd = os.getcwd()
    try:
        os.chdir(cwd)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = cli_main(argv)
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else 1
    finally:
        os.chdir(prev_cwd)
    completed = subprocess.CompletedProcess(
        args=[sys.executable, "-m", "loopx.cli", *argv],
        returncode=rc,
        stdout=out.getvalue(),
        stderr=err.getvalue(),
    )
    if check and rc != 0:
        raise subprocess.CalledProcessError(
            rc, completed.args, output=completed.stdout, stderr=completed.stderr
        )
    return completed


def _load_fixture(name: str, *, via_subprocess: bool = False):
    source = (
        Path(__file__).resolve().parents[2]
        / "examples/project/goal-vision-refresh-state-budget-smoke.py"
    )
    spec = importlib.util.spec_from_file_location(name, source)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    if via_subprocess:
        return fixture

    def _run_cli(
        registry_path: Path,
        runtime: Path,
        *,
        output_format: str = "json",
        vision_path: Path | None = None,
        inline_vision_args: list[str] | None = None,
        check: bool,
        extra_args: list[str] | None = None,
        dry_run: bool = True,
        include_agent_id: bool = True,
        autonomous_replan_recorded: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        command = [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime),
            "--format",
            output_format,
            "refresh-state",
            "--goal-id",
            fixture.GOAL_ID,
            "--classification",
            "goal_vision_patch_recorded",
            "--delivery-batch-scale",
            "single_surface",
            "--delivery-outcome",
            "outcome_progress",
            "--no-global-sync",
        ]
        if autonomous_replan_recorded:
            command.append("--autonomous-replan-recorded")
        if include_agent_id:
            command.extend(["--agent-id", fixture.AGENT_ID])
        if vision_path is not None:
            command.extend(["--agent-vision-json", str(vision_path)])
        if inline_vision_args:
            command.extend(inline_vision_args)
        if extra_args:
            command.extend(extra_args)
        if dry_run:
            command.append("--dry-run")
        return _run_loopx_cli_in_process(command, cwd=fixture.REPO_ROOT, check=check)

    def _run_status(registry_path: Path, runtime: Path) -> dict:
        return fixture.payload(
            _run_loopx_cli_in_process(
                [
                    "--registry",
                    str(registry_path),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    "status",
                    "--goal-id",
                    fixture.GOAL_ID,
                ],
                cwd=fixture.REPO_ROOT,
                check=True,
            )
        )

    def _run_quota(registry_path: Path, runtime: Path) -> dict:
        return fixture.payload(
            _run_loopx_cli_in_process(
                [
                    "--registry",
                    str(registry_path),
                    "--runtime-root",
                    str(runtime),
                    "--format",
                    "json",
                    "quota",
                    "should-run",
                    "--context-delivery",
                    "off",
                    "--goal-id",
                    fixture.GOAL_ID,
                    "--agent-id",
                    fixture.AGENT_ID,
                ],
                cwd=fixture.REPO_ROOT,
                check=True,
            )
        )

    fixture.run_cli = _run_cli
    fixture.run_status = _run_status
    fixture.run_quota = _run_quota
    return fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_cli_collects_budget_diagnostics_before_writes_and_preserves_corrected_packet(tmp_path, provider):
    fixture = _load_fixture("budget_diagnostics_fixture")
    registry, runtime, project = fixture.write_fixture(tmp_path)
    import_fixture_authority(registry, fixture.GOAL_ID, provider=provider)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    before = state.read_bytes()
    document = tmp_path / "vision.json"
    packet = {"vision_patch": {"vision_summary": "Keep the original objective.", "last_patch_summary": "s" * 244},
              "path_delta": {"outcome": "continue", "prior_assumption": "Retain the route.",
                             "observed_reality": "o" * 354, "retained": ["a", "b", "c", "d"],
                             "changed": ["Measured change.", "c" * 178], "evidence_refs": ["a", "b", "c", "d", "e"]}}
    fixture.write_json(document, packet)
    authored = document.read_bytes()
    result = fixture.run_cli(registry, runtime, vision_path=document, check=False,
                             dry_run=False, autonomous_replan_recorded=False)
    rejected = fixture.payload(result)
    assert result.returncode == 1 and rejected["appended"] is False
    for detail in ("last_patch_summary uses 244", "path_delta.observed_reality uses 354",
                   "path_delta.retained has 4 items", "path_delta.changed[1] uses 178",
                   "path_delta.evidence_refs has 5 items"):
        assert detail in rejected["error"]
    assert document.read_bytes() == authored and state.read_bytes() == before
    index = runtime / "goals" / fixture.GOAL_ID / "runs/index.jsonl"
    assert not index.exists()
    packet["vision_patch"]["last_patch_summary"] = "Verified the bounded change."
    packet["path_delta"].update(observed_reality="Evidence supports continuing.", retained=["Keep acceptance."],
                               changed=["Measured change."], evidence_refs=["evidence:checked"])
    fixture.write_json(document, packet)
    result = fixture.run_cli(registry, runtime, vision_path=document, check=True,
                             dry_run=False, autonomous_replan_recorded=False)
    accepted = fixture.payload(result)
    assert accepted["appended"] is True
    cold = fixture.run_status(registry, runtime)
    goal = next(g for g in cold["run_history"]["goals"] if g["id"] == fixture.GOAL_ID)
    assert goal["latest_runs"][0]["agent_vision"]["vision_patch"] == packet["vision_patch"]
    assert goal["latest_runs"][0]["agent_vision"]["path_delta"] == {"schema_version": "goal_path_delta_v0", **packet["path_delta"]}


@pytest.mark.parametrize(
    ("provider", "complete_prior", "reader"),
    [
        ("file", False, "status"),
        ("sqlite", False, "history"),
        ("file", True, "status"),
        ("sqlite", True, "history"),
    ],
)
def test_projected_autonomous_example_updates_evidence_without_changing_goal(
    tmp_path, provider, complete_prior, reader,
):
    fixture = _load_fixture("replan_authoring_fixture")
    registry, runtime, project = fixture.write_fixture(tmp_path)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    original_goal = "## Goal\n\nPreserve the original objective and verify each scoped result.\n\n"
    state.write_text(state.read_text().replace("## Next Action", original_goal + "## Next Action"))
    import_fixture_authority(registry, fixture.GOAL_ID, provider=provider)
    document = tmp_path / "vision.json"
    prior_patch = {"acceptance_summary": "Original evidence pending."}
    if complete_prior:
        prior_patch.update({
            "vision_summary": "Verify the whole original delivery with evidence.",
            "role_scope": "Own this bounded verification; do not change peer work.",
            "advancement_policy": "repeat_until_closed",
            "replan_trigger_summary": "Keep the remaining evidence frontier visible.",
            "dreaming_policy": "Propose only evidence-backed alternatives.",
            "last_patch_summary": "Retain the existing role and continuation intent.",
        })
    fixture.write_json(document, {"vision_patch": prior_patch})
    fixture.run_cli(registry, runtime, vision_path=document, check=True,
                    dry_run=False, autonomous_replan_recorded=False)

    guard = fixture.run_quota(registry, runtime)
    assert guard["effective_action"] == "autonomous_replan_required"
    assert guard["requires_user_action"] is False
    stride = guard["replan_action_packet"]["stride_control"]["minimal_example"]
    contract = guard["replan_action_packet"]["writeback_contract"]["vision_authoring"]
    packet = copy.deepcopy(contract["minimal_example"])
    assert "JSON replaces the complete packet" in contract["authoring_hint"]
    assert "full vision_patch" in contract["authoring_hint"]
    if complete_prior:
        # Follow the returned authoring procedure using the complete current
        # Agent packet from a separate read, not fields reconstructed by a model.
        if reader == "status":
            history = fixture.run_status(registry, runtime)["run_history"]
        else:
            # Compact history is a public readback too. Its index retains null
            # for absent optional decisions, unlike the full status projection.
            history_argv = [
                "--registry", str(registry), "--runtime-root", str(runtime),
                "--format", "json", "history", "--goal-id", fixture.GOAL_ID,
                "--agent-id", fixture.AGENT_ID,
            ]
            if provider == "file":
                result = subprocess.run([
                    sys.executable, "-m", "loopx.cli", *history_argv,
                ], cwd=fixture.REPO_ROOT, capture_output=True, text=True, check=True)
            else:
                result = _run_loopx_cli_in_process(history_argv, cwd=fixture.REPO_ROOT, check=True)
            history = fixture.payload(result)
        goal = next(g for g in history["goals"] if g["id"] == fixture.GOAL_ID)
        current_packet = copy.deepcopy(goal["latest_runs"][0]["agent_vision"])
        assert current_packet["agent_id"] == fixture.AGENT_ID
        current_packet["vision_patch"].update(packet["vision_patch"])
        current_packet["path_delta"] = packet["path_delta"]
        packet = current_packet
    packet["stride_decision"] = stride
    fixture.write_json(document, packet)
    result = fixture.run_cli(registry, runtime, vision_path=document,
        check=False, dry_run=False, autonomous_replan_recorded=True)
    accepted = fixture.payload(result)
    assert result.returncode == 0, accepted.get("error") or accepted
    assert accepted["ok"] and accepted["appended"]
    assert accepted["agent_vision"]["path_delta"]["outcome"] == "replan"
    assert accepted["agent_vision"]["stride_decision"] == stride
    assert original_goal in state.read_text()

    # A separate CLI read must preserve every existing field, not merely echo
    # an accepted summary while discarding direction, role or repeat policy.
    expected_patch = prior_patch | packet["vision_patch"]
    cold = fixture.run_status(registry, runtime)
    goal = next(g for g in cold["run_history"]["goals"] if g["id"] == fixture.GOAL_ID)
    assert goal["latest_runs"][0]["agent_vision"]["vision_patch"] == expected_patch
    index = runtime / "goals" / fixture.GOAL_ID / "runs/index.jsonl"
    assert json.loads(index.read_text().splitlines()[-1])["agent_vision"]["vision_patch"] == expected_patch
    if complete_prior:
        assert goal["latest_runs"][0]["agent_vision"]["state"] == current_packet["state"]

    # Updating evidence is still a durable change under the existing rule.
    # A caller replacing the projected disposition must fail before writing.
    before = index.read_bytes()
    packet["vision_patch"]["acceptance_summary"] = "Another evidence update."
    packet["path_delta"]["outcome"] = "continue"
    fixture.write_json(document, packet)
    rejected = fixture.run_cli(registry, runtime, vision_path=document,
        check=False, dry_run=False, autonomous_replan_recorded=True)
    assert rejected.returncode == 1
    assert "changes durable fields acceptance_summary" in fixture.payload(rejected)["error"]
    assert index.read_bytes() == before

    # A review that retains the durable fields may continue without changing
    # the Goal, asking its owner, or inventing a direction change.
    packet["vision_patch"] = accepted["agent_vision"]["vision_patch"]
    for disposition in ("continue", "no_change"):
        packet["path_delta"]["outcome"] = disposition
        current = fixture.run_quota(registry, runtime).get("replan_action_packet")
        if current and current.get("stride_control"):
            packet["stride_decision"] = current["stride_control"]["minimal_example"]
        fixture.write_json(document, packet)
        result = fixture.run_cli(registry, runtime, vision_path=document,
            check=False, dry_run=False, autonomous_replan_recorded=True)
        retained = fixture.payload(result)
        assert result.returncode == 0, retained.get("error") or retained
        assert retained["agent_vision"]["vision_patch"] == packet["vision_patch"]
        assert retained["agent_vision"]["path_delta"]["outcome"] == disposition
        assert original_goal in state.read_text()

    if complete_prior and reader == "history":
        before = index.read_bytes()
        for invalid in (False, 0, "", [], {}):
            malformed = copy.deepcopy(packet)
            malformed["stride_decision"] = invalid
            fixture.write_json(document, malformed)
            rejected = fixture.run_cli(registry, runtime, vision_path=document,
                check=False, dry_run=False, autonomous_replan_recorded=False)
            failure = fixture.payload(rejected)
            assert rejected.returncode == 1
            assert "stride_decision" in failure["error"]
            assert failure["appended"] is False
            assert index.read_bytes() == before


@pytest.mark.parametrize("character", ["x", "界"])
def test_full_budget_roundtrips_without_erasing_replan_or_partial_writes(tmp_path, character):
    fixture = _load_fixture("vision_budget_fixture")
    registry, runtime, project = fixture.write_fixture(tmp_path / "current")
    import_fixture_authority(registry, fixture.GOAL_ID, provider="file")
    packet = {
        "state": "vision_closed",
        "vision_patch": {
            "vision_summary": character * 420,
            "acceptance_summary": character * 420,
            "role_scope": character * 280,
        },
        # 420 + 420 + 280 + 320 + 320 + 6 + 34 = 1800, independent of the validator.
        "path_delta": {"outcome": "replan", "prior_assumption": character * 320,
                       "observed_reality": character * 320, "changed": [character * 34]},
    }
    path = tmp_path / "vision.json"
    baseline = copy.deepcopy(packet)
    baseline["vision_patch"]["vision_summary"] = character * 220
    baseline["vision_patch"]["acceptance_summary"] = character * 220
    baseline["path_delta"]["prior_assumption"] = character * 220
    baseline["path_delta"]["observed_reality"] = character * 220
    baseline_registry, baseline_runtime, _ = fixture.write_fixture(tmp_path / "control")
    import_fixture_authority(baseline_registry, fixture.GOAL_ID, provider="file")
    fixture.write_json(path, baseline)
    fixture.run_cli(baseline_registry, baseline_runtime, vision_path=path, check=True,
                    dry_run=False, autonomous_replan_recorded=False)
    baseline_quota = fixture.run_quota(baseline_registry, baseline_runtime)
    fixture.write_json(path, packet)
    result = fixture.payload(fixture.run_cli(registry, runtime, vision_path=path,
        check=True, dry_run=False, autonomous_replan_recorded=False))
    assert result["ok"] is True
    assert result["agent_vision"]["vision_budget"]["total_usage"] == 1800
    assert result["agent_vision"]["vision_budget"]["total_limit"] == 1800
    index = runtime / "goals" / fixture.GOAL_ID / "runs/index.jsonl"
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    before_index, before_state = index.read_bytes(), state.read_bytes()
    persisted = json.loads(index.read_text().splitlines()[-1])["agent_vision"]
    assert persisted["path_delta"]["observed_reality"] == character * 320

    # Read-model compaction must not truncate newly valid authoring back to 220.
    status = fixture.run_status(registry, runtime)
    goal = next(g for g in status["run_history"]["goals"] if g["id"] == fixture.GOAL_ID)
    assert goal["latest_runs"][0]["agent_vision"]["path_delta"] == persisted["path_delta"]
    quota = fixture.run_quota(registry, runtime)
    assert quota["effective_action"] == "autonomous_replan_required"
    assert quota["interaction_contract"]["agent_channel"]["must_attempt"] is True
    # This replan lane is not the CLI budget suite's "small" fixture. Check
    # growth against the same lane with an old-limit packet, not that fixture's cap.
    output_growth = len(json.dumps(quota, ensure_ascii=False)) - len(json.dumps(baseline_quota, ensure_ascii=False))
    assert output_growth <= 600

    packet["path_delta"]["changed"] = [character * 35]
    fixture.write_json(path, packet)
    rejected = fixture.run_cli(registry, runtime, vision_path=path, check=False,
                              dry_run=False, autonomous_replan_recorded=False)
    assert rejected.returncode == 1
    assert "total_agent_vision uses 1801 chars; limit is 1800" in fixture.payload(rejected)["error"]
    assert "usage: vision_patch=1120, path_delta=681, stride_decision=0, fallback_declarations=0" in fixture.payload(rejected)["error"]
    assert index.read_bytes() == before_index
    assert state.read_bytes() == before_state


def test_misplaced_delta_rejects_before_write_and_corrected_packet_roundtrips(tmp_path):
    fixture = _load_fixture("vision_packet_fixture", via_subprocess=True)
    registry, runtime, project = fixture.write_fixture(tmp_path)
    import_fixture_authority(registry, fixture.GOAL_ID, provider="file")
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    before = state.read_bytes()
    delta = {"schema_version": "goal_path_delta_v0", "outcome": "replan",
             "prior_assumption": "Keep the route.", "observed_reality": "A dependency changed.",
             "changed": ["Use the successor."]}
    packet = {"vision_patch": {"vision_summary": "Deliver the successor."},
              "goal_path_delta_v0": delta}
    path = tmp_path / "vision.json"
    fixture.write_json(path, packet)
    rejected = fixture.run_cli(registry, runtime, vision_path=path, check=False,
                               dry_run=False, autonomous_replan_recorded=False)
    assert rejected.returncode == 1
    assert "must be supplied as agent_vision.path_delta" in fixture.payload(rejected)["error"]
    assert state.read_bytes() == before
    index = runtime / "goals" / fixture.GOAL_ID / "runs/index.jsonl"
    assert not index.exists()
    packet["path_delta"] = packet.pop("goal_path_delta_v0")
    packet["telemetry"] = {"outcome": "ok", "evidence_refs": ["evidence:probe"]}
    fixture.write_json(path, packet)
    result = fixture.payload(fixture.run_cli(registry, runtime, vision_path=path, check=True,
        dry_run=False, autonomous_replan_recorded=False))
    assert result["agent_vision"]["path_delta"] == delta
    assert json.loads(index.read_text().splitlines()[-1])["agent_vision"]["path_delta"] == delta


@pytest.mark.parametrize(
    ("omitted", "provider"),
    [(None, "file"), ("path_delta", "sqlite"), ("evidence_refs", "file"), ("wait", "sqlite")],
)
def test_authoring_example_material_closeout_has_no_missing_path_replan(tmp_path, omitted, provider):
    from loopx.state_refresh import render_state_refresh_markdown
    from loopx.control_plane.work_items.progress_observation import replan_writeback_requirements

    fixture = _load_fixture("vision_closeout_fixture")
    registry, runtime, _ = fixture.write_fixture(tmp_path)
    import_fixture_authority(registry, fixture.GOAL_ID, provider=provider)
    contract = replan_writeback_requirements({
        "satisfying_semantic_outcomes": ["fresh_vision_path_outcome"],
    })["writeback_contract"]["vision_authoring"]
    # Consumer test: execute the projected example, but derive the expected
    # acceptance independently: missing a path or evidence must still replan.
    packet = copy.deepcopy(contract["minimal_example"])
    if omitted == "path_delta":
        packet.pop("path_delta", None)
    elif omitted == "evidence_refs":
        packet.get("path_delta", {}).pop("evidence_refs", None)
    if omitted == "wait":
        packet["path_delta"]["outcome"] = "wait"
    path = tmp_path / "vision.json"
    fixture.write_json(path, packet)
    result = fixture.payload(fixture.run_cli(
        registry, runtime, vision_path=path, check=True,
        dry_run=False, autonomous_replan_recorded=False,
    ))
    assert result["vision_checkpoint"]["satisfied"] is (omitted != "wait")
    quota = fixture.run_quota(registry, runtime)
    gaps = quota["goal_frontier_projection"]["acceptance_gaps"]
    outcome_gaps = [g for g in gaps if g["kind"] == "vision_outcome_checkpoint_required"]
    assert bool(outcome_gaps) is (omitted is not None)
    assert result["vision_checkpoint"].get("acceptance_gaps", []) == outcome_gaps
    assert ("outcome qualification gap:" in render_state_refresh_markdown(result)) is (omitted is not None)
    if omitted:
        checks = outcome_gaps[0]["component_checks"]
        assert checks["evidence_refs_present"] is (omitted == "wait")
        assert checks["path_outcome_valid"] is (omitted == "evidence_refs")
    else:
        persisted = result["agent_vision"]
        assert persisted["path_delta"]["outcome"] == "replan"
        assert persisted["path_delta"]["evidence_refs"]


def test_historical_stride_probe_whitespace_roundtrips_with_strategy_off(tmp_path):
    fixture = _load_fixture("historical_stride_fixture")
    registry, runtime, _ = fixture.write_fixture(tmp_path)
    import_fixture_authority(registry, fixture.GOAL_ID, provider="file")
    expected = {"scope": "One complete experiment.", "prediction": "Distinguish the remaining explanations.",
                "adoption_criterion": "Retain a validated gain.", "cost_bound": "One bounded comparison."}
    packet = {"vision_patch": {"vision_summary": "Preserve the historical proposal."},
        "path_delta": {"outcome": "continue", "prior_assumption": "The recorded route is bounded.",
                       "observed_reality": "The historical read contract remains applicable.",
                       "retained": ["The recorded proposal"], "evidence_refs": ["evidence:historical-probe"]},
        "stride_decision": {
        "schema_version": "stride_decision_v1", "strategy_version": "evidence_conditioned_v1",
        "reference_context_id": "replan-context-" + "a" * 24,
        "reference_obligation_id": "replan-" + "a" * 16, "basis": "unexplained_gap",
        "next_probe": {key: " " * 4000 + value + " " * 4000 for key, value in expected.items()}}}
    path = tmp_path / "vision.json"
    fixture.write_json(path, packet)
    completed = fixture.run_cli(registry, runtime, vision_path=path,
        check=False, dry_run=False, autonomous_replan_recorded=False)
    result = fixture.payload(completed)
    assert completed.returncode == 0, result
    assert result["agent_vision"]["stride_decision"]["next_probe"] == expected
    usage = result["agent_vision"]["vision_budget"]["field_usage"]
    for key, value in expected.items():
        assert usage["stride_decision.next_probe." + key] == len(value)
    index = runtime / "goals" / fixture.GOAL_ID / "runs/index.jsonl"
    persisted = json.loads(index.read_text().splitlines()[-1])["agent_vision"]
    assert persisted["stride_decision"]["next_probe"] == expected
    status = fixture.run_status(registry, runtime)
    goal = next(g for g in status["run_history"]["goals"] if g["id"] == fixture.GOAL_ID)
    assert goal["latest_runs"][0]["agent_vision"]["stride_decision"]["next_probe"] == expected
    read_budget = goal["latest_runs"][0]["agent_vision"]["vision_budget"]
    for key in ("status", "field_usage", "total_usage", "total_limit"):
        assert read_budget[key] == persisted["vision_budget"][key]

    # Malformed supplied historical values must reject before any append, not
    # be silently replaced by the compatibility mapping. Omission above is legal.
    vector = {"work_slice": "shrink", "route_distance": "grow", "validation_scope": "shrink"}
    changes = [{"axes": value} for value in (None, False, {**vector, "extra": "hold"})]
    for field in ("reference_context_id", "reference_obligation_id"):
        for value in ([packet["stride_decision"][field]], {"value": packet["stride_decision"][field]}):
            changes.append({field: value})
    journal_before = index.read_bytes()
    for change in changes:
        invalid = copy.deepcopy(packet)
        invalid["stride_decision"].update(change)
        fixture.write_json(path, invalid)
        rejected = fixture.run_cli(registry, runtime, vision_path=path,
            check=False, dry_run=False, autonomous_replan_recorded=False)
        assert rejected.returncode != 0, change
        assert index.read_bytes() == journal_before
    after = fixture.run_status(registry, runtime)
    after_goal = next(g for g in after["run_history"]["goals"] if g["id"] == fixture.GOAL_ID)
    assert after_goal["latest_runs"][0]["agent_vision"] == goal["latest_runs"][0]["agent_vision"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize(
    "state, canonical, expected",
    [
        ("constructor", "constructor", ["vision_acceptance_gap"]),
        (" Vision-Satisfied ", "vision_closed", ["vision_successor_required"]),
        ("vision-retired", "retired", []),
        ("no-follow-up", "no_followup", []),
    ],
)
def test_vision_lifecycle_write_and_frontier_read_agree_after_restart(
    tmp_path, provider, state, canonical, expected
):
    from loopx.control_plane.goals.goal_vision_read_model import acceptance_gaps_from_agent_vision
    from loopx.control_plane.goals.goal_vision_state import normalize_goal_vision_state

    fixture = _load_fixture("vision_lifecycle_fixture")
    registry, runtime, _ = fixture.write_fixture(tmp_path)
    import_fixture_authority(registry, fixture.GOAL_ID, provider=provider)
    document = tmp_path / "vision.json"
    index = runtime / "goals" / fixture.GOAL_ID / "runs" / "index.jsonl"
    fixture.write_json(document, {"state": state, "vision_patch": {"acceptance_summary": "Verify the export."}})
    response = fixture.run_cli(
        registry, runtime, vision_path=document, check=False,
        dry_run=False, autonomous_replan_recorded=False,
    )
    assert response.returncode == 0, (state, response.stderr, response.stdout)
    result = fixture.payload(response)
    assert result["agent_vision"]["state"] == canonical == normalize_goal_vision_state(state)
    restart_effect_runtime(wait_for_exit=True)
    saved = json.loads(index.read_text().splitlines()[-1])["agent_vision"]
    assert saved["state"] == canonical
    for entry in (saved, {**saved, "state": state}):
        gaps = acceptance_gaps_from_agent_vision(entry, goal_status="active")
        assert [row["kind"] for row in gaps] == expected
