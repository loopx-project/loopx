"""Select current work and execute its returned settlement, using real stores/CLI."""
from __future__ import annotations

from canonical_authority_fixture import assert_todo_read_unchanged

import json
import os
import shlex
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import test_quota_settlement_cli as cli
from test_declared_terminal_settlement_cli import _fixture as _repository_worktree_fixture
from canonical_authority_fixture import initialize_canonical_authority
from codex_checkpoint_fixture import read_cli_policy_payload, selected_context_values

from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.quota import slot_accounting
from loopx.control_plane.quota.settlement import SettlementIdentity, read_heartbeat_settlement
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.entrypoint import main as cli_main
from loopx.presentation.renderers.quota_event_markdown import render_quota_slot_preview_markdown
from loopx.rollout_event_log import (
    append_rollout_event, build_rollout_event, iter_rollout_events, rollout_event_log_path,
)
from loopx.state_refresh import render_state_refresh_markdown
from loopx.todos import complete_goal_todo, list_goal_todos


def _row(todo_id: str, *, status: str = "open", extra: str = "") -> str:
    return (
        f"- [{'x' if status == 'done' else ' '}] [P1] Validate {todo_id}.\n"
        f"  <!-- loopx:todo todo_id={todo_id} status={status} "
        f"task_class=advancement_task action_kind=validate {extra} -->\n"
    )


def _source(root: Path, *, provider: str, status: str = "open", extra: str = "", empty: bool = False,
            handoff_mode: str = "soft_claim", user_rows: str = ""):
    project, runtime, registry = cli._write_fixture(root)
    goal = json.loads(registry.read_text())["goals"][0]
    path = project / goal["state_file"]
    prefix = path.read_text().split("## Agent Todo")[0]
    if user_rows:
        prefix += "## User Todo / Owner Review Reading Queue\n\n" + user_rows + "\n"
    prefix += "## Agent Todo\n\n"
    rows = "".join(_row(f"todo_ready_{i}") for i in range(35))
    path.write_text(prefix + ("" if empty else rows + _row(cli.TODO_ID, status=status, extra=extra)))
    fields = parse_active_state_todos(path.read_text(), goal=goal, item_limit=None)
    initialize_canonical_authority(
        runtime, cli.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=cli.GOAL_ID,
            todos=fields["agent_todos"]["items"] + fields.get("user_todos", {}).get("items", []),
            handoff_mode=handoff_mode,
        ),
        state_path=path, provider=provider,
    )
    return project, runtime, registry, path, prefix


def _guard(project: Path, runtime: Path, registry: Path, *, turn_id: str = cli.TURN_ID):
    return cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--todo-id", cli.TODO_ID, "--turn-instance-id", turn_id,
         cwd=project,
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("status", ["done", "blocked"])
def test_stale_markdown_cannot_admit_terminal_or_blocked_work(tmp_path, provider, status):
    project, runtime, registry, path, prefix = _source(tmp_path, provider=provider, status=status)
    path.write_text(prefix + _row(cli.TODO_ID))
    listed = list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                            runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)
    assert listed["todo"]["status"] == status
    code, guard = _guard(project, runtime, registry)
    assert code == 1
    assert guard["decision"] == "skip"
    assert guard["heartbeat_receipt"]["status"] == "not_committed"
    assert not guard.get("selected_todo")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_exact_selection_reaches_work_beyond_display_limits(tmp_path, provider):
    project, runtime, registry, path, prefix = _source(tmp_path, provider=provider)
    # Goal intent remains readable, while its bounded Todo display cannot
    # supply the exact candidate from the canonical provider.
    path.write_text(prefix)
    code, guard = _guard(project, runtime, registry)
    assert code == 0, guard
    assert guard["decision"] == "run"
    assert guard["selected_todo"]["todo_id"] == cli.TODO_ID
    assert guard["heartbeat_receipt"]["settlement_identity"]["todo_id"] == cli.TODO_ID


def test_unmigrated_goal_cannot_select_work_from_markdown(tmp_path):
    project, runtime, registry = cli._write_fixture(tmp_path)
    state = project / json.loads(registry.read_text())["goals"][0]["state_file"]
    before = state.read_bytes()
    code, guard = _guard(project, runtime, registry)
    assert code != 0 and not guard["ok"], guard
    assert "canonical authority" in json.dumps(guard).lower()
    assert not guard.get("selected_todo")
    assert cli._heartbeat_receipt_count(runtime, cli.TURN_ID) == 0
    assert cli._spend_run_count(runtime) == 0
    assert state.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_canonical_todos_cannot_replace_missing_goal_intent(tmp_path, provider):
    project, runtime, registry, path, _ = _source(tmp_path, provider=provider)
    before = list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                            runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)
    path.unlink()
    # A read-only canonical Todo lookup still works; it cannot authorize a
    # delivery whose Goal objective and constraints are unavailable.
    assert_todo_read_unchanged(list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                           runtime_root_arg=str(runtime), todo_id=cli.TODO_ID), before)
    code, guard = _guard(project, runtime, registry)
    assert code == 1
    assert guard["should_run"] is False
    assert not guard.get("selected_todo")
    assert cli._heartbeat_receipt_count(runtime, cli.TURN_ID) == 0
    assert cli._spend_run_count(runtime) == 0
    assert not path.exists()
    assert_todo_read_unchanged(list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                           runtime_root_arg=str(runtime), todo_id=cli.TODO_ID), before)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("conflicting_target", [False, True])
def test_canonical_decision_gate_cannot_be_bypassed_by_exact_selection(
    tmp_path, provider, conflicting_target,
):
    target = "todo_other" if conflicting_target else cli.TODO_ID
    user_rows = (
        "- [ ] [P0] Decide whether the selected write may proceed.\n"
        f"  <!-- loopx:todo todo_id=todo_gate status=open task_class=user_gate "
        f"blocks_agent={cli.AGENT_ID} decision_scope=write_scope:action:release "
        f"unblocks_todo_id={target} -->\n"
    )
    project, runtime, registry, path, prefix = _source(
        tmp_path, provider=provider,
        extra=f"claimed_by={cli.AGENT_ID} required_decision_scopes=write_scope:action:release",
        user_rows=user_rows,
    )
    # An apparently unblocked display cannot erase the canonical gate/requirement.
    path.write_text(prefix.split("## User Todo")[0] + "## Agent Todo\n\n" + _row(cli.TODO_ID))
    _, guard = _guard(project, runtime, registry)
    assert guard["normal_delivery_allowed"] is False, guard
    if conflicting_target:
        consistency = guard["todo_decision_scope_consistency"]
        assert consistency["ok"] is False
        assert any(error["reason_code"] == "required_decision_scope_target_mismatch"
                   for error in consistency["errors"])
    current = list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                             runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)["todo"]
    assert current["required_decision_scopes"][0]["scope_key"] == "release"
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("extra", [f"excluded_agents={cli.AGENT_ID}", "claimed_by=agent-other",
                                   "required_capabilities=production_access"])
def test_exact_selection_keeps_executor_and_capability_gates(tmp_path, provider, extra):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, extra=extra,
    )
    code, guard = _guard(project, runtime, registry)
    assert code == 1
    assert guard["decision"] == "skip"
    assert guard["heartbeat_receipt"]["status"] == "not_committed"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_absent_current_identity_cannot_be_selected(tmp_path, provider):
    project, runtime, registry, path, prefix = _source(tmp_path, provider=provider, empty=True)
    path.write_text(prefix + _row(cli.TODO_ID))
    code, guard = _guard(project, runtime, registry)
    assert code == 1
    assert guard["decision"] == "skip"
    assert guard["heartbeat_receipt"]["status"] == "not_committed"


def test_failed_canonical_read_cannot_fall_back_to_markdown(tmp_path):
    project, runtime, registry, path, _ = _source(tmp_path, provider="file")
    (runtime / "authority" / "file-v0").rename(runtime / "unavailable-provider")
    assert cli.TODO_ID in path.read_text()
    code, guard = _guard(project, runtime, registry)
    assert code != 0
    assert not guard.get("selected_todo")
    assert cli._heartbeat_receipt_count(runtime, cli.TURN_ID) == 0




def _refresh(project: Path, runtime: Path, registry: Path, *extra: str, outcome: str = "outcome_progress"):
    return cli._run_cli(
        registry, runtime, "refresh-state", "--goal-id", cli.GOAL_ID,
        "--classification", "validated_progress", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", outcome, "--agent-id", cli.AGENT_ID,
        "--todo-id", cli.TODO_ID, "--turn-instance-id", cli.TURN_ID,
        "--no-global-sync", "--suppress-external-sinks", *extra, cwd=project,
    )


def _execute(command: str, project: Path, runtime: Path, registry: Path):
    # Execute the returned argv unchanged. The fixture supplies only CLI output
    # format and the same registry/runtime, never missing actor/binding arguments.
    return cli._run_cli(registry, runtime, *shlex.split(command)[1:], cwd=project)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_semantic_progress_replay_keeps_original_turn_after_todo_wait(tmp_path, provider):
    """Keep a public regression for a deferred Todo on both authority stores."""
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, extra=f"claimed_by={cli.AGENT_ID}",
    )
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["decision"] == "run", guard
    original = guard["heartbeat_receipt"]["settlement_identity"]

    # A legitimate native wait changes the runnable frontier; it neither
    # completes the original Todo nor changes the already admitted host Turn.
    code, updated = cli._run_cli(
        registry, runtime, "todo", "update", "--goal-id", cli.GOAL_ID,
        "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID,
        "--status", "deferred", "--resume-when", "resume_at:2099-01-01T00:00:00Z", cwd=project,
    )
    assert code == 0 and updated["ok"] is True, json.dumps(updated)
    code, recovery = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--turn-instance-id", cli.TURN_ID, cwd=project,
    )
    assert code == 0, recovery
    channel = recovery["interaction_contract"]["cli_channel"]
    plan = channel.get("settlement_plan")
    assert plan is not None, recovery
    assert plan["identity"] == original
    assert not recovery["normal_delivery_allowed"]
    assert not recovery.get("selected_todo")
    assert channel["spend_allowed_now"] is False
    assert plan["schema_version"] == "quota_settlement_plan_v2"
    steps = {step["kind"]: step for step in plan["ordered_steps"]}
    assert steps["quota_spend"]["owner"] == "runtime"
    assert "command_template" not in steps["quota_spend"]
    writeback = steps["durable_writeback"]["command_template"]
    assert channel["next_cli_actions"] == [writeback]
    code, refused = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--todo-id", "todo_ready_0", "--turn-instance-id", cli.TURN_ID, cwd=project,
    )
    assert code == 1 and refused["error_code"] == "heartbeat_receipt_identity_conflict", refused
    refresh = writeback.replace(
        "<validated_progress>", "validated_progress",
    ).replace("<scale>", "implementation").replace("<outcome>", "outcome_progress")
    refresh += (
        " --vision-state vision_on_track --vision-summary 'Continue current eligible work.'"
        " --vision-acceptance 'The waiting Todo remains open; the next Turn selects fresh work.'"
        " --no-global-sync --suppress-external-sinks"
    )
    code, refreshed = _execute(refresh, project, runtime, registry)
    assert code == 0, refreshed
    assert refreshed["vision_checkpoint"]["delivery_boundary"] == "semantic_closeout"
    assert refreshed["vision_checkpoint"]["satisfied"] is True
    assert refreshed["settlement_identity"] == original
    assert refreshed["settlement_progress"]["state"] == "settled"
    assert [row["step_kind"] for row in refreshed["settlement_result"]["receipts"]] == [
        "validation", "durable_writeback", "quota_spend",
    ]
    assert "settlement_owed" not in refreshed
    code, retried = _execute(refresh, project, runtime, registry)
    assert code == 0 and retried["idempotent_replay"] and not retried["appended"], retried
    assert retried["settlement_result"] == refreshed["settlement_result"]
    assert cli._classification_count(runtime, "validated_progress") == 1

    readback = read_heartbeat_settlement(
        runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID,
    )
    assert readback is not None and readback.replay_phase.value == "settled"
    for explicit in (False, True):
        code, replay = cli._run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
            "--turn-instance-id", cli.TURN_ID,
            *(["--todo-id", cli.TODO_ID] if explicit else []), cwd=project,
        )
        assert code == 0 and replay["effective_action"] == "heartbeat_settled_skip", replay
        assert replay["heartbeat_receipt"]["settlement_identity"] == original
        assert replay["interaction_contract"]["agent_channel"]["must_attempt"] is False
        channel = replay["interaction_contract"]["cli_channel"]
        assert channel["spend_allowed_now"] is False
        assert channel["spend_after_validation"] is False
        assert all("refresh-state" not in command and "spend-slot" not in command
                   for command in channel["next_cli_actions"])
        assert not replay.get("selected_todo")
        assert not replay.get("autonomous_replan_obligation")
    assert cli._heartbeat_receipt_count(runtime, cli.TURN_ID) == 1
    assert cli._spend_run_count(runtime) == 1
    current = list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                             runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)["todo"]
    assert current["status"] == "deferred"
    assert current["resume_ready"] is False

    code, fresh = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--turn-instance-id", "turn-after-semantic-progress",  cwd=project,
    )
    assert code == 0 and fresh["decision"] in ("run", "autonomous_replan_required"), fresh
    assert fresh["heartbeat_receipt"]["turn_instance_id"] == "turn-after-semantic-progress"
    selected_fresh_id = (fresh.get("selected_todo") or {}).get("todo_id")
    assert selected_fresh_id != cli.TODO_ID
    if fresh["decision"] == "autonomous_replan_required":
        assert fresh["replan_action_packet"]["obligation_id"]
    assert fresh["effective_action"] != "unsettled_host_turn_recovery"
    assert cli._spend_run_count(runtime) == 1


