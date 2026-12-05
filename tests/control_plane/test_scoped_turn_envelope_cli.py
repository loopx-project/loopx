"""End-to-end File + SQLite verification for scoped outcomes & lean settlement plans."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
from loopx.configure_goal import configure_goal
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.testing.canary_harness import write_fixture_registry
from loopx.control_plane.todos.machine_section_projection import render_canonical_todo_sections
from loopx.control_plane.turn_driver.codex_context import codex_context_hook
from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference
from tests.managed_effect_runtime_fixture import (
    capture_disposable_effect_runtimes,
    stop_disposable_effect_runtimes,
)


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    """Share one disposable SQLite/Effect runtime across this module and tear it down cleanly."""
    runtime_tmp = tmp_path_factory.mktemp("scoped-turn-envelope-cli-runtime")
    mp = pytest.MonkeyPatch()
    isolate_sqlite_runtime(runtime_tmp, mp)
    try:
        yield
    finally:
        captured = capture_disposable_effect_runtimes(runtime_tmp)
        mp.undo()
        stop_disposable_effect_runtimes(runtime_tmp, captured)


def _run_cli_inprocess(
    argv: list[str],
    *,
    cwd: Path,
    check: bool = True,
) -> tuple[int, dict]:
    from loopx.cli import main as cli_main

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    previous_cwd = Path.cwd()
    try:
        os.chdir(cwd)
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            try:
                rc = cli_main(argv)
            except SystemExit as exc:
                code = exc.code
                rc = code if isinstance(code, int) else (0 if code is None else 1)
    finally:
        os.chdir(previous_cwd)
    stdout = out_buf.getvalue()
    stderr = err_buf.getvalue()
    data = json.loads(stdout) if stdout.strip() else {"raw": stderr}
    if check:
        assert rc == 0, (stdout, stderr)
    return rc, data


@pytest.fixture(scope="module", autouse=True)
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


def _strip_loopx_cli_prefix(parts: list[str]) -> list[str] | None:
    if len(parts) >= 3 and parts[1] == "-m" and parts[2] in {"loopx.cli", "loopx.entrypoint"}:
        return parts[3:]
    if parts and Path(parts[0]).name in {"loopx", "loopx.exe"}:
        return parts[1:]
    return None


def _run_emitted_cli_inprocess(
    cmd: list[str] | str,
    *,
    cwd: Path,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    parts = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
    stripped = _strip_loopx_cli_prefix(parts)
    if stripped is None:
        return subprocess.run(parts, cwd=cwd, capture_output=True, text=True, check=check)

    from loopx.cli import main as cli_main

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    previous_cwd = Path.cwd()
    try:
        os.chdir(cwd)
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            try:
                rc = cli_main(stripped)
            except SystemExit as exc:
                code = exc.code
                if code is None:
                    rc = 0
                elif isinstance(code, int):
                    rc = code
                else:
                    err_buf.write(str(code))
                    rc = 1
    finally:
        os.chdir(previous_cwd)
    returncode = int(rc) if isinstance(rc, int) else 0
    stdout = out_buf.getvalue()
    stderr = err_buf.getvalue()
    if check and returncode != 0:
        raise subprocess.CalledProcessError(returncode, parts, output=stdout, stderr=stderr)
    return subprocess.CompletedProcess(parts, returncode, stdout, stderr)


def _seed_mature_goal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    provider: str,
    outcome_count: int = 33,
    goal_id: str = "mature-scoped-goal",
    objective_prefix: str = "Historical outcome",
    explore_graph_enabled: bool = False,
    leading_todos: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    project = tmp_path / "project"
    runtime = tmp_path / "runtime"
    registry = project / ".loopx" / "registry.json"
    state = project / "ACTIVE_GOAL_STATE.md"
    project.mkdir(parents=True)
    registry.parent.mkdir(parents=True)

    agent_id = "worker"
    prefix_todos = copy.deepcopy(leading_todos) if leading_todos else []
    offset = len(prefix_todos)
    todos = [
        *prefix_todos,
        {
            "schema_version": "todo_item_v0",
            "todo_id": "todo_current",
            "role": "agent",
            "text": "Validate and settle the active scoped slice.",
            "status": "open",
            "done": False,
            "task_class": "advancement_task",
            "action_kind": "implement",
            "index": 1 + offset,
            "source_section": "Agent Todo",
            "archive_state": "active",
            "claimed_by": agent_id,
        },
        {
            "schema_version": "todo_item_v0",
            "todo_id": "todo_next",
            "role": "agent",
            "text": "Follow-up pending open deliverable.",
            "status": "open",
            "done": False,
            "task_class": "advancement_task",
            "action_kind": "implement",
            "index": 2 + offset,
            "source_section": "Agent Todo",
            "archive_state": "active",
            "claimed_by": "peer-0",
        },
    ]
    for i in range(outcome_count - 1):
        todos.append({
            "schema_version": "todo_item_v0",
            "todo_id": f"todo_hist_{i}",
            "role": "agent",
            "text": f"Historical archived task {i}.",
            "status": "done",
            "done": True,
            "task_class": "advancement_task",
            "action_kind": "implement",
            "index": i + 3 + offset,
            "source_section": "Completed Work Archive",
            "archive_state": "archive",
            "claimed_by": f"peer-{i % 4}",
        })

    body = (
        "---\nstatus: active\n---\n# Goal\n## Objective\n"
        "Ship public-safe scoped context projections.\n"
        "## Agent Todo\n\n## User Todo\n\n## Completed Work Archive\n"
    )
    state.write_text(render_canonical_todo_sections(body, todos, provider_revision="fixture-src").markdown)
    write_fixture_registry(
        project=project,
        runtime_root=runtime,
        registry_path=registry,
        goal_id=goal_id,
        domain="software",
        adapter_kind="generic_project_goal_v0",
        state_file=str(state),
        registered_agents=[agent_id, "peer-0", "peer-1", "peer-2", "peer-3"],
        quota_allowed_slots=4,
    )
    configure_goal(registry_path=registry, goal_id=goal_id, execute=True, explore_mode="planning")
    if explore_graph_enabled:
        cfg = json.loads(registry.read_text())
        cfg["goals"][0]["explore_graph"] = {"enabled": True}
        registry.write_text(json.dumps(cfg))
    initialize_canonical_authority(
        runtime,
        goal_id,
        build_todo_runtime_shadow_projection(goal_id=goal_id, todos=todos, handoff_mode="hard_lease"),
        state_path=state,
        provider=provider,
    )

    patches = [{
        "outcome_id": "outcome-current",
        "owner_agent_id": agent_id,
        "objective": "Deliver current feature slice with verified parity.",
        "todo_ids": ["todo_current"],
        "storage_format": "records",
        "requirements": [
            {"id": f"req-{r}", "description": (f"Current requirement {r}. " + ("Verify parity. " * 20)).strip()}
            for r in range(4)
        ],
        "source": {"ref": "spec:current", "summary": ("Current spec provenance " * 20).strip()},
    }]
    for i in range(outcome_count - 1):
        patches.append({
            "outcome_id": f"outcome-hist-{i}",
            "owner_agent_id": f"peer-{i % 4}",
            "objective": f"{objective_prefix} {i}.",
            "todo_ids": [f"todo_hist_{i}"],
            "storage_format": "records",
            "requirements": [
                {"id": f"hreq-{r}", "description": (f"Hist req {i}-{r}. " + ("Detail check. " * 22)).strip()}
                for r in range(8)
            ],
            "source": {"ref": f"hist:{i}", "summary": ("Historical provenance " * 15).strip()},
            "review": [
                {"id": f"hreq-{r}", "conclusion": "met", "note": ("Verified acceptance criteria. " * 8).strip(),
                 "evidence_refs": [f"ev:{i}-{r}"]}
                for r in range(8)
            ],
        })

    ts_seed = """
