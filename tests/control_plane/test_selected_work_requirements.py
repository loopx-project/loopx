"""Default heartbeat delivers current work and preserves progressive full Goal reads."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.testing.canary_harness import run_json_cli_result, write_fixture_registry
from loopx.control_plane.effect_runtime import effect_runtime_result, restart_effect_runtime
from loopx.control_plane.todos.active_state_todo_parser import parse_todo_source
from loopx.control_plane.todos.goal_todo_projection import retained_todo_summary_fields
from loopx.control_plane.turn_driver.codex_cli import _prompt
from loopx.control_plane.turn_driver.driver import build_loopx_turn_plan
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
from loopx.entrypoint import main as entrypoint_main

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _cleanup_effect_runtime_after_test(monkeypatch: pytest.MonkeyPatch):
    yield
    restart_effect_runtime(wait_for_exit=True)


def _run_in_process_cli(argv: list[str], *, env: dict[str, str] | None = None) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    saved_env: dict[str, str | None] = {}
    if env is not None:
        for key in ("LOOPX_REGISTRY", "LOOPX_CONTEXT_DELIVERY"):
            if key in env:
                saved_env[key] = os.environ.get(key)
                os.environ[key] = env[key]
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                code = int(entrypoint_main(argv))
            except SystemExit as exc:
                raw_code = exc.code
                code = 0 if raw_code is None else (int(raw_code) if isinstance(raw_code, int) else 1)
    finally:
        for key, prev in saved_env.items():
            if prev is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = prev
    return code, stdout.getvalue(), stderr.getvalue()


def _run_json_cli_fast(
    *args: str,
    registry_path: Path,
    runtime_root: Path,
    via_subprocess: bool = False,
) -> tuple[int, dict]:
    if via_subprocess:
        return run_json_cli_result(
            *args,
            registry_path=registry_path,
            runtime_root=runtime_root,
        )
    argv = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        *args,
    ]
    code, out, err = _run_in_process_cli(argv, env={"LOOPX_CONTEXT_DELIVERY": "off"})
    payload = json.loads(out) if out.strip() else {"raw_stdout": out, "raw_stderr": err}
    return code, payload


def _run_cli_tokens(
    tokens: list[str],
    *,
    env: dict[str, str] | None = None,
    via_subprocess: bool = False,
) -> subprocess.CompletedProcess[str]:
    if via_subprocess:
        return subprocess.run(tokens, cwd=REPO, env=env, capture_output=True, text=True, check=True)
    argv = tokens[1:] if tokens and Path(tokens[0]).name.startswith("loopx") else list(tokens)
    code, out, err = _run_in_process_cli(argv, env=env)
    proc = subprocess.CompletedProcess(tokens, code, out, err)
    proc.check_returncode()
    return proc


def test_selected_todo_refuses_unmigrated_source(tmp_path: Path) -> None:
    state = tmp_path / "state.md"
    state.write_text(
        "---\nstatus: active\n---\n# Goal\n## Agent Todo\n"
        "- [ ] Keep the selected task current.\n"
        "  <!-- loopx:todo todo_id=todo_current status=open task_class=advancement_task -->\n"
    )

    original = state.read_bytes()
    result = effect_runtime_result("work_item.context.project", {
        "required_reads": [{"source": "selected_todo", "command": "read-selected"}],
        "source_results": [], "selected_todo": {"todo_id": "todo_current"},
        "source_context": {"runtime_root": str(tmp_path / "runtime"), "goal_id": "goal-current"},
    })
    context = result["work_context"]
    assert context["complete"] is False
    assert context["failures"][0]["error_code"] == "context_source_unavailable"
    assert state.read_bytes() == original


@pytest.mark.parametrize("provider", ["legacy", "file", "sqlite"])
def test_inline_user_context_preserves_full_scoped_gates_without_granting_delivery(tmp_path, monkeypatch, provider):
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    gate_text = "Review the publication evidence. " * 35 + "Approval is required before publication."
    state_text = (
        "---\nstatus: active\n---\n# Goal\n## Objective\nInspect then publish an approved report.\n## Agent Todo\n"
        "- [ ] [P1] Inspect the report\n"
        "  <!-- loopx:todo todo_id=todo_inspect status=open task_class=advancement_task claimed_by=agent-a action_kind=inspect_report -->\n"
        "- [ ] [P0] Publish the report\n"
        "  <!-- loopx:todo todo_id=todo_publish status=open task_class=advancement_task claimed_by=agent-a action_kind=publish_report -->\n"
        "## User Todo\n- [ ] " + gate_text + "\n"
        "  <!-- loopx:todo todo_id=todo_gate role=user status=open task_class=user_gate blocks_agent=agent-a unblocks_todo_id=todo_publish -->\n"
        "- [ ] Decide the report format\n"
        "  <!-- loopx:todo todo_id=todo_user_action role=user status=open task_class=user_action bound_agent=agent-a -->\n"
        "- [ ] Peer-only approval\n"
        "  <!-- loopx:todo todo_id=todo_peer_gate role=user status=open task_class=user_gate blocks_agent=agent-b -->\n"
        "- [ ] Peer-only decision\n"
        "  <!-- loopx:todo todo_id=todo_peer_action role=user status=open task_class=user_action bound_agent=agent-b -->\n"
        "- [ ] Global evidence decision\n"
        "  <!-- loopx:todo todo_id=todo_global_action role=user status=open task_class=user_action goal_bound=true -->\n"
        "- [x] Completed approval\n"
        "  <!-- loopx:todo todo_id=todo_closed_gate role=user status=done task_class=user_gate blocks_agent=agent-a -->\n"
    )
    state.write_text(state_text)
    write_fixture_registry(project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id="requirements-goal", domain="software", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a", "agent-b"], quota_allowed_slots=None)
    if provider != "legacy":
        goal = json.loads(registry.read_text())["goals"][0]
        fields, _, _ = parse_todo_source(state_text, goal=goal, state_path=state)
        items = (retained_todo_summary_fields(fields["agent"], rollout_events=[])["agent_todos"]["items"]
            + retained_todo_summary_fields(fields["user"], rollout_events=[])["user_todos"]["items"])
        initialize_canonical_authority(runtime, "requirements-goal",
            build_todo_runtime_shadow_projection(goal_id="requirements-goal", todos=items, handoff_mode="soft_claim"),
            state_path=state, provider=provider)

    def guard(*extra, expected_exit=0):
        code, packet = _run_json_cli_fast("quota", "should-run", "--goal-id", "requirements-goal",
            "--agent-id", "agent-a",  *extra,
            registry_path=registry, runtime_root=runtime)
        assert code == expected_exit, json.dumps(packet, indent=2)
        return packet

    if provider == "legacy":
        refused = guard(expected_exit=1)
        assert refused["error_code"] == "canonical_authority_required"
        assert refused["decision_read_from_provider"] is False
        assert refused["should_run"] is False
        assert state.read_text() == state_text
        return

    # The old implementation performs inventory plus one whole-source read per
    # scoped User Todo. The optimized path must return identical exact bodies
    # from one read, without changing scope or canonical authority.
    from loopx.control_plane.work_items import context_readback
    original_read = context_readback.list_goal_todos
    expected_users = [original_read(registry_path=registry, runtime_root_arg=str(runtime),
        goal_id="requirements-goal", role="user", status="open", agent_id="agent-a",
        todo_id=todo)["todo"] for todo in ("todo_gate", "todo_user_action", "todo_global_action")]
    bounded = original_read(registry_path=registry, runtime_root_arg=str(runtime),
        goal_id="requirements-goal", role="user", status="open", agent_id="agent-a")
    assert bounded["todos"][0]["text"] != gate_text, "ordinary inventories remain bounded"
    reads = []

    def counted_read(**options):
        reads.append(options)
        return original_read(**options)

    monkeypatch.setattr(context_readback, "list_goal_todos", counted_read)
    direct = context_readback._user_context(registry_path=registry, runtime_root=runtime,
        goal_id="requirements-goal", agent_id="agent-a")
    assert direct["todos"] == expected_users
    assert len(reads) == 1, "scoped full User bodies need one canonical query, not N+1"
    assert direct["authority_read"]["decision_read_from_provider"] is True
    from loopx.control_plane.todos import goal_todo_projection
    typed_read = goal_todo_projection.project_todo_read

    def old_delivery(options):
        result = typed_read(options)
        if "payload" in result:
            result["payload"].pop("full_text", None)
        return result

    with monkeypatch.context() as patch:
        patch.setattr(goal_todo_projection, "project_todo_read", old_delivery)
        with pytest.raises(ValueError, match="unsupported by this runtime"):
            context_readback._user_context(registry_path=registry, runtime_root=runtime,
                goal_id="requirements-goal", agent_id="agent-a")

    packet = guard()
    channel = packet["interaction_contract"]["agent_channel"]
    users = channel["work_context"]["user_todos"]["todos"]
    assert {row["todo_id"] for row in users} == {"todo_gate", "todo_user_action", "todo_global_action"}
    gate = next(row for row in users if row["todo_id"] == "todo_gate")
    assert gate["text"] == gate_text
    assert gate["blocks_agent"] == "agent-a" and gate["unblocks_todo_id"] == "todo_publish"
    assert packet["requires_user_action"] is True
    assert packet["scoped_user_gate_fallback"]["selected_executable"]["todo_id"] == "todo_inspect"
    assert channel["work_context"]["complete"] is True
    assert state.read_text() == state_text
    # Canonical tasks still exist: the full Goal source must fail closed,
    # rather than silently substituting a Todo summary for missing intent.
    state.unlink()
    failed = guard(expected_exit=1)
    assert failed["ok"] is False
    assert failed["decision"] == "skip" and failed["should_run"] is False
    assert failed["diagnostic_code"] == "invalid_request"
    assert failed["reason"] == "Complete Goal source is required before host dispatch"
    assert "interaction_contract" not in failed
    assert "reference_file" not in failed
    state.write_text(state_text)
    assert guard()["interaction_contract"]["agent_channel"]["work_context"]["complete"] is True


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_current_work_requirements_reach_real_guard_and_host_without_display_loss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state's requirements.md"
    work = ("Repair the cursor boundary. " + "Preserve the existing query contract. " * 24 +
            "Acceptance: no missing or repeated boundary records; retain cancellation and add regression coverage.")
    goal_requirements = ("---\nstatus: active\n---\n# Goal\n## Objective\nDeliver a compatible query service.\n"
        "## Acceptance\n" + "Retain all query guarantees. " * 24 + "Do not omit records in any query mode.\n"
        "## Non-goals\nNo unrelated migration.\n## Stop Conditions\nStop before an unauthorized deployment.\n\n")
    state.write_text(goal_requirements +
        "## Agent Todo\n- [ ] [P2] Unrelated peer work must not replace the selected requirements.\n"
        "  <!-- loopx:todo todo_id=todo_peer_work status=open task_class=advancement_task claimed_by=agent-b -->\n"
        f"- [ ] [P1] {work}\n"
        "  <!-- loopx:todo todo_id=todo_cursor_work status=open task_class=advancement_task claimed_by=agent-a -->\n")
    write_fixture_registry(project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id="requirements-goal", domain="requirements", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a", "agent-b"], quota_allowed_slots=None)
    expected = "[P1] " + work
    goal = json.loads(registry.read_text())["goals"][0]
    fields, _archived, _sections = parse_todo_source(
        state.read_text(), goal=goal, state_path=state,
    )
    full_items = retained_todo_summary_fields(
        fields["agent"], rollout_events=[],
    )["agent_todos"]["items"]
    snapshot = build_todo_runtime_shadow_projection(
        goal_id="requirements-goal", todos=full_items, handoff_mode="soft_claim",
    )
    initialize_canonical_authority(
        runtime, "requirements-goal", snapshot, state_path=state, provider=provider,
    )
    state.write_text(
        goal_requirements + "## Agent Todo\n- [ ] Stale display: do only an easier check.\n",
    )
    cli_bin = Path(sys.executable).parent / "loopx"

    def guard(*extra: str) -> dict:
        code, packet = _run_json_cli_fast("--cli-bin", str(cli_bin),
            "quota", "should-run", "--goal-id", "requirements-goal",
            "--agent-id", "agent-a",  *extra,
            registry_path=registry, runtime_root=runtime)
        assert code == 0, json.dumps(packet, indent=2)
        assert packet["should_run"] is True, packet.get("reason")
        return packet

    envelope = guard()
    before = state.read_bytes()
    # Run the actual default product prompt's guard: no capture/envelope opt-in.
    code, generated = _run_json_cli_fast("heartbeat-prompt", "--goal-id", "requirements-goal",
        "--agent-id", "agent-a", "--codex-app", "--cli-bin", str(cli_bin),
        registry_path=registry, runtime_root=runtime)
    assert code == 0 and generated["ok"], generated
    body = generated["task_body"]
    assert "work_context" in body
    script = re.search(r"```sh\n(.*?)\n```", body, re.S).group(1)
    assert "--turn-envelope" not in script and "--decision-output-root" not in script
    env = {
        **os.environ,
        "LOOPX_REGISTRY": str(registry),
        "PYTHONPATH": str(REPO),
    }
    # Compare both revisions with read-only guards. The generated heartbeat
    # records the admission after those reads.
    full = guard()
    assert full["should_run"] is True, full.get("reason")
    channel = full["interaction_contract"]["agent_channel"]
    assert channel["required_reads"] == []
    assert "required_reads" not in full["interaction_contract"]["cli_channel"]
    context = channel["work_context"]
    assert context["complete"] and not context.get("failures", [])
    assert "progress/change, current blockers, next work, acceptance and stops" in context["instruction"]
    assert "unknown, not unchanged" in context["instruction"]
    assert "summaries cannot replace full requirements" in context["instruction"]
    reads = context["sources"]
    assert [read["source"] for read in reads] == ["goal_state", "selected_todo"]
    goal_read = next(read for read in reads if read["source"] == "goal_state")
    assert goal_requirements in goal_read["content"]["text"]
    assert "Stop before an unauthorized deployment." in goal_read["content"]["text"]
    goal_result = subprocess.run(shlex.split(goal_read["command"]), capture_output=True, text=True, check=True)
    assert goal_requirements in goal_result.stdout
    assert "Stop before an unauthorized deployment." in goal_result.stdout
    assert full["selected_todo"]["todo_id"] == "todo_cursor_work"
    assert full["selected_todo"]["text"] != expected  # Deliberately bounded hot view.
    assert "_context_text_sha256" not in full["selected_todo"]
    assert reads[-1]["content"]["todo"]["text"] == expected
    assert json.dumps(context).count(expected) == 1
    env_channel = envelope["interaction_contract"]["agent_channel"]
    assert env_channel["required_reads"] == channel["required_reads"]
    assert context["selected_todo_text_verified"] is True
    assert env_channel["work_context"] == context
    selected = envelope["selected_todo"]
    assert selected["todo_id"] == "todo_cursor_work"
    read = reads[-1]
    tokens = shlex.split(read["command"])
    assert tokens[:3] == [str(cli_bin), "--cli-bin", str(cli_bin)]
    assert tokens[tokens.index("--registry") + 1] == str(registry)
    assert tokens[tokens.index("--runtime-root") + 1] == str(runtime)
    assert tokens[tokens.index("--todo-id") + 1] == "todo_cursor_work"

    def read_detail(*, via_subprocess: bool = False) -> dict:
        result = _run_cli_tokens(tokens, env=env, via_subprocess=via_subprocess)
        return json.loads(result.stdout)

    detail = read_detail(via_subprocess=(provider == "sqlite"))
    assert detail["ok"] and detail["matched"] and detail["todo_count"] == 1
    assert detail["todo"]["text"] == expected
    assert not {"todos", "agent_todos", "user_todos"}.intersection(detail)
    assert json.dumps(detail).count(expected) == 1
    assert detail["todo"]["claimed_by"] == "agent-a"
    assert envelope["contract_binding"]["source_decision_hash"]
    assert envelope["contract_binding"]["content_hash"]
    assert state.read_bytes() == before

    plan = build_loopx_turn_plan(envelope, host="codex-cli", execution_mode="isolated-headless",
        turn_instance_id="requirements-synthetic-turn")
    request = build_loopx_turn_host_request(plan)
    assert read["command"] in _prompt(request)
    assert "work_context" in _prompt(request)
    authority = extract_turn_authority(request)
    auth_channel = authority["interaction_contract"]["agent_channel"]
    assert authority["selected_todo"]["todo_id"] == "todo_cursor_work"
    assert auth_channel["required_reads"] == channel["required_reads"]
    assert auth_channel["work_context"] == env_channel["work_context"]
    assert auth_channel["work_context"]["selected_todo_text_verified"] is True
    assert read["command"] in render_prompt(authority)

    # A fresh CLI process must recover current requirements from the same owner,
    # including a changed last condition, rather than reusing a cached summary.
    replacement = expected.replace("retain cancellation", "retain cancellation and timeout behavior")
    code, update = _run_json_cli_fast("todo", "update", "--goal-id", "requirements-goal",
        "--todo-id", "todo_cursor_work", "--agent-id", "agent-a", "--text", replacement,
        registry_path=registry, runtime_root=runtime)
    assert code == 0, json.dumps(update)
    assert read_detail()["todo"]["text"] == replacement
    fresh = guard()
    assert fresh["selected_todo"]["todo_id"] == "todo_cursor_work"
    fresh_reads = fresh["interaction_contract"]["agent_channel"]["work_context"]["sources"]
    assert fresh_reads[-1]["content"]["todo"]["text"] == replacement
    fresh_envelope = guard()
    fresh_plan = build_loopx_turn_plan(fresh_envelope, host="codex-cli", execution_mode="isolated-headless",
        turn_instance_id="requirements-next-turn")
    fresh_prompt = _prompt(build_loopx_turn_host_request(fresh_plan))
    assert replacement in fresh_prompt
    assert "unknown, not unchanged" in fresh_prompt
    result = subprocess.run(["sh", "-c", script.replace("<current_time_iso>", "requirements-default-wake")],
        cwd=REPO, env=env, capture_output=True, text=True, check=True)
    admitted = json.loads(result.stdout)
    assert admitted["heartbeat_receipt"]["closeout_required"] is True
    assert admitted["selected_todo"]["todo_id"] == fresh["selected_todo"]["todo_id"]
    delivered = admitted["interaction_contract"]["agent_channel"]["work_context"]
    assert delivered["selected_todo_text_verified"] is True
    assert delivered["sources"][-1]["content"]["todo"]["text"] == replacement
    assert delivered == fresh["interaction_contract"]["agent_channel"]["work_context"]
    # The old observation remains an observation, not a rewritten current brief.
    assert reads[-1]["content"]["todo"]["text"] == expected
    missing_tokens = ["todo_missing" if token == "todo_cursor_work" else token for token in tokens]
    missing = _run_cli_tokens(missing_tokens, env=env)
    assert json.loads(missing.stdout)["not_found"] is True
    # Source reads are fresh, not snapshots of the earlier guard. Failure is
    # visible to the host and must not be mistaken for successful consumption.
    state.write_text(state.read_text().replace("Do not omit records in any query mode.",
        "Do not omit records in any query mode, including archived queries."))
    current_goal = subprocess.run(shlex.split(goal_read["command"]), capture_output=True, text=True, check=True)
    assert "including archived queries." in current_goal.stdout
    saved = state.with_suffix(".saved")
    state.rename(saved)
    try:
        failed = subprocess.run(shlex.split(goal_read["command"]), capture_output=True, text=True)
        assert failed.returncode != 0 and not failed.stdout
    finally:
        saved.rename(state)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_selected_todo_body_change_between_selection_and_readback_blocks_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    """The exact selected-Todo read must reject a body changed after selection."""
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    original_text = "[P1] Preserve the selected query contract and its cancellation behavior."
    changed_text = original_text + " Do not run the stale selection."
    state.write_text(
        "---\nstatus: active\n---\n# Goal\n## Objective\nMaintain a query service.\n"
        "## Agent Todo\n- [ ] " + original_text + "\n"
        "  <!-- loopx:todo todo_id=todo_selected_work status=open task_class=advancement_task claimed_by=agent-a -->\n",
        encoding="utf-8",
    )
    write_fixture_registry(
        project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id="selected-race-goal", domain="requirements",
        adapter_kind="generic_project_goal_v0", state_file=str(state),
        registered_agents=["agent-a"], quota_allowed_slots=None,
    )
    goal = json.loads(registry.read_text())["goals"][0]
    fields, _archived, _sections = parse_todo_source(state.read_text(), goal=goal, state_path=state)
    full_items = retained_todo_summary_fields(fields["agent"], rollout_events=[])["agent_todos"]["items"]
    initialize_canonical_authority(
        runtime, "selected-race-goal",
        build_todo_runtime_shadow_projection(
            goal_id="selected-race-goal", todos=full_items, handoff_mode="soft_claim",
        ),
        state_path=state, provider=provider,
    )
    from loopx.control_plane.work_items import context_readback

    run_effect = context_readback.effect_runtime_result
    projected_request = {}
    changed = False

    def capture_projection(effect, request, **kwargs):
        nonlocal changed
        if effect == "work_item.context.project" and not changed:
            update_code, update = _run_json_cli_fast(
                "todo", "update", "--goal-id", "selected-race-goal",
                "--todo-id", "todo_selected_work", "--agent-id", "agent-a",
                "--text", changed_text, registry_path=registry, runtime_root=runtime,
            )
            assert update_code == 0, update
            changed = True
        if effect == "work_item.context.project":
            projected_request.update(request)
        return run_effect(effect, request, **kwargs)

    monkeypatch.setattr(context_readback, "effect_runtime_result", capture_projection)
    from loopx.cli import build_parser
    from loopx.cli_commands.quota import handle_quota_command
    from loopx.cli_rollout import append_cli_rollout_event

    args = build_parser().parse_args([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json",
        "quota", "should-run", "--context-delivery", "off",
        "--goal-id", "selected-race-goal", "--agent-id", "agent-a",
    ])
    packet: dict[str, object] = {}

    def capture_payload(payload, *_args):
        packet.update(payload)

    code = handle_quota_command(
        args, registry_path=registry, runtime_root_arg=str(runtime),
        print_payload=capture_payload, append_cli_rollout_event=append_cli_rollout_event,
    )
    assert code == 0, json.dumps(packet, indent=2)
    assert changed
    assert packet["selected_todo"]["todo_id"] == "todo_selected_work"
    selected_revision = projected_request["selected_todo"]["content_revision"]
    assert selected_revision
    current_code, current = _run_json_cli_fast(
        "todo", "list", "--goal-id", "selected-race-goal", "--todo-id", "todo_selected_work",
        registry_path=registry, runtime_root=runtime,
    )
    assert current_code == 0 and current["todo"]["text"] == changed_text, current
    channel = packet["interaction_contract"]["agent_channel"]
    assert channel["work_context"]["complete"] is False
    assert channel["delivery_allowed"] is False

@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_short_selected_todo_deduplicates_body_but_keeps_canonical_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    if provider == "sqlite":
        isolate_sqlite_runtime(tmp_path, monkeypatch)
    runtime, registry, state = tmp_path / "runtime", tmp_path / "registry.json", tmp_path / "state.md"
    text = "Keep the release note aligned with the verified behavior."
    note = "Stop before publication until the evidence is approved."
    state.write_text(
        "---\nstatus: active\n---\n# Goal\n## Objective\nVerify the release note.\n"
        "## Agent Todo\n- [ ] [P1] " + text + "\n"
        "  <!-- loopx:todo todo_id=todo_release_note status=open task_class=advancement_task claimed_by=agent-a -->\n"
    )
    write_fixture_registry(project=tmp_path, runtime_root=runtime, registry_path=registry,
        goal_id="requirements-goal", domain="software", adapter_kind="generic_project_goal_v0",
        state_file=str(state), registered_agents=["agent-a"], quota_allowed_slots=None)
    goal = json.loads(registry.read_text())["goals"][0]
    fields, _archived, _sections = parse_todo_source(state.read_text(), goal=goal, state_path=state)
    todos = retained_todo_summary_fields(fields["agent"], rollout_events=[])["agent_todos"]["items"]
    target = next(item for item in todos if item.get("todo_id") == "todo_release_note")
    target["note"] = note
    snapshot = build_todo_runtime_shadow_projection(
        goal_id="requirements-goal", todos=todos, handoff_mode="soft_claim")
    initialize_canonical_authority(runtime, "requirements-goal", snapshot,
        state_path=state, provider=provider)

    code, turn = _run_json_cli_fast("quota", "should-run", "--goal-id", "requirements-goal",
        "--agent-id", "agent-a",
        registry_path=registry, runtime_root=runtime)
    assert code == 0 and turn["ok"], turn
    turn_context = turn["interaction_contract"]["agent_channel"]["work_context"]
    assert turn_context["complete"] is True
    assert turn_context["selected_todo_ref"] == "selected_todo"
    turn_source = next(source for source in turn_context["sources"] if source["source"] == "selected_todo")
    assert turn_source["content"]["todo"]["note"] == note
    assert turn_source["content"]["authority_read"]["provider_revision"]
    assert json.dumps(turn_context).count(note) == 1

    code, generated = _run_json_cli_fast("heartbeat-prompt", "--goal-id", "requirements-goal",
        "--agent-id", "agent-a", "--codex-app", "--cli-bin", str(Path(sys.executable).parent / "loopx"),
        registry_path=registry, runtime_root=runtime)
    assert code == 0 and generated["ok"], generated
    script = re.search(r"```sh\n(.*?)\n```", generated["task_body"], re.S).group(1)
    env = {
        **os.environ,
        "LOOPX_REGISTRY": str(registry),
        "PYTHONPATH": str(REPO),
    }
    result = subprocess.run(["sh", "-c", script.replace("<current_time_iso>", "short-note-wake")],
        cwd=REPO, env=env, capture_output=True, text=True, check=True)
    full = json.loads(result.stdout)
    channel = full["interaction_contract"]["agent_channel"]
    context = channel["work_context"]
    assert context["complete"] is True
    assert context["selected_todo_ref"] == "selected_todo"
    assert channel["required_reads"] == []
    assert [read["source"] for read in context["sources"]] == ["goal_state", "selected_todo"]
    selected_source = next(source for source in context["sources"] if source["source"] == "selected_todo")
    source_todo = selected_source["content"]["todo"]
    assert source_todo.get("text") is None
    assert source_todo["note"] == note
    assert selected_source["content"]["authority_read"]["provider_revision"]
    assert json.dumps(context).count(note) == 1