def _workspace_repair_source(tmp_path, provider, goal_scopes=None, todo_scopes=None):
    project, runtime, registry = cli._write_fixture(tmp_path)
    state = cli._configure_repository_write_todo(project)
    body = state.read_text().replace("action_kind=validate", "action_kind=implement")
    if todo_scopes is not None:
        body = body.replace("required_capabilities=filesystem_write -->",
                            "required_capabilities=filesystem_write "
                            f"required_write_scopes={','.join(todo_scopes)} -->")
    state.write_text(body)
    registered = json.loads(registry.read_text())
    coordination = registered["goals"][0]["coordination"]
    coordination["registered_agents"].append("fixture-peer")
    if goal_scopes is not None:
        coordination["write_scope"] = goal_scopes
    registry.write_text(json.dumps(registered))
    cli._initialize_git_checkout(project)
    subprocess.run([
        "git", "-c", "user.name=LoopX Test", "-c", "user.email=loopx-test@example.invalid",
        "commit", "--quiet", "--allow-empty", "-m", "fixture",
    ], cwd=project, check=True)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    return project, runtime, registry


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("native", [
    pytest.param(False, id="stateless"),
    pytest.param(True, id="native", marks=pytest.mark.skipif(
        os.name != "posix", reason="Native session continuity uses a private POSIX journal",
    )),
])
def test_workspace_repair_opening_keeps_action_and_recovers_scopes(tmp_path, monkeypatch, provider, native):
    goal_path = "/goal_boundary/write_scope"
    goal_scopes = ["src/**"] + [f"docs/area-{i:03d}/reference/specifications/**" for i in range(300)]
    todo_scopes = [f"src/area-{i:03d}/implementations/shared/**" for i in range(300)]
    project, runtime, registry = _workspace_repair_source(tmp_path, provider, goal_scopes, todo_scopes)
    turn = "workspace-repair-context"
    code, plain = _guard(project, runtime, registry, turn_id=turn)
    assert code == 0 and plain["effective_action"] == "agent_workspace_repair"
    assert plain["goal_boundary"]["write_scope"] == goal_scopes
    assert "required_write_scopes" not in plain["selected_todo"]
    assert cli._heartbeat_receipt_count(runtime, turn) == 1
    identity = plain["heartbeat_receipt"]["settlement_identity"]
    repair_action = plain["interaction_contract"]["agent_channel"]["primary_action"]
    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    context_args = ["--codex-context-root", str(captures)]
    if native:
        from loopx.control_plane.turn_driver.codex_context import codex_context_hook

        journal = tmp_path / "native"
        journal.mkdir(mode=0o700)
        session_id = "workspace-repair-native"
        monkeypatch.setenv("CODEX_THREAD_ID", session_id)
        assert codex_context_hook(str(journal), {"session_id": session_id, "cwd": str(project),
            "hook_event_name": "SessionStart", "source": "startup"}) == {}
        context_args = ["--codex-context-dir", str(journal)]
    code, view = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID,
        "--turn-instance-id", turn, "--context-delivery", "on", "--delta-delivery", "auto" if native else "off",
        "--decision-output-root", str(captures), *context_args, cwd=project,
    )
    assert code == 0 and view["ok"], view
    if native:
        assert json.loads((journal / "session.json").read_bytes())["recovery"]

    def selection(command):
        parts = bytearray()
        pages = []
        while command:
            args = shlex.split(command)
            code, page = cli._run_cli(registry, runtime, *args[args.index("quota"):], cwd=project)
            assert code == 0 and page["ok"] and page["offset"] == len(parts), page
            parts.extend(page["content"].encode())
            pages.append(page)
            command = page.get("next_command")
        assert pages[-1]["eof"] and pages[-1]["total_bytes"] == len(parts)
        return pages, selected_context_values(parts.decode())

    pages, initial = selection(view["first_read_command"])
    first = pages[0]
    if remainder := view.get("remaining_read_command"):
        more, remaining = selection(remainder)
        assert initial.keys().isdisjoint(remaining)
        pages.extend(more)
        initial.update(remaining)
    print(json.dumps({"provider": provider, "pages_before_worktree_move": len(pages),
                      "selection_bytes": sum(len(page["content"].encode()) for page in pages)}))
    assert json.dumps(repair_action, ensure_ascii=False) in first["content"]
    assert initial["/execution_obligation"] == plain["execution_obligation"]
    assert initial["/goal_boundary/stop_condition"] == plain["goal_boundary"]["stop_condition"]
    assert initial["/heartbeat_receipt/settlement_identity"] == identity
    assert initial["/interaction_contract/agent_channel/delivery_allowed"] is False
    assert goal_path not in initial
    assert initial["/goal_boundary/write_scope_pointer"] == goal_path
    detail = initial["/context_details/unread_context_index/source"]
    template = shlex.split(initial["/context_details/command_template"])
    delivered_reader = shlex.split(view["recovery"]["command"])
    assert template[-2:] == ["--select", "<pointer>"]
    assert template[:template.index("--format")] == delivered_reader[:delivered_reader.index("--format")]
    assert template[template.index("--capture-file") + 1] == detail["path"]
    assert template[template.index("--capture-sha256") + 1] == detail["sha256"]
    code, rejected = cli._run_cli(registry, runtime, *delivered_reader[delivered_reader.index("quota"):],
        "--select", goal_path, cwd=project)
    assert code != 0 and rejected["diagnostic_code"] == "context_selection_missing_pointer"
    _, exact = selection(shlex.join([*template[:-1], goal_path]))
    assert exact[goal_path] == goal_scopes
    assert cli._heartbeat_receipt_count(runtime, turn) == 1

    workspace = tmp_path / "repair-worktree"
    subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(workspace)], cwd=project, check=True)
    code, ready = _guard(workspace, runtime, registry, turn_id=turn)
    assert code == 0 and ready["normal_delivery_allowed"] is True
    assert ready["heartbeat_receipt"]["settlement_identity"] == identity
    assert ready["goal_boundary"]["write_scope"] == goal_scopes
    assert cli._heartbeat_receipt_count(runtime, turn) == 2  # Repair and legitimate same-Turn reentry.
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("qualified", [False, True])
def test_workspace_repair_wait_requires_original_business_admission(tmp_path, provider, qualified):
    project, runtime, registry = _workspace_repair_source(tmp_path, provider)
    turn_id = "turn-workspace-repair-wait"
    code, initial = _guard(project, runtime, registry, turn_id=turn_id)
    assert code == 0, initial
    assert initial["interaction_contract"]["mode"] == "agent_workspace_repair", initial
    assert initial["interaction_contract"]["agent_channel"]["delivery_allowed"] is False
    original = initial["heartbeat_receipt"]["settlement_identity"]
    workspace = project
    if qualified:
        workspace = tmp_path / "independent-worktree"
        subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(workspace)],
                       cwd=project, check=True)
        code, admitted = cli._run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
            "--turn-instance-id", turn_id, "--todo-id", cli.TODO_ID, cwd=workspace,
        )
        assert code == 0, admitted
        assert admitted["interaction_contract"]["agent_channel"]["delivery_allowed"] is True
        assert admitted["heartbeat_receipt"]["settlement_identity"] == original
    code, updated = cli._run_cli(
        registry, runtime, "todo", "update", "--goal-id", cli.GOAL_ID,
        "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID,
        "--resume-when", "resume_at:2099-01-01T00:00:00Z", cwd=workspace,
    )
    assert code == 0, updated
    for explicit in (False, True):
        code, replay = cli._run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
            "--turn-instance-id", turn_id,
            *(["--todo-id", cli.TODO_ID] if explicit else []), cwd=workspace,
        )
        assert code == 0, replay
        assert replay["heartbeat_receipt"]["settlement_identity"] == original
        recovery = replay.get("unsettled_host_turn_recovery") or {}
        plan = replay["interaction_contract"]["cli_channel"].get("settlement_plan")
        if qualified:
            assert replay["interaction_contract"]["agent_channel"]["delivery_allowed"] is False
            assert recovery.get("repair") == "durable_writeback", replay
            assert plan["identity"] == original
        else:
            assert recovery.get("repair") != "durable_writeback", replay
            # Replanning may still be admitted as planning. It cannot be
            # replaced by a closeout for an unperformed business result.
            if plan:
                assert replay.get("replan_action_packet"), replay
                assert replay["replan_action_packet"].get("settlement_only") is not True
    assert cli._classification_count(runtime, "validated_progress") == 0
    assert cli._spend_run_count(runtime) == 0
    readback = read_heartbeat_settlement(
        runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=turn_id,
    )
    assert readback is not None
    assert readback.native_child_admission["report_permission"] == (
        "new_operation" if qualified else "not_admitted"
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_initial_due_wait_preserves_original_replan_on_reentry(
    tmp_path, provider,
):
    """Planning admission has no completed business result to recover."""
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._configure_selected_todo_replan_fixture(project, registry)
    state = project / f".codex/goals/{cli.GOAL_ID}/ACTIVE_GOAL_STATE.md"
    state.write_text(state.read_text().replace(
        f"todo_id={cli.SELECTED_REPLAN_TODO_ID} status=open",
        f"todo_id={cli.SELECTED_REPLAN_TODO_ID} status=open "
        "resume_when=resume_at%3A2001-01-01T00%3A00%3A00Z",
    ))
    cli._initialize_git_checkout(project)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    turn_id = "turn-original-due-wait-replan"
    code, pending = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--turn-instance-id", turn_id, cwd=project,
    )
    assert code == 0, pending
    code, admitted = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--turn-instance-id", turn_id, "--todo-id", cli.SELECTED_REPLAN_TODO_ID,
        cwd=project,
    )
    assert code == 0, json.dumps(admitted, ensure_ascii=False)
    assert admitted["decision"] == "autonomous_replan_required", admitted
    original = admitted["heartbeat_receipt"]["settlement_identity"]
    obligation = admitted["replan_action_packet"]["obligation_id"]
    admission_receipts = cli._heartbeat_receipt_count(runtime, turn_id)
    before = list_goal_todos(
        registry_path=registry, goal_id=cli.GOAL_ID,
        runtime_root_arg=str(runtime), todo_id=cli.SELECTED_REPLAN_TODO_ID,
    )
    assert before["todo"]["status"] == "open"
    assert before["todo"]["resume_ready"] is True
    for explicit in (False, True):
        code, replay = cli._run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
            "--turn-instance-id", turn_id,
            *(["--todo-id", cli.SELECTED_REPLAN_TODO_ID] if explicit else []),
            cwd=project,
        )
        assert code == 0 and replay["decision"] == "autonomous_replan_required", replay
        assert replay["heartbeat_receipt"]["settlement_identity"] == original
        assert replay["replan_action_packet"]["obligation_id"] == obligation
        assert replay["replan_action_packet"].get("settlement_only") is not True
        assert not replay.get("unsettled_host_turn_recovery")
        assert not replay["interaction_contract"]["cli_channel"]["spend_allowed_now"]
    after = list_goal_todos(
        registry_path=registry, goal_id=cli.GOAL_ID,
        runtime_root_arg=str(runtime), todo_id=cli.SELECTED_REPLAN_TODO_ID,
    )
    assert_todo_read_unchanged(before, after)
    assert cli._heartbeat_receipt_count(runtime, turn_id) == admission_receipts
    assert cli._spend_run_count(runtime) == 0
    assert cli._classification_count(runtime, "validated_progress") == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_migrated_hard_lease_can_write_settle_retry_and_continue(tmp_path, provider):
    project, runtime, registry, path, prefix = _source(
        tmp_path, provider=provider, handoff_mode="legacy",
        extra=f"claimed_by={cli.AGENT_ID}",
    )

    def run(*args):
        return cli._run_cli(registry, runtime, *args, "--goal-id", cli.GOAL_ID, cwd=project)

    plan = tmp_path / "handoff-plan.json"
    code, planned = run("handoff-mode", "plan-migration", "--mode", "hard_lease", "--plan", str(plan))
    assert code == 0 and planned["status"] == "planned", planned
    assert planned["preserved_claim_count"] == 1
    migration = ("handoff-mode", "migrate", "--plan", str(plan),
                 "--plan-sha256", planned["plan_sha256"], "--execute")
    code, migrated = run(*migration)
    assert code == 0 and migrated["status"] == "applied", migrated
    assert Path(migrated["backup_path"]).is_file()
    assert migrated["execution_authority_granted"] is False
    goal_context = path.read_text().split("## Agent Todo")[0]
    path.write_text(goal_context + "## Agent Todo\n\n")

    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["decision"] == "run", guard
    assert guard["heartbeat_receipt"]["settlement_identity"]["todo_id"] == cli.TODO_ID
    update = ("todo", "update", "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID,
              "--text", "Continue after policy migration")
    # A migrated owner may edit copy, but migration supplies no execution proof.
    code, rejected = run(*update, "--task-lease-idempotency-key", "not-acquired",
                         "--task-lease-expected-version", "1")
    assert code == 1 and rejected["error_code"] == "handoff_mode_requires_lease", rejected

    lease_key = "migrated-delivery"
    code, acquired = run("task-lease", "acquire", "--todo-id", cli.TODO_ID, "--owner", cli.AGENT_ID,
                         "--idempotency-key", lease_key, "--expected-version", "0", "--ttl-seconds", "3600",
                         "--write-scope", "tests/**")
    assert code == 0 and acquired["acquired"] is True, acquired
    version = str(acquired["lease"]["version"])
    code, updated = run(*update, "--task-lease-idempotency-key", lease_key,
                        "--task-lease-expected-version", version)
    assert code == 0 and updated["ok"] is True, updated

    proof_args = ("--task-lease-idempotency-key", lease_key, "--task-lease-expected-version", version)
    code, unprepared = _refresh(project, runtime, registry, *proof_args)
    assert code == 1 and unprepared["error_code"] == "refresh_task_lease_unavailable", unprepared
    assert unprepared["appended"] is False and cli._spend_run_count(runtime) == 0
    before_ready = read_heartbeat_settlement(runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID, registry_path=registry)
    assert before_ready is not None and not before_ready.writeback.receipts and not before_ready.spend.receipts

    code, ready = _guard(project, runtime, registry)
    assert code == 0 and ready["normal_delivery_allowed"], ready
    assert ready["heartbeat_receipt"]["settlement_identity"] == guard["heartbeat_receipt"]["settlement_identity"]
    prep = ready["interaction_contract"]["cli_channel"]["execution_preparation"]
    assert prep["state"] == "ready"
    assert prep["lease_proof"] == {"idempotency_key": lease_key, "expected_version": int(version)}

    captures = tmp_path / "captures"
    captures.mkdir(mode=0o700)
    code, captured = run(
        "quota", "should-run", "--codex-app", "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID,
        "--turn-instance-id", cli.TURN_ID, "--context-delivery", "on", "--delta-delivery", "off",
        "--decision-output-root", str(captures), "--codex-context-root", str(captures),
    )
    assert code == 0 and captured["ok"], captured
    selector = "/interaction_contract/cli_channel/settlement_plan/ordered_steps/1/vision_authoring"
    reader = shlex.split(captured["recovery"]["command"])
    code, page = cli._run_cli(registry, runtime, *reader[reader.index("quota"):], "--select", selector, cwd=project)
    assert code == 0 and page["eof"], page
    authoring = selected_context_values(page["content"])[selector]
    assert authoring["path_delta"]["open_progress_outcomes"] == ["continue", "no_change", "replan"]
    assert "wait" in authoring["path_delta"]["outcomes"]
    assert "resume_when" in authoring["rule"]
    assert "path_delta.reentry_condition" in authoring["rule"]
    assert authoring["fields"]["todo_delta"]["retain_existing"] == "retain:todo_<id>"

    dependency = "Continue when the next verification input is available."
    vision = authoring["minimal_example"]
    vision["path_delta"]["reentry_condition"] = dependency
    vision_file = tmp_path / "vision.json"
    vision_file.write_text(json.dumps(vision))
    code, refreshed = _refresh(project, runtime, registry, *proof_args, "--agent-vision-json", str(vision_file))
    assert code == 0, refreshed
    assert refreshed["vision_checkpoint"]["satisfied"] is True
    persisted = json.loads(Path(refreshed["json_path"]).read_text())
    assert persisted["agent_vision"]["path_delta"]["reentry_condition"] == dependency
    command = refreshed["settlement_owed"]["command"]
    code, spent = _execute(command, project, runtime, registry)
    assert code == 0 and spent["appended"] is True, spent
    assert spent["settlement_progress"]["state"] == "settled"
    code, retried = _execute(command, project, runtime, registry)
    assert code == 0 and retried["appended"] is False, retried
    assert cli._spend_run_count(runtime) == 1

    # A migration retry after actual work cannot reset the current projection.
    before = list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                            runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)["todo"]
    assert before["text"] == "[P1] Continue after policy migration"
    code, replayed = run(*migration)
    assert code == 0 and replayed["status"] == "replayed", replayed
    assert list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                          runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)["todo"] == before
    code, released = run("task-lease", "release", "--todo-id", cli.TODO_ID, "--owner", cli.AGENT_ID,
                         "--idempotency-key", lease_key, "--expected-version", version)
    assert code == 0 and released["released"] is True, released
    code, next_wake = _guard(project, runtime, registry, turn_id="turn-after-policy-migration")
    assert code == 0 and next_wake["decision"] == "run", next_wake
    assert next_wake["selected_todo"]["todo_id"] == cli.TODO_ID
    assert next_wake["effective_action"] != "unsettled_host_turn_recovery"
    code, newer = run("todo", "claim", "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID,
                      "--claimed-by", cli.AGENT_ID)
    assert code == 0 and newer["execution_managed"], newer
    code, inspected = run("task-lease", "inspect", "--todo-id", cli.TODO_ID)
    assert code == 0 and inspected["active"], inspected
    newer_epoch = inspected["lease"]["lease_epoch"]
    assert newer_epoch > acquired["lease"]["lease_epoch"]
    code, qualified = _guard(project, runtime, registry, turn_id="turn-after-policy-migration")
    assert code == 0 and qualified["normal_delivery_allowed"], qualified
    assert qualified["execution_preparation"]["lease_epoch"] == newer_epoch
    assert qualified["heartbeat_receipt"]["settlement_identity"] == next_wake["heartbeat_receipt"]["settlement_identity"]
    assert cli._spend_run_count(runtime) == 1