import {openLocalAuthorityStore} from "./loopx/control_plane/coordination/local_authority_provider.ts";
import {refineGoalOutcome, serializeGoalOutcomes} from "./loopx/control_plane/goals/outcome_requirements.ts";
let input = ''; for await (const c of process.stdin) input += c;
const {root, goal, patches} = JSON.parse(input);
const store = await openLocalAuthorityStore(root, goal);
const prior = await store.loadAuthority();
if (prior.status !== 'loaded') throw new Error('missing authority');
let head = prior.head;
for (const p of patches) {
  const {review, ...decl} = p;
  let next = refineGoalOutcome(head, goal, null, p.owner_agent_id, decl);
  head = {...head, goal_outcomes: serializeGoalOutcomes(next)};
  if (review) {
    next = refineGoalOutcome(head, goal, null, p.owner_agent_id, {outcome_id: p.outcome_id, review, storage_format: "records"});
    head = {...head, goal_outcomes: serializeGoalOutcomes(next)};
  }
}
const res = await store.commitAuthority({operation_id: 'seed-mature', expected_provider_revision: prior.provider_revision, events: [], receipts: [], next_projection: head});
if (res.status !== 'applied') throw new Error(JSON.stringify(res));
"""
    repo_root = Path(__file__).resolve().parents[2]
    subprocess.run(
        ["node", "--no-warnings", "--experimental-sqlite", "--experimental-strip-types", "--input-type=module", "-e", ts_seed],
        cwd=repo_root,
        input=json.dumps({"root": str(runtime), "goal": goal_id, "patches": patches}),
        text=True,
        check=True,
    )

    def cli(*args: str, check: bool = True) -> tuple[int, dict]:
        return _run_cli_inprocess(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                *args,
            ],
            cwd=project,
            check=check,
        )

    return {"project": project, "runtime": runtime, "registry": registry, "goal_id": goal_id, "agent_id": agent_id, "cli": cli}


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_mature_goal_scoped_envelope_inspect_detail_replan_and_settle_parity(tmp_path, monkeypatch, provider):
    env = _seed_mature_goal(tmp_path, monkeypatch, provider=provider)
    cli = env["cli"]
    goal_id = env["goal_id"]
    agent_id = env["agent_id"]

    # 1. Claim todo_current under hard_lease (soft claim + task-lease acquire/inspect).
    _, claim = cli("todo", "claim", "--goal-id", goal_id, "--todo-id", "todo_current", "--agent-id", agent_id, "--claimed-by", agent_id)
    assert claim["ok"], claim
    _, inspected_lease = cli("task-lease", "inspect", "--goal-id", goal_id, "--todo-id", "todo_current")
    lease = inspected_lease.get("lease")
    if not lease:
        _, acquired = cli("task-lease", "acquire", "--goal-id", goal_id, "--todo-id", "todo_current",
                            "--agent-id", agent_id, "--lease-owner", agent_id, "--execute")
        lease = acquired["lease"]

    native = tmp_path / "native"
    native.mkdir(mode=0o700)
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    monkeypatch.setenv("CODEX_THREAD_ID", f"scoped-{provider}")
    codex_context_hook(str(native), {"hook_event_name": "SessionStart", "session_id": f"scoped-{provider}", "cwd": str(env["project"]), "source": "startup"})

    # 2. Routine Turn produces lean decision.json + required-context.json.
    _, view = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-routine", "--codex-context-dir", str(native),
        "--decision-output-root", str(captures),
    )
    decision_path = next(captures.rglob("decision.json"))
    decision = json.loads(decision_path.read_text())
    _, req_ref = read_context_read_reference(view["recovery"]["reference_file"])
    required_ctx = json.loads(Path(req_ref["path"]).read_bytes())

    # required-context.json omits deferred_settlement_details and stays lean; decision.json preserves admission-time goal_acceptance.
    assert Path(req_ref["path"]).stat().st_size < decision_path.stat().st_size * 0.38
    assert "deferred_settlement_details" not in required_ctx
    deferred_ga = decision["deferred_settlement_details"]["goal_acceptance"]["outcome_requirements"]
    assert len(deferred_ga["outcomes"]) == 33
    assert all("requirements" in row and "sources" in row for row in deferred_ga["outcomes"])
    wc_ga = next(s["content"]["goal_acceptance_contract"]
                 for s in decision["interaction_contract"]["agent_channel"]["work_context"]["sources"]
                 if s.get("source") == "goal_acceptance")
    reqs = wc_ga["outcome_requirements"]
    assert reqs["projection_mode"] == "turn_scoped_v0"
    assert reqs["full_outcome_count"] == 33
    assert reqs["inline_outcome_count"] == 1
    assert reqs["compacted_outcome_count"] == 32
    assert isinstance(reqs["full_outcomes_sha256"], str) and reqs["full_outcomes_sha256"].startswith("sha256:")
    assert reqs["outcome_revision"] == reqs["revision"]
    assert "--reference-file" in reqs["capture_read_command"]
    assert "--select /deferred_settlement_details/goal_acceptance" in reqs["capture_read_command"]
    assert "--include-detail goal_acceptance" in reqs["cold_read_instruction"]
    assert str(env["registry"]) in reqs["cold_read_command"]
    assert str(env["runtime"]) in reqs["cold_read_command"]
    assert f"goal-acceptance inspect --goal-id {goal_id}" in reqs["cold_read_command"]
    assert len(reqs["outcomes"]) == 33
    assert reqs["outcomes"][0]["id"] == "outcome-current" and "requirements" in reqs["outcomes"][0]
    assert all(
        row["summary_only"] is True
        and row["cold_read_command"] == reqs["cold_read_command"]
        and f"/deferred_settlement_details/goal_acceptance/outcome_requirements/outcomes/{idx}" in row["capture_read_command"]
        for idx, row in enumerate(reqs["outcomes"][1:], start=1)
    )
    assert len(required_ctx.get("context_details", {}).get("unread_context_index", {}).get("pointers", [])) < 20

    step1 = decision["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]
    assert len(step1["vision_authoring"]) == 11
    assert "minimal_example" in step1["vision_authoring"]
    assert step1["optional_attachments"][0]["summary_only"] is True
    assert step1["optional_attachments"][0]["required"] is False
    assert "--settle-turn" in step1["command_template"]

    # 3. Full cold-read via goal-acceptance inspect still returns all 33 full outcomes verbatim.
    _, inspected = cli("goal-acceptance", "inspect", "--goal-id", goal_id)
    full_outcomes = inspected["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert len(full_outcomes) == 33
    assert all("requirements" in row and "sources" in row for row in full_outcomes)

    # 4. --include-detail vision on the same Turn delivers full optional_attachments alongside complete vision_authoring.
    _, detail = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off", "--include-detail", "vision",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-routine",
    )
    detail_step1 = detail["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]
    assert detail_step1["vision_authoring"] == step1["vision_authoring"]
    assert len(detail_step1["vision_authoring"]) == 11
    assert "guidance" in detail_step1["optional_attachments"][0]

    # 4b. Captured Turn retains complete 11-field vision_authoring at its canonical step pointer
    #     and preserves full optional_attachments in deferred_settlement_details inside decision.json
    #     while omitting deferred_settlement_details from required-context.json; initial first-read
    #     keeps vision_authoring concise while immutable capture readback and explore cold-read succeed
    #     verbatim on File & SQLite.
    deferred = decision["deferred_settlement_details"]
    assert deferred["optional_attachments"] == detail_step1["optional_attachments"]
    assert "deferred_settlement_details" not in required_ctx

    first_read = subprocess.run(
        shlex.split(view["first_read_command"]),
        cwd=env["project"],
        capture_output=True,
        text=True,
    )
    assert first_read.returncode == 0, first_read.stderr
    first_page = json.loads(first_read.stdout)
    assert first_page["ok"] is True
    assert "minimal_example" not in first_page["content"]

    ga_index = next(
        i for i, s in enumerate(decision["interaction_contract"]["agent_channel"]["work_context"]["sources"])
        if s.get("source") == "goal_acceptance"
    )
    recovery_read_cmd = (
        view["recovery"]["command"]
        + " --select /interaction_contract/cli_channel/settlement_plan/ordered_steps/1/vision_authoring"
        + " --select /interaction_contract/cli_channel/settlement_plan/identity"
        + f" --select /interaction_contract/agent_channel/work_context/sources/{ga_index}/content/goal_acceptance_contract"
    )
    captured_cold_read = _run_emitted_cli_inprocess(recovery_read_cmd, cwd=env["project"])
    assert captured_cold_read.returncode == 0, captured_cold_read.stdout + captured_cold_read.stderr
    read_page = json.loads(captured_cold_read.stdout)
    assert read_page["ok"] is True and read_page["eof"] is True
    selected = json.loads(read_page["content"])
    by_pointer = {row["pointer"]: row["value"] for row in selected["selections"]}
    vision_pointer = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/1/vision_authoring"
    vision = by_pointer[vision_pointer]
    if "supporting_material_pointer" in vision:
        assert vision["supporting_material_pointer"] == vision_pointer
        assert vision["rule"] == detail_step1["vision_authoring"]["rule"]
        authoring_command = required_ctx["context_details"]["command_template"]
        authoring_read = subprocess.run(
            shlex.split(authoring_command.replace("<pointer>", vision_pointer)),
            cwd=env["project"], capture_output=True, text=True,
        )
        assert authoring_read.returncode == 0, authoring_read.stdout + authoring_read.stderr
        authoring_page = json.loads(authoring_read.stdout)
        assert authoring_page["ok"] and authoring_page["eof"]
        selection, = json.loads(authoring_page["content"])["selections"]
        assert selection["pointer"] == vision_pointer
        vision = selection["value"]
    assert vision == detail_step1["vision_authoring"]
    assert by_pointer["/interaction_contract/cli_channel/settlement_plan/identity"]["effect_id"] == decision["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"]["effect_id"]
    acceptance_ptrs = [ptr for ptr in by_pointer if ptr.endswith(("goal_acceptance_contract", "acceptance_contract"))]
    assert acceptance_ptrs == [f"/interaction_contract/agent_channel/work_context/sources/{ga_index}/content/goal_acceptance_contract"]
    assert by_pointer[acceptance_ptrs[0]]["outcome_requirements"]["outcomes"][0]["id"] == "outcome-current"

    # Full decision capture reader (.reader.json) delivers deferred_settlement_details,
    # 11-field vision_authoring, settlement identity, and scoped goal_acceptance verbatim.
    decision_reader_cmd = [
        sys.executable, "-m", "loopx.entrypoint", "--format", "json", "quota", "context-read",
        "--reference-file", str(decision_path.with_suffix(".reader.json")),
        "--select", "/interaction_contract/cli_channel/settlement_plan/ordered_steps/1/vision_authoring",
        "--select", "/deferred_settlement_details/optional_attachments",
        "--select", "/interaction_contract/cli_channel/settlement_plan/identity",
        "--select", f"/interaction_contract/agent_channel/work_context/sources/{ga_index}/content/goal_acceptance_contract",
        "--page-bytes", "64000", "--max-page-output-bytes", "64000",
    ]
    decision_read = _run_emitted_cli_inprocess(decision_reader_cmd, cwd=env["project"])
    assert decision_read.returncode == 0, decision_read.stdout + decision_read.stderr
    decision_selected = {
        row["pointer"]: row["value"]
        for row in json.loads(json.loads(decision_read.stdout)["content"])["selections"]
    }
    assert decision_selected["/interaction_contract/cli_channel/settlement_plan/ordered_steps/1/vision_authoring"] == detail_step1["vision_authoring"]
    assert decision_selected["/deferred_settlement_details/optional_attachments"] == detail_step1["optional_attachments"]
    assert decision_selected["/interaction_contract/cli_channel/settlement_plan/identity"]["effect_id"] == decision["interaction_contract"]["cli_channel"]["settlement_plan"]["identity"]["effect_id"]
    assert decision_selected[f"/interaction_contract/agent_channel/work_context/sources/{ga_index}/content/goal_acceptance_contract"] == wc_ga

    # Explore cold_read_command inherits registry & runtime-root and executes verbatim.
    explore_cold_read = _run_emitted_cli_inprocess(
        step1["optional_attachments"][0]["cold_read_command"],
        cwd=env["project"],
    )
    assert explore_cold_read.returncode == 0, explore_cold_read.stderr
    explore_payload = json.loads(explore_cold_read.stdout)
    assert explore_payload["ok"] is True

    # Uncaptured --context-delivery off omits deferred_settlement_details and preserves both
    # all 33 full inline goal_acceptance outcomes and all 14 Explore attachment fields alongside
    # complete 11-field vision_authoring for disabled-delivery parity.
    _, uncaptured = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-routine",
    )
    assert "deferred_settlement_details" not in uncaptured
    uncaptured_ga = next(
        s["content"]["goal_acceptance_contract"]
        for s in uncaptured["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    uncaptured_ga_reqs = uncaptured_ga["outcome_requirements"]
    assert "projection_mode" not in uncaptured_ga_reqs
    assert "capture_read_command" not in uncaptured_ga_reqs
    assert len(uncaptured_ga_reqs["outcomes"]) == 33
    assert all(
        "requirements" in row and "sources" in row and "summary_only" not in row
        for row in uncaptured_ga_reqs["outcomes"]
    )
    uncaptured_step1 = uncaptured["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]
    assert uncaptured_step1["vision_authoring"] == detail_step1["vision_authoring"]
    assert uncaptured_step1["optional_attachments"] == detail_step1["optional_attachments"]
    assert "summary_only" not in uncaptured_step1["optional_attachments"][0]
    assert "guidance" in uncaptured_step1["optional_attachments"][0]

    # 4c. --include-detail goal_acceptance returns all 33 full inline outcomes cleanly,
    #     and unsupported or invalid --include-detail choices fail cleanly.
    _, ga_detail = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off", "--include-detail", "goal_acceptance",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-routine",
    )
    ga_full = next(
        s["content"]["goal_acceptance_contract"]
        for s in ga_detail["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    ga_full_reqs = ga_full["outcome_requirements"]
    assert "projection_mode" not in ga_full_reqs
    assert Path(req_ref["path"]).stat().st_size < len(json.dumps(ga_detail).encode("utf-8")) * 0.45
    assert len(ga_full_reqs["outcomes"]) == 33
    assert all("requirements" in row and "sources" in row and "summary_only" not in row for row in ga_full_reqs["outcomes"])

    bad_detail_rc, _ = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off", "--include-detail", "bogus",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-routine", check=False,
    )
    assert bad_detail_rc == 2
    plan_detail_rc, plan_detail_err = cli(
        "quota", "plan", "--include-detail", "goal_acceptance",
        "--goal-id", goal_id, "--agent-id", agent_id, check=False,
    )
    assert plan_detail_rc == 1
    assert plan_detail_err["error_code"] == "QUOTA_VALIDATION_FAILED"
    assert "goal_acceptance" in json.dumps(plan_detail_err)

    # 5. End-to-end execution parity: refresh-state + spend-slot settles cleanly on File & SQLite.
    _, settled = cli(
        "refresh-state", "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-routine", "--classification", "implemented",
        "--delivery-batch-scale", "implementation", "--delivery-outcome", "outcome_progress",
        "--delivery-boundary", "in_flight_continuation", "--delivery-workspace-path", str(env["project"]),
        "--task-lease-idempotency-key", lease["idempotency_key"],
        "--task-lease-expected-version", str(lease["version"]),
        "--settle-turn", "--settlement-receipt", "--no-global-sync", "--suppress-external-sinks",
    )
    assert settled["ok"] and settled["settlement_progress"]["state"] == "settled", settled

    # 6. Tampered scoped capture is rejected fail-closed.
    tampered_path = tmp_path / "tampered-decision.json"
    tampered = copy.deepcopy(decision)
    tampered["contract_binding"]["content_hash"] = "sha256:" + ("0" * 64)
    tampered_path.write_text(json.dumps(tampered))
    from loopx.control_plane.quota.turn_envelope import assert_complete_turn_decision
    with pytest.raises(Exception):
        assert_complete_turn_decision(tampered)


def _claim_current_todo(env: dict[str, object]) -> None:
    cli = env["cli"]
    goal_id = env["goal_id"]
    agent_id = env["agent_id"]
    _, claim = cli(
        "todo", "claim", "--goal-id", goal_id, "--todo-id", "todo_current",
        "--agent-id", agent_id, "--claimed-by", agent_id,
    )
    assert claim["ok"], claim
    _, inspected_lease = cli("task-lease", "inspect", "--goal-id", goal_id, "--todo-id", "todo_current")
    if not inspected_lease.get("lease"):
        _, acquired = cli(
            "task-lease", "acquire", "--goal-id", goal_id, "--todo-id", "todo_current",
            "--agent-id", agent_id, "--lease-owner", agent_id, "--execute",
        )
        assert acquired.get("lease"), acquired


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_scoped_acceptance_cold_read_binds_original_workspace_across_sibling_cwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    ws_a = _seed_mature_goal(
        tmp_path / "ws_a",
        monkeypatch,
        provider=provider,
        outcome_count=9,
        goal_id="shared-goal",
        objective_prefix="Workspace A outcome",
    )
    ws_b = _seed_mature_goal(
        tmp_path / "ws_b",
        monkeypatch,
        provider=provider,
        outcome_count=7,
        goal_id="shared-goal",
        objective_prefix="Workspace B outcome",
    )
    _claim_current_todo(ws_a)

    # Sanity check: Workspace B directly holds 7 outcomes under the same goal_id.
    _, ws_b_direct = ws_b["cli"]("goal-acceptance", "inspect", "--goal-id", "shared-goal")
    ws_b_outcomes = ws_b_direct["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert len(ws_b_outcomes) == 7
    assert ws_b_outcomes[1]["objective"].startswith("Workspace B outcome")

    native = tmp_path / "native_a"
    native.mkdir(mode=0o700)
    captures = tmp_path / "captures_a"
    captures.mkdir(mode=0o700)
    monkeypatch.setenv("CODEX_THREAD_ID", f"cross-ws-{provider}")
    codex_context_hook(
        str(native),
        {"hook_event_name": "SessionStart", "session_id": f"cross-ws-{provider}", "cwd": str(ws_a["project"]), "source": "startup"},
    )

    _, view = ws_a["cli"](
        "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
        "--goal-id", "shared-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        "--turn-instance-id", "turn-ws-a", "--codex-context-dir", str(native),
        "--decision-output-root", str(captures),
    )
    decision_path = next(captures.rglob("decision.json"))
    decision = json.loads(decision_path.read_text())
    _, req_ref = read_context_read_reference(view["recovery"]["reference_file"])
    required_ctx = json.loads(Path(req_ref["path"]).read_bytes())

    wc_ga = next(
        s["content"]["goal_acceptance_contract"]
        for s in decision["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    reqs = wc_ga["outcome_requirements"]
    assert reqs["full_outcome_count"] == 9
    assert reqs["compacted_outcome_count"] == 8
    assert isinstance(reqs["full_outcomes_sha256"], str) and reqs["full_outcomes_sha256"].startswith("sha256:")
    assert reqs["outcome_revision"] == reqs["revision"]
    assert "--include-detail goal_acceptance" in reqs["cold_read_instruction"]

    summary_cmd = reqs["cold_read_command"]
    compact_rows = [row for row in reqs["outcomes"] if row.get("summary_only") is True]
    assert len(compact_rows) == 8
    row_cmd = compact_rows[0]["cold_read_command"]
    assert row_cmd == summary_cmd

    # Progressive first read carries the exact same bound summary command, metadata, and row commands.
    req_ga = next(
        s["content"]["goal_acceptance_contract"]
        for s in required_ctx["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    req_reqs = req_ga["outcome_requirements"]
    assert req_reqs["cold_read_command"] == summary_cmd
    assert req_reqs["full_outcomes_sha256"] == reqs["full_outcomes_sha256"]
    assert req_reqs["outcome_revision"] == reqs["outcome_revision"]
    assert req_reqs["cold_read_instruction"] == reqs["cold_read_instruction"]
    assert req_reqs["outcomes"][1]["cold_read_command"] == summary_cmd

    # Run BOTH emitted cold_read_commands verbatim from Workspace B without adding flags.
    for cmd in (summary_cmd, row_cmd):
        proc = _run_emitted_cli_inprocess(cmd, cwd=ws_b["project"])
        assert proc.returncode == 0, proc.stdout + proc.stderr
        inspected = json.loads(proc.stdout)
        outcomes = inspected["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
        assert len(outcomes) == 9
        assert all(row["objective"].startswith("Workspace A outcome") for row in outcomes[1:])

    # Default relative `.loopx/registry.json` invocation in Workspace A also binds absolutely across cwd.
    ws_a_rel = _seed_mature_goal(
        tmp_path / "ws_a_rel",
        monkeypatch,
        provider=provider,
        outcome_count=9,
        goal_id="shared-goal",
        objective_prefix="Workspace A rel outcome",
    )
    _claim_current_todo(ws_a_rel)
    rel_native = tmp_path / "native_rel"
    rel_native.mkdir(mode=0o700)
    rel_captures = tmp_path / "captures_rel"
    rel_captures.mkdir(mode=0o700)
    monkeypatch.setenv("CODEX_THREAD_ID", f"cross-ws-rel-{provider}")
    codex_context_hook(
        str(rel_native),
        {"hook_event_name": "SessionStart", "session_id": f"cross-ws-rel-{provider}", "cwd": str(ws_a_rel["project"]), "source": "startup"},
    )
    rel_proc = _run_emitted_cli_inprocess(
        [
            sys.executable, "-m", "loopx.cli",
            "--runtime-root", str(ws_a_rel["runtime"]),
            "--format", "json",
            "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
            "--goal-id", "shared-goal", "--agent-id", "worker", "--todo-id", "todo_current",
            "--turn-instance-id", "turn-ws-a-rel", "--codex-context-dir", str(rel_native),
            "--decision-output-root", str(rel_captures),
        ],
        cwd=ws_a_rel["project"],
    )
    assert rel_proc.returncode == 0, rel_proc.stdout + rel_proc.stderr
    rel_view = json.loads(rel_proc.stdout)
    _, rel_req_ref = read_context_read_reference(rel_view["recovery"]["reference_file"])
    rel_req_ctx = json.loads(Path(rel_req_ref["path"]).read_bytes())
    rel_reqs = next(
        s["content"]["goal_acceptance_contract"]
        for s in rel_req_ctx["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )["outcome_requirements"]
    rel_cold_proc = _run_emitted_cli_inprocess(rel_reqs["cold_read_command"], cwd=ws_b["project"])
    assert rel_cold_proc.returncode == 0, rel_cold_proc.stdout + rel_cold_proc.stderr
    rel_outcomes = json.loads(rel_cold_proc.stdout)["goal_acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert len(rel_outcomes) == 9
    assert all(row["objective"].startswith("Workspace A rel outcome") for row in rel_outcomes[1:])


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_captured_turn_recovers_admission_time_outcomes_after_goal_advances(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    env = _seed_mature_goal(
        tmp_path,
        monkeypatch,
        provider=provider,
        outcome_count=9,
        goal_id="drift-goal",
        objective_prefix="Admitted outcome",
    )
    cli = env["cli"]
    _claim_current_todo(env)

    _, before_inspect = cli("goal-acceptance", "inspect", "--goal-id", "drift-goal")
    admitted_rev = before_inspect["goal_acceptance_contract"]["outcome_requirements"]["revision"]
    provider_rev = before_inspect["provider_revision"]
    orig_hist0 = before_inspect["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][1]
    assert orig_hist0["id"] == "outcome-hist-0"
    orig_req_ids = [req["id"] for req in orig_hist0["requirements"]]
    assert len(orig_req_ids) == 8

    native = tmp_path / "native"
    native.mkdir(mode=0o700)
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    monkeypatch.setenv("CODEX_THREAD_ID", f"drift-{provider}")
    codex_context_hook(
        str(native),
        {"hook_event_name": "SessionStart", "session_id": f"drift-{provider}", "cwd": str(env["project"]), "source": "startup"},
    )

    # 1. Admit Turn 1 with capture + progressive delivery.
    _, view = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
        "--goal-id", "drift-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        "--turn-instance-id", "turn-drift", "--codex-context-dir", str(native),
        "--decision-output-root", str(captures),
    )
    decision_path = next(captures.rglob("decision.json"))
    decision = json.loads(decision_path.read_text())
    _, req_ref = read_context_read_reference(view["recovery"]["reference_file"])
    required_ctx = json.loads(Path(req_ref["path"]).read_bytes())

    assert "deferred_settlement_details" not in required_ctx
    assert Path(req_ref["path"]).stat().st_size < decision_path.stat().st_size * 0.6
    req_reqs = next(
        s["content"]["goal_acceptance_contract"]["outcome_requirements"]
        for s in required_ctx["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    assert req_reqs["projection_mode"] == "turn_scoped_v0"
    assert req_reqs["outcome_revision"] == admitted_rev
    row1 = req_reqs["outcomes"][1]
    assert row1["id"] == "outcome-hist-0" and row1["summary_only"] is True
    assert "capture_read_command" in req_reqs and "capture_read_command" in row1
    assert "cold_read_command" in req_reqs and "cold_read_command" in row1

    # 2. Advance live Goal acceptance after Turn 1 admission by adding a new requirement.
    refine_doc = tmp_path / "advance-outcome.json"
    refine_doc.write_text(json.dumps({
        "outcome_id": "outcome-hist-0",
        "owner_agent_id": "peer-0",
        "objective": orig_hist0["objective"],
        "todo_ids": orig_hist0["todo_ids"],
        "storage_format": "records",
        "source": {"ref": "spec:post-admission", "summary": "Post-admission requirement provenance."},
        "requirements": [
            {"id": req["id"], "description": req["description"]}
            for req in orig_hist0["requirements"]
        ] + [
            {"id": "hreq-post-admission", "description": "Post-admission requirement added after Turn 1."},
        ],
    }))
    _, refined = cli(
        "goal-acceptance", "refine",
        "--goal-id", "drift-goal",
        "--agent-id", "peer-0",
        "--document", str(refine_doc),
        "--operation-id", "op-advance-after-turn1",
        "--expected-provider-revision", provider_rev,
        "--execute",
    )
    assert refined["ok"] is True
    live_reqs = refined["goal_acceptance_contract"]["outcome_requirements"]
    assert live_reqs["revision"] == admitted_rev + 1

    # 3. Immutable capture readback (both summary and compacted row capture_read_command)
    #    recovers the exact admission-time outcomes/requirements (NO post-admission requirement).
    summary_capture_proc = _run_emitted_cli_inprocess(req_reqs["capture_read_command"], cwd=env["project"])
    assert summary_capture_proc.returncode == 0, summary_capture_proc.stdout + summary_capture_proc.stderr
    summary_page = json.loads(summary_capture_proc.stdout)
    assert summary_page["ok"] is True and summary_page["eof"] is True
    captured_ga = json.loads(summary_page["content"])["selections"][0]["value"]
    captured_reqs = captured_ga["outcome_requirements"]
    assert captured_reqs["revision"] == admitted_rev
    assert len(captured_reqs["outcomes"]) == 9
    assert [r["id"] for r in captured_reqs["outcomes"][1]["requirements"]] == orig_req_ids
    assert all(r["id"] != "hreq-post-admission" for r in captured_reqs["outcomes"][1]["requirements"])

    row_capture_proc = _run_emitted_cli_inprocess(row1["capture_read_command"], cwd=env["project"])
    assert row_capture_proc.returncode == 0, row_capture_proc.stdout + row_capture_proc.stderr
    row_page = json.loads(row_capture_proc.stdout)
    assert row_page["ok"] is True and row_page["eof"] is True
    captured_row = json.loads(row_page["content"])["selections"][0]["value"]
    assert captured_row["id"] == "outcome-hist-0"
    assert [r["id"] for r in captured_row["requirements"]] == orig_req_ids

    # 4. Live cold_read_command and --include-detail goal_acceptance inspect current live revision.
    live_proc = _run_emitted_cli_inprocess(req_reqs["cold_read_command"], cwd=env["project"])
    assert live_proc.returncode == 0, live_proc.stdout + live_proc.stderr
    live_inspect_reqs = json.loads(live_proc.stdout)["goal_acceptance_contract"]["outcome_requirements"]
    assert live_inspect_reqs["revision"] == admitted_rev + 1
    assert "hreq-post-admission" in [r["id"] for r in live_inspect_reqs["outcomes"][1]["requirements"]]

    _, live_detail = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--include-detail", "goal_acceptance",
        "--goal-id", "drift-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        "--turn-instance-id", "turn-drift",
    )
    detail_reqs = next(
        s["content"]["goal_acceptance_contract"]["outcome_requirements"]
        for s in live_detail["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    assert detail_reqs["revision"] == admitted_rev + 1
    assert "hreq-post-admission" in [r["id"] for r in detail_reqs["outcomes"][1]["requirements"]]
    assert decision["deferred_settlement_details"]["goal_acceptance"]["outcome_requirements"]["revision"] == admitted_rev


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_disabled_context_delivery_preserves_full_inline_outcomes_without_capture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    env = _seed_mature_goal(
        tmp_path,
        monkeypatch,
        provider=provider,
        outcome_count=9,
        goal_id="disabled-delivery-goal",
        objective_prefix="Disabled delivery outcome",
        explore_graph_enabled=True,
    )
    cli = env["cli"]
    _claim_current_todo(env)

    _, before_inspect = cli("goal-acceptance", "inspect", "--goal-id", "disabled-delivery-goal")
    admitted_rev = before_inspect["goal_acceptance_contract"]["outcome_requirements"]["revision"]
    provider_rev = before_inspect["provider_revision"]
    orig_hist0 = before_inspect["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][1]
    assert orig_hist0["id"] == "outcome-hist-0"
    orig_req_ids = [req["id"] for req in orig_hist0["requirements"]]
    assert len(orig_req_ids) == 8

    # 1. Explicit `--context-delivery off` with NO capture location must keep all 9 full outcomes,
    #    all 8 historical requirements, all 14 Explore attachment fields, and Explore graph guidance ref inline.
    _, off_nocapture = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--goal-id", "disabled-delivery-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        "--turn-instance-id", "turn-off-nocapture",
    )
    assert "deferred_settlement_details" not in off_nocapture
    off_reqs = next(
        s["content"]["goal_acceptance_contract"]["outcome_requirements"]
        for s in off_nocapture["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    assert "projection_mode" not in off_reqs
    assert off_reqs["revision"] == admitted_rev
    assert len(off_reqs["outcomes"]) == 9
    assert all("summary_only" not in row and "requirements" in row for row in off_reqs["outcomes"])
    assert [r["id"] for r in off_reqs["outcomes"][1]["requirements"]] == orig_req_ids

    off_step1 = off_nocapture["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]
    off_att = off_step1["optional_attachments"][0]
    assert len(off_att) == 14
    assert "summary_only" not in off_att and "cold_read_command" not in off_att
    for key in ("guidance", "attachment_template", "path_delta_attachment_template"):
        assert key in off_att
    off_graph = next(
        s["content"]["graph"]
        for s in off_nocapture["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("kind") == "explore_turn_context"
    )
    assert "result_writeback_guidance_summary_only" not in off_graph
    assert "result_writeback_guidance_ref" in off_graph

    # Uncaptured compose_turn_decision (without capture_reference_file) also refuses to compact outcomes or attachments.
    from loopx.control_plane.quota.turn_envelope import compose_turn_decision

    stripped_input = {
        key: copy.deepcopy(val)
        for key, val in off_nocapture.items()
        if key not in {"schema_version", "contract_binding", "deferred_settlement_details"}
    }
    composed_no_capture = compose_turn_decision(
        stripped_input,
        scheduler_execution_context=None,
        composed_settlement=True,
        include_goal_acceptance_detail=False,
        include_vision_detail=False,
        capture_reference_file=None,
    )
    assert "deferred_settlement_details" not in composed_no_capture
    nocap_reqs = next(
        s["content"]["goal_acceptance_contract"]["outcome_requirements"]
        for s in composed_no_capture["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    assert "projection_mode" not in nocap_reqs
    assert len(nocap_reqs["outcomes"]) == 9
    assert [r["id"] for r in nocap_reqs["outcomes"][1]["requirements"]] == orig_req_ids
    nocap_att = composed_no_capture["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]["optional_attachments"][0]
    assert nocap_att == off_att and len(nocap_att) == 14

    # 2. Advance live Goal acceptance (`admitted_rev -> admitted_rev + 1`), run `--context-delivery off`
    #    with `--decision-output-dir` while Explore is enabled, then disable Explore in registry.
    refine_doc = tmp_path / "advance-disabled-delivery.json"
    refine_doc.write_text(json.dumps({
        "outcome_id": "outcome-hist-0",
        "owner_agent_id": "peer-0",
        "objective": orig_hist0["objective"],
        "todo_ids": orig_hist0["todo_ids"],
        "storage_format": "records",
        "source": {"ref": "spec:post-off-admission", "summary": "Post-admission requirement provenance."},
        "requirements": [
            {"id": req["id"], "description": req["description"]}
            for req in orig_hist0["requirements"]
        ] + [
            {"id": "hreq-post-off-admission", "description": "Added after off admission."},
        ],
    }))
    _, refined = cli(
        "goal-acceptance", "refine",
        "--goal-id", "disabled-delivery-goal",
        "--agent-id", "peer-0",
        "--document", str(refine_doc),
        "--operation-id", "op-advance-after-off",
        "--expected-provider-revision", provider_rev,
        "--execute",
    )
    assert refined["ok"] is True

    off_capture_dir = tmp_path / "off-capture-dir"
    _, off_with_dir = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--decision-output-dir", str(off_capture_dir),
        "--goal-id", "disabled-delivery-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        "--turn-instance-id", "turn-off-nocapture",
    )
    off_dir_decision = json.loads((off_capture_dir / "decision.json").read_text())

    configure_goal(registry_path=env["registry"], goal_id="disabled-delivery-goal", execute=True, explore_mode="off")
    explore_rc, explore_disabled = cli(
        "explore", "turn-context", "--goal-id", "disabled-delivery-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        check=False,
    )
    assert explore_rc == 0
    assert explore_disabled["graph_enabled"] is False
    assert "result_writeback_guidance" not in (explore_disabled.get("graph") or {})

    # Original response and `--context-delivery off --decision-output-dir` both preserve all 14 Explore
    # attachment fields and full inline outcomes even after Explore is disabled and Goal advances;
    # same-Turn `--include-detail goal_acceptance` reads live rev + 1.
    assert len(off_att) == 14 and "guidance" in off_att
    for payload in (off_with_dir, off_dir_decision):
        assert "deferred_settlement_details" not in payload
        dir_reqs = next(
            s["content"]["goal_acceptance_contract"]["outcome_requirements"]
            for s in payload["interaction_contract"]["agent_channel"]["work_context"]["sources"]
            if s.get("source") == "goal_acceptance"
        )
        assert "projection_mode" not in dir_reqs
        assert dir_reqs["revision"] == admitted_rev + 1
        assert len(dir_reqs["outcomes"]) == 9
        assert all("summary_only" not in row and "requirements" in row for row in dir_reqs["outcomes"])
        assert "hreq-post-off-admission" in [r["id"] for r in dir_reqs["outcomes"][1]["requirements"]]
        dir_att = payload["interaction_contract"]["cli_channel"]["settlement_plan"]["ordered_steps"][1]["optional_attachments"][0]
        assert dir_att == off_att and len(dir_att) == 14

    _, detail_after = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "off",
        "--include-detail", "goal_acceptance",
        "--goal-id", "disabled-delivery-goal", "--agent-id", "worker", "--todo-id", "todo_current",
        "--turn-instance-id", "turn-off-nocapture",
    )
    detail_after_reqs = next(
        s["content"]["goal_acceptance_contract"]["outcome_requirements"]
        for s in detail_after["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    assert detail_after_reqs["revision"] == admitted_rev + 1
    assert "hreq-post-off-admission" in [r["id"] for r in detail_after_reqs["outcomes"][1]["requirements"]]
    assert [r["id"] for r in off_reqs["outcomes"][1]["requirements"]] == orig_req_ids


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_prereqs_recovery_and_first_read_keep_file_and_sqlite_lean_with_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    env = _seed_mature_goal(tmp_path, monkeypatch, provider=provider, outcome_count=15)
    cli = env["cli"]
    goal_id = env["goal_id"]
    agent_id = env["agent_id"]

    # 1. Pre-claim should-run without --codex-app keeps planning_horizon lean via progressive context
    #    capture while preserving verbatim historical requirement recovery from context_details.
    _, pre_view = cli("quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id)
    pre_required = (
        json.loads(Path(read_context_read_reference(pre_view["recovery"]["reference_file"])[1]["path"]).read_bytes())
        if "recovery" in pre_view
        else pre_view
    )
    ph_outcomes = pre_required["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"]
    assert len(ph_outcomes) == 15
    by_id = {row["id"]: row for row in ph_outcomes}
    assert "requirements" in by_id["outcome-current"]
    assert "requirements" not in by_id["outcome-hist-5"]
    assert "sources" not in by_id["outcome-hist-5"]
    hist_ptr = by_id["outcome-hist-5"]["supporting_material_pointer"]
    unread_ptrs = set(pre_required["context_details"]["unread_context_index"]["pointers"])
    assert f"{hist_ptr}/requirements" in unread_ptrs
    pre_read_cmd = pre_required["context_details"]["command_template"].replace(
        "'<pointer>'", shlex.quote(f"{hist_ptr}/requirements"),
    )
    pre_read = _run_emitted_cli_inprocess(pre_read_cmd, cwd=env["project"])
    assert pre_read.returncode == 0, pre_read.stderr
    pre_selected = json.loads(json.loads(pre_read.stdout)["content"])["selections"]
    assert len(pre_selected) == 1 and len(pre_selected[0]["value"]) == 8

    # 2. Claim todo_current: first_read_command skips redundant summary_only row pointers when container
    #    capture_read_command + cold_read_command exist, while decision.json and required-context.json keep them.
    _claim_current_todo(env)
    native_claimed = tmp_path / "native_claimed"
    native_claimed.mkdir(mode=0o700)
    captures_claimed = tmp_path / "captures_claimed"
    captures_claimed.mkdir(mode=0o700)
    captures_claimed_resolved = captures_claimed.resolve()
    monkeypatch.setenv("CODEX_THREAD_ID", f"claimed-{provider}")
    codex_context_hook(
        str(native_claimed),
        {"hook_event_name": "SessionStart", "session_id": f"claimed-{provider}", "cwd": str(env["project"]), "source": "startup"},
    )
    _, claimed_view = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-claimed-1",
        "--codex-context-dir", str(native_claimed), "--decision-output-root", str(captures_claimed_resolved),
    )
    claimed_required = json.loads(Path(read_context_read_reference(claimed_view["recovery"]["reference_file"])[1]["path"]).read_bytes())
    assert claimed_required["effective_action"] == "normal_run"
    first_chunks: list[str] = []
    page_count = 0
    next_offset: int | None = None
    while True:
        page_cmd = shlex.split(claimed_view["first_read_command"])
        if next_offset is not None:
            page_cmd.extend(["--offset", str(next_offset)])
        first_read = _run_emitted_cli_inprocess(page_cmd, cwd=env["project"])
        assert first_read.returncode == 0, first_read.stderr
        page = json.loads(first_read.stdout)
        first_chunks.append(page["content"])
        page_count += 1
        if page["eof"]:
            break
        next_offset = page["next_offset"]
    assert page_count <= 4
    first_content = json.loads("".join(first_chunks))
    first_ptrs = [row["pointer"] for row in first_content["selections"]]
    ga_idx, ga_src = next(
        (idx, src)
        for idx, src in enumerate(claimed_required["interaction_contract"]["agent_channel"]["work_context"]["sources"])
        if src.get("source") == "goal_acceptance"
    )
    req_prefix = f"/interaction_contract/agent_channel/work_context/sources/{ga_idx}/content/goal_acceptance_contract/outcome_requirements"
    assert f"{req_prefix}/capture_read_command" in first_ptrs
    assert f"{req_prefix}/cold_read_command" in first_ptrs
    assert f"{req_prefix}/outcomes/0" in first_ptrs
    assert not any(p.startswith(f"{req_prefix}/outcomes/1") or p.startswith(f"{req_prefix}/outcomes/14") for p in first_ptrs)
    assert ga_src["content"]["goal_acceptance_contract"]["outcome_requirements"]["outcomes"][1]["capture_read_command"]

    # 3. Unsettled recovery (no --todo-id and --todo-id + --include-detail agent-todos) scopes acceptance
    #    while preserving full deferred admission outcomes.
    native_rec1 = tmp_path / "native_rec1"
    native_rec1.mkdir(mode=0o700)
    captures_rec1 = tmp_path / "captures_rec1"
    captures_rec1.mkdir(mode=0o700)
    captures_rec1_resolved = captures_rec1.resolve()
    monkeypatch.setenv("CODEX_THREAD_ID", f"rec1-{provider}")
    codex_context_hook(
        str(native_rec1),
        {"hook_event_name": "SessionStart", "session_id": f"rec1-{provider}", "cwd": str(env["project"]), "source": "startup"},
    )
    _, rec_view = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
        "--goal-id", goal_id, "--agent-id", agent_id,
        "--turn-instance-id", "turn-rec-1",
        "--codex-context-dir", str(native_rec1), "--decision-output-root", str(captures_rec1_resolved),
    )
    rec_decision = json.loads(next(captures_rec1_resolved.rglob("decision.json")).read_text())
    assert rec_decision["effective_action"] == "unsettled_host_turn_recovery"
    rec_ph_reqs = rec_decision["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]
    assert rec_ph_reqs["projection_mode"] == "turn_scoped_v0"
    assert rec_ph_reqs["full_outcome_count"] == 15
    assert rec_ph_reqs["inline_outcome_count"] == 1
    assert rec_ph_reqs["compacted_outcome_count"] == 14
    assert rec_ph_reqs["outcomes"][0]["id"] == "outcome-current"
    assert len(rec_decision["deferred_settlement_details"]["goal_acceptance"]["outcome_requirements"]["outcomes"]) == 15
    rec_required = (
        json.loads(Path(read_context_read_reference(rec_view["recovery"]["reference_file"])[1]["path"]).read_bytes())
        if "recovery" in rec_view
        else rec_view
    )
    assert rec_required.get("blocked_priority_fallback") is None or (
        rec_required.get("heartbeat_recommendation", {}).get("blocked_priority_fallback")
        == {"context_ref": "/blocked_priority_fallback"}
    )

    native_rec2 = tmp_path / "native_rec2"
    native_rec2.mkdir(mode=0o700)
    captures_rec2 = tmp_path / "captures_rec2"
    captures_rec2.mkdir(mode=0o700)
    captures_rec2_resolved = captures_rec2.resolve()
    monkeypatch.setenv("CODEX_THREAD_ID", f"rec2-{provider}")
    codex_context_hook(
        str(native_rec2),
        {"hook_event_name": "SessionStart", "session_id": f"rec2-{provider}", "cwd": str(env["project"]), "source": "startup"},
    )
    _, rec_detail_view = cli(
        "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
        "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
        "--turn-instance-id", "turn-rec-2", "--include-detail", "agent-todos",
        "--codex-context-dir", str(native_rec2), "--decision-output-root", str(captures_rec2_resolved),
    )
    rec_detail_decision = json.loads(next(captures_rec2_resolved.rglob("decision.json")).read_text())
    assert rec_detail_decision["effective_action"] == "unsettled_host_turn_recovery"
    rec_summary_reqs = rec_detail_decision["agent_todo_summary"]["goal_acceptance_contract"]["outcome_requirements"]
    assert rec_summary_reqs["projection_mode"] == "turn_scoped_v0"
    assert rec_summary_reqs["full_outcome_count"] == 15
    assert rec_summary_reqs["inline_outcome_count"] == 1
    assert rec_summary_reqs["compacted_outcome_count"] == 14
    assert len(rec_detail_decision["deferred_settlement_details"]["goal_acceptance"]["outcome_requirements"]["outcomes"]) == 15


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_explicit_goal_acceptance_detail_retains_historical_requirements_directly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    env = _seed_mature_goal(
        tmp_path, monkeypatch, provider=provider, outcome_count=9, goal_id=f"explicit-ga-{provider}",
    )
    cli = env["cli"]
    goal_id = str(env["goal_id"])
    agent_id = str(env["agent_id"])

    # 1a. Pre-claim plain entry defers historical requirements in planning_horizon (recoverable via context-read);
    #     explicit --include-detail goal_acceptance and --include-detail all return all 8 directly.
    _, ordinary_plain = cli("quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id)
    ordinary_plain_req = (
        json.loads(Path(read_context_read_reference(ordinary_plain["recovery"]["reference_file"])[1]["path"]).read_bytes())
        if "recovery" in ordinary_plain
        else ordinary_plain
    )
    plain_hist = [
        row
        for row in ordinary_plain_req["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"]
        if row["id"].startswith("outcome-hist-")
    ]
    assert len(plain_hist) == 8
    assert all("requirements" not in row and row.get("supporting_material_pointer") for row in plain_hist)
    plain_cmd = ordinary_plain_req["context_details"]["command_template"].replace(
        "'<pointer>'", shlex.quote(f"{plain_hist[0]['supporting_material_pointer']}/requirements"),
    )
    plain_recovered = json.loads(
        json.loads(_run_emitted_cli_inprocess(plain_cmd, cwd=env["project"], check=True).stdout)["content"]
    )
    assert len(plain_recovered["selections"][0]["value"]) == 8

    for detail in ("goal_acceptance", "all"):
        _, detail_plain = cli("quota", "should-run", "--goal-id", goal_id, "--agent-id", agent_id, "--include-detail", detail)
        detail_plain_req = (
            json.loads(Path(read_context_read_reference(detail_plain["recovery"]["reference_file"])[1]["path"]).read_bytes())
            if "recovery" in detail_plain
            else detail_plain
        )
        plain_detail_hist = [
            row
            for row in detail_plain_req["planning_horizon"]["core_goal"]["acceptance_contract"]["outcome_requirements"]["outcomes"]
            if row["id"].startswith("outcome-hist-")
        ]
        assert len(plain_detail_hist) == 8
        assert all(isinstance(row.get("requirements"), list) and len(row["requirements"]) == 8 for row in plain_detail_hist)

    # 1b. Claimed Codex App entry compacts ordinary goal_acceptance (recoverable from capture) while
    #     explicit --include-detail goal_acceptance and --include-detail all keep all 8 inline directly.
    _claim_current_todo(env)

    def _run_case(name: str, extra_args: tuple[str, ...]) -> tuple[dict, dict]:
        native = tmp_path / f"native_{name}"
        captures = tmp_path / f"captures_{name}"
        native.mkdir(mode=0o700)
        captures.mkdir(mode=0o700)
        caps_resolved = captures.resolve()
        monkeypatch.setenv("CODEX_THREAD_ID", f"{name}-{provider}")
        codex_context_hook(
            str(native),
            {"hook_event_name": "SessionStart", "session_id": f"{name}-{provider}", "cwd": str(env["project"]), "source": "startup"},
        )
        _, view = cli(
            "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
            "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
            "--turn-instance-id", f"turn-{name}",
            "--codex-context-dir", str(native), "--decision-output-root", str(caps_resolved),
            *extra_args,
        )
        _, req_ref = read_context_read_reference(view["recovery"]["reference_file"])
        return view, json.loads(Path(req_ref["path"]).read_bytes())

    _, ordinary_req = _run_case("ordinary", ())
    ordinary_wc_ga = next(
        s["content"]["goal_acceptance_contract"]["outcome_requirements"]
        for s in ordinary_req["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        if s.get("source") == "goal_acceptance"
    )
    assert ordinary_wc_ga["projection_mode"] == "turn_scoped_v0"
    assert len(ordinary_wc_ga["outcomes"]) == 9
    assert "requirements" in ordinary_wc_ga["outcomes"][0]
    hist_ordinary = [row for row in ordinary_wc_ga["outcomes"] if row["id"].startswith("outcome-hist-")]
    assert len(hist_ordinary) == 8
    assert all(row.get("summary_only") is True and "requirements" not in row for row in hist_ordinary)
    recovered = json.loads(
        json.loads(
            _run_emitted_cli_inprocess(
                hist_ordinary[0]["capture_read_command"].replace(
                    "outcome_requirements/outcomes/1",
                    "outcome_requirements/outcomes/1/requirements",
                ),
                cwd=env["project"], check=True,
            ).stdout
        )["content"]
    )
    assert len(recovered["selections"][0]["value"]) == 8

    for detail in ("goal_acceptance", "all"):
        detail_root = tmp_path / f"case_{detail}"
        detail_root.mkdir()
        detail_env = _seed_mature_goal(
            detail_root, monkeypatch, provider=provider, outcome_count=9, goal_id=f"explicit-ga-{detail}-{provider}",
        )
        _claim_current_todo(detail_env)
        d_native = detail_root / "native"
        d_captures = detail_root / "captures"
        d_native.mkdir(mode=0o700)
        d_captures.mkdir(mode=0o700)
        monkeypatch.setenv("CODEX_THREAD_ID", f"{detail}-{provider}")
        codex_context_hook(
            str(d_native),
            {"hook_event_name": "SessionStart", "session_id": f"{detail}-{provider}", "cwd": str(detail_env["project"]), "source": "startup"},
        )
        _, detail_view = detail_env["cli"](
            "quota", "should-run", "--codex-app", "--context-delivery", "on", "--delta-delivery", "auto",
            "--goal-id", str(detail_env["goal_id"]), "--agent-id", str(detail_env["agent_id"]), "--todo-id", "todo_current",
            "--turn-instance-id", f"turn-{detail}",
            "--codex-context-dir", str(d_native), "--decision-output-root", str(d_captures.resolve()),
            "--include-detail", detail,
        )
        _, d_ref = read_context_read_reference(detail_view["recovery"]["reference_file"])
        detail_req = json.loads(Path(d_ref["path"]).read_bytes())
        assert detail_req["effective_action"] == "normal_run"
        wc_ga = next(
            s["content"]["goal_acceptance_contract"]["outcome_requirements"]
            for s in detail_req["interaction_contract"]["agent_channel"]["work_context"]["sources"]
            if s.get("source") == "goal_acceptance"
        )
        hist_rows = [row for row in wc_ga["outcomes"] if row["id"].startswith("outcome-hist-")]
        assert len(hist_rows) == 8
        assert all(isinstance(row.get("requirements"), list) and len(row["requirements"]) == 8 for row in hist_rows)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_explicit_agent_todos_detail_preserves_full_blocked_priority_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    blocked_leading = [{
        "schema_version": "todo_item_v0",
        "todo_id": "todo_primary_blocked",
        "role": "agent",
        "text": "Wait for external dependency clearance before core implementation.",
        "status": "blocked",
        "done": False,
        "task_class": "advancement_task",
        "action_kind": "implement",
        "index": 1,
        "source_section": "Agent Todo",
        "archive_state": "active",
        "claimed_by": "worker",
    }]
    env = _seed_mature_goal(
        tmp_path, monkeypatch, provider=provider, outcome_count=9,
        goal_id=f"fallback-detail-{provider}", leading_todos=blocked_leading,
    )
    _claim_current_todo(env)
    cli = env["cli"]
    goal_id = str(env["goal_id"])
    agent_id = str(env["agent_id"])

    def _run_case(
        case_name: str,
        *,
        context_delivery: str,
        include_detail: str | None = None,
        with_native_dir: bool = True,
    ) -> tuple[dict, dict, Path, dict, dict | None]:
        case_root = tmp_path / f"case_{case_name}"
        captures = case_root / "captures"
        captures.mkdir(parents=True, mode=0o700)
        args = [
            "quota", "should-run", "--codex-app",
            "--context-delivery", context_delivery,
            "--goal-id", goal_id, "--agent-id", agent_id, "--todo-id", "todo_current",
            "--turn-instance-id", "turn-fallback",
            "--decision-output-root", str(captures.resolve()),
        ]
        if context_delivery == "on":
            args.extend(["--delta-delivery", "auto"])
        if with_native_dir:
            native = case_root / "native"
            native.mkdir(mode=0o700)
            monkeypatch.setenv("CODEX_THREAD_ID", f"{case_name}-{provider}")
            codex_context_hook(
                str(native),
                {"hook_event_name": "SessionStart", "session_id": f"{case_name}-{provider}",
                 "cwd": str(env["project"]), "source": "startup"},
            )
            args.extend(["--codex-context-dir", str(native)])
        else:
            monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
        if include_detail is not None:
            args.extend(["--include-detail", include_detail])

        _, view = cli(*args)
        decision_path = next(captures.rglob("decision.json"))
        decision = json.loads(decision_path.read_text())
        if "recovery" in view:
            delivered = json.loads(Path(read_context_read_reference(view["recovery"]["reference_file"])[1]["path"]).read_bytes())
        else:
            delivered = view
        required_path = next(captures.rglob("required-context.json"), None)
        return view, delivered, decision_path, decision, (json.loads(required_path.read_text()) if required_path else None)

    cases: list[tuple[str, str, str | None, bool]] = [
        ("ordinary_on_native", "on", None, True),
        ("ordinary_on_stateless", "on", None, False),
        ("agent_todos_on_native", "on", "agent-todos", True),
        ("agent_todos_on_stateless", "on", "agent-todos", False),
        ("all_on_native", "on", "all", True),
        ("all_on_stateless", "on", "all", False),
        ("ordinary_off", "off", None, True),
        ("agent_todos_off", "off", "agent-todos", True),
        ("all_off", "off", "all", True),
    ]

    expected_fallback: dict | None = None
    for case_name, delivery_mode, detail, use_native in cases:
        view, delivered, decision_path, decision, required_copy = _run_case(
            case_name, context_delivery=delivery_mode, include_detail=detail, with_native_dir=use_native,
        )
        assert decision["effective_action"] == "normal_run"
        assert delivered["effective_action"] == "normal_run"
        root_fallback = decision["blocked_priority_fallback"]
        assert root_fallback["kind"] == "blocked_priority_fallback"
        assert [row["todo_id"] for row in root_fallback["blocked_items"]] == ["todo_primary_blocked"]
        assert root_fallback["selected_executable"]["todo_id"] == "todo_current"
        assert decision["heartbeat_recommendation"]["blocked_priority_fallback"] == root_fallback
        if expected_fallback is None:
            expected_fallback = root_fallback
        else:
            assert root_fallback == expected_fallback

        # Verify digest-bound selection read on saved decision.json returns both complete fallback objects.
        decision_sha = hashlib.sha256(decision_path.read_bytes()).hexdigest()
        _, read_back = cli(
            "quota", "context-read",
            "--capture-file", str(decision_path),
            "--capture-sha256", decision_sha,
            "--select", "/blocked_priority_fallback",
            "--select", "/heartbeat_recommendation/blocked_priority_fallback",
        )
        selections = json.loads(read_back["content"])["selections"]
        assert [row["value"] for row in selections] == [expected_fallback, expected_fallback]

        for target in [delivered, *([required_copy] if required_copy is not None else [])]:
            assert target["blocked_priority_fallback"] == expected_fallback
            rec = target["heartbeat_recommendation"]
            if detail in {"agent-todos", "all"} or delivery_mode == "off":
                assert rec["blocked_priority_fallback"] == expected_fallback
                assert "blocked_priority_fallback_ref" not in rec
            else:
                assert rec["blocked_priority_fallback"] == {"context_ref": "/blocked_priority_fallback"}
                assert "blocked_priority_fallback_ref" not in rec