@pytest.fixture
def hard_lease_todo_cli(tmp_path, provider):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID}",
    )
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID)

    def run(*args):
        return cli._run_cli(registry, runtime, *args, *scope, cwd=project)

    return project, runtime, registry, run


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_heartbeat_leaves_lease_writer_free_until_rollout_commit(hard_lease_todo_cli, monkeypatch):
    from contextlib import contextmanager

    from loopx import rollout_event_log
    from loopx.control_plane.coordination.shadow_management import shadow_maintenance_lock_target
    from loopx.file_lock import LockAcquireTimeoutError, exclusive_mutation_file_lock

    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["execution_managed"], claim
    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    writer = shadow_maintenance_lock_target(runtime, cli.GOAL_ID)
    original_lock = rollout_event_log.exclusive_cross_runtime_file_lock
    original_append = rollout_event_log._append_rollout_event_line
    observed = []

    def writer_available():
        try:
            with exclusive_mutation_file_lock(writer, timeout_seconds=0):
                return True
        except LockAcquireTimeoutError:
            return False

    @contextmanager
    def contend(path, **kwargs):
        if path == journal and kwargs.get("operation") == "append_rollout_event_once":
            # A steward holding the journal needs the canonical writer to transfer its claim.
            with original_lock(path, operation="steward_adopt_claim_lease"):
                observed.append(("adoption", writer_available()))
        with original_lock(path, **kwargs) as acquired:
            yield acquired

    def append(path, payload):
        if path == journal and payload["event_kind"] == "quota_should_run":
            observed.append(("commit", writer_available()))
        original_append(path, payload)

    monkeypatch.setattr(rollout_event_log, "exclusive_cross_runtime_file_lock", contend)
    monkeypatch.setattr(rollout_event_log, "_append_rollout_event_line", append)
    code, ready = _guard(project, runtime, registry)
    assert code == 0 and ready["normal_delivery_allowed"], ready
    assert observed == [("adoption", True), ("commit", False)]
    assert writer_available()
    code, replay = _guard(project, runtime, registry)
    assert code == 0 and replay["heartbeat_receipt"]["status"] == "replayed", replay
    assert [row["run_id"] for row in iter_rollout_events(journal)
            if row["event_kind"] == "quota_should_run"] == [cli.TURN_ID]
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
# A competing guard with no lease requires a claim before append. Only
# a pre-existing claim allows the transfer race at the append boundary.
@pytest.mark.parametrize(("preclaim", "during_append", "retry"), [
    (False, False, False), (False, False, True), (True, False, False), (True, True, False),
])
def test_explicit_todo_cannot_borrow_native_turn_before_admission(hard_lease_todo_cli, monkeypatch, during_append, preclaim, retry):
    from contextlib import ExitStack
    from types import SimpleNamespace

    from loopx.cli_commands import quota_should_run
    from loopx.managed_runtime.task_lease import task_execution_lease

    project, runtime, registry, run = hard_lease_todo_cli
    if preclaim:
        code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
        assert code == 0 and claim["execution_managed"], claim
    controller = SimpleNamespace(registry_path=registry, coordination_runtime_root=runtime)
    request = {"actor": {"goal_id": cli.GOAL_ID, "agent_id": cli.AGENT_ID},
               "todo_id": cli.TODO_ID, "turn_instance_id": cli.TURN_ID}
    append = quota_should_run._append_quota_heartbeat_receipt
    with ExitStack() as stack:
        def adopt():
            return stack.enter_context(task_execution_lease(controller, request, "native-host", admission_retry=retry))

        lease = None if during_append else adopt()

        def before_append(payload, args, **kwargs):
            nonlocal lease
            if lease is None and payload.get("normal_delivery_allowed"):
                lease = adopt()
            return append(payload, args, **kwargs)

        monkeypatch.setattr(quota_should_run, "_append_quota_heartbeat_receipt", before_append)
        code, refused = _guard(project, runtime, registry, turn_id="competing-turn")
        assert lease is not None and lease["lease_epoch"] == (2 if preclaim else 1)
        assert lease["bound_turn_instance_id"] == cli.TURN_ID
        assert code != 0 and refused["should_run"] is False, refused
        assert refused["heartbeat_receipt"]["status"] == "not_committed"
        assert "lease_proof" not in json.dumps(refused)
        assert cli._spend_run_count(runtime) == 0

        code, ready = _guard(project, runtime, registry)
        assert code == 0 and ready["normal_delivery_allowed"], ready
        proof = ready["execution_preparation"]["lease_proof"]
        key = cli.TURN_ID + (".admission-retry.native-host" if retry else "")
        assert proof == {"idempotency_key": key, "expected_version": lease["version"]}
        code, result = _refresh(project, runtime, registry, "--task-lease-idempotency-key", key,
                                "--task-lease-expected-version", str(lease["version"]))
        assert code == 0 and result["appended"], result
        code, spent = _execute(result["settlement_owed"]["command"], project, runtime, registry)
        assert code == 0 and spent["settlement_progress"]["state"] == "settled", spent
    code, inspected = run("task-lease", "inspect")
    assert code == 0 and not inspected["active"], inspected
    assert cli._spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_busy_lease_writer_refuses_heartbeat_then_allows_same_turn(hard_lease_todo_cli, monkeypatch):
    from contextlib import contextmanager

    from loopx import rollout_event_log
    from loopx.control_plane.coordination.shadow_management import shadow_maintenance_lock_target
    from loopx.file_lock import exclusive_mutation_file_lock

    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["execution_managed"], claim
    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    original_lock = rollout_event_log.exclusive_cross_runtime_file_lock

    @contextmanager
    def hold_writer(path, **kwargs):
        with original_lock(path, **kwargs) as acquired:
            if path == journal and kwargs.get("operation") == "append_rollout_event_once":
                with exclusive_mutation_file_lock(shadow_maintenance_lock_target(runtime, cli.GOAL_ID), timeout_seconds=0):
                    yield acquired
            else:
                yield acquired

    with monkeypatch.context() as patch:
        patch.setattr(rollout_event_log, "exclusive_cross_runtime_file_lock", hold_writer)
        code, failed = _guard(project, runtime, registry)
    assert code != 0 and failed["should_run"] is False, failed
    assert failed["heartbeat_receipt"]["status"] == "write_failed"
    assert failed["lock_timeout"]["waiter"]["operation"] == "heartbeat-prepared-lease-commit"
    assert not any(row["event_kind"] == "quota_should_run" for row in iter_rollout_events(journal))
    code, ready = _guard(project, runtime, registry)
    assert code == 0 and ready["heartbeat_receipt"]["status"] == "committed", ready
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_heartbeat_rechecks_lease_retired_before_receipt_append(hard_lease_todo_cli, monkeypatch):
    from contextlib import redirect_stderr, redirect_stdout
    from io import StringIO
    from loopx.cli_commands import quota_should_run

    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["execution_managed"], claim
    code, inspected = run("task-lease", "inspect")
    assert code == 0 and inspected["active"], inspected
    lease = inspected["lease"]
    original_append = quota_should_run._append_quota_heartbeat_receipt
    retired = False

    def delivery_admissions():
        return [
            row["details"] for row in iter_rollout_events(rollout_event_log_path(runtime, cli.GOAL_ID))
            if row["event_kind"] == "quota_should_run" and row["run_id"] == cli.TURN_ID
            and row["details"].get("closeout_required") is True
        ]

    def retire_before_append(payload, args, **kwargs):
        nonlocal retired
        if not retired and payload.get("normal_delivery_allowed") is True:
            assert payload["execution_preparation"]["state"] == "ready"
            retired = True
            release = subprocess.run([
                sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
                "--runtime-root", str(runtime), "--format", "json", "task-lease", "release",
                "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--owner", cli.AGENT_ID,
                "--idempotency-key", lease["idempotency_key"], "--expected-version", str(lease["version"]),
            ], cwd=project, capture_output=True, text=True, check=True, timeout=30)
            assert json.loads(release.stdout)["released"]
        return original_append(payload, args, **kwargs)

    monkeypatch.setattr(quota_should_run, "_append_quota_heartbeat_receipt", retire_before_append)
    monkeypatch.chdir(project)
    stdout = StringIO()
    with redirect_stdout(stdout), redirect_stderr(StringIO()):
        code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "quota",
            "should-run", "--codex-app", "--context-delivery", "off", "--goal-id", cli.GOAL_ID,
            "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID, "--turn-instance-id", cli.TURN_ID,
        ])
    decision = json.loads(stdout.getvalue())
    assert retired and code == 0, decision
    assert decision["normal_delivery_allowed"] is False
    assert decision["execution_preparation"]["state"] == "claim_required"
    assert not delivery_admissions()
    assert cli._spend_run_count(runtime) == 0

    code, replacement = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and replacement["execution_managed"], replacement
    code, ready = _guard(project, runtime, registry)
    assert code == 0 and ready["normal_delivery_allowed"], ready
    assert ready["execution_preparation"]["lease_epoch"] > lease["lease_epoch"]
    assert [row["prepared_lease_epoch"] for row in delivery_admissions()] == [
        ready["execution_preparation"]["lease_epoch"],
    ]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_heartbeat_rechecks_lease_expired_while_waiting_for_rollout_lock(hard_lease_todo_cli, monkeypatch):
    from contextlib import contextmanager, redirect_stderr, redirect_stdout
    from datetime import datetime, timedelta, timezone
    from io import StringIO
    import time
    from loopx import rollout_event_log

    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["execution_managed"], claim
    code, inspected = run("task-lease", "inspect")
    assert code == 0 and inspected["active"], inspected
    lease = inspected["lease"]
    code, renewed = run(
        "task-lease", "renew", "--owner", cli.AGENT_ID,
        "--idempotency-key", lease["idempotency_key"],
        "--expected-version", str(lease["version"]),
        "--ttl-seconds", "2",
    )
    assert code == 0 and renewed["renewed"], renewed
    short_lease = renewed["lease"]
    expires_at = datetime.fromisoformat(short_lease["expires_at"].replace("Z", "+00:00"))
    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    original_lock = rollout_event_log.exclusive_cross_runtime_file_lock
    waited = False

    def delivery_admissions():
        return [
            row["details"] for row in iter_rollout_events(journal)
            if row["event_kind"] == "quota_should_run" and row["run_id"] == cli.TURN_ID
            and row["details"].get("closeout_required") is True
        ]

    @contextmanager
    def contend_until_expiry(lock_target, *args, **kwargs):
        nonlocal waited
        if not waited and Path(lock_target) == journal:
            waited = True
            deadline = expires_at + timedelta(milliseconds=150)
            while datetime.now(timezone.utc) < deadline:
                time.sleep(0.05)
        with original_lock(lock_target, *args, **kwargs):
            yield

    monkeypatch.setattr(rollout_event_log, "exclusive_cross_runtime_file_lock", contend_until_expiry)
    monkeypatch.chdir(project)
    stdout = StringIO()
    with redirect_stdout(stdout), redirect_stderr(StringIO()):
        code = cli_main([
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "quota",
            "should-run", "--codex-app", "--context-delivery", "off", "--goal-id", cli.GOAL_ID,
            "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID, "--turn-instance-id", cli.TURN_ID,
        ])
    decision = json.loads(stdout.getvalue())
    assert waited and code == 0, decision
    assert decision["normal_delivery_allowed"] is False
    assert decision["execution_preparation"]["state"] == "claim_required"
    assert not delivery_admissions()
    assert cli._spend_run_count(runtime) == 0
    code, after_expiry = run("task-lease", "inspect")
    assert code == 0 and not after_expiry["active"], after_expiry

    code, replacement = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and replacement["execution_managed"], replacement
    code, ready = _guard(project, runtime, registry)
    assert code == 0 and ready["normal_delivery_allowed"], ready
    assert ready["execution_preparation"]["lease_epoch"] > short_lease["lease_epoch"]
    assert [row["prepared_lease_epoch"] for row in delivery_admissions()] == [
        ready["execution_preparation"]["lease_epoch"],
    ]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("case", ["completion", "monitor", "outstanding", "dependency_completed", "lease_renewed"])
def test_settled_causal_wait_retires_its_workspace_lease(hard_lease_todo_cli, tmp_path, case):
    project, runtime, registry, _ = hard_lease_todo_cli
    cli._initialize_git_checkout(project)
    subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "--allow-empty", "--quiet", "-m", "fixture"], cwd=project, check=True)
    workspace = tmp_path / "causal-wait-worktree"
    subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(workspace)], cwd=project, check=True)
    goal = ("--goal-id", cli.GOAL_ID)
    actor = ("--agent-id", cli.AGENT_ID)
    original = ("--todo-id", cli.TODO_ID)
    repository = "git:github.com/example/read-only-settlement-fixture"

    def run(*args, cwd=workspace):
        code, result = cli._run_cli(registry, runtime, *args, *goal, cwd=cwd)
        assert code == 0, result.get("error") or result.get("reason") or json.dumps(result)
        return result

    before = run("todo", "list", *original)
    run("todo", "update", *original, *actor, "--task-domain", "code", "--task-repository", repository,
        "--update-operation-id", "declare-causal-wait-code-domain",
        "--update-expected-provider-revision", before["authority_read"]["provider_revision"])
    run("todo", "claim", *original, *actor, "--claimed-by", cli.AGENT_ID, "--claim-operation-id", "causal-wait-claim")
    lease = run("task-lease", "inspect", *original)["lease"]
    assert lease["write_workspace"]
    successor = run("todo", "add", "--role", "agent", "--claimed-by", cli.AGENT_ID, "--priority", "P0",
        "--task-class", "advancement_task", "--action-kind", "implement", "--task-domain", "code",
        "--task-repository", repository, "--text", "Deliver the independent fixture change.")["todo_id"]
    monitor = None
    capabilities = ("--available-capability", "network", "--available-capability", "external_evidence_poll")
    if case in {"monitor", "lease_renewed"}:
        monitor = cli._add_newly_due_monitor(registry, runtime)
        run("todo", "claim", "--todo-id", monitor, *actor, "--claimed-by", cli.AGENT_ID)
    guard = run("quota", "should-run", "--codex-app", *actor, *original, "--turn-instance-id", cli.TURN_ID,
                *(capabilities if monitor else ()))
    assert guard["normal_delivery_allowed"], guard
    proof = guard["execution_preparation"]["lease_proof"]
    if monitor:
        run("quota", "monitor-poll", "--codex-app", *actor, "--turn-instance-id", cli.TURN_ID,
            "--todo-id", monitor, "--target-key", "due-monitor-fixture", "--result-hash", "causal-wait-initial",
            *capabilities, "--use-current-task-lease", "--execute")
    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    if case == "outstanding":
        # Retained history can contain overlapping business admissions from
        # a Host that raced before the current admission fence was installed.
        event = next(row for row in iter_rollout_events(journal)
                     if row["event_kind"] == "quota_should_run" and row["run_id"] == cli.TURN_ID)
        other = SettlementIdentity(goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID, todo_id=cli.TODO_ID,
                                   turn_instance_id="unsettled-causal-wait-sibling")
        details = {**event["details"], "turn_instance_id": other.turn_instance_id, "settlement_effect_id": other.effect_id}
        append_rollout_event(journal, build_rollout_event(goal_id=cli.GOAL_ID, event_kind="quota_should_run",
            agent_id=cli.AGENT_ID, todo_id=cli.TODO_ID, run_id=other.turn_instance_id,
            status=event["status"], details=details))
    blocker = monitor or successor
    wait = f"monitor_changed:{monitor}" if monitor else f"todo_done:{successor}"
    run("todo", "update", *original, *actor, "--status", "open", "--resume-when", wait,
        "--successor-todo-id", successor, "--claim-operation-id", "causal-wait-claim")
    writeback = (
        "--progress-result-class", "blocked", "--progress-blocker-id", blocker,
        "--progress-evidence-id", "evidence:fixture-causal-wait", "--task-lease-idempotency-key",
        proof["idempotency_key"], "--task-lease-expected-version", str(proof["expected_version"]),
    )
    if case in {"dependency_completed", "lease_renewed"}:
        code, before_retirement = _refresh(workspace, runtime, registry, *writeback, outcome="outcome_gap")
        assert code == 0 and before_retirement["settlement_progress"]["state"] == "settled"
        assert run("task-lease", "inspect", *original)["lease"]["status"] == "active"
        if case == "dependency_completed":
            separate = tmp_path / "dependency-worktree"
            subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(separate)], cwd=project, check=True)
            claim = run("todo", "claim", "--todo-id", successor, *actor, "--claimed-by", cli.AGENT_ID, cwd=separate)
            run("todo", "complete", "--todo-id", successor, *actor, "--claim-operation-id", claim["claim_operation_id"],
                "--evidence", "evidence:fixture-dependency-delivered", cwd=separate)
        else:
            run("task-lease", "renew", *original, "--owner", cli.AGENT_ID, "--idempotency-key",
                proof["idempotency_key"], "--expected-version", str(proof["expected_version"]), "--ttl-seconds", "600")

    writeback = (*writeback, "--settle-turn")
    code, settled = _refresh(workspace, runtime, registry, *writeback, outcome="outcome_gap")
    assert code == 0 and settled["settlement_progress"]["closeout_kind"] == "typed_blocked_writeback_no_spend", settled
    result = settled["causal_wait_lease_retirement"]
    assert cli._spend_run_count(runtime) == 0
    waiting = run("todo", "list", *original)["todo"]
    assert waiting["resume_when"] == wait and waiting["resume_ready"] is (case == "dependency_completed")
    if case == "outstanding":
        assert result == {"released": False, "reason_code": "other_turn_owes_closeout"}
        assert run("task-lease", "inspect", *original)["lease"] == lease
        return
    if case in {"dependency_completed", "lease_renewed"}:
        reason = "causal_wait_changed" if case == "dependency_completed" else "prepared_lease_changed"
        assert result == {"released": False, "reason_code": reason}
        assert run("task-lease", "inspect", *original)["lease"]["status"] == "active"
        return
    assert result["released"] is True and result["lease_epoch"] == lease["lease_epoch"]
    assert not run("task-lease", "inspect", *original)["active"]

    code, replay = _refresh(workspace, runtime, registry, *writeback, outcome="outcome_gap")
    assert code == 0 and replay["settlement_identity"] == settled["settlement_identity"], replay
    assert replay["causal_wait_lease_retirement"]["operation_id"] == result["operation_id"]
    assert replay["causal_wait_lease_retirement"]["idempotent"] is True
    assert cli._spend_run_count(runtime) == 0

    next_turn = "after-causal-wait-lease-retirement"
    candidate = run("quota", "should-run", "--codex-app", *actor, "--turn-instance-id", next_turn)
    assert candidate["selected_todo"]["todo_id"] == successor
    run("todo", "claim", "--todo-id", successor, *actor, "--claimed-by", cli.AGENT_ID)
    ready = run("quota", "should-run", "--codex-app", *actor, "--todo-id", successor, "--turn-instance-id", next_turn)
    assert ready["normal_delivery_allowed"] and ready["execution_preparation"]["state"] == "ready"
    assert run("task-lease", "inspect", "--todo-id", successor)["lease"]["write_workspace"] == lease["write_workspace"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_bound_wait_command_closes_with_original_lease(hard_lease_todo_cli):
    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["execution_managed"], claim
    code, successor = cli._run_cli(
        registry, runtime, "todo", "add", "--goal-id", cli.GOAL_ID, "--role", "agent",
        "--claimed-by", cli.AGENT_ID, "--text", "Deliver the independent fixture change.",
        "--priority", "P1", "--task-class", "advancement_task", "--action-kind", "implement",
        cwd=project,
    )
    assert code == 0 and successor["added"], successor
    successor_id = successor["todo_id"]
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    proof = guard["execution_preparation"]["lease_proof"]
    code, waiting = run(
        "todo", "update", "--agent-id", cli.AGENT_ID, "--status", "open",
        "--resume-when", f"todo_done:{successor_id}", "--successor-todo-id", successor_id,
        "--claim-operation-id", claim["claim_operation_id"],
    )
    assert code == 0 and waiting["ok"], waiting

    code, recovery = _guard(project, runtime, registry)
    assert code == 0 and not recovery["normal_delivery_allowed"], recovery
    assert recovery["unsettled_host_turn_recovery"]["repair"] == "blocked_writeback"
    assert recovery["heartbeat_receipt"]["settlement_identity"] == identity
    _, command, _ = recovery["interaction_contract"]["cli_channel"]["next_cli_actions"]
    values = {"<verified-blocker-id>": successor_id, "<verified-evidence-ref>": "evidence:pending-dependency"}
    args = [values.get(arg, arg) for arg in shlex.split(command)[1:]]
    assert args[args.index("--task-lease-idempotency-key") + 1] == proof["idempotency_key"]
    version_index = args.index("--task-lease-expected-version") + 1
    assert args[version_index] == str(proof["expected_version"])

    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    before = journal.read_bytes()
    stale_version = [*args[:version_index], str(proof["expected_version"] + 1), *args[version_index + 1:]]
    code, refused = cli._run_cli(
        registry, runtime, *stale_version[stale_version.index("refresh-state"):], cwd=project,
    )
    assert code == 1 and refused["error_code"] == "refresh_task_lease_unavailable", refused
    assert journal.read_bytes() == before

    for replay in (False, True):
        code, closed = cli._run_cli(registry, runtime, *args[args.index("refresh-state"):], cwd=project)
        assert code == 0 and closed["settlement_identity"] == identity, closed
        assert closed["settlement_progress"]["closeout_kind"] == "typed_blocked_writeback_no_spend"
        assert closed.get("idempotent_replay", False) is replay
    assert cli._classification_count(runtime, "blocked_attempt") == 1
    assert cli._spend_run_count(runtime) == 0
    code, next_turn = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app", "--goal-id", cli.GOAL_ID,
        "--agent-id", cli.AGENT_ID, "--turn-instance-id", "turn-after-verified-dependency-wait",
        cwd=project,
    )
    assert code == 0 and next_turn["selected_todo"]["todo_id"] == successor_id, next_turn


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_durable_wait_plan_uses_the_current_version_of_the_admitted_lease(hard_lease_todo_cli):
    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["execution_managed"], claim
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    identity = guard["heartbeat_receipt"]["settlement_identity"]
    proof = guard["execution_preparation"]["lease_proof"]
    code, renewed = run(
        "task-lease", "renew", "--owner", cli.AGENT_ID, "--ttl-seconds", "3600",
        "--idempotency-key", proof["idempotency_key"], "--expected-version", str(proof["expected_version"]),
    )
    assert code == 0, renewed
    lease = renewed["lease"]
    assert lease["lease_epoch"] == guard["execution_preparation"]["lease_epoch"]
    assert lease["version"] > proof["expected_version"]
    code, waiting = run(
        "todo", "update", "--agent-id", cli.AGENT_ID, "--status", "open",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z",
        "--claim-operation-id", claim["claim_operation_id"],
    )
    assert code == 0 and waiting["ok"], waiting
    code, recovery = _guard(project, runtime, registry)
    assert code == 0 and not recovery["normal_delivery_allowed"], recovery
    assert recovery["unsettled_host_turn_recovery"]["repair"] == "durable_writeback"
    code, inspected = run("task-lease", "inspect")
    assert code == 0 and inspected["lease"], json.dumps(inspected)
    current = inspected["lease"]
    assert current["lease_epoch"] == lease["lease_epoch"]
    assert current["version"] >= lease["version"]
    channel = recovery["interaction_contract"]["cli_channel"]
    assert channel["settlement_plan"]["identity"] == identity
    command, = channel["next_cli_actions"]
    key = f"--task-lease-idempotency-key={lease['idempotency_key']}"
    args = shlex.split(command)
    assert key in args
    assert args[args.index("--task-lease-expected-version") + 1] == str(current["version"])

    refresh = (
        command.replace("<validated_progress>", "validated_progress")
        .replace("<scale>", "implementation")
        .replace("<outcome>", "outcome_progress")
        + " --vision-state vision_on_track --vision-summary 'Preserve the external wait.'"
        + " --vision-acceptance 'Keep the original Todo and its registered wait.'"
        + " --no-global-sync --suppress-external-sinks"
    )
    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    before = journal.read_bytes()
    code, refused = _execute(refresh.replace(key, "--task-lease-idempotency-key=foreign-fixture-key"),
                             project, runtime, registry)
    assert code == 1 and refused["error_code"] == "refresh_task_lease_unavailable", refused
    assert journal.read_bytes() == before
    code, settled = _execute(refresh, project, runtime, registry)
    assert code == 0 and settled["settlement_progress"]["state"] == "settled", settled
    assert settled["settlement_identity"] == identity
    code, replay = _execute(refresh, project, runtime, registry)
    assert code == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert cli._spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_replacement_lease_requires_original_turn_guard_before_writeback(hard_lease_todo_cli):
    project, runtime, registry, run = hard_lease_todo_cli

    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["ok"], claim
    code, admitted = _guard(project, runtime, registry)
    assert code == 0 and admitted["normal_delivery_allowed"], admitted
    original_proof = admitted["execution_preparation"]["lease_proof"]
    journal = rollout_event_log_path(runtime, cli.GOAL_ID)
    code, released = run("task-lease", "release", "--owner", cli.AGENT_ID,
                         "--idempotency-key", original_proof["idempotency_key"],
                         "--expected-version", str(original_proof["expected_version"]))
    assert code == 0 and released["released"], released
    code, replacement = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and replacement["ok"], replacement
    assert replacement["claim_operation_id"] != claim["claim_operation_id"]
    code, inspection = run("task-lease", "inspect")
    assert code == 0 and inspection["active"], inspection
    replacement_lease = inspection["lease"]
    assert replacement_lease["lease_epoch"] > admitted["execution_preparation"]["lease_epoch"]
    before_retry = journal.read_bytes()

    replacement_proof = (
        "--task-lease-idempotency-key", replacement_lease["idempotency_key"],
        "--task-lease-expected-version", str(replacement_lease["version"]),
    )
    code, refused = _refresh(project, runtime, registry, *replacement_proof)
    assert code == 1 and refused["error_code"] == "refresh_task_lease_unavailable", refused
    assert not refused["appended"]
    assert journal.read_bytes() == before_retry
    readback = read_heartbeat_settlement(
        runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID, todo_id=cli.TODO_ID,
        turn_instance_id=cli.TURN_ID, registry_path=registry,
    )
    assert readback is not None and readback.heartbeat_receipt["event_id"] == admitted["heartbeat_receipt"]["event_id"]
    assert not readback.writeback.receipts and not readback.spend.receipts
    assert cli._spend_run_count(runtime) == 0

    assert readback.prepared_lease["prepared_lease_epoch"] == admitted["execution_preparation"]["lease_epoch"]
    assert readback.prepared_lease["prepared_lease_version"] == original_proof["expected_version"]

    code, recovery = _guard(project, runtime, registry)
    assert code == 0 and recovery["normal_delivery_allowed"] is True, recovery
    assert recovery["interaction_contract"]["cli_channel"]["spend_allowed_now"] is False
    assert "settlement_owed" not in recovery
    receipt = recovery["heartbeat_receipt"]
    original_receipt = admitted["heartbeat_receipt"]
    assert receipt["status"] == "upgraded"
    identity = original_receipt["settlement_identity"]
    assert receipt["settlement_identity"] == identity
    assert receipt["lease_takeover"]["original_receipt_event_id"] == original_receipt["event_id"]
    assert receipt["lease_takeover"]["original_lease_epoch"] == admitted["execution_preparation"]["lease_epoch"]
    assert receipt["lease_takeover"]["current_lease_epoch"] == replacement_lease["lease_epoch"]

    after_retry = journal.read_bytes()
    assert after_retry.startswith(before_retry)
    assert len(after_retry[len(before_retry):].splitlines()) == 1
    prepared = read_heartbeat_settlement(
        runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID, todo_id=cli.TODO_ID,
        turn_instance_id=cli.TURN_ID, registry_path=registry,
    )
    assert prepared is not None and prepared.heartbeat_receipt["event_id"] == receipt["event_id"]
    assert prepared.prepared_lease["prepared_lease_epoch"] == replacement_lease["lease_epoch"]
    assert prepared.prepared_lease["prepared_lease_version"] == replacement_lease["version"]
    assert not prepared.writeback.receipts and not prepared.spend.receipts
    assert cli._spend_run_count(runtime) == 0

    code, stale = _refresh(
        project, runtime, registry,
        "--task-lease-idempotency-key", original_proof["idempotency_key"],
        "--task-lease-expected-version", str(original_proof["expected_version"]),
    )
    assert code == 1 and stale["error_code"] == "refresh_task_lease_unavailable", stale
    assert not stale["appended"]
    code, repeated_guard = _guard(project, runtime, registry)
    assert code == 0 and repeated_guard["heartbeat_receipt"]["event_id"] == receipt["event_id"]
    assert journal.read_bytes() == after_retry

    closeout = (*replacement_proof, "--settle-turn", "--settlement-receipt")
    code, settled = _refresh(project, runtime, registry, *closeout)
    assert code == 0 and settled["settlement_result"]["ok"], settled
    assert settled["settlement_identity"] == identity
    assert settled["settlement_progress"]["state"] == "settled"
    code, replay = _refresh(project, runtime, registry, *closeout)
    assert code == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert replay["settlement_result"] == settled["settlement_result"]
    assert cli._classification_count(runtime, "validated_progress") == 1
    assert cli._spend_run_count(runtime) == 1


def _prepared_turn(hard_lease_todo_cli):
    """Claim the fixture Todo and admit the fixture Turn with that prepared lease."""
    project, runtime, registry, run = hard_lease_todo_cli
    code, claim = run("todo", "claim", "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["ok"], claim
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    complete = ("todo", "complete", "--agent-id", cli.AGENT_ID,
                "--claim-operation-id", claim["claim_operation_id"],
                "--evidence", "evidence:fixture-complete")
    return guard, complete


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_cannot_strand_the_turn_that_prepared_its_lease(hard_lease_todo_cli):
    project, runtime, registry, run = hard_lease_todo_cli
    _, complete = _prepared_turn(hard_lease_todo_cli)

    # Without --turn-instance-id the completion would release the Turn's
    # prepared lease without its completion receipt; refuse and name the Turn.
    code, refused = run(*complete)
    assert code == 1 and not refused.get("ok"), refused
    assert f"held by the prepared lease of Turn {cli.TURN_ID}" in refused["error"], refused
    assert f"--turn-instance-id {cli.TURN_ID}" in refused["error"], refused
    todo = list_goal_todos(registry_path=registry, goal_id=cli.GOAL_ID,
                           runtime_root_arg=str(runtime), todo_id=cli.TODO_ID)["todo"]
    assert todo["status"] == "open", todo

    # The completion the refusal names succeeds, and the Turn settles.
    code, completed = run(*complete, "--turn-instance-id", cli.TURN_ID)
    assert code == 0 and completed["completion_identity_source"] == "turn_settlement", completed
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0 and refreshed["appended"], refreshed
    code, spent = _execute(refreshed["settlement_owed"]["command"], project, runtime, registry)
    assert code == 0 and spent["settlement_progress"]["state"] == "settled", spent
    assert cli._spend_run_count(runtime) == 1


def _strand_with_unscoped_completion(hard_lease_todo_cli):
    """Strand the fixture Turn the way a pre-guard CLI or a non-CLI caller can."""
    project, runtime, registry, _ = hard_lease_todo_cli
    guard, _ = _prepared_turn(hard_lease_todo_cli)
    proof = guard["execution_preparation"]["lease_proof"]
    completed = complete_goal_todo(
        registry_path=registry, runtime_root_arg=str(runtime), goal_id=cli.GOAL_ID,
        todo_id=cli.TODO_ID, agent_id=cli.AGENT_ID, evidence="evidence:fixture-complete",
        task_lease_idempotency_key=proof["idempotency_key"],
        task_lease_expected_version=proof["expected_version"],
        completion_validation_workspace_path=project,
    )
    assert completed["completion_identity_source"] == "unscoped_completion", completed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_done_todo_is_not_held_by_its_released_lease(hard_lease_todo_cli):
    _, _, _, run = hard_lease_todo_cli
    _strand_with_unscoped_completion(hard_lease_todo_cli)

    # The Turn's lease is already released, so the guard has nothing to protect;
    # whatever the completion owner answers, it is not this guard's refusal.
    code, answered = run("todo", "complete", "--agent-id", cli.AGENT_ID, "--evidence", "evidence:fixture-complete")
    assert "held by the prepared lease" not in str(answered.get("error") or ""), answered


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("relative", ["registry", "argument"])
def test_unscoped_completion_under_a_relative_runtime_root_is_not_refused(hard_lease_todo_cli, relative):
    project, runtime, registry, _ = hard_lease_todo_cli
    _, complete = _prepared_turn(hard_lease_todo_cli)
    root = os.path.relpath(runtime, project)
    if relative == "registry":
        config = json.loads(registry.read_text())
        config["common_runtime_root"] = root
        registry.write_text(json.dumps(config))

    # The `--turn-instance-id` retry cannot resolve a relative root on main, so
    # refusing would leave no way to complete; the check stays out.
    argv = ["--registry", str(registry), *(["--runtime-root", root] if relative == "argument" else []),
            "--format", "json", *complete, "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID]
    code, stdout = cli._invoke_loopx_cli(argv, cwd=project)
    completed = json.loads(stdout)
    assert code == 0 and completed["completion_identity_source"] == "unscoped_completion", completed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("corrupt", ["rollout_log", "run_index"])
def test_unscoped_completion_is_not_blocked_by_unreadable_history(hard_lease_todo_cli, corrupt):
    _, runtime, _, run = hard_lease_todo_cli
    _, complete = _prepared_turn(hard_lease_todo_cli)
    path = (rollout_event_log_path(runtime, cli.GOAL_ID) if corrupt == "rollout_log"
            else runtime / "goals" / cli.GOAL_ID / "runs" / "index.jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("{malformed json line\n")

    # The check is best effort; history it cannot read never fails a
    # completion that would otherwise proceed.
    code, completed = run(*complete)
    assert code == 0 and completed["completion_identity_source"] == "unscoped_completion", completed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_stopped_goal_is_not_refused(hard_lease_todo_cli):
    project, runtime, registry, run = hard_lease_todo_cli
    _, complete = _prepared_turn(hard_lease_todo_cli)
    code, stopped = cli._run_cli(registry, runtime, "goal-lifecycle", "--goal-id", cli.GOAL_ID,
                                 "--operation", "stop", "--actor-kind", "owner",
                                 "--reason", "Owner stopped the fixture goal.", "--execute", cwd=project)
    assert code == 0, stopped

    # A stopped Goal owes no prior-Turn closeout; complete as before.
    code, completed = run(*complete, "--no-follow-up")
    assert code == 0 and completed["completion_identity_source"] == "unscoped_completion", completed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_with_a_mismatched_role_keeps_its_own_error(hard_lease_todo_cli):
    _, _, _, run = hard_lease_todo_cli
    _, complete = _prepared_turn(hard_lease_todo_cli)

    code, rejected = run(*complete, "--role", "user")
    assert code == 1 and rejected.get("error_code") == "todo_role_mismatch", rejected


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_monitor_cycle_is_not_refused(tmp_path, provider):
    now = datetime.now(timezone.utc)
    due = (now - timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
    expires = (now + timedelta(hours=5)).isoformat().replace("+00:00", "Z")
    project, runtime, registry = cli._write_fixture(tmp_path)
    goal = json.loads(registry.read_text())["goals"][0]
    path = project / goal["state_file"]
    prefix = path.read_text().split("## Agent Todo")[0] + "## Agent Todo\n\n"
    path.write_text(prefix + (
        f"- [ ] [P1] Poll {cli.TODO_ID}.\n"
        f"  <!-- loopx:todo todo_id={cli.TODO_ID} status=open task_class=continuous_monitor "
        f"action_kind=monitor target_key=ci-run cadence=5m next_due_at={due} expires_at={expires} "
        f"claimed_by={cli.AGENT_ID} -->\n"
    ))
    fields = parse_active_state_todos(path.read_text(), goal=goal, item_limit=None)
    initialize_canonical_authority(
        runtime, cli.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=cli.GOAL_ID, todos=fields["agent_todos"]["items"], handoff_mode="hard_lease",
        ),
        state_path=path, provider=provider,
    )
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID)
    code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope, "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    code, guard = _guard(project, runtime, registry)
    assert code == 0 and guard["execution_preparation"]["state"] == "ready", guard

    # A monitor cycle closes by its lifecycle, not by a durable writeback, so
    # completing it outside the Turn does not strand the Turn.
    code, completed = cli._run_cli(registry, runtime, "todo", "complete", *scope,
                                   "--claim-operation-id", claim["claim_operation_id"],
                                   "--evidence", "evidence:monitor-cycle", cwd=project)
    assert code == 0 and completed["completion_identity_source"] == "unscoped_completion", completed


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_due_wait_without_successor_is_refused_and_the_turn_settles(tmp_path, provider):
    due = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID} resume_when=resume_at:{due}",
    )

    def run(*args):
        return cli._run_cli(registry, runtime, *args, "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, cwd=project)

    # A due wait with no successor is still open advancement work for the Turn.
    _, complete = _prepared_turn((project, runtime, registry, run))
    code, refused = run(*complete)
    assert code == 1 and f"--turn-instance-id {cli.TURN_ID}" in refused["error"], refused
    code, completed = run(*complete, "--turn-instance-id", cli.TURN_ID)
    assert code == 0 and completed["completion_identity_source"] == "turn_settlement", completed
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0 and refreshed["appended"], refreshed
    code, spent = _execute(refreshed["settlement_owed"]["command"], project, runtime, registry)
    assert code == 0 and spent["settlement_progress"]["state"] == "settled", spent
    assert cli._spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file"])
@pytest.mark.parametrize("failing", ["recovery", "readback"])
def test_unscoped_completion_guard_fails_open_when_a_read_times_out(hard_lease_todo_cli, monkeypatch, failing):
    from argparse import Namespace

    from loopx.cli_commands import todo_settlement
    from loopx.control_plane.quota import unsettled_host_turn
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous

    _, runtime, registry, _ = hard_lease_todo_cli
    _prepared_turn(hard_lease_todo_cli)
    args = Namespace(goal_id=cli.GOAL_ID, todo_id=cli.TODO_ID, agent_id=cli.AGENT_ID)
    assert todo_settlement._unsettled_turn_holding_todo(
        args, registry_path=registry, runtime_root=runtime,
    ) is not None

    # A timed-out read-only query happens before any write: complete as before.
    def timed_out(*_args, **_kwargs):
        raise EffectRuntimeResponseAmbiguous("quota.fixture", timeout=5.0)

    if failing == "recovery":
        monkeypatch.setattr(unsettled_host_turn, "owed_host_turn_recovery", timed_out)
    else:
        monkeypatch.setattr(todo_settlement, "read_heartbeat_settlement", timed_out)
    assert todo_settlement._unsettled_turn_holding_todo(
        args, registry_path=registry, runtime_root=runtime,
    ) is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_guard_normalizes_the_agent_id(hard_lease_todo_cli):
    project, runtime, registry, run = hard_lease_todo_cli
    _, complete = _prepared_turn(hard_lease_todo_cli)

    # The completion owner lowercases the actor, so the guard must too.
    shouted = tuple(cli.AGENT_ID.upper() if part == cli.AGENT_ID else part for part in complete)
    code, refused = run(*shouted)
    # The retry it names uses the normalized actor that the Turn's receipts use.
    assert code == 1, refused
    assert f"--agent-id {cli.AGENT_ID} --turn-instance-id {cli.TURN_ID}" in refused["error"], refused
    code, completed = run("todo", "complete", "--agent-id", cli.AGENT_ID, "--turn-instance-id", cli.TURN_ID,
                          *complete[complete.index("--claim-operation-id"):])
    assert code == 0 and completed["completion_identity_source"] == "turn_settlement", completed
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0 and refreshed["appended"], refreshed


def _repository_turn(tmp_path, monkeypatch, provider):
    """Admit the fixture Turn for a validated repository Todo from its independent worktree."""
    project, workspace, runtime, registry, run, lease, marker, _, todo = _repository_worktree_fixture(
        tmp_path, monkeypatch, provider,
    )
    code, guard = run("quota", "should-run", "--codex-app", "--goal-id", cli.GOAL_ID,
                      "--agent-id", cli.AGENT_ID, "--todo-id", cli.TODO_ID, "--turn-instance-id", cli.TURN_ID,
                      "--available-capability", "shell", "--available-capability", "filesystem_write")
    assert code == 0 and guard["normal_delivery_allowed"], guard
    complete = ("todo", "complete", "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID,
                "--agent-id", cli.AGENT_ID, *lease, "--evidence", "evidence:fixture-complete")
    return project, workspace, runtime, registry, marker, todo["task_repository"], complete


def _complete_in_turn_and_settle(workspace, runtime, registry, complete, marker=None):
    """Run the retry a refusal names from `workspace`, then close the Turn out with one spend."""
    code, completed = cli._run_cli(registry, runtime, *complete, "--turn-instance-id", cli.TURN_ID, cwd=workspace)
    assert code == 0 and completed["completion_identity_source"] == "turn_settlement", completed
    if marker is not None:  # the Todo's own declared check ran exactly once
        assert completed["validation_receipt"]["passed"] is True and marker.read_text() == "run\n", completed
    code, refreshed = _refresh(workspace, runtime, registry)
    assert code == 0 and refreshed["appended"], refreshed
    code, spent = _execute(refreshed["settlement_owed"]["command"], workspace, runtime, registry)
    assert code == 0 and spent["settlement_progress"]["state"] == "settled", spent
    assert cli._spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_repository_todo_in_its_worktree_is_refused_and_the_turn_settles(
    tmp_path, monkeypatch, provider,
):
    _, workspace, runtime, registry, marker, _, complete = _repository_turn(tmp_path, monkeypatch, provider)

    # The Turn-scoped retry validates from this worktree, so name it as usual.
    code, refused = cli._run_cli(registry, runtime, *complete, cwd=workspace)
    assert code == 1 and not refused.get("ok"), refused
    assert ("Complete it inside that Turn: rerun with "
            f"--agent-id {cli.AGENT_ID} --turn-instance-id {cli.TURN_ID}") in refused["error"], refused
    assert not marker.exists()
    _complete_in_turn_and_settle(workspace, runtime, registry, complete, marker)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("blocked", ["canonical_checkout", "dirty_worktree"])
def test_unscoped_completion_of_a_repository_todo_names_the_worktree_its_retry_needs(
    tmp_path, monkeypatch, provider, blocked,
):
    project, workspace, runtime, registry, marker, repository, complete = _repository_turn(
        tmp_path, monkeypatch, provider,
    )
    cwd, status = (project, "workspace_receipt_mismatch") if blocked == "canonical_checkout" else (
        workspace, "workspace_dirty")
    untracked = workspace / "untracked.txt"
    if blocked == "dirty_worktree":
        untracked.write_text("pending\n")

    # Completing here would strand the Turn from any directory, and its retry
    # cannot validate here: refuse, and name the worktree before the retry.
    code, refused = cli._run_cli(registry, runtime, *complete, cwd=cwd)
    assert code == 1 and not refused.get("ok"), refused
    assert f"cannot run from the current directory ({status})" in refused["error"], refused
    assert (f"clean independent git worktree of {repository}. From such a worktree, rerun with "
            f"--agent-id {cli.AGENT_ID} --turn-instance-id {cli.TURN_ID}") in refused["error"], refused
    assert "Complete it inside that Turn" not in refused["error"], refused
    # The validation owner the refusal asked rejects that retry from here too.
    code, rejected = cli._run_cli(registry, runtime, *complete, "--turn-instance-id", cli.TURN_ID, cwd=cwd)
    assert code == 1, rejected
    assert rejected["validation_failure"]["validation_receipt"]["status"] == status, rejected
    assert not marker.exists()

    untracked.unlink(missing_ok=True)
    _complete_in_turn_and_settle(workspace, runtime, registry, complete, marker)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_repository_todo_without_validation_is_refused_as_usual(tmp_path, provider):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID} task_repository=git:github.com/example/read-only-settlement-fixture",
    )
    cli._initialize_git_checkout(project)

    def run(*args):
        return cli._run_cli(registry, runtime, *args, "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, cwd=project)

    _, complete = _prepared_turn((project, runtime, registry, run))

    # No declared validation, so the retry needs no particular worktree.
    code, refused = run(*complete)
    assert code == 1 and "Complete it inside that Turn: rerun with " in refused["error"], refused
    _complete_in_turn_and_settle(
        project, runtime, registry, (*complete, "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID),
    )


def _goal_acceptance_repository_turn(tmp_path, provider):
    """Admit the fixture Turn, from an independent worktree, for a repository Todo bound to an owner criterion."""
    repository = "git:github.com/example/read-only-settlement-fixture"
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID} task_repository={repository}",
    )
    cli._initialize_git_checkout(project)
    subprocess.run(["git", "add", ".codex"], cwd=project, check=True, capture_output=True)
    subprocess.run(["git", "-c", "user.name=LoopX Test", "-c", "user.email=loopx-test@example.invalid",
                    "commit", "--quiet", "-m", "settlement fixture"], cwd=project, check=True, capture_output=True)
    workspace = tmp_path / "independent-worktree"
    subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(workspace)],
                   cwd=project, check=True, capture_output=True)

    def run(*args, cwd=workspace):
        return cli._run_cli(registry, runtime, *args, "--goal-id", cli.GOAL_ID, cwd=cwd)

    # The Todo declares no check of its own; an owner criterion bound to it validates its completion.
    document = tmp_path / "acceptance.json"
    document.write_text(json.dumps({
        "scope": {"kind": "selected_work", "todo_ids": [cli.TODO_ID]}, "objective": "Deliver the fixture",
        "non_goals": [], "criteria": [{"id": "fixture", "description": "The fixture is verified",
                                        "validation_argv": [sys.executable, "-c", "pass"]}],
        "bindings": [{"todo_id": cli.TODO_ID, "criterion_ids": ["fixture"]}],
    }))
    code, inspected = run("goal-acceptance", "inspect")
    assert code == 0, inspected
    code, configured = run("goal-acceptance", "configure", "--document", str(document),
                           "--expected-provider-revision", inspected["provider_revision"],
                           "--operation-id", "confirm-owner", "--execute")
    assert code == 0, configured
    code, claim = run("todo", "claim", "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID)
    assert code == 0 and claim["ok"], claim
    code, guard = _guard(workspace, runtime, registry)
    assert code == 0 and guard["normal_delivery_allowed"], guard
    complete = ("todo", "complete", "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID,
                "--claim-operation-id", claim["claim_operation_id"], "--evidence", "evidence:fixture-complete")
    return project, workspace, runtime, registry, run, repository, complete


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_of_a_goal_acceptance_repository_todo_names_the_worktree(tmp_path, provider):
    project, workspace, runtime, registry, run, repository, complete = _goal_acceptance_repository_turn(
        tmp_path, provider,
    )

    code, refused = run(*complete, cwd=project)
    assert code == 1 and not refused.get("ok"), refused
    assert "cannot run from the current directory (workspace_receipt_mismatch)" in refused["error"], refused
    assert f"clean independent git worktree of {repository}" in refused["error"], refused
    # The acceptance check rejects the retry from the canonical checkout too.
    code, rejected = run(*complete, "--turn-instance-id", cli.TURN_ID, cwd=project)
    assert code == 1 and "workspace_receipt_mismatch" in json.dumps(rejected), rejected

    _complete_in_turn_and_settle(workspace, runtime, registry, (*complete, "--goal-id", cli.GOAL_ID))


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unscoped_completion_blocked_by_goal_acceptance_keeps_its_own_error(tmp_path, provider):
    project, _, _, _, run, _, complete = _goal_acceptance_repository_turn(tmp_path, provider)
    # Changing the work after owner confirmation makes its acceptance association stale.
    code, updated = run("todo", "update", "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID,
                        complete[complete.index("--claim-operation-id")], complete[complete.index("--claim-operation-id") + 1],
                        "--text", "Deliver the clarified fixture.")
    assert code == 0, updated

    # Acceptance rejects the completion before any write, with or without the Turn.
    for scope in ((), ("--turn-instance-id", cli.TURN_ID)):
        code, rejected = run(*complete, *scope, cwd=project)
        assert code == 1 and rejected.get("error_code") == "goal_acceptance_stale", rejected
        assert "held by the prepared lease" not in rejected["error"], rejected


@pytest.mark.parametrize("provider", ["file"])
def test_unscoped_completion_guard_reads_the_retry_workspace_and_fails_open(tmp_path, monkeypatch, provider):
    from argparse import Namespace

    from loopx.cli_commands import todo_settlement
    from loopx.control_plane.todos import completion_validation

    project, workspace, runtime, registry, _, repository, _ = _repository_turn(tmp_path, monkeypatch, provider)
    args = Namespace(goal_id=cli.GOAL_ID, todo_id=cli.TODO_ID, agent_id=cli.AGENT_ID)

    def holding():
        return todo_settlement._unsettled_turn_holding_todo(args, registry_path=registry, runtime_root=runtime)

    monkeypatch.chdir(workspace)
    assert holding()[3] is None
    monkeypatch.chdir(project)
    assert holding()[3] == ("workspace_receipt_mismatch", repository)

    # An unreadable workspace is a failed read before any write: complete as before.
    def unreadable(**_kwargs):
        raise RuntimeError("TypeScript delivery workspace result shape mismatch")

    monkeypatch.setattr(completion_validation, "completion_validation_workspace_status", unreadable)
    assert holding() is None


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_unprepared_turn_does_not_become_admitted_after_deferral(tmp_path, provider):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID}",
    )
    code, pending = _guard(project, runtime, registry)
    assert code == 0 and pending["execution_preparation"]["state"] == "claim_required", pending
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID)
    code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                              "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    code, deferred = cli._run_cli(registry, runtime, "todo", "update", *scope, "--status", "deferred",
        "--resume-when", "resume_at:2099-01-01T00:00:00Z", "--reason", "Wait for the fixture's dependency",
        "--claim-operation-id", claim["claim_operation_id"], cwd=project)
    assert code == 0 and deferred["ok"], deferred
    code, denied = _refresh(project, runtime, registry)
    assert code == 1 and not denied["appended"], denied
    assert denied["error_code"] == "refresh_task_lease_unavailable", denied
    readback = read_heartbeat_settlement(runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID, registry_path=registry)
    assert readback is not None and readback.prepared_lease_required and readback.prepared_lease is None
    assert not readback.writeback.receipts and not readback.spend.receipts
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("recover_execution", [False, True])
@pytest.mark.parametrize("previous_lease", [False, True])
def test_claim_required_turn_settles_after_its_own_completion(tmp_path, provider, recover_execution, previous_lease):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID}",
    )
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID)
    expected_epoch = 1
    if previous_lease:
        code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                                   "--claimed-by", cli.AGENT_ID, cwd=project)
        assert code == 0 and claim["ok"], claim
        lease_scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID)
        code, inspected = cli._run_cli(registry, runtime, "task-lease", "inspect", *lease_scope, cwd=project)
        assert code == 0 and inspected["active"], inspected
        lease = inspected["lease"]
        code, released = cli._run_cli(
            registry, runtime, "task-lease", "release", *lease_scope,
            "--owner", cli.AGENT_ID, "--idempotency-key", lease["idempotency_key"],
            "--expected-version", str(lease["version"]), cwd=project,
        )
        assert code == 0 and released["released"], released
        expected_epoch = lease["lease_epoch"] + 1
    code, pending = _guard(project, runtime, registry)
    assert code == 0 and pending["execution_preparation"]["state"] == "claim_required", pending
    assert pending["execution_preparation"]["claim_lease_epoch"] == expected_epoch
    if recover_execution:
        execution = ("--recover-execution",)
    else:
        code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                                   "--claimed-by", cli.AGENT_ID, cwd=project)
        assert code == 0 and claim["ok"], claim
        execution = ("--claim-operation-id", claim["claim_operation_id"])
    # Complete without rerunning the guard: the Turn never records a prepared lease.
    code, completed = cli._run_cli(registry, runtime, "todo", "complete", *scope,
                                   "--turn-instance-id", cli.TURN_ID, *execution,
                                   "--evidence", "evidence:fixture-complete", cwd=project)
    assert code == 0 and completed["ok"], completed
    readback = read_heartbeat_settlement(runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID, registry_path=registry)
    assert readback is not None and readback.prepared_lease_required and readback.prepared_lease is None
    assert readback.claim_lease_epoch == expected_epoch

    closeout = ("--settle-turn", "--settlement-receipt")
    code, settled = _refresh(project, runtime, registry, *closeout)
    assert code == 0 and settled["settlement_result"]["ok"], settled
    assert settled["settlement_progress"]["state"] == "settled"
    code, replay = _refresh(project, runtime, registry, *closeout)
    assert code == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert cli._classification_count(runtime, "validated_progress") == 1
    assert cli._spend_run_count(runtime) == 1
    code, after = _guard(project, runtime, registry)
    assert code == 0 and after.get("effective_action") != "unsettled_host_turn_recovery", after


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_legacy_claim_required_second_generation_turn_settles_without_claim_lease_epoch(tmp_path, provider):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID}",
    )
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID)
    code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                               "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    lease_scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID)
    code, inspected = cli._run_cli(registry, runtime, "task-lease", "inspect", *lease_scope, cwd=project)
    assert code == 0 and inspected["active"], inspected
    lease = inspected["lease"]
    code, released = cli._run_cli(
        registry, runtime, "task-lease", "release", *lease_scope,
        "--owner", cli.AGENT_ID, "--idempotency-key", lease["idempotency_key"],
        "--expected-version", str(lease["version"]), cwd=project,
    )
    assert code == 0 and released["released"], released

    code, pending = _guard(project, runtime, registry)
    assert code == 0 and pending["execution_preparation"]["state"] == "claim_required", pending
    assert pending["execution_preparation"]["claim_lease_epoch"] == lease["lease_epoch"] + 1
    code, second_claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                                      "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and second_claim["ok"], second_claim
    code, completed = cli._run_cli(registry, runtime, "todo", "complete", *scope,
                                   "--turn-instance-id", cli.TURN_ID,
                                   "--claim-operation-id", second_claim["claim_operation_id"],
                                   "--evidence", "evidence:fixture-complete", cwd=project)
    assert code == 0 and completed["ok"], completed

    # Simulate an older runtime admission receipt without claim_lease_epoch in the
    # goal rollout log (rollout-event-log.jsonl backs both file and sqlite providers).
    log_path = rollout_event_log_path(runtime, cli.GOAL_ID)
    rows = [json.loads(line) for line in log_path.read_bytes().splitlines() if line.strip()]
    stripped = 0
    for row in rows:
        if row.get("event_kind") == "quota_should_run" and isinstance(row.get("details"), dict):
            if "claim_lease_epoch" in row["details"]:
                del row["details"]["claim_lease_epoch"]
                stripped += 1
    assert stripped == 1
    log_path.write_text("".join(json.dumps(row) + "\n" for row in rows))

    readback = read_heartbeat_settlement(runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID, registry_path=registry)
    assert readback is not None and readback.prepared_lease_required and readback.prepared_lease is None
    assert readback.claim_lease_epoch is None and readback.legacy_claim_only_admission is True

    code, recovery = _guard(project, runtime, registry)
    assert code == 0 and recovery["effective_action"] == "unsettled_host_turn_recovery", recovery

    closeout = ("--settle-turn", "--settlement-receipt")
    code, settled = _refresh(project, runtime, registry, *closeout)
    assert code == 0 and settled["settlement_result"]["ok"], settled
    assert settled["settlement_progress"]["state"] == "settled"
    code, replay = _refresh(project, runtime, registry, *closeout)
    assert code == 0 and replay["idempotent_replay"] and not replay["appended"], replay
    assert cli._classification_count(runtime, "validated_progress") == 1
    assert cli._spend_run_count(runtime) == 1
    code, after = _guard(project, runtime, registry)
    assert code == 0 and after.get("effective_action") != "unsettled_host_turn_recovery", after


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_claim_required_turn_rejects_later_lease_generation(tmp_path, provider):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID}",
    )
    code, pending = _guard(project, runtime, registry)
    assert code == 0 and pending["execution_preparation"]["state"] == "claim_required", pending
    assert pending["execution_preparation"]["claim_lease_epoch"] == 1
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID)
    code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                               "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    lease_scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID)
    code, inspected = cli._run_cli(registry, runtime, "task-lease", "inspect", *lease_scope, cwd=project)
    assert code == 0 and inspected["active"], inspected
    lease = inspected["lease"]
    code, released = cli._run_cli(
        registry, runtime, "task-lease", "release", *lease_scope,
        "--owner", cli.AGENT_ID, "--idempotency-key", lease["idempotency_key"],
        "--expected-version", str(lease["version"]), cwd=project,
    )
    assert code == 0 and released["released"], released

    code, second_claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                                      "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and second_claim["ok"], second_claim
    code, completed = cli._run_cli(registry, runtime, "todo", "complete", *scope,
                                   "--turn-instance-id", cli.TURN_ID,
                                   "--claim-operation-id", second_claim["claim_operation_id"],
                                   "--evidence", "evidence:fixture-complete", cwd=project)
    assert code == 0 and completed["ok"], completed

    code, denied = _refresh(project, runtime, registry, "--settle-turn", "--settlement-receipt")
    assert code == 1 and denied["error_code"] == "refresh_task_lease_unavailable", denied
    assert not denied["appended"]
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_claim_required_turn_cannot_borrow_another_turns_completion(tmp_path, provider):
    project, runtime, registry, _, _ = _source(
        tmp_path, provider=provider, handoff_mode="hard_lease",
        extra=f"claimed_by={cli.AGENT_ID}",
    )
    code, pending = _guard(project, runtime, registry)
    assert code == 0 and pending["execution_preparation"]["state"] == "claim_required", pending
    scope = ("--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID, "--agent-id", cli.AGENT_ID)
    code, claim = cli._run_cli(registry, runtime, "todo", "claim", *scope,
                               "--claimed-by", cli.AGENT_ID, cwd=project)
    assert code == 0 and claim["ok"], claim
    other_turn = f"{cli.TURN_ID}-later"
    code, later = _guard(project, runtime, registry, turn_id=other_turn)
    assert code == 0 and later["execution_preparation"]["state"] == "ready", later
    code, completed = cli._run_cli(registry, runtime, "todo", "complete", *scope,
                                   "--turn-instance-id", other_turn,
                                   "--claim-operation-id", claim["claim_operation_id"],
                                   "--evidence", "evidence:fixture-complete", cwd=project)
    assert code == 0 and completed["ok"], completed

    code, denied = _refresh(project, runtime, registry, "--settle-turn", "--settlement-receipt")
    assert code == 1 and denied["error_code"] == "refresh_task_lease_unavailable", denied
    assert not denied["appended"]
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_open_todo_with_committed_run_only_recovers_its_receipt(tmp_path, provider):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    code, initial = _guard(project, runtime, registry)
    assert code == 0 and initial["normal_delivery_allowed"]
    identity = initial["heartbeat_receipt"]["settlement_identity"]
    code, written = _refresh(project, runtime, registry)
    assert code == 0 and written["appended"]
    # Retain the real Run and original admission at the durable boundary just
    # before the CLI records its refresh event.
    path = rollout_event_log_path(runtime, cli.GOAL_ID)
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    retained = [row for row in rows if row["event_kind"] != "refresh_state"]
    assert len(retained) + 1 == len(rows)
    path.write_text("".join(json.dumps(row) + "\n" for row in retained))
    for explicit in (False, True):
        code, guard = cli._run_cli(
            registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, "--turn-instance-id", cli.TURN_ID,
            *(["--todo-id", cli.TODO_ID] if explicit else []), cwd=project,
        )
        assert code == 0 and guard["normal_delivery_allowed"] is False
        assert guard["unsettled_host_turn_recovery"]["repair"] == "durable_writeback"
        assert guard["settlement_progress"]["state"] == "writeback_receipt_required"
        channel = guard["interaction_contract"]["cli_channel"]
        assert channel["settlement_plan"]["identity"] == identity
        assert channel["spend_allowed_now"] is False and "settlement_owed" not in guard
    template, = channel["next_cli_actions"]
    command = (template.replace("<validated_progress>", written["classification"])
               .replace("<scale>", written["delivery_batch_scale"])
               .replace("<outcome>", written["delivery_outcome"]))
    code, repaired = _execute(command, project, runtime, registry)
    assert code == 0 and repaired["settlement_progress"]["state"] == "settled", repaired
    assert repaired["appended"] is False and repaired["settlement_identity"] == identity
    code, replay = _refresh(project, runtime, registry, "--settle-turn", "--settlement-receipt")
    assert code == 0 and not replay["appended"] and replay["settlement_progress"]["state"] == "settled"
    assert cli._classification_count(runtime, "validated_progress") == 1
    assert cli._spend_run_count(runtime) == 1


def _configure_membership(registry, members, limit):
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    with project_registry_transaction(registry, operation="change_membership") as tx:
        payload = tx.payload_copy()
        goal = payload["goals"][0]
        goal["coordination"]["registered_agents"] = members
        goal["quota"]["allowed_slots"] = limit
        assert tx.commit(payload)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("rejoin", [False, True])
def test_returned_command_settles_and_repairs_receipts_without_another_debit(tmp_path, provider, rejoin):
    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0, guard
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0, refreshed
    command = refreshed["settlement_owed"]["command"]
    code, spent = _execute(command, project, runtime, registry)
    assert code == 0, spent
    assert refreshed["settlement_progress"]["state"] == "spend_required"
    assert command in render_state_refresh_markdown(refreshed)
    argv = shlex.split(command)
    assert argv[argv.index("--registry") + 1] == str(registry)
    assert argv[argv.index("--runtime-root") + 1] == str(runtime)
    assert spent["appended"] is True
    assert spent["settlement_progress"]["state"] == "settled"
    assert "settlement: `settled`" in render_quota_slot_preview_markdown(spent)
    assert cli._spend_run_count(runtime) == 1

    path = rollout_event_log_path(runtime, cli.GOAL_ID)
    events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    retained = [event for event in events if event["event_kind"] != "quota_spend"]
    assert len(events) - len(retained) == 1
    path.write_text("".join(json.dumps(event) + "\n" for event in retained))
    # Revocation cannot erase the already indexed debit or prevent its repair after rejoin.
    if rejoin:
        limit = json.loads(registry.read_text())["goals"][0]["quota"]["allowed_slots"]
        _configure_membership(registry, ["other-agent"], limit + 1)
        _configure_membership(registry, [cli.AGENT_ID], limit)
    code, recovery = _refresh(project, runtime, registry)
    assert code == 0, recovery
    assert recovery["settlement_progress"]["state"] == "spend_receipt_required"
    assert recovery["settlement_owed"]["recovery_does_not_spend"] is True
    repair_command = recovery["settlement_owed"]["command"]
    assert repair_command in render_state_refresh_markdown(recovery)
    code, repaired = _execute(repair_command, project, runtime, registry)
    assert code == 0, repaired
    assert repaired["appended"] is False
    assert cli._spend_run_count(runtime) == 1
    readback = read_heartbeat_settlement(runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
                                       todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID)
    assert readback.settlement.failure is None
    code, replay = _refresh(project, runtime, registry)
    assert code == 0, replay
    assert replay["settlement_progress"]["state"] == "settled"
    assert "settlement_owed" not in replay
    code, next_wake = _guard(project, runtime, registry, turn_id="turn-after-repair")
    assert code == 0, next_wake
    assert next_wake["effective_action"] != "unsettled_host_turn_recovery"
    assert cli._spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("stage", ["initial", "exclusive", "repair", "replay"])
def test_spend_receipt_publication_excludes_deletion(tmp_path, monkeypatch, provider, stage):
    from loopx import file_lock, rollout_event_log
    from loopx.cli_commands import quota
    from loopx.control_plane.goals import turn_publication
    from test_turn_interruption_recovery import delete_stopped_goal, set_goal_activation_state

    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0
    command = refreshed["settlement_owed"]["command"]
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    if stage == "exclusive":
        from functools import partial

        # Use a real non-reentrant kernel lock as on Windows.
        monkeypatch.setattr(turn_publication, "try_shared_file_lock",
                            partial(file_lock.try_exclusive_file_lock, preserve_holder=True))
    if stage in {"repair", "replay"}:
        assert _execute(command, project, runtime, registry)[0] == 0
    if stage == "repair":
        log.write_bytes(b"".join(line for line in log.read_bytes().splitlines(keepends=True)
                                 if json.loads(line)["event_kind"] != "quota_spend"))
    # If deletion is already in flight, neither the debit nor the receipt can publish.
    index = log.parent / "runs" / "index.jsonl"
    before = log.read_bytes(), index.read_bytes()
    with turn_publication.deletion_barrier(registry, cli.GOAL_ID):
        code, denied = _execute(command, project, runtime, registry)
        assert code != 0 and not denied["ok"]
        assert (log.read_bytes(), index.read_bytes()) == before

    # A completed Turn skips the writer. Exercise the point after its receipt
    # was matched but before it can be acknowledged.
    target, operation = (
        (rollout_event_log, "confirm_rollout_replay") if stage == "replay"
        else (quota, "_record_non_guard_quota_event")
    )
    record = getattr(target, operation)
    blocked = []

    def at_publication(*args, **kwargs):
        assert cli._spend_run_count(runtime) == 1
        stopped = set_goal_activation_state(
            registry_path=registry, runtime_root_override=str(runtime), goal_id=cli.GOAL_ID,
            state="stopped", actor_kind="owner", reason="Stop before receipt publication", execute=True,
        )
        assert stopped["written"]
        if stage == "repair":
            # Both retries observed a missing receipt. Finish one in a
            # separate process before deleting under the remaining reader.
            status, other = cli._run_cli(
                registry, runtime, *shlex.split(command)[1:], cwd=project, via_subprocess=True,
            )
            assert status == 0 and other["rollout_event"]["appended"] is True
            assert other["appended"] is False and index.read_bytes() == before[1]
        prior = registry.read_bytes()
        with pytest.raises(ValueError, match="settlement is in flight"):
            delete_stopped_goal(registry_path=registry, goal_id=cli.GOAL_ID, execute=True)
        assert registry.read_bytes() == prior
        blocked.append(True)
        return record(*args, **kwargs)

    monkeypatch.setattr(target, operation, at_publication)
    code, settled = _execute(command, project, runtime, registry)
    assert code == 0 and settled["ok"], settled.get("error_code")
    assert blocked == [True]
    if stage == "replay":
        assert settled["idempotent_replay"] and not settled["appended"]
        assert (log.read_bytes(), index.read_bytes()) == before
    else:
        assert settled["settlement_progress"]["state"] == "settled"
    if stage == "repair":
        assert settled["rollout_event"]["appended"] is False
        assert settled["appended"] is False and index.read_bytes() == before[1]
    assert cli._spend_run_count(runtime) == 1
    [receipt] = [row for row in map(json.loads, log.read_bytes().splitlines()) if row["event_kind"] == "quota_spend"]
    effect = refreshed["settlement_identity"]["effect_id"]
    assert receipt["details"]["settlement_effect_id"] == effect
    [charge] = [row for row in map(json.loads, index.read_bytes().splitlines())
                if row["classification"] == "quota_slot_spent"]
    event = json.loads(Path(charge["json_path"]).read_bytes())["quota_event"]
    assert event["effect_ref"] == effect + "#quota_spend" and event["slots"] == 1
    assert delete_stopped_goal(registry_path=registry, goal_id=cli.GOAL_ID, execute=True)["ok"]


@pytest.mark.skipif(os.name != "posix", reason="process interruption requires POSIX signals")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("cut", ["available", "exhausted", "paused", "resumed", "stop_after", "cycle_after", "limit_after",
                                 "indexed_expired", "indexed_full", "prepared_expired",
                                 "limit_stop_after", "stop_limit_after", "raise_after"])
def test_prepared_turn_retry_after_index_refresh(tmp_path, monkeypatch, capsys, provider, cut):
    from loopx.control_plane.goals.activation_service import set_goal_activation_state
    from loopx.control_plane.projects.registry_codec import project_registry_transaction
    from loopx.control_plane.quota import spend_commit

    project, runtime, registry = cli._write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["goals"][0]["quota"]["allowed_slots"] = 1 if cut in {"exhausted", "indexed_full"} else 10
    registry.write_text(json.dumps(config))
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refreshed = _refresh(project, runtime, registry, "--delivery-boundary", "in_flight_continuation")
    assert code == 0
    command = refreshed["settlement_owed"]["command"]
    worker = Path(__file__).resolve().parents[1] / "control_plane_ts/quota_spend_interruption.mjs"
    dispatch = spend_commit.effect_runtime_result

    class Interrupted(BaseException):
        pass

    indexed = cut in {"indexed_expired", "indexed_full"}
    rollover = indexed or cut == "prepared_expired"
    old = datetime.now(timezone.utc) - timedelta(hours=config["goals"][0]["quota"].get("window_hours", 24) + 1)

    def interrupt(method, params, **kwargs):
        if method == "quota.spend.commit" and params.get("execute"):
            child = subprocess.run(
                ["node", str(worker)], input=json.dumps({"boundary": "indexed" if indexed else "artifacts", "params": params}),
                text=True, timeout=15,
            )
            assert child.returncode == -9
            raise Interrupted
        return dispatch(method, params, **kwargs)

    with monkeypatch.context() as patch:
        patch.chdir(project)
        if rollover:
            patch.setattr(spend_commit, "now_local_iso", lambda: old.isoformat())
        patch.setattr(spend_commit, "effect_runtime_result", interrupt)
        with pytest.raises(Interrupted):
            cli_main(shlex.split(command)[1:])
    capsys.readouterr()
    assert cli._spend_run_count(runtime) == int(indexed)
    if rollover:
        from loopx.quota import goal_quota_with_spend_ledger

        runs = runtime / "goals" / cli.GOAL_ID / "runs"

        def current_spend():
            rows = [json.loads(line) for line in (runs / "index.jsonl").read_text().splitlines()]
            return goal_quota_with_spend_ledger(config["goals"][0], rows, runs_dir=runs)["spent_slots"]

        assert current_spend() == 0
    if not rollover or cut == "indexed_full":
        code, winner = cli._run_cli(
            registry, runtime, "quota", "spend-slot", "--execute", "--source", "controller",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, cwd=project, via_subprocess=True,
        )
        assert code == 0 and winner["appended"]
    if rollover:
        for _ in range(2):
            code, result = _execute(command, project, runtime, registry)
            assert code == 0, result
            assert result["settlement_identity"] == refreshed["settlement_identity"]
            assert cli._spend_run_count(runtime) == 1 + int(cut == "indexed_full")
            assert current_spend() == int(cut != "indexed_expired")
        return

    def stop_or_resume(state):
        assert set_goal_activation_state(
            registry_path=registry, goal_id=cli.GOAL_ID, state=state,
            actor_kind="owner", execute=True,
        )["written"]

    def change_authority():
        if cut == "stop_limit_after":
            stop_or_resume("stopped")
        if cut in {"limit_after", "limit_stop_after", "stop_limit_after", "raise_after"}:
            with project_registry_transaction(registry, operation="test_change_limit") as tx:
                payload = tx.payload_copy()
                payload["goals"][0]["quota"]["allowed_slots"] = 20 if cut == "raise_after" else 1
                assert tx.commit(payload)
            if cut == "limit_stop_after":
                stop_or_resume("stopped")
            return
        stop_or_resume("stopped")
        if cut in {"resumed", "cycle_after"}:
            stop_or_resume("active")

    if cut in {"paused", "resumed"}:
        change_authority()
    if cut.endswith("_after"):
        commit = slot_accounting.record_quota_slot_spend_from_preview

        def at_commit(*args, **kwargs):
            change_authority()
            return commit(*args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", at_commit)
            code, result = _execute(command, project, runtime, registry)
    else:
        code, result = _execute(command, project, runtime, registry)
    accepted = cut in {"available", "resumed", "stop_after"}
    assert (code == 0) == accepted, result
    assert result["ok"] is accepted and result["appended"] is accepted
    assert cli._spend_run_count(runtime) == 1 + int(accepted)
    if cut.endswith("_after") and cut != "stop_after":
        assert result["error_code"] == "stale_goal_authority", result
    # A new observation can re-admit a resumed Goal. The old attempt could not.
    for attempt in range(2):
        code, result = _execute(command, project, runtime, registry)
        settled = accepted or cut in {"cycle_after", "raise_after"}
        assert (code == 0) == settled, result
        assert result["appended"] is (settled and not accepted and attempt == 0)
        if settled:
            assert result["settlement_identity"] == refreshed["settlement_identity"]
        assert cli._spend_run_count(runtime) == 1 + int(settled)


def _race_spend(monkeypatch, project, runtime, registry, attempt, *, competitor=None):
    if competitor is None:
        competitor = ["quota", "spend-slot", "--execute", "--source", "controller",
                      "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID]
    commit = slot_accounting.record_quota_slot_spend_from_preview

    def spend_with_competing_write(preview, status, **kwargs):
        # The competing writer must not inherit this process’s patched commit.
        code, competing = cli._run_cli(registry, runtime, *competitor, cwd=project, via_subprocess=True)
        assert code == 0 and competing["appended"] is True, competing
        return commit(preview, status, **kwargs)

    with monkeypatch.context() as patch:
        patch.chdir(project)
        patch.setattr(
            slot_accounting, "record_quota_slot_spend_from_preview", spend_with_competing_write,
        )
        return cli_main(attempt)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("cut", [
    "old_status", "old_preview", "new_status", "missing_basis", "missing_registry", "mirror", "replay", "member_rejoin",
])
def test_direct_spend_uses_the_preview_authority(tmp_path, provider, cut, monkeypatch):
    from loopx.control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from loopx.control_plane.projects.registry_codec import project_registry_transaction
    from loopx.control_plane.quota.spend_commit import record_quota_slot_spend_from_preview
    from loopx.quota import build_quota_slot_preview, spend_quota_slot
    from loopx.status import collect_status

    _, runtime, source = cli._write_fixture(tmp_path, provider=provider)
    registry = source
    if cut == "mirror":
        data = json.loads(source.read_bytes())
        data["registry_role"] = "global-local"
        data["goals"][0]["source_registry"] = str(source)
        registry = tmp_path / "registry.global.json"
        registry.write_text(json.dumps(data))

    def read():
        return collect_status(
            registry_path=registry, runtime_root_override=str(runtime), limit=12, goal_id=cli.GOAL_ID,
            agent_lane_id=cli.AGENT_ID, include_presentation_projections=False,
        )

    status = read()
    request = dict(goal_id=cli.GOAL_ID, source="controller", registry_path=registry)
    effect = "direct-retry#quota_spend"
    args = dict(**request, agent_id=cli.AGENT_ID, effect_ref=effect, slots=2)
    preview = build_quota_slot_preview(status, **args)
    assert preview["ok"]
    if cut == "member_rejoin":
        _configure_membership(registry, ["other-agent"], 2)
        _configure_membership(registry, [cli.AGENT_ID], 2)
        # A managed Host can reject earlier. Here the unchanged Goal row
        # must reach the real TS commit with the original membership ticket.
        from loopx.control_plane.quota import spend_commit

        dispatch = spend_commit.effect_runtime_result
        decisions = []

        def observe(method, params, **kwargs):
            result = dispatch(method, params, **kwargs)
            if method == "quota.spend.commit" and "registry_authority" in params:
                gate = params["registry_authority"]
                decisions.append((gate["expected_agent"], gate["current_agent"], result.get("reason_code")))
            return result

        monkeypatch.setattr(spend_commit, "effect_runtime_result", observe)
        reply = record_quota_slot_spend_from_preview(preview, read(), execute=True, **request)
        assert decisions == [(0, 1, "stale_goal_authority")]
        assert not reply["ok"] and not reply["appended"] and reply["error_code"] == "stale_goal_authority"
        assert cli._spend_run_count(runtime) == 0
        return
    if cut == "replay":
        assert record_quota_slot_spend_from_preview(preview, status, execute=True, **request)["ok"]
        assert cli._spend_run_count(runtime) == 1
    if cut not in {"missing_basis", "missing_registry"}:
        with project_registry_transaction(source, operation="test_change_limit") as tx:
            data = tx.payload_copy()
            data["goals"][0]["quota"]["allowed_slots"] = 0
            assert tx.commit(data)

    if cut == "replay":
        reply = spend_quota_slot(read(), execute=True, **args)
        assert reply["ok"] and reply["idempotent_replay"] and reply["effect_ref"] == effect
        assert cli._spend_run_count(runtime) == 1
        index = runtime / "goals" / cli.GOAL_ID / "runs" / "index.jsonl"
        [charge] = [r for r in map(json.loads, index.read_bytes().splitlines())
                    if r.get("quota_spend_commit", {}).get("effect_id") == effect]
        event = json.loads(Path(charge["json_path"]).read_bytes())["quota_event"]
        assert event["effect_ref"] == effect and event["slots"] == args["slots"]
        return
    if cut == "old_status":
        reply = spend_quota_slot(status, execute=True, **args)
        assert not reply["ok"] and reply["error_code"] == "stale_goal_authority"
    else:
        if cut == "missing_basis":
            preview.pop("expected_goal_digest", None)
        if cut == "missing_registry":
            request.pop("registry_path")
        with pytest.raises(FirstPartyHostRuntimeRejected) as rejected:
            record_quota_slot_spend_from_preview(
                preview, read() if cut == "new_status" else status, execute=True, **request,
            )
        assert rejected.value.code == "stale_goal_authority"
    assert cli._spend_run_count(runtime) == 0
    if cut in {"old_status", "old_preview", "new_status"}:
        assert not spend_quota_slot(read(), execute=True, **args)["ok"]
        assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("mode", ["standalone", "turn", "recovery"])
def test_refresh_cannot_relabel_observed_usage_with_a_later_limit(
    tmp_path, monkeypatch, capsys, provider, mode,
):
    from loopx.cli_commands import quota as command
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    project, runtime, registry = cli._write_fixture(tmp_path, provider=provider)
    if mode == "recovery":
        source, primary = registry, runtime
        state = json.loads(source.read_bytes())
        state["registry_role"] = "global-local"
        state["goals"][0]["source_registry"] = str(source)
        registry, runtime = tmp_path / "global.json", tmp_path / "recovery"
        registry.write_text(json.dumps(state))
        cli._initialize_fixture_authority(project, runtime, provider=provider)
    if mode == "turn":
        assert _guard(project, runtime, registry)[0] == 0
        code, refresh = _refresh(project, runtime, registry, "--delivery-boundary", "in_flight_continuation")
        assert code == 0
        attempt = shlex.split(refresh["settlement_owed"]["command"])[1:]
    else:
        attempt = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
                   "quota", "spend-slot", "--execute", "--source", "adapter",
                   "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID]

    assert _race_spend(monkeypatch, project, runtime, registry, attempt) == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "index_digest_conflict"
    assert cli._spend_run_count(runtime) == 1

    def set_limit(n):
        with project_registry_transaction(registry, operation="test_quota_limit") as tx:
            payload = tx.payload_copy()
            payload["goals"][0]["quota"]["allowed_slots"] = n
            assert tx.commit(payload)

    read = command._prepare_quota_command_execution

    def lower_after_read(*args, **kwargs):
        prepared = read(*args, **kwargs)
        set_limit(1)
        return prepared

    with monkeypatch.context() as patch:
        patch.setattr(command, "_prepare_quota_command_execution", lower_after_read)
        code, raw = cli._invoke_loopx_cli(attempt, cwd=project)
    assert code == 1 and json.loads(raw)["error_code"] == "stale_goal_authority"
    assert cli._spend_run_count(runtime) == 1
    assert cli._invoke_loopx_cli(attempt, cwd=project)[0] == 1
    set_limit(2)
    assert cli._invoke_loopx_cli(attempt, cwd=project)[0] == 0
    if mode == "turn":
        code, raw = cli._invoke_loopx_cli(attempt, cwd=project)
        assert code == 0 and json.loads(raw)["settlement_identity"] == refresh["settlement_identity"]
        assert not json.loads(raw)["appended"]
        log = rollout_event_log_path(runtime, cli.GOAL_ID)
        effect = refresh["settlement_identity"]["effect_id"]
        rows = (log.parent / "runs" / "index.jsonl").read_bytes().splitlines()
        [debit] = [r for r in map(json.loads, rows) if r.get("settlement_identity") == refresh["settlement_identity"]
                   and r["classification"] == "quota_slot_spent"]
        event = json.loads(Path(debit["json_path"]).read_bytes())["quota_event"]
        assert event["effect_ref"] == effect + "#quota_spend" and event["slots"] == 1
    if mode == "recovery":
        assert cli._spend_run_count(primary) == 0
    assert cli._spend_run_count(runtime) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quota_policy_writer_waits_for_the_debit(tmp_path, monkeypatch, provider):
    from loopx.control_plane.quota import spend_commit

    project, runtime, registry = cli._write_fixture(tmp_path, provider=provider)
    commit = spend_commit._quota_spend_commit_result
    observations = []

    def writer_can_enter():
        probe = """
import sys
from pathlib import Path
from loopx.file_lock import exclusive_cross_runtime_file_lock, LockAcquireTimeoutError
try:
    with exclusive_cross_runtime_file_lock(Path(sys.argv[1]), timeout_seconds=0.1):
        pass
except LockAcquireTimeoutError:
    sys.exit(17)
"""
        result = subprocess.run([sys.executable, "-c", probe, str(registry)], timeout=15)
        assert result.returncode in (0, 17)
        return result.returncode == 0

    def probe_append(*args, **kwargs):
        if kwargs["execute"]:
            observations.append(writer_can_enter())
        return commit(*args, **kwargs)

    monkeypatch.setattr(spend_commit, "_quota_spend_commit_result", probe_append)
    code, reply = cli._run_cli(registry, runtime, "quota", "spend-slot", "--execute", "--source", "controller",
                               "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID, cwd=project)
    assert code == 0 and reply["appended"] and cli._spend_run_count(runtime) == 1
    assert observations == [False] and writer_can_enter()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("binding", ["explicit", "inferred", "unbound"])
def test_spend_index_conflict_keeps_its_diagnostic_and_retries_the_same_turn(
    tmp_path, monkeypatch, capsys, provider, binding,
):
    project, runtime, registry = cli._write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["goals"][0]["quota"]["allowed_slots"] = 10
    registry.write_text(json.dumps(config))
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    code, guard = _guard(project, runtime, registry)
    assert code == 0, guard
    # Older writes may settle accounting while leaving the work binding open.
    boundary = ("--delivery-boundary", "in_flight_continuation") if binding == "explicit" else ()
    code, refreshed = _refresh(project, runtime, registry, *boundary)
    assert code == 0, refreshed
    command = refreshed["settlement_owed"]["command"]

    attempt = shlex.split(command)[1:]
    if binding == "inferred":
        for flag in ("--turn-instance-id", "--max-page-output-bytes"):
            index = attempt.index(flag)
            del attempt[index:index + 2]
    elif binding == "unbound":
        attempt = [
            "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
            "quota", "spend-slot", "--execute", "--source", "adapter",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        ]
    code = _race_spend(monkeypatch, project, runtime, registry, attempt)
    rejected = json.loads(capsys.readouterr().out)
    assert code == 1 and rejected["ok"] is False, rejected
    assert cli._spend_run_count(runtime) == 1
    assert rejected["error_code"] == "index_digest_conflict", rejected
    assert rejected["status"] == "index_digest_conflict"
    assert rejected["appended"] is False
    assert "same Turn" in rejected["recommended_action"]

    if binding == "unbound":
        assert "settlement_recovery" not in rejected
        assert "fresh preview" in rejected["recommended_action"]
        return

    recovery = rejected["settlement_recovery"]
    assert recovery["settlement_identity"] == refreshed["settlement_identity"]
    [reentry] = recovery["next_cli_actions"]
    assert "--execute" not in shlex.split(reentry)
    assert reentry in render_quota_slot_preview_markdown(rejected)
    code, guard_view = _execute(reentry, project, runtime, registry)
    still_owed = read_cli_policy_payload(json.dumps(guard_view), returncode=code)
    assert code == 0 and still_owed["settlement_owed"]["command"] == command, still_owed
    assert cli._spend_run_count(runtime) == 1
    code, recovered = _execute(still_owed["settlement_owed"]["command"], project, runtime, registry)
    assert code == 0 and recovered["settlement_progress"]["state"] == "settled", recovered
    assert recovered["settlement_identity"] == refreshed["settlement_identity"]
    assert recovered["appended"] is True
    code, replay = _execute(command, project, runtime, registry)
    assert code == 0 and replay["appended"] is False, replay
    assert replay["settlement_identity"] == recovered["settlement_identity"]
    code, guard_view = _execute(reentry, project, runtime, registry)
    settled = read_cli_policy_payload(json.dumps(guard_view), returncode=code)
    assert code == 0 and settled["heartbeat_receipt"]["settlement_identity"] == recovered["settlement_identity"]
    assert settled["heartbeat_receipt"]["status"] == "replayed"
    assert "settlement_owed" not in settled
    assert cli._spend_run_count(runtime) == 2


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_default_refresh_spend_conflict_recovers_across_profiles_and_remote_wait(
    tmp_path, monkeypatch, capsys, provider,
):
    from loopx.control_plane.quota.settlement import read_heartbeat_settlement

    project, runtime, registry = cli._write_fixture(tmp_path)
    reg_data = json.loads(registry.read_text(encoding="utf-8"))
    reg_data["goals"][0]["quota"]["allowed_slots"] = 10
    registry.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")
    cli._initialize_fixture_authority(project, runtime, provider=provider)

    code, guard = _guard(project, runtime, registry)
    assert code == 0, guard
    code, refreshed = cli._run_cli(
        registry, runtime, "refresh-state",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--todo-id", cli.TODO_ID, "--turn-instance-id", cli.TURN_ID,
        "--classification", "verified", "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress", "--no-global-sync",
        "--suppress-external-sinks", cwd=project,
    )
    assert code == 0, refreshed
    assert refreshed["settlement_progress"]["state"] == "spend_required", refreshed
    command = refreshed["settlement_owed"]["command"]

    code = _race_spend(monkeypatch, project, runtime, registry, shlex.split(command)[1:])
    rejected = json.loads(capsys.readouterr().out)
    assert code == 1 and rejected["error_code"] == "index_digest_conflict", rejected
    assert rejected["appended"] is False and cli._spend_run_count(runtime) == 1

    readback = read_heartbeat_settlement(
        runtime,
        goal_id=cli.GOAL_ID,
        agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID,
        turn_instance_id=cli.TURN_ID,
        registry_path=registry,
    )
    assert readback is not None and readback.replay_phase.value == "settlement_pending"

    for extra in (
        ["--codex-app", "--todo-id", cli.TODO_ID],
        ["--codex-app"],
        ["--runtime-profile", "generic_cli"],
        [],
    ):
        code, rerun = cli._run_cli(
            registry, runtime, "quota", "should-run",
            "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
            "--turn-instance-id", cli.TURN_ID, *extra, cwd=project,
        )
        assert code == 0, (extra, rerun)
        assert rerun["decision"] == "unsettled_host_turn_recovery", (extra, rerun)
        assert rerun["effective_action"] == "unsettled_host_turn_recovery", (extra, rerun)
        assert rerun["unsettled_host_turn_recovery"]["repair"] == "quota_spend", (extra, rerun)
        assert rerun["settlement_progress"]["state"] == "spend_required", (extra, rerun)
        assert rerun["settlement_owed"]["command"] == command, (extra, rerun)
        assert rerun["interaction_contract"]["cli_channel"]["next_cli_actions"] == [command]

    # Remote authority wait gating on readback.replay_phase == SETTLEMENT_PENDING must also recover.
    remote_reg = json.loads(registry.read_text(encoding="utf-8"))
    remote_reg["goals"][0]["remote_authority"] = {"enabled": True}
    registry.write_text(json.dumps(remote_reg, indent=2), encoding="utf-8")
    try:
        for extra in (["--codex-app", "--todo-id", cli.TODO_ID], ["--codex-app"], []):
            code, remote_rerun = cli._run_cli(
                registry, runtime, "quota", "should-run",
                "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
                "--turn-instance-id", cli.TURN_ID, *extra, cwd=project,
            )
            assert code == 0, (extra, remote_rerun)
            assert remote_rerun["decision"] == "unsettled_host_turn_recovery", (extra, remote_rerun)
            assert remote_rerun["effective_action"] == "unsettled_host_turn_recovery", (extra, remote_rerun)
            assert remote_rerun["unsettled_host_turn_recovery"]["repair"] == "quota_spend", (extra, remote_rerun)
            assert remote_rerun["settlement_owed"]["command"] == command, (extra, remote_rerun)
    finally:
        registry.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")

    code, recovered = _execute(command, project, runtime, registry)
    assert code == 0 and recovered["appended"] is True, recovered
    assert recovered["settlement_progress"]["state"] == "settled", recovered
    assert cli._spend_run_count(runtime) == 2

    code, next_turn = _guard(project, runtime, registry, turn_id=f"{cli.TURN_ID}-next")
    assert code == 0 and next_turn["effective_action"] != "unsettled_host_turn_recovery", next_turn


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("claim_before_writeback", [False, True])
def test_hard_lease_control_plane_self_repair_turn_settles_without_prepared_lease(
    tmp_path, provider, claim_before_writeback,
):
    project, runtime, registry = cli._write_fixture(tmp_path)
    reg_data = json.loads(registry.read_text(encoding="utf-8"))
    goal = reg_data["goals"][0]
    goal.setdefault("coordination", {})["registered_agents"] = [cli.AGENT_ID]
    goal["control_plane"] = {
        "self_repair": {
            "enabled": True,
            "allow_health_blocker_repair": True,
            "allow_waiting_projection_repair": True,
        }
    }
    registry.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")
    (project / "README.md").write_text("# Fixture\n", encoding="utf-8")

    state_path = project / goal["state_file"]
    prefix = (
        state_path.read_text(encoding="utf-8").split("## Agent Todo")[0]
        + "## User Todo / Owner Review Reading Queue\n\n"
        + "- [ ] User reminder bound to a not-yet-registered peer.\n"
        + "  <!-- loopx:todo todo_id=todo_bad_user_01 role=user status=open "
        + "task_class=user_action bound_agent=missing-peer -->\n\n"
        + "## Agent Todo\n\n"
    )
    rows = (
        f"- [ ] [P1] Validate {cli.TODO_ID}.\n"
        f"  <!-- loopx:todo todo_id={cli.TODO_ID} status=open "
        f"task_class=advancement_task action_kind=validate claimed_by={cli.AGENT_ID} -->\n"
    )
    state_path.write_text(prefix + rows, encoding="utf-8")
    fields = parse_active_state_todos(state_path.read_text(encoding="utf-8"), goal=goal, item_limit=None)
    initialize_canonical_authority(
        runtime, cli.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=cli.GOAL_ID,
            todos=fields["agent_todos"]["items"] + fields.get("user_todos", {}).get("items", []),
            handoff_mode="hard_lease",
        ),
        state_path=state_path, provider=provider,
    )

    code, repair_guard = cli._run_cli(
        registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", cli.GOAL_ID, "--agent-id", cli.AGENT_ID,
        "--turn-instance-id", cli.TURN_ID, cwd=project,
    )
    assert code == 0, repair_guard
    assert repair_guard["decision"] == "self_repair", repair_guard
    assert repair_guard["effective_action"] == "control_plane_health_repair", repair_guard
    assert "execution_preparation" not in repair_guard
    assert repair_guard["selected_todo"]["todo_id"] == cli.TODO_ID

    if claim_before_writeback:
        c_code, claimed = cli._run_cli(
            registry, runtime, "todo", "claim",
            "--goal-id", cli.GOAL_ID, "--todo-id", cli.TODO_ID,
            "--agent-id", cli.AGENT_ID, "--claimed-by", cli.AGENT_ID, cwd=project,
        )
        assert c_code == 0 and claimed["ok"], claimed

    goal["coordination"]["registered_agents"] = [cli.AGENT_ID, "missing-peer"]
    registry.write_text(json.dumps(reg_data, indent=2), encoding="utf-8")

    readback = read_heartbeat_settlement(
        runtime, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID,
        todo_id=cli.TODO_ID, turn_instance_id=cli.TURN_ID, registry_path=registry,
    )
    assert readback is not None and readback.prepared_lease is None and not readback.prepared_lease_required

    r_code, refreshed = _refresh(project, runtime, registry, "--vision-unchanged-reason", "Health blocker archived.")
    assert r_code == 0 and refreshed["appended"] is True, refreshed
    assert refreshed["settlement_progress"]["state"] == "spend_required", refreshed

    s_code, spent = _execute(refreshed["settlement_owed"]["command"], project, runtime, registry)
    assert s_code == 0 and spent["appended"] is True, spent
    assert spent["settlement_progress"]["state"] == "settled", spent


@pytest.mark.parametrize(
    "interaction_mode",
    [
        "control_plane_self_repair",
        "boundary_projection_repair",
        "capability_bridge_repair",
        "outcome_floor_recovery",
    ],
)
def test_non_delivery_guard_bound_modes_and_competing_lease_rejection(interaction_mode):
    from types import SimpleNamespace
    from loopx.control_plane.quota.execution_preparation import _non_delivery_guard_bound

    proof = {"idempotency_key": "claim-self", "expected_version": 1}
    settlement = SimpleNamespace(
        semantic_replan_guard=None,
        heartbeat_receipt={
            "status": "control_plane_health_repair",
            "details": {
                "closeout_required": True,
                "delivery_allowed": True,
                "interaction_mode": interaction_mode,
            },
        },
    )
    for state in ("claim_required", "ready"):
        assert _non_delivery_guard_bound(
            settlement=settlement, current={"state": state},
            current_proof=proof if state == "ready" else None, requested_proof=None,
        ) is True

    # Competing peer lease must fail closed even during repair/recovery modes.
    assert _non_delivery_guard_bound(
        settlement=settlement, current={"state": "lease_held_by_other"},
        current_proof=None, requested_proof=None,
    ) is False

    # Mismatched explicit proof must fail closed.
    assert _non_delivery_guard_bound(
        settlement=settlement, current={"state": "ready"},
        current_proof=proof, requested_proof={"idempotency_key": "forged", "expected_version": 1},
    ) is False

    # Ordinary bounded_delivery without a prepared lease must never bypass via repair guard.
    normal_settlement = SimpleNamespace(
        semantic_replan_guard=None,
        heartbeat_receipt={
            "status": "normal_run",
            "details": {
                "closeout_required": True,
                "delivery_allowed": True,
                "interaction_mode": "bounded_delivery",
            },
        },
    )
    assert _non_delivery_guard_bound(
        settlement=normal_settlement, current={"state": "ready"},
        current_proof=proof, requested_proof=None,
    ) is False


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("removed", [cli.AGENT_ID, "other-agent"])
def test_spend_preview_after_agent_rejoin(tmp_path, monkeypatch, provider, removed):
    project, runtime, registry = cli._write_fixture(tmp_path)
    agents = [cli.AGENT_ID, "other-agent"]
    _configure_membership(registry, agents, 1)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0, refreshed
    command = refreshed["settlement_owed"]["command"]
    commit = slot_accounting.record_quota_slot_spend_from_preview
    observed = []

    def rejoin(preview, status, **kwargs):
        _configure_membership(registry, [agent for agent in agents if agent != removed], 2)
        _configure_membership(registry, agents, 1)
        observed.append(True)
        return commit(preview, status, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", rejoin)
        code, result = _execute(command, project, runtime, registry)
    assert observed == [True]
    if removed == cli.AGENT_ID:
        assert code == 1 and result["error_code"] == "stale_goal_authority"
        assert cli._spend_run_count(runtime) == 0
        code, result = _execute(command, project, runtime, registry)
    assert code == 0 and result["appended"] is True, result
    assert cli._spend_run_count(runtime) == 1
    code, replay = _execute(command, project, runtime, registry)
    assert code == 0 and replay["appended"] is False, replay
    assert cli._spend_run_count(runtime) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_spend_ticket_cannot_cross_goal_recreation(tmp_path, monkeypatch, provider):
    from loopx.control_plane.goals.activation_service import set_goal_activation_state
    from loopx.control_plane.goals.deletion_service import delete_stopped_goal
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    project, runtime, registry = cli._write_fixture(tmp_path, provider=provider)
    original = json.loads(registry.read_text())["goals"][0]
    shared = runtime / "registry.global.json"

    def activate(state):
        result = set_goal_activation_state(registry_path=registry, goal_id=cli.GOAL_ID,
            runtime_root_override=str(runtime), actor_kind="owner", state=state, execute=True)
        assert result["ok"], result
        row = json.loads(registry.read_text())["goals"][0]
        return row["provenance"]["goal_instance_id"], row["provenance"]["lifetime"]

    first = activate("stopped")
    assert first[1] == 0 and first[0].startswith("ginst_")
    assert activate("active") == first
    assert _guard(project, runtime, registry)[0] == 0
    code, refreshed = _refresh(project, runtime, registry)
    assert code == 0, refreshed
    command = refreshed["settlement_owed"]["command"]
    commit = slot_accounting.record_quota_slot_spend_from_preview

    def block_inflight_delete(preview, status, **kwargs):
        assert activate("stopped") == first
        with pytest.raises(ValueError, match="Goal settlement is in flight"):
            delete_stopped_goal(registry_path=shared, goal_id=cli.GOAL_ID, execute=True)
        assert activate("active") == first
        return {"ok": False, "execute": True, "appended": False, "goal_id": cli.GOAL_ID, "error_code": "aborted_for_test"}

    with monkeypatch.context() as patch:
        patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", block_inflight_delete)
        code, aborted = _execute(command, project, runtime, registry)
    assert code == 1 and aborted["error_code"] == "aborted_for_test", aborted
    assert cli._spend_run_count(runtime) == 0

    assert activate("stopped") == first
    deleted = delete_stopped_goal(registry_path=shared, goal_id=cli.GOAL_ID, execute=True)
    assert deleted["ok"], deleted
    with project_registry_transaction(registry, operation="recreate") as tx:
        payload = tx.payload_copy()
        assert not payload["goals"] and payload["goal_lifetimes"][cli.GOAL_ID] == 1
        payload["goals"].append(original)
        tx.commit(payload)
    second = activate("stopped")
    assert second[1] == 1 and second[0] != first[0]
    assert activate("active") == second

    def replay_with_refreshed_agent_gen(preview, status, **kwargs):
        # Even a re-read of membership cannot turn a prior Goal's ticket into
        # an admission for the successor.
        current = json.loads(registry.read_text())
        preview["expected_agent_generation"] = current["goal_agent_generations"][cli.GOAL_ID][cli.AGENT_ID]
        return commit(preview, status, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", replay_with_refreshed_agent_gen)
        code, result = _execute(command, project, runtime, registry)
    assert code == 1 and result["error_code"] == "stale_goal_authority", result
    assert cli._spend_run_count(runtime) == 0
    code, retry = _execute(command, project, runtime, registry)
    assert code == 1 and retry["error_code"] == "stale_goal_authority", retry
    assert cli._spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("missing", [False, True])
def test_duplicate_indexed_debit_cannot_certify_turn(tmp_path, provider, missing):
    from loopx.quota import goal_quota_with_spend_ledger

    project, runtime, registry = cli._write_fixture(tmp_path)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    assert _guard(project, runtime, registry)[0] == 0
    code, refresh = _refresh(
        project, runtime, registry, "--delivery-boundary", "in_flight_continuation"
    )
    assert code == 0
    command = refresh["settlement_owed"]["command"]
    assert _execute(command, project, runtime, registry)[0] == 0
    log = rollout_event_log_path(runtime, cli.GOAL_ID)
    index = log.parent / "runs" / "index.jsonl"
    original = index.read_bytes()
    debit, = [line for line in original.splitlines(keepends=True)
              if json.loads(line).get("classification") == "quota_slot_spent"]
    row = json.loads(debit)
    goal = {"id": cli.GOAL_ID, **(row.get("goal_ref") or {})}

    def slots():
        rows = list(map(json.loads, index.read_bytes().splitlines()))
        return goal_quota_with_spend_ledger(goal, rows, runs_dir=index.parent)["spent_slots"]

    assert slots() == 1
    if missing:
        log.write_bytes(b"".join(line for line in log.read_bytes().splitlines(keepends=True)
                                 if json.loads(line)["event_kind"] != "quota_spend"))
    retained = log.read_bytes()
    # The alias ledger still charges rows whose GoalRef is not an object.
    # Those rows may prevent confirmation but cannot establish ownership.
    assert "goal_ref" not in row
    malformed = json.dumps({**row, "goal_ref": None}).encode() + b"\n"
    for history in (original + debit, malformed + original, original + malformed):
        index.write_bytes(history)
        assert slots() == 2
        code, result = _execute(command, project, runtime, registry)
        assert code != 0 and result["ok"] is False
        assert "multiple index rows" in result["reason"]
        assert index.read_bytes() == history and log.read_bytes() == retained

    index.write_bytes(original)
    code, result = _execute(command, project, runtime, registry)
    assert code == 0 and result["appended"] is False
    assert index.read_bytes() == original and slots() == 1
    assert sum(row["event_kind"] == "quota_spend" for row in map(json.loads, log.read_bytes().splitlines())) == 1


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("path", ["direct", "cache"])
@pytest.mark.parametrize("removed", [cli.AGENT_ID, "other-agent"])
def test_spend_preview_after_agent_rejoin_before_planning(tmp_path, provider, path, removed):
    from loopx.quota import spend_quota_slot
    from loopx.status import collect_status

    project, runtime, registry = cli._write_fixture(tmp_path)
    members = [cli.AGENT_ID, "other-agent"]

    def cycle():
        _configure_membership(registry, [member for member in members if member != removed], 0)
        _configure_membership(registry, members, 2)

    def read():
        return collect_status(
            registry_path=registry, runtime_root_override=str(runtime), goal_id=cli.GOAL_ID,
            agent_lane_id=cli.AGENT_ID, limit=12, include_presentation_projections=False,
        )

    def command(*flags):
        return cli._run_cli(
            registry, runtime, "quota", "spend-slot", "--source", "controller",
            "--agent-id", cli.AGENT_ID, "--goal-id", cli.GOAL_ID, *flags, cwd=project,
        )

    _configure_membership(registry, members, 2)
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    original = json.loads(registry.read_bytes())["goals"][0]
    old = read()
    if path == "cache":
        assert command("--write-projection-cache")[1]["status_projection_cache"]["written"]
    cycle()
    assert json.loads(registry.read_bytes())["goals"][0] == original
    if path == "cache":
        code, reply = command("--use-projection-cache", "--execute")
        assert code == 0
        cache = reply["status_projection_cache"]
        assert cache["hit"] is (removed != cli.AGENT_ID)
        if removed == cli.AGENT_ID:
            assert cache["miss_reason"] == "goal_registry_changed"
    else:
        def spend(status):
            return spend_quota_slot(
                status, goal_id=cli.GOAL_ID, agent_id=cli.AGENT_ID, registry_path=registry,
                execute=True, source="controller", effect_ref="before-planning#quota_spend",
            )

        if removed == cli.AGENT_ID:
            for epoch in (1, 2):
                stale = spend(old)
                assert not stale["ok"] and stale["error_code"] == "stale_goal_authority"
                assert cli._spend_run_count(runtime) == 0
                old = read()
                assert old["run_history"]["goals"][0]["registry_agent_generations"] == {removed: epoch}
                if epoch == 1:
                    # True compares equal to 1 in Python. It is not a registry epoch.
                    malformed = json.loads(json.dumps(old))
                    malformed["run_history"]["goals"][0]["registry_agent_generations"][removed] = True
                    with pytest.raises(ValueError, match="invalid Agent generations"):
                        spend(malformed)
                    assert cli._spend_run_count(runtime) == 0
                    cycle()
        assert spend(old)["ok"]
        cycle()
        assert spend(old)["idempotent_replay"]
    assert cli._spend_run_count(runtime) == 1


@pytest.fixture(scope="module")
def shared_debit_checks():
    checks = []
    yield checks
    if os.environ.get("LOOPX_TEST_NATIVE_LEAN") == "1":
        assert checks
        model = (Path(__file__).resolve().parents[2] / "regression" / "CrashRecovery.lean").read_text()
        subprocess.run(["lean", "-DwarningAsError=true", "--stdin"], check=True, timeout=90,
                       input=model + "\nopen CrashRecovery.RefreshedDebit\n" + "\n".join(checks), text=True)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("winner", [0, 1])
def test_two_turns_share_last_slot(tmp_path, monkeypatch, capsys, provider, winner, shared_debit_checks):
    from loopx.control_plane.projects.registry_codec import project_registry_transaction

    project, runtime, registry = cli._write_fixture(tmp_path)
    config = json.loads(registry.read_text())
    config["goals"][0]["quota"]["allowed_slots"] = 1
    peers = [cli.AGENT_ID, "codex-peer"]
    config["goals"][0]["coordination"]["registered_agents"] = peers
    path = project / config["goals"][0]["state_file"]
    path.write_text(path.read_text() + "\n" + _row(cli.ALTERNATIVE_TODO_ID, extra="claimed_by=codex-peer"))
    registry.write_text(json.dumps(config))
    cli._initialize_fixture_authority(project, runtime, provider=provider)
    commands, identities = [], []
    for agent, turn, todo in zip(peers, ("turn-left", "turn-right"), (cli.TODO_ID, cli.ALTERNATIVE_TODO_ID)):
        with monkeypatch.context() as patch:
            patch.setattr(cli, "AGENT_ID", agent)
            patch.setattr(cli, "TODO_ID", todo)
            code, guard = _guard(project, runtime, registry, turn_id=turn)
            assert code == 0 and guard["decision"] == "run", guard
            patch.setattr(cli, "TURN_ID", turn)
            code, refreshed = _refresh(project, runtime, registry, "--delivery-boundary", "in_flight_continuation")
        assert code == 0, refreshed
        commands.append(refreshed["settlement_owed"]["command"])
        identities.append(refreshed["settlement_identity"])
    assert identities[0] != identities[1]
    loser = 1 - winner
    commit = slot_accounting.record_quota_slot_spend_from_preview

    code = _race_spend(monkeypatch, project, runtime, registry, shlex.split(commands[loser])[1:],
                       competitor=shlex.split(commands[winner])[1:])
    conflict = json.loads(capsys.readouterr().out)
    assert code == 1 and conflict["error_code"] == "index_digest_conflict", conflict
    runs = runtime / "goals" / cli.GOAL_ID / "runs"
    ops = ["Action.refresh", ".compete", ".commit"]

    def observe(expected):
        from loopx.quota import goal_quota_with_spend_ledger

        rows = [json.loads(line) for line in (runs / "index.jsonl").read_text().splitlines()]
        debits = [row["settlement_identity"] for row in rows if row["classification"] == "quota_slot_spent"]
        assert debits == [identities[i] for i in expected]
        goal = json.loads(registry.read_text())["goals"][0]
        spent = goal_quota_with_spend_ledger(goal, rows, runs_dir=runs)["spent_slots"]
        assert spent == len(expected)
        # Model the initially losing Turn. The other identity owns the competing row.
        own = debits.count(identities[loser])
        shared_debit_checks.append(
            f"example : (let s := [{', '.join(ops)}].foldl (run 1) {{}}\n"
            f"           (s.own, s.spent, s.revision)) = ({own}, {spent}, {len(debits)}) := by decide"
        )

    observe([winner])
    for i in (loser, winner, loser):
        code, result = _execute(commands[i], project, runtime, registry)
        assert code == int(i == loser) and not result["appended"], result
        if i == loser:
            ops.extend([".refresh", ".commit"])
        observe([winner])

    def configure(members):
        with project_registry_transaction(registry, operation="test_shared_limit") as tx:
            payload = tx.payload_copy()
            payload["goals"][0]["quota"]["allowed_slots"] = 2
            payload["goals"][0]["coordination"]["registered_agents"] = members
            assert tx.commit(payload)

    configure([peers[winner]])
    code, refused = _execute(commands[loser], project, runtime, registry)
    assert code == 1 and refused["error_code"] == "quota_agent_not_registered", refused
    ops.extend([".configure 2", ".membership false", ".refresh", ".commit"])
    observe([winner])
    configure(peers)

    def revoke_before_commit(preview, status, **kwargs):
        configure([peers[winner]])
        return commit(preview, status, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(slot_accounting, "record_quota_slot_spend_from_preview", revoke_before_commit)
        code, stale = _execute(commands[loser], project, runtime, registry)
    assert code == 1 and stale["error_code"] == "stale_goal_authority", stale
    ops.extend([".membership true", ".refresh", ".membership false", ".commit"])
    observe([winner])

    configure(peers)
    ops.append(".membership true")
    for i, appended in ((loser, True), (winner, False), (loser, False)):
        code, result = _execute(commands[i], project, runtime, registry)
        assert code == 0 and result["appended"] is appended, result
        assert result["settlement_identity"] == identities[i]
        if i == loser:
            ops.extend([".refresh", ".commit"])
        observe([winner, loser])
