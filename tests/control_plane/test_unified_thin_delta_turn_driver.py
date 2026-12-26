"""Unified thin static-prefix turn driver, single-goal prompt stripping, and undeclared write-authorized execution."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
from pathlib import Path

import pytest

from loopx.configure_goal import configure_goal
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
from loopx.control_plane.turn_driver.decision_capture import prepare_turn_decision_capture
from loopx.control_plane.turn_driver.executor import build_loopx_turn_host_request
from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority, render_prompt
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)
from tests.control_plane.host_process_fixture import (
    assert_host_capture_readback,
    assert_host_task_context,
)
from tests.test_native_steward_private import finish, steward as steward  # noqa: F401


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="thin-delta-driver-rt-"):
        yield


def _fixture_module():
    path = Path(__file__).resolve().parents[2] / "examples/loopx-turn-codex-cli-e2e-smoke.py"
    spec = importlib.util.spec_from_file_location("unified_thin_turn_fixture", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_pinned_selection(command, selector, *, paginated=True):
    current = command
    data = bytearray()
    pin = command[command.index("--capture-sha256") + 1]
    for i in range(10):
        selectors = [current[j + 1] for j, key in enumerate(current) if key == "--select"]
        assert sorted(selectors) == (sorted(selector) if isinstance(selector, list) else [selector])
        assert current[current.index("--capture-sha256") + 1] == pin
        page = json.loads(subprocess.check_output(current, text=True))
        if i == 0:
            digest = page["selection_sha256"]
        else:
            assert current[current.index("--selection-sha256") + 1] == digest
        assert page["ok"] and page["sha256"] == pin and page["selection_sha256"] == digest
        assert page["offset"] == len(data)
        data.extend(page["content"].encode())
        if page["eof"]:
            break
        current = shlex.split(page["next_command"])
    assert (i > 0) == paginated
    assert page["eof"] and len(data) == page["total_bytes"]
    assert hashlib.sha256(data).hexdigest() == digest
    if isinstance(selector, list):
        return {row["pointer"]: row["value"] for row in json.loads(data)["selections"]}
    selected = json.loads(data)["selections"][0]
    assert selected["pointer"] == selector
    return selected["value"]


@pytest.mark.skipif(os.name != "posix", reason="native file delivery requires private storage")
def test_oversized_replan_opening_offloads_sections_under_budget_with_lossless_pinned_recovery(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    replan_context = {
        "schema_version": "replan_context_v0",
        "obligation_id": "replan-cutover",
        "evidence_count": 12,
        "evidence": [{"id": "e1", "summary": "核" * 18000}],
        "coverage_ledger": [{"id": "c1", "detail": "覆" * 5000}],
        "decision_followthrough": {"detail": "跟" * 4000},
    }
    candidates = [
        {"todo_id": "todo_first", "summary": "候" * 14000},
        {"todo_id": "todo_second", "summary": "选" * 14000},
    ]
    blocked_items = [{"todo_id": "todo_gate", "reason": "门" * 6000}]
    sources = [
        {"source": "turn_start_capability_hook", "ordering": "before_work", "content": {"status": "ok", "payload": "钩" * 8000}},
        {"source": "goal_state", "ordering": "before_work", "content": {"status": "loaded", "revision": 7, "text": "态" * 10000}},
    ]
    packet = {
        "turn_key": "replan-example",
        "detail_ref": {"context_read": "read original"},
        "task_context": {
            "autonomous_replan_obligation": {
                "required": True,
                "obligation_id": "replan-cutover",
                "replan_context": replan_context,
            },
            "capability_gate": {
                "schema_version": "capability_gate_v0",
                "runnable_count": 2,
                "runnable_candidates": candidates,
            },
            "blocked_priority_fallback": {
                "schema_version": "blocked_fallback_v0",
                "severity": "high",
                "blocked_items": blocked_items,
            },
            "interaction_contract": {"agent_channel": {"work_context": {"sources": sources}}},
        },
    }
    before = copy.deepcopy(packet)
    instructions = "Complete post-handoff replan before work.\n"
    full = instructions + "Turn request:\n" + json.dumps(packet, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    assert len(full.encode()) > 185000

    render = managed_session_model_delivery(
        root=tmp_path / "delivery",
        host="oar",
        native_session="agy-thread",
        session_id="test-session",
        identity={"goal_id": "g", "agent_id": "a"},
        policy={"type": "readOnly"},
        capture_id="replan-initial",
        epoch="start",
    )
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    assert render(instructions, packet, full) == full
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY")
    shown = render(instructions, packet, full)
    assert len(shown.encode()) <= 110000
    assert packet == before
    assert "next_command" in shown and "before" in shown

    wire = json.loads(shown.split("Turn request:\n", 1)[1])
    task = wire["task_context"]
    review = task["autonomous_replan_obligation"]["replan_context"]
    assert review["obligation_id"] == "replan-cutover"
    assert task["capability_gate"]["runnable_count"] == 2
    assert task["blocked_priority_fallback"]["severity"] == "high"
    assert "evidence" not in review and "runnable_candidates" not in task["capability_gate"]
    args = shlex.split(task.pop("read_before_work_command"))
    task.pop("read_instruction")
    selectors = [args[j + 1] for j, key in enumerate(args) if key == "--select"]
    recovered = _read_pinned_selection(args, selectors)
    assert len(recovered) == len(selectors) >= 2
    for pointer, value in recovered.items():
        parent = wire
        _, root, *path, field = pointer.split("/")
        assert root == "request"
        for key in path:
            parent = parent[int(key)] if isinstance(parent, list) else parent[key]
        parent["offloaded_fields"].remove(field)
        if not parent["offloaded_fields"]:
            del parent["offloaded_fields"]
        assert field not in parent
        parent[field] = value
    assert wire == before


@pytest.mark.skipif(os.name != "posix", reason="native file delivery requires private storage")
@pytest.mark.parametrize(("count", "gaps", "other"), [(34, 1, 0), (9, 2500, 110_000)])
def test_large_required_outcomes_stay_mandatory_and_recoverable_across_sessions(
    tmp_path, monkeypatch, count, gaps, other,
):
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    outcomes = [{"id": f"criterion-{n}", "objective": "核对" * 950, "revision": n}
                for n in range(count)]
    source = {"source": "goal_acceptance", "ordering": "before_work", "content": {
        "status": "loaded", "outcome_context": {"coverage_complete": False},
        "goal_acceptance_contract": {"goal_objective": "Do not publish.",
            "outcome_requirements": {"schema_version": "loopx_goal_outcomes_v0", "outcomes": outcomes,
                                     "revision": 8, "acceptance_gaps": ["still open" * gaps]}}}}
    packet = {"turn_key": "example", "detail_ref": {"context_read": "read original"},
        "task_context": {"selected_todo": {"todo_id": "one", "text": "x" * other},
        "interaction_contract": {"agent_channel": {"work_context": {"sources": [
            {"source": "selected_todo", "content": {"text": "Check status only."}}, source]}}}}}
    before = copy.deepcopy(packet)
    # Leave enough stable text for an unchanged delta to beat a fresh opening.
    instructions = "Use current work. " * 275 + "\n"
    full = instructions + "Turn request:\n" + json.dumps(packet, ensure_ascii=False,
        separators=(",", ":"), sort_keys=True)
    assert len(full.encode()) > 185000

    def deliver(host, *, epoch="start", capture="initial"):
        render = managed_session_model_delivery(root=tmp_path / "delivery", host=host,
            native_session="thread", session_id="member", identity={"goal_id": "g", "agent_id": "a"},
            policy={"type": "readOnly"}, capture_id=f"{host}-{epoch}-{capture}", epoch=epoch)
        return render(instructions, packet, full)

    for host, epoch in (("oar", "start"), ("codex", "start"), ("oar", "reset")):
        shown = deliver(host, epoch=epoch)
        assert len(shown.encode()) < 10_000 + other + 10 * gaps
        wire = json.loads(shown.split("Turn request:\n", 1)[1])
        sources = wire["task_context"]["interaction_contract"]["agent_channel"]["work_context"]["sources"]
        requirements = sources[1]["content"]["goal_acceptance_contract"]["outcome_requirements"]
        assert "outcomes" not in requirements and sources[1]["ordering"] == "before_work"
        args = shlex.split(requirements.pop("read_before_work_command"))
        assert args[args.index("--select") + 1] == (
            "/request/task_context/interaction_contract/agent_channel/work_context/sources/1/"
            "content/goal_acceptance_contract/outcome_requirements/outcomes")
        path = Path(args[args.index("--capture-file") + 1])
        digest = args[args.index("--capture-sha256") + 1]
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest
        assert json.loads(path.read_bytes())["request"] == before
        assert "Before work, read all outcomes" in requirements.pop("read_instruction")
        selector = args[args.index("--select") + 1]
        requirements["outcomes"] = (
            _read_pinned_selection(args, selector, paginated=count == 34)
            if (host, epoch) == ("oar", "start") else outcomes
        )
        assert packet == before == wire
        warm = deliver(host, epoch=epoch, capture="next")
        header, delta = warm.split("\n", 1)
        assert f"--select {selector}" in header and "Before work" in header
        assert json.loads(delta)["mode"] == "delta"
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    assert deliver("off") == full


@pytest.mark.skipif(os.name != "posix", reason="native file delivery requires private storage")
def test_managed_opening_recovers_only_the_index_from_the_current_quota_file(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    index = {
        "source": {"path": "goal.json", "sha256": "a" * 64},
        "coverage_confirmed": False, "read_before_dependent_work": True,
        "source_blocks": ["/work/selected"],
        "pointers": [f"/work/criteria/{item}/review/evidence" for item in range(2400)],
    }
    details = {"instruction": "Consult original evidence before dependent work.",
        **index["source"], "unread_context_index": index}
    packet = {"turn_key": "example", "detail_ref": {"context_read": "read original"},
        "task_context": {"goal_boundary": {"requires_parent_approval": ["publish"]},
            "context_details": details, "selected_todo": {"todo_id": "one", "text": "Stop before publishing."}}}
    instructions = "Use the selected Todo.\n"

    def deliver(n, *, epoch="start"):
        before = copy.deepcopy(packet)
        render = managed_session_model_delivery(root=tmp_path / "delivery", host="codex",
            native_session="thread", session_id="agent", identity={"goal_id": "g", "agent_id": "a"},
            policy={"type": "readOnly"}, capture_id=f"capture-{n}", epoch=epoch)
        full = instructions + "Turn request:\n" + json.dumps(packet, ensure_ascii=False,
            separators=(",", ":"), sort_keys=True)
        shown = render(instructions, packet, full)
        assert packet == before
        return full, shown

    def check_opening(n, epoch):
        full, shown = deliver(n, epoch=epoch)
        assert len(shown.encode()) < len(full.encode()) - 2000
        assert shown.startswith(instructions + "Turn request:\n")
        received = json.loads(shown.split("Turn request:\n", 1)[1])
        presented = received["task_context"]["context_details"]["unread_context_index"]
        assert "pointers" not in presented
        command = shlex.split(presented.pop("pointers_command"))
        selector = "/request/task_context/context_details/unread_context_index/pointers"
        assert command[command.index("--select") + 1] == selector
        presented["pointers"] = _read_pinned_selection(command, selector)
        assert received == packet
        return command

    first = check_opening(1, "start")
    _, warm = deliver(2)
    assert json.loads(warm.split("\n", 1)[1])["mode"] == "delta"
    index["pointers"][-1] = "/work/criteria/new/review/evidence"
    index["pointers"] = [f"/other/changed/{item}/check/evidence" for item in range(2400)]
    # Replacing most of the pointer list makes a delta more expensive than
    # the current indexed opening. Both paths must recover the new values.
    check_opening("changed", "start")
    reset = check_opening(3, "compacted")
    assert first != reset
    for i, unexpected in enumerate([{"future_gate": True}, {"coverage_confirmed": True},
            {"source": {"path": "other", "sha256": "b" * 64}}, {"pointers": [None]},
            {"pointers": ["/small"]}]):
        details["unread_context_index"] = {**index, **unexpected}
        full, shown = deliver(10 + i, epoch=f"unknown-{i}")
        assert full == shown
    details["unread_context_index"] = index
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    full, shown = deliver("off")
    assert full == shown


def test_thin_static_prefix_and_delta_offload_on_heavy_multisource_goal(tmp_path, monkeypatch):
    """A >250KB multi-source Goal compacts to <=8KB task_context with 100% static prefix and verified context-read."""
    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private capture context-read requires POSIX")
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=2)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"

    # Inflate ACTIVE_GOAL_STATE.md with >250 KB of realistic multi-section context + 25 backlog Todos.
    heavy_narrative = "\n".join(
        f"- [Section {idx:03d}] Durable architecture evidence block: " + ("context detail " * 12)
        for idx in range(1200)
    )
    extra_todos = "\n".join(
        f"- [ ] [P2] Backlog work item {idx:02d}: " + ("verification detail " * 15)
        + f"\n  <!-- loopx:todo todo_id=todo_heavy_backlog_{idx:02d} status=open task_class=advancement_task claimed_by={fixture.AGENT_ID} -->"
        for idx in range(25)
    )
    state.write_text(
        state.read_text(encoding="utf-8")
        + f"\n\n## Extended Context Archive\n\n{heavy_narrative}\n\n"
        + f"## Additional Backlog\n\n{extra_todos}\n",
        encoding="utf-8",
    )
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    code, plan1 = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "turn", "plan",
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "thin-turn-001", "--host", "generic-cli",
        "--iteration-context", "fresh", "--execution-mode", "isolated-headless",
        "--include-transaction-detail",
    ])
    assert code == 0, plan1

    # Baseline WITHOUT captured_decision -> full inline fallback (heavy >250 KB).
    inline_req = build_loopx_turn_host_request(copy.deepcopy(plan1))
    inline_auth = extract_turn_authority(inline_req)
    inline_prompt = render_prompt(inline_auth)
    inline_model = inline_auth["_model_input"]
    inline_task_bytes = len(json.dumps(inline_model["task_context"], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert inline_task_bytes > 250_000, f"expected heavy inline task_context >250KB, got {inline_task_bytes}"
    assert "offloaded_pointers" not in inline_model.get("detail_ref", {})
    assert inline_model["task_context"]["interaction_contract"]["agent_channel"]["work_context"]["sources"]

    # Captured Turn 1 -> thin <= 8 KB task_context + verified offloaded_pointers + section_digests + static prefix.
    captured_plan1 = prepare_turn_decision_capture(
        copy.deepcopy(plan1),
        journal_path=tmp_path / "t1" / "journal.json",
        decision=plan1["work_contract"],
        existing_journal=False,
    )
    req1 = build_loopx_turn_host_request(captured_plan1)
    auth1 = extract_turn_authority(req1)
    prompt1 = render_prompt(auth1)
    model1 = auth1["_model_input"]
    thin_task_bytes = len(json.dumps(model1["task_context"], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert thin_task_bytes <= 8192, f"expected thin task_context <=8192 bytes, got {thin_task_bytes}"
    assert len(prompt1) < len(inline_prompt) / 10

    # Check the hints at all three delivery sites against the live TS authoring contract.
    from loopx.control_plane.host_adapter_settlement import project_host_interaction
    from loopx.control_plane.turn_driver.codex_cli import prepare_codex_cli_input, prepare_codex_controller_input
    from loopx.control_plane.work_items.progress_result import ProgressResultClass

    guard = json.loads(project_host_interaction(json.dumps({"ok": True, "interaction_contract": {}})))
    vision = guard["interaction_contract"]["mcp_channel"]["vision_authoring"]
    worker_prompt, _ = prepare_codex_cli_input(req1)
    dispatch, _, assessment = prepare_codex_controller_input(req1)
    for entry in (inline_prompt, prompt1, worker_prompt, dispatch):
        assert "todo add/update/claim/complete" in entry
        assert "Leave the selected Todo" in entry
        assert "todo complete" in entry and "refresh-state" in entry
        assert "spend-slot" in entry and "scheduler ack/fail" in entry
    for delivered in (prompt1, worker_prompt, assessment):
        assert f"total <={vision['total_text_limit']}" in delivered
        patch = vision["fields"]["vision_patch"]
        assert f"last_patch_summary/replan_trigger_summary/dreaming_policy <={patch['last_patch_summary']}" in delivered
        retained = vision["path_delta"]["list_limits"]["retained"]
        assert f"retained/changed/stopped <={retained['max_items']} items of <={retained['max_item_chars']} units" in delivered
        assert " | ".join(choice.value for choice in ProgressResultClass) in delivered

    assert_host_task_context(model1, captured_plan1["work_contract"])
    assert_host_capture_readback(model1["detail_ref"], captured_plan1["detail_ref"])

    detail1 = model1["detail_ref"]
    pointers1 = detail1["offloaded_pointers"]
    digests1 = detail1["section_digests"]
    assert "/interaction_contract/agent_channel/work_context/sources" in pointers1
    assert "/agent_todo_summary" in pointers1
    assert "/user_todo_summary" in pointers1
    assert detail1["context_read_command"] == f"{detail1['context_read']} --select <pointer>"

    # Every offloaded pointer must resolve cleanly through the real `loopx quota context-read` CLI.
    base_reader = shlex.split(detail1["context_read"])
    for pointer in (
        "/interaction_contract/agent_channel/work_context/sources",
        "/agent_todo_summary",
        "/user_todo_summary",
    ):
        proc = subprocess.run([*base_reader, "--select", pointer], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, (pointer, proc.stdout, proc.stderr)
        page = json.loads(proc.stdout)
        assert page["sha256"] == detail1["captured_decision"]["sha256"]

    # Turn 2 with a distinct turn_instance_id must share a 100% byte-identical static cacheable prefix
    # (containing BOTH execution rules AND JSON output-schema rules, with ZERO volatile hashes/turn_keys).
    code2, plan2 = fixture._run_cli([
        "--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "turn", "plan",
        "--goal-id", fixture.GOAL_ID, "--agent-id", fixture.AGENT_ID,
        "--turn-instance-id", "thin-turn-002", "--host", "generic-cli",
        "--iteration-context", "fresh", "--execution-mode", "isolated-headless",
        "--include-transaction-detail",
    ])
    assert code2 == 0, plan2
    captured_plan2 = prepare_turn_decision_capture(
        copy.deepcopy(plan2),
        journal_path=tmp_path / "t2" / "journal.json",
        decision=plan2["work_contract"],
        existing_journal=False,
    )
    req2 = build_loopx_turn_host_request(captured_plan2)
    auth2 = extract_turn_authority(req2)
    prompt2 = render_prompt(auth2)

    # Compare the complete wire the managed adapter would actually submit.
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery

    def managed(authority, *, session="native-thread", epoch="before", policy="readOnly"):
        packet = authority["_model_input"]
        return render_prompt(authority, deliver_model_input=managed_session_model_delivery(
            root=tmp_path / "managed-context", host="codex", native_session=session,
            session_id="managed", epoch=epoch, identity=authority["_work_identity"],
            policy={"type": policy}, capture_id=packet["turn_key"]))

    assert managed(auth1) == prompt1
    warm = managed(auth2)
    assert len(warm.encode()) <= 6500 and len(warm.encode()) < len(prompt2.encode()) / 2, (
        f"expected compact warm delta <=6500B and <50% of cold {len(prompt2.encode())}B, got {len(warm.encode())}B"
    )
    recovery_guidance, warm_payload = warm.split("\n", 1)
    delta = json.loads(warm_payload)
    assert delta["continuity_basis"] == "captured_file"
    assert delta["mode"] == "delta"
    # The same CLI resolves current context without the preceding model turn.
    command = shlex.split(delta["recovery"]["command"])
    selection = subprocess.run(
        [*command, "--select", "/instructions", "--select", "/request/task_context",
         "--select", "/request/turn_key", "--select", "/request/detail_ref"],
        capture_output=True, text=True, check=True,
    )
    page = json.loads(selection.stdout)
    assert page["eof"]
    selected = {row["pointer"]: row["value"] for row in json.loads(page["content"])["selections"]}
    assert selected["/instructions"] == prompt2.split("Turn request:\n", 1)[0]
    assert selected["/request/task_context"] == auth2["_model_input"]["task_context"]
    assert selected["/request/turn_key"] == req2["turn_key"]
    recovered = selected["/request/detail_ref"]
    assert recovered == auth2["_model_input"]["detail_ref"]
    original_command = shlex.split(recovered["context_read"])
    original = subprocess.run([*original_command, "--select", "/selected_todo/todo_id"],
                              capture_output=True, text=True, check=True)
    original_page = json.loads(original.stdout)
    assert original_page["eof"]
    assert original_page["sha256"] == recovered["captured_decision"]["sha256"]
    [todo] = json.loads(original_page["content"])["selections"]
    assert todo["pointer"] == "/selected_todo/todo_id"
    assert todo["value"] == captured_plan2["work_contract"]["selected_todo"]["todo_id"]
    assert "/request/detail_ref" in recovery_guidance
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    assert managed(auth2) == prompt2
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY")
    assert managed(auth2, epoch="after") == prompt2
    assert managed(auth2, session="other-thread") == prompt2
    assert managed(auth2, policy="workspaceWrite") == prompt2

    prefix1, body1 = prompt1.split("\nTurn request:\n", 1)
    prefix2, body2 = prompt2.split("\nTurn request:\n", 1)
    assert prefix1 == prefix2
    assert "When finished, return only one JSON object" in prefix1
    assert "detail_ref.offloaded_pointers" in prefix1
    assert "detail_ref.section_digests" in prefix1
    assert re.search(r"sha256:[0-9a-f]{16,}", prefix1) is None
    assert "thin-turn-001" not in prefix1
    assert json.loads(body1)["turn_key"] != json.loads(body2)["turn_key"]
    assert auth2["_model_input"]["detail_ref"]["section_digests"] == digests1

    # Non-private capture file (0o644 on POSIX) MUST fail closed to full inline fallback
    # without context_read/offloaded_pointers, and restoring 0o600 restores identical thin parity.
    if os.name == "posix":
        import pathlib

        capture_path = pathlib.Path(detail1["captured_decision"]["path"])
        capture_path.chmod(0o644)
        try:
            fallback_auth = extract_turn_authority(req1)
            fallback_model = fallback_auth["_model_input"]
            assert "context_read" not in fallback_model.get("detail_ref", {})
            assert "offloaded_pointers" not in fallback_model.get("detail_ref", {})
            fallback_sources = fallback_model["task_context"]["interaction_contract"]["agent_channel"]["work_context"].get("sources")
            assert isinstance(fallback_sources, list) and len(fallback_sources) > 0
        finally:
            capture_path.chmod(0o600)
        restored_auth = extract_turn_authority(req1)
        assert restored_auth["_model_input"]["task_context"] == auth1["_model_input"]["task_context"]


def test_single_goal_managed_employee_prompt_strips_portfolio_evidence():
    """Single-Goal managed employee turns omit portfolio `Original conversation evidence (data):`; Steward turns keep it."""
    from types import SimpleNamespace

    from loopx.capabilities.native_chat.steward_turn_context import build_steward_turn_prompt

    host = SimpleNamespace(
        _governance_replan_context=lambda actor, authority: {},
        _steward_followup_context=lambda actor, sid, req, authority: {"followups": []},
    )
    authority = {
        "primary_action": "Execute focused work",
        "selected_todo": {"todo_id": "todo_1", "text": "Focused task"},
    }
    portfolio_context = {
        "schema_version": "manager_turn_context_v1",
        "goals": [{"goal_id": f"other-goal-{i}", "summary": "x" * 200} for i in range(10)],
    }

    single_goal_actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "g1",
        "agent_id": "a1",
        "session_id": "sess-1",
    }
    employee_prompt = build_steward_turn_prompt(
        host,
        actor=single_goal_actor,
        session_id="sess-1",
        request={"work_kind": "native_turn"},
        authority=authority,
        context=portfolio_context,
        report_work=False,
        governance_work=False,
        managed_turn_active=True,
        steward_advancement=False,
        report_context="",
    )
    assert "Original conversation evidence (data):" not in employee_prompt
    assert "manager_turn_context_v1" not in employee_prompt
    assert "other-goal-0" not in employee_prompt

    steward_actor = {
        "schema_version": "loopx_steward_managed_actor_v0",
        "goal_id": "loopx-manager",
        "agent_id": "steward",
        "session_id": "sess-mgr",
    }
    steward_prompt = build_steward_turn_prompt(
        host,
        actor=steward_actor,
        session_id="sess-mgr",
        request={"work_kind": "native_turn"},
        authority=authority,
        context=portfolio_context,
        report_work=False,
        governance_work=False,
        managed_turn_active=False,
        steward_advancement=True,
        report_context="",
    )
    assert "Original conversation evidence (data):" in steward_prompt
    assert "manager_turn_context_v1" in steward_prompt


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("result_kind", ["validated_progress", "validated_completion", "missing_evidence"])
def test_managed_ordinary_todo_settles_once_under_attached_quota_policy(
    steward, tmp_path, monkeypatch, provider, result_kind
):
    """The Agent decides whether the bounded outcome is met. Only Core commits it."""
    from tests.test_native_steward_turn_host import cli, managed_fixture

    candidate = {
        "result_kind": "validated_completion" if result_kind == "missing_evidence" else result_kind,
        "classification": "implementation",
        "summary": "Implemented bounded progress on undeclared task.",
        "next_action": "Continue verification in next step.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "Goal route unchanged.",
        "work_evidence": ["artifact:updated-module"],
        "validation_evidence": ["check:targeted-unit-tests"],
    }
    if result_kind == "missing_evidence":
        candidate.pop("work_evidence")
    elif result_kind == "validated_completion":
        candidate.update(summary="Verified the required readiness signal.", next_action="Reassess remaining Goal work.",
                         delivery_batch_scale="single_surface",
                         work_evidence=["Read managed-source.txt and confirmed the required ready signal."])
        candidate.pop("validation_evidence")
    service, session, actor, todo_id, _observation, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider=provider, validator=False, candidate=candidate
    )
    _store, runtime, *_ = steward
    # Grant checkpointed whole-workspace write authority on this Goal.
    configured = configure_goal(
        registry_path=runtime.registry_path,
        goal_id=actor["goal_id"],
        write_scope=["**"],
        boundary_authority_scopes=["**"],
        boundary_authority_source="goal_creation_review",
        boundary_authority_decision_id="test-write-approval",
        boundary_authority_recorded_at="2026-01-01T00:00:00Z",
        execute=True,
    )
    assert configured["ok"], configured

    target = ("--goal-id", actor["goal_id"], "--agent-id", actor["agent_id"])

    def attached_quota():
        return cli(runtime, "quota", "should-run", *target, "--dry-run", "--context-delivery", "off")

    sibling = cli(runtime, "todo", "add", "--goal-id", actor["goal_id"], "--role", "agent",
                  "--text", "Verify the independent export result.", "--claimed-by", actor["agent_id"],
                  "--priority", "P2", "--action-kind", "validate", "--execute")
    before = attached_quota()
    assert before["should_run"], before
    assert before["agent_todo_summary"]["open_count"] >= 1
    start = capture.stat().st_size
    accepted, created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id=f"undeclared-{result_kind}",
        todo_id=todo_id,
    )
    assert created
    finished = finish(runtime, accepted)
    native = finished["response"]["native_loopx"]
    calls = [json.loads(line) for line in capture.read_bytes()[start:].splitlines()]
    starts = [call["params"] for call in calls if call["method"] == "turn/start"]
    assert len(starts) == 1
    assert starts[0]["sandboxPolicy"]["type"] == "workspaceWrite"
    prompt_text = starts[0]["input"][0]["text"]
    assert "Return result_kind=wait" not in prompt_text
    assert "Original conversation evidence (data):" not in prompt_text
    assert "create_successor" not in prompt_text and "settle_no_followup" not in prompt_text
    assert "validated_progress" in prompt_text and "next_action" in prompt_text

    todo = cli(runtime, "todo", "list", *target, "--todo-id", todo_id)["todo"]
    complete = result_kind == "validated_completion"
    assert todo["status"] == ("done" if complete else "open"), native
    assert bool(todo["done"]) is complete
    assert "No command is required" in prompt_text and "work_evidence" in prompt_text
    assert "validated_progress | validated_completion |" in prompt_text
    assert "Do not run todo complete" in prompt_text
    assert "An open Goal or scale target does not expand this Todo" in prompt_text
    if result_kind == "missing_evidence":
        assert native["status"] != "committed" and not native["effects"]["quota_spent"]
        return
    assert native["status"] == "committed" and native["result_kind"] == result_kind, native
    assert native["effects"]["host_invoked"] and native["effects"]["quota_spent"]
    assert native["quota_slot_spend_count"] == 1
    assert native["validation"]["validator_kind"] == (
        "todo_lifecycle" if complete else "undeclared_progress_boundary"
    )
    recorded = capture.read_bytes()
    replay, created = service.submit(session["session_id"], agent_id=actor["agent_id"],
                                     operation_id=f"undeclared-{result_kind}", todo_id=todo_id)
    assert not created and replay["turn_id"] == finished["turn_id"] and recorded == capture.read_bytes()
    after = attached_quota()
    assert after["agent_todo_summary"]["open_count"] == before["agent_todo_summary"]["open_count"] - int(complete)
    if complete:
        assert after["selected_todo"]["todo_id"] == sibling["todo_id"]


def test_shared_execution_prompt_rules_single_owner_across_turn_driver_and_heartbeat():
    """host_candidate, codex_cli, and heartbeat/rules share canonical rules from quota.execution_prompt_rules."""
    from loopx.control_plane.heartbeat import rules as heartbeat_rules
    from loopx.control_plane.quota import execution_prompt_rules as canonical_rules
    from loopx.control_plane.turn_driver import codex_cli, host_candidate

    assert host_candidate.TURN_EXECUTION_BOUNDARY_RULE is canonical_rules.TURN_EXECUTION_BOUNDARY_RULE
    assert host_candidate.WORKFLOW_SKILLS_ROUTING_RULE is canonical_rules.WORKFLOW_SKILLS_ROUTING_RULE
    assert codex_cli.WORKFLOW_SKILLS_ROUTING_RULE is canonical_rules.WORKFLOW_SKILLS_ROUTING_RULE
    assert host_candidate.GOAL_ACCEPTANCE_READ_RULE is canonical_rules.GOAL_ACCEPTANCE_READ_RULE
    assert host_candidate.HOST_RESULT_VISION_DELTA_GUIDANCE is canonical_rules.HOST_RESULT_VISION_DELTA_GUIDANCE
    assert (
        host_candidate.PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE
        is canonical_rules.PUBLIC_SAFE_HOST_RESULT_EVIDENCE_GUIDANCE
    )
    assert host_candidate.captured_context_read_instruction is canonical_rules.captured_context_read_instruction
    assert host_candidate.ordinary_work_segment_instruction is canonical_rules.ordinary_work_segment_instruction
    assert host_candidate.replan_prompt_instruction is canonical_rules.replan_prompt_instruction
    assert host_candidate.goal_acceptance_prompt_instruction is canonical_rules.goal_acceptance_prompt_instruction

    assert codex_cli.build_codex_material_result_instructions is canonical_rules.build_codex_material_result_instructions
    material = codex_cli.build_codex_material_result_instructions({"replan_admitted": True})
    assert canonical_rules.AUTONOMOUS_REPLAN_SUCCESSOR_RULE in material
    assert canonical_rules.PROGRESS_OBSERVATION_RULE in material
    structured = canonical_rules.build_structured_result_schema_rules(
        allow_completion=True, has_execution_profile=True,
    )
    assert canonical_rules.AUTONOMOUS_REPLAN_SUCCESSOR_RULE in structured
    assert canonical_rules.PROGRESS_OBSERVATION_RULE in structured
    for instructions in (" ".join(material), structured):
        assert canonical_rules.SELECTED_TODO_RESULT_RULE in instructions
        assert "success_bar" not in instructions and "non_goals" not in instructions
        assert "preserve durable vision_patch fields, including acceptance_summary" in instructions
        assert "path_delta_mode=material_replan" in instructions
        assert "vision_unchanged_reason" in instructions
    assert "delivery_outcome=outcome_gap" in canonical_rules.PROGRESS_OBSERVATION_RULE
    for field in ("result_class=blocked", "work_item_id", "blocker_id", "evidence_ids"):
        assert field in canonical_rules.PROGRESS_OBSERVATION_RULE
    assert canonical_rules.SHARED_PUBLIC_SAFE_EVIDENCE_SHORT_RULE in heartbeat_rules.HOST_LOOP_SAFETY_RULE
    assert canonical_rules.SHARED_GATE_INDEPENDENT_WORK_RULE in heartbeat_rules.HOST_LOOP_SAFETY_RULE


def test_turn_mode_allows_loopx_cli_state_autonomy_aligned_with_quota_mode():
    from loopx.control_plane.quota.execution_prompt_rules import (
        OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE,
        outer_executor_effect_boundary_rule,
    )

    assert "Do not write LoopX state" not in OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE
    assert "aligned with loopx quota mode" in OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE
    assert "todo add/update/claim/complete" in OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE
    assert "the outer Turn executor" in OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE
    adapter_rule = outer_executor_effect_boundary_rule("the adapter")
    assert "Do not write LoopX state" not in adapter_rule
    assert "the adapter" in adapter_rule


def test_completion_requires_original_managed_grant_and_current_task_basis(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.command_validation import CanonicalTurnTaskValidation

    core = CanonicalTurnTaskValidation(registry_path=tmp_path, runtime_root=tmp_path,
        goal_id="g1", agent_id="a1", workspace=tmp_path)
    todo = {"todo_id": "todo_alpha"}
    basis = {**todo, "role": "agent", "task_basis_sha256": "a" * 64,
             "plan": {**todo, "state": "unbound", "reason": "no_declaration"}}
    core.validation_basis = basis
    fresh = dict(basis)
    monkeypatch.setattr(core, "read_source", lambda *a, **kw: fresh)
    plan = {"turn_envelope": {"action": {"selected_todo": todo}}}
    result = {"result_kind": "validated_completion", "work_evidence": ["check:result"],
              "delivery_outcome": "outcome_progress"}
    validate = core.build_validator(recheck_admission=lambda: None)
    core.allow_undeclared_progress = True
    assert validate(plan, result)["status"] == "failed"  # Standalone or resumed progress fallback.
    core.bind_managed_access(writable=True)
    assert validate(plan, result)["status"] == "passed"
    assert core.build_validator()(plan, result)["status"] == "failed"
    for change in ({"work_evidence": []}, {"delivery_outcome": "outcome_gap"}):
        assert validate(plan, {**result, **change})["status"] == "failed"
    for digest in (None, "b" * 64):
        fresh["task_basis_sha256"] = digest
        assert validate(plan, result)["status"] == "failed"
    core.bind_managed_access(writable=False)
    assert not core.allows_completion and core.observation_only


def test_recheck_observation_allows_model_todo_lifecycle_updates_when_write_authorized(tmp_path):
    from loopx.control_plane.turn_driver.command_validation import CanonicalTurnTaskValidation

    base_source = {
        "todo_id": "todo_alpha",
        "role": "agent",
        "text": "Complete authorized deliverable",
        "status": "open",
        "done": False,
        "updated_at": "2026-12-11T00:00:00Z",
        "completion_validation_required": False,
        "completion_validation_sha256": None,
        "task_repository": None,
        "plan": {
            "todo_id": "todo_alpha",
            "state": "unbound",
            "source": None,
            "reason": "no_declaration",
            "effects": [],
            "canonical_done": False,
        },
    }

    # 1) Write-authorized undeclared turn: model-driven Todo lifecycle, priority
    # prefix (`[P0]` -> `[P2]`), and progress wording updates are permitted.
    turn = CanonicalTurnTaskValidation(registry_path=tmp_path, runtime_root=tmp_path,
        goal_id="g1", agent_id="a1", workspace=tmp_path)
    turn.validation_basis = dict(base_source)
    turn.allow_undeclared_progress = True
    mutated_lifecycle = {
        **base_source,
        "text": "[P2] Complete authorized deliverable (awaiting PR review)",
        "status": "done",
        "done": True,
        "done_at": "2026-12-11T00:05:00Z",
        "updated_at": "2026-12-11T00:05:00Z",
        "notes": "Completed via loopx todo done",
    }
    turn.read_source = lambda todo_id, allow_observation=False: dict(mutated_lifecycle)  # type: ignore[method-assign]
    turn.recheck_observation()

    # 2) Write-authorized undeclared turn: tampering with task identity, role,
    # repository scope, or acceptance plan still fails closed.
    for tampered in (
        {**base_source, "role": "user"},
        {**base_source, "task_repository": "git:github.com/other/repo"},
        {**base_source, "completion_validation_required": True},
        {**base_source, "plan": {**base_source["plan"], "state": "ready"}},
    ):
        turn.read_source = lambda todo_id, allow_observation=False, row=tampered: dict(row)  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="the observed original task or its acceptance changed"):
            turn.recheck_observation()

    # 3) Read-only observation turn (allow_undeclared_progress=False): any text or lifecycle change still fails closed.
    readonly_turn = CanonicalTurnTaskValidation(registry_path=tmp_path, runtime_root=tmp_path,
        goal_id="g1", agent_id="a1", workspace=tmp_path)
    readonly_turn.validation_basis = dict(base_source)
    readonly_turn.allow_undeclared_progress = False
    for mutated in ({**base_source, "text": "[P2] Complete authorized deliverable"}, mutated_lifecycle):
        readonly_turn.read_source = lambda todo_id, allow_observation=False, row=mutated: dict(row)  # type: ignore[method-assign]
        with pytest.raises(ValueError, match="the observed original task or its acceptance changed"):
            readonly_turn.recheck_observation()


def test_advance_idle_session_wakes_for_pending_delegation_when_multi_choice_exhausted(monkeypatch):
    from types import SimpleNamespace
    import loopx.capabilities.native_chat.managed_goal_continuation as mgc
    import loopx.capabilities.native_chat.managed_history as mh
    import loopx.capabilities.native_chat.managed_progress as mp
    import loopx.capabilities.native_chat.managed_route as mr
    import loopx.control_plane.quota.live_decision_turn_reads as ldtr

    actor = {"goal_id": "g1", "agent_id": "a1", "session_id": "s1", "workspace_path": "."}
    session_row = {"session_id": "s1", "continue_goal": True, "last_activity_at": "2026-12-19T06:15:51Z"}
    todo_ids = [f"todo_{i:024x}" for i in (1, 2, 3)]
    guard = {
        "should_run": True,
        "effective_action": "normal_run",
        "selected_todo": {"todo_id": todo_ids[0], "task_class": "advancement_task", "claimed_by": "a1"},
        "automation_cadence_readback": {"eligibility": {"eligible_now": True}},
    }
    todos = [
        {
            "todo_id": tid,
            "status": "open",
            "task_class": "advancement_task",
            "claimed_by": "a1",
            "priority": "P1",
            "content_revision": f"crev-{idx}",
            "action_kind": "implement",
        }
        for idx, tid in enumerate(todo_ids, 1)
    ]

    store = SimpleNamespace(load_session=lambda _sid: dict(session_row))
    controller = SimpleNamespace(_managed_continuation_checks={})
    service = SimpleNamespace(store=store, controller=controller)

    monkeypatch.setattr(mp, "settle_idle_progress", lambda *_a, **_kw: False)
    monkeypatch.setattr(mp, "settle_displaced_progress", lambda *_a, **_kw: False)
    monkeypatch.setattr(mgc, "check_continuation", lambda _svc, act, *_a, **_kw: (act, guard))
    monkeypatch.setattr(mgc, "cold_writer_busy", lambda *_a, **_kw: False)
    monkeypatch.setattr(mgc, "native_agent_todos", lambda *_a, **_kw: list(todos))
    monkeypatch.setattr(mgc, "recent_automatic_turns", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        mh,
        "managed_history",
        lambda *_a, **_kw: SimpleNamespace(earlier_choices=lambda *_x, **_y: []),
    )
    monkeypatch.setattr(mr, "persisted_revisions", lambda _s, _c, _a, revs, **_kw: dict(revs))
    monkeypatch.setattr(mgc, "held_choice_ids", lambda *_a, **_kw: {todo_ids[2]})
    monkeypatch.setattr(mgc, "action_portfolio_requires_explicit_selection", lambda _g: True)
    monkeypatch.setattr(mgc, "_resolve_managed_advancement_operation_id", lambda *_a, **_kw: "advancement.ok")
    monkeypatch.setattr(mgc, "_next_advancement", lambda *_a, **_kw: None)

    submitted: list[dict[str, object]] = []
    monkeypatch.setattr(
        mgc,
        "_submit_idle_replan",
        lambda _svc, _act, *, observed=None, evidence=None: submitted.append(
            {"observed": observed, "evidence": evidence}
        )
        or {"turn_id": "t_replan"},
    )

    # Without a pending delegation, an exhausted multi-Todo choice still returns None cleanly.
    monkeypatch.setattr(ldtr, "pending_delegation_revision", lambda *_a, **_kw: None)
    assert mgc.advance_idle_session(service, dict(actor)) is None
    assert submitted == []

    # With a pending incoming delegation alongside a held wait, advance_idle_session dispatches intake replan.
    monkeypatch.setattr(ldtr, "pending_delegation_revision", lambda *_a, **_kw: "rev-123:1")
    result = mgc.advance_idle_session(service, dict(actor))
    assert result == {"turn_id": "t_replan"}
    assert len(submitted) == 1
    assert submitted[0]["observed"] == "2026-12-19T06:15:51Z"
    evidence = submitted[0]["evidence"]
    assert isinstance(evidence, dict) and evidence["frontier_revision"] == "rev-123:1"
    assert isinstance(evidence.get("held_advancement_digest"), str) and evidence["held_advancement_digest"]


def test_ensure_turn_codex_workflow_skills_materializes_and_guards_symlinks(tmp_path):
    from loopx.workflow_skill_install import ensure_turn_codex_workflow_skills
    from loopx.skill_install_readback import PACKAGED_HOST_SKILL_IDS

    # 1) Missing CODEX_HOME is not created unexpectedly.
    missing_home = tmp_path / "nonexistent-codex-home"
    skipped = ensure_turn_codex_workflow_skills(missing_home)
    assert skipped["status"] == "skipped_missing_home"
    assert not missing_home.exists()

    # 2) Writable CODEX_HOME gets loopx-project and packaged workflow skills installed, then is idempotent.
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    first = ensure_turn_codex_workflow_skills(codex_home)
    assert first["ok"] is True
    assert first["status"] == "installed"
    for skill_id in PACKAGED_HOST_SKILL_IDS:
        assert (codex_home / "skills" / skill_id / "SKILL.md").is_file()

    second = ensure_turn_codex_workflow_skills(codex_home)
    assert second["ok"] is True
    assert second["status"] == "already_loaded"

    # The generated entry routes a managed session to the Kernel. It can go
    # missing independently of all the packaged workflow directories.
    entry = codex_home / "skills" / "loopx" / "SKILL.md"
    original = entry.read_bytes()
    entry.unlink()
    (entry.parent / "notes.md").write_text("custom")
    recovered = ensure_turn_codex_workflow_skills(codex_home)
    assert recovered["status"] == "installed"
    assert recovered["missing_skill_ids"] == ["loopx"]
    assert "loopx" in recovered["installed_skill_ids"]
    assert entry.read_bytes() == original
    assert (entry.parent / "notes.md").read_text() == "custom"
    entry.unlink()
    entry.mkdir()
    refused = ensure_turn_codex_workflow_skills(codex_home)
    assert refused["status"] == "repair_required" and refused["incomplete_skill_ids"] == ["loopx"]
    assert entry.is_dir()

    # 3) Symlinked skills/ directory is refused without following symlinks.
    symlink_home = tmp_path / ".codex-symlink"
    symlink_home.mkdir()
    external_target = tmp_path / "external-skills"
    external_target.mkdir()
    (symlink_home / "skills").symlink_to(external_target)
    refused = ensure_turn_codex_workflow_skills(symlink_home)
    assert refused["ok"] is False
    assert refused["status"] == "skipped_symlink_skills_dir"
    assert not (external_target / "loopx-project").exists()


def test_workflow_repair_is_independent_of_custom_or_blocked_entry(tmp_path):
    from loopx.workflow_skill_install import ensure_turn_codex_workflow_skills

    entry = tmp_path / "skills" / "loopx" / "SKILL.md"
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"---\nname: loopx\ndescription: custom\n---\n# Custom\n")
    custom = entry.read_bytes()
    sibling = tmp_path / "skills" / "loopx-project" / "SKILL.md"
    assert ensure_turn_codex_workflow_skills(tmp_path)["ok"]
    assert entry.read_bytes() == custom and sibling.is_file()
    entry.unlink()
    entry.mkdir()
    sibling.unlink()
    partial = ensure_turn_codex_workflow_skills(tmp_path)
    assert partial["incomplete_skill_ids"] == ["loopx"]
    assert entry.is_dir() and sibling.is_file()
    entry.rmdir()
    outside = tmp_path / "other"
    outside.mkdir()
    (entry.parent / "agents").symlink_to(outside, target_is_directory=True)
    assert ensure_turn_codex_workflow_skills(tmp_path)["ok"]
    assert entry.is_file() and not list(outside.iterdir())


def test_ensure_turn_codex_workflow_skills_preserves_customized_directories_on_backfill_and_resume(
    tmp_path,
):
    """Backfilling one missing packaged skill must preserve existing customized skills byte-for-byte."""
    import shutil

    from loopx.workflow_skill_install import ensure_turn_codex_workflow_skills
    from loopx.skill_install_readback import PACKAGED_HOST_SKILL_IDS
    from loopx.workflow_skill_install import workflow_skill_install

    codex_home = tmp_path / ".codex-mixed"
    codex_home.mkdir()
    assert ensure_turn_codex_workflow_skills(codex_home)["ok"] is True

    # Customize an existing packaged skill and add a companion file, plus a custom user skill.
    custom_skill_dir = codex_home / "skills" / "loopx-project"
    custom_skill_bytes = b"---\nname: loopx-project\ndescription: custom override\n---\n# Custom\n"
    companion_bytes = b"owner companion notes\n"
    (custom_skill_dir / "SKILL.md").write_bytes(custom_skill_bytes)
    (custom_skill_dir / "companion.md").write_bytes(companion_bytes)
    extra_user_skill = codex_home / "skills" / "my-private-skill" / "SKILL.md"
    extra_user_skill.parent.mkdir(parents=True)
    extra_user_skill.write_bytes(b"# My skill\n")

    # Remove one packaged skill to trigger automatic backfill on Turn start.
    missing_id = next(sid for sid in PACKAGED_HOST_SKILL_IDS if sid != "loopx-project")
    shutil.rmtree(codex_home / "skills" / missing_id)
    assert not (codex_home / "skills" / missing_id).exists()

    # Automatic backfill (start) and subsequent idempotent call (resume) add only the missing skill.
    start_res = ensure_turn_codex_workflow_skills(codex_home)
    assert start_res["ok"] is True
    assert start_res["status"] == "installed"
    assert (codex_home / "skills" / missing_id / "SKILL.md").is_file()
    assert (custom_skill_dir / "SKILL.md").read_bytes() == custom_skill_bytes
    assert (custom_skill_dir / "companion.md").read_bytes() == companion_bytes
    assert extra_user_skill.read_bytes() == b"# My skill\n"

    resume_res = ensure_turn_codex_workflow_skills(codex_home)
    assert resume_res["ok"] is True
    assert resume_res["status"] == "already_loaded"
    assert (custom_skill_dir / "SKILL.md").read_bytes() == custom_skill_bytes
    assert (custom_skill_dir / "companion.md").read_bytes() == companion_bytes

    # Explicit installer upgrade (preserve_existing=False) retains full replacement semantics.
    explicit = workflow_skill_install(skills_dir=codex_home / "skills", execute=True)
    assert explicit["ok"] is True
    assert (custom_skill_dir / "SKILL.md").read_bytes() != custom_skill_bytes
    assert not (custom_skill_dir / "companion.md").exists()


def test_ensure_turn_codex_workflow_skills_repairs_half_installed_dir_and_surfaces_unsafe_incomplete(
    tmp_path,
):
    """An existing regular skill dir missing SKILL.md is safely backfilled while companion files survive."""
    from loopx.workflow_skill_install import ensure_turn_codex_workflow_skills
    from loopx.skill_install_readback import PACKAGED_HOST_SKILL_IDS

    codex_home = tmp_path / ".codex-partial"
    codex_home.mkdir()
    assert ensure_turn_codex_workflow_skills(codex_home)["ok"] is True

    # Simulate a half-installed directory: directory + companion file exist, SKILL.md is missing.
    partial_id = next(sid for sid in PACKAGED_HOST_SKILL_IDS if sid != "loopx-project")
    partial_dir = codex_home / "skills" / partial_id
    (partial_dir / "SKILL.md").unlink()
    companion_bytes = b"keep this local companion file\n"
    (partial_dir / "companion.md").write_bytes(companion_bytes)
    assert partial_dir.is_dir() and not (partial_dir / "SKILL.md").exists()

    repaired = ensure_turn_codex_workflow_skills(codex_home)
    assert repaired["ok"] is True, repaired
    assert repaired["status"] == "installed"
    assert (partial_dir / "SKILL.md").is_file()
    assert (partial_dir / "companion.md").read_bytes() == companion_bytes

    resumed = ensure_turn_codex_workflow_skills(codex_home)
    assert resumed["ok"] is True
    assert resumed["status"] == "already_loaded"
    assert (partial_dir / "companion.md").read_bytes() == companion_bytes

    # Unsafe half-installed directory (SKILL.md is a directory) must fail visibly without overwriting it.
    (partial_dir / "SKILL.md").unlink()
    (partial_dir / "SKILL.md").mkdir()
    unsafe = ensure_turn_codex_workflow_skills(codex_home)
    assert unsafe["ok"] is False
    assert unsafe["status"] == "repair_required"
    assert partial_id in unsafe["incomplete_skill_ids"]
    assert (partial_dir / "SKILL.md").is_dir()


def test_projected_reader_does_not_override_a_different_admitted_action():
    from loopx.control_plane.turn_driver.host_candidate import render_prompt

    detached = {
        "primary_action": "Use the admitted action",
        "_model_input": {
            "task_context": {"autonomous_replan_obligation": {"obligation_id": "prior"}},
            "detail_ref": {"replan_action_packet": {"review": "read", "writeback": "view"}},
        },
    }
    previous = render_prompt(detached)
    current = render_prompt({**detached, "replan_action_packet": None})
    for rule in ("create_successor", "settle_no_followup", "Read detail_ref.replan_action_packet.review"):
        assert rule in previous and rule not in current
    assert "validated_completion" not in current
    assert "replan_required" in current and "outcome_gap" in current
    assert previous.split("Turn request:\n")[1] == current.split("Turn request:\n")[1]


def test_turn_render_prompt_includes_workflow_skills_and_inline_autonomy():
    from loopx.control_plane.quota.execution_prompt_rules import (
        OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE,
        WORKFLOW_SKILLS_ROUTING_RULE,
    )
    from loopx.control_plane.turn_driver.host_candidate import render_prompt

    authority = {
        "primary_action": "Execute admitted work",
        "_model_input": {
            "task_context": {"primary_action": "Execute admitted work"},
            "detail_ref": {},
        },
    }
    rendered = render_prompt(
        authority,
        inline_provenance_note=True,
    )
    assert WORKFLOW_SKILLS_ROUTING_RULE in rendered
    assert OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE in rendered
    assert "Do not write LoopX state" not in rendered
    assert "Loaded LoopX workflow skills" not in rendered
    assert "`loopx-project`" in rendered
    assert rendered.count(OUTER_EXECUTOR_EFFECT_BOUNDARY_RULE) == 1


def test_handoff_rechecks_a_concurrent_return_to_the_same_executor(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver import session_recovery as recovery
    from loopx.control_plane.work_items import replan_semantics_codec as codec

    member = dict(runtime_root=tmp_path, goal_id="demo", agent_id="worker")
    initial = recovery.record_executor_cutover(
        **member, from_executor="pi", to_executor="codex-cli", has_prior_work=True,
    )
    original = codec.project_replan_semantics
    returned = None

    def interleave(request):
        nonlocal returned
        result = original(request)
        if request.get("event") == "observe" and returned is None:
            # These real writers must finish before the old commit acquires the lock.
            recovery.ensure_turn_executor_continuity(**member, host="oar", runtime_id="pi")
            returned = recovery.ensure_turn_executor_continuity(**member, host="codex-cli")
        return result

    monkeypatch.setattr(codec, "project_replan_semantics", interleave)
    recovery.observe_turn_executor_activity(
        **member, host="codex-cli", turn_committed=True,
        committed_replan={"triggers": [{"kind": "executor_handoff_replan_required",
                                       "frontier_revision": initial["frontier_revision"]}]},
    )
    assert returned and returned["frontier_revision"] != initial["frontier_revision"]
    assert recovery.pending_executor_handoff_replan_request(**member, unbound=True) == {
        "agent_id": "worker", "frontier_revision": returned["frontier_revision"],
    }
    assert recovery.pending_executor_handoff_replan_request(**member, unbound=False) is None


def test_core_turn_quota_executor_handoff_convergence_and_zero_prior_work_safety(tmp_path, monkeypatch):
    """Core `turn_driver` + `quota` own cross-executor handoff replan and orientation without `native_chat`."""
    import argparse
    from loopx.cli_commands.turn_action_selection import _choice_prompt
    from loopx.control_plane.quota.live_decision import build_live_quota_should_run_decision
    from loopx.control_plane.scheduler.execution_context import scheduler_execution_context_for_turn
    from loopx.control_plane.turn_driver.session_recovery import (
        ensure_turn_executor_continuity,
        has_recorded_executor_transition,
        observe_turn_executor_activity,
        pending_executor_handoff_replan_request,
        record_executor_cutover,
        render_executor_handoff_orientation,
    )
    from loopx.status import AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK, collect_status

    fixture = _fixture_module()
    workspace, runtime_root, _role_ws, registry_path = fixture._write_fixture(tmp_path, turn_count=1)
    goal_id = fixture.GOAL_ID
    agent_id = fixture.AGENT_ID
    state = workspace / ".codex/goals" / goal_id / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime_root,
        goal_id,
        build_todo_runtime_shadow_projection(
            goal_id=goal_id,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )

    transcript = tmp_path / "messages.jsonl"
    transcript.write_text('{"role":"agent","text":"Prior observation"}\n', encoding="utf-8")

    # 1) Cutover with ZERO prior work (`has_prior_work=False`):
    #    Orientation is rendered once, NO `executor_handoff_replan_required` is demanded,
    #    and finishing the new executor's first turn NEVER retroactively invents a replan lock!
    first_cutover = record_executor_cutover(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        from_executor="codex",
        to_executor="agy-cli",
        host="oar",
        runtime_id="antigravity",
        native_session_id="thread-agy-1",
        prior_transcript_path=transcript,
        has_prior_work=False,
    )
    assert first_cutover["replan_required"] is False
    assert pending_executor_handoff_replan_request(
        runtime_root, goal_id=goal_id, agent_id=agent_id, unbound=True,
    ) is None
    first_orientation = render_executor_handoff_orientation(runtime_root, goal_id=goal_id, agent_id=agent_id)
    assert "Mandatory post-handoff checks before ordinary edits" in first_orientation
    assert str(transcript.resolve()) in first_orientation

    # First committed turn on new executor clears pending_cutover while recording has_prior_work for FUTURE cutovers.
    observe_turn_executor_activity(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="oar",
        runtime_id="antigravity",
        native_session_id="thread-agy-1",
        work_attempted=True,
        turn_committed=True,
    )
    assert render_executor_handoff_orientation(runtime_root, goal_id=goal_id, agent_id=agent_id) == ""
    assert pending_executor_handoff_replan_request(
        runtime_root, goal_id=goal_id, agent_id=agent_id, unbound=True,
    ) is None

    # 2) Automatic CLI cutover (`oar:antigravity` -> `codex-cli`) AFTER prior work:
    #    `ensure_turn_executor_continuity` sets `replan_required=True` and `quota should-run` demands replan!
    second_cutover = ensure_turn_executor_continuity(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-cli",
    )
    assert second_cutover is not None and second_cutover["replan_required"] is True
    assert has_recorded_executor_transition(
        runtime_root, goal_id=goal_id, agent_id=agent_id, from_host="oar", to_host="codex-cli",
    )
    pending_req = pending_executor_handoff_replan_request(
        runtime_root, goal_id=goal_id, agent_id=agent_id, unbound=True,
    )
    assert pending_req == {
        "agent_id": agent_id,
        "frontier_revision": second_cutover["frontier_revision"],
    }

    from loopx.cli_commands.quota_context import live_admission_inputs

    status = collect_status(
        registry_path=registry_path,
        runtime_root_override=str(runtime_root),
        limit=AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK,
        goal_id=goal_id,
        agent_lane_id=agent_id,
        available_capabilities=None,
        include_presentation_projections=False,
    )
    decision = build_live_quota_should_run_decision(
        status,
        available_capabilities=None,
        include_scheduler_detail=False,
        codex_app_current_rrule=None,
        workspace_path=workspace,
        scheduler_execution_context=scheduler_execution_context_for_turn(
            host="codex-cli", execution_mode="isolated-headless",
        ),
        **live_admission_inputs(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
        ),
    )
    assert decision["effective_action"] == "autonomous_replan_required", decision
    triggers = decision["autonomous_replan_obligation"]["triggers"]
    assert any(
        t.get("kind") == "executor_handoff_replan_required"
        and t.get("frontier_revision") == second_cutover["frontier_revision"]
        for t in triggers
    ), triggers

    # Prompt rendering preserves 100% deterministic static_prefix at index 0 while injecting orientation.
    orientation_text = render_executor_handoff_orientation(runtime_root, goal_id=goal_id, agent_id=agent_id)
    assert "oar:antigravity -> codex-cli" in orientation_text
    authority = {
        "primary_action": "Settle post-handoff replan",
        "_executor_handoff_orientation": orientation_text,
        "_model_input": {"task_context": {"primary_action": "Settle post-handoff replan"}, "detail_ref": {}},
    }
    rendered_with_handoff = render_prompt(authority)
    assert rendered_with_handoff.startswith("You are executing one bounded LoopX-governed work segment.\n")
    assert orientation_text in rendered_with_handoff
    assert "_executor_handoff_orientation" not in rendered_with_handoff.split("Turn request:\n", 1)[1]

    # Single-line choice header keeps line-1 JSON invariant intact.
    choice_args = argparse.Namespace(
        goal_id=goal_id, agent_id=agent_id, turn_instance_id="turn.choice.1", host="oar",
    )
    choice_text = _choice_prompt(choice_args, {"ok": True, "goal_id": goal_id}, registry_path, runtime_root, None)
    header_line, json_line = choice_text.split("\n", 1)
    assert "Post-handoff continuation (oar:antigravity -> codex-cli):" in header_line
    assert json.loads(json_line)["goal_id"] == goal_id

    # A failed turn attempt (`turn_committed=False`) retains both orientation and replan obligation.
    observe_turn_executor_activity(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-cli",
        work_attempted=True,
        turn_committed=False,
    )
    assert pending_executor_handoff_replan_request(
        runtime_root, goal_id=goal_id, agent_id=agent_id, unbound=True,
    ) == pending_req

    # A late result or an earlier obligation for the same executor cannot
    # acknowledge a new cutover, even when both replans were committed.
    admitted = decision["autonomous_replan_obligation"]
    for host, obligation in (
        ("oar", admitted),
        ("codex-cli", {"triggers": [{"kind": "executor_handoff_replan_required", "frontier_revision": "a" * 64}]}),
        ("codex-cli", {"triggers": [{"kind": "periodic_review_due", **pending_req}]}),
    ):
        observe_turn_executor_activity(
            runtime_root, goal_id=goal_id, agent_id=agent_id, host=host,
            turn_committed=True, committed_replan=obligation,
        )
        assert pending_executor_handoff_replan_request(
            runtime_root, goal_id=goal_id, agent_id=agent_id, unbound=True,
        ) == pending_req
        assert render_executor_handoff_orientation(runtime_root, goal_id=goal_id, agent_id=agent_id) == orientation_text

    # Only the admitted, committed replan durably retires this handoff.
    observe_turn_executor_activity(
        runtime_root,
        goal_id=goal_id,
        agent_id=agent_id,
        host="codex-cli",
        work_attempted=True,
        turn_committed=True,
        committed_replan=admitted,
    )
    assert pending_executor_handoff_replan_request(
        runtime_root, goal_id=goal_id, agent_id=agent_id, unbound=True,
    ) is None
    assert render_executor_handoff_orientation(runtime_root, goal_id=goal_id, agent_id=agent_id) == ""
    # The bounded chat window no longer shows work, but Core still has its durable fact.
    later = record_executor_cutover(
        runtime_root, goal_id=goal_id, agent_id=agent_id, from_executor="codex-cli",
        to_executor="agy-cli", has_prior_work=False,
    )
    assert later["replan_required"] is True
    _ = extract_turn_authority


def test_standalone_oar_todo_choice_and_resume_cwd_error_taxonomy(tmp_path):
    """Core `oar_turn_host.choose_oar_todo` selects read-only and `_decode_error` classifies resume cwd codes."""
    from contextlib import nullcontext
    from types import SimpleNamespace
    from loopx.control_plane.turn_driver import oar_turn_host
    from loopx.hosts.oar_client import _decode_error
    from tests.control_plane.test_managed_turn_oar_agy import _FakeOarClient

    for code in ("oar_resume_cwd_unlisted", "oar_resume_cwd_unverified", "oar_resume_cwd_mismatch"):
        mapped = _decode_error({"error": {"code": code, "message": f"simulated {code}"}})
        assert mapped.code == code
        assert mapped.failure_kind == "session_missing"

    client = _FakeOarClient()
    client.responses[:] = ['{"todo_id":"todo_1234567890abcdef12345678"}']
    admission = SimpleNamespace(
        launch_lifetime=lambda **_: nullcontext(),
        require_running=lambda **_: None,
    )
    dispatched: list[bool] = []
    chosen = oar_turn_host.choose_oar_todo(
        project=tmp_path,
        admission=admission,  # type: ignore[arg-type]
        runtime_id="antigravity",
        executable_path=None,
        model="gemini-4-carbon",
        reasoning_effort="high",
        timeout_seconds=30,
        input_text='Choose\n{"goal_id":"g1"}',
        admit_start=lambda: None,
        on_dispatch=lambda: dispatched.append(True),
        oar_client=client,  # type: ignore[arg-type]
    )
    assert chosen == "todo_1234567890abcdef12345678"
    assert dispatched == [True]
    assert client.opens[0]["permissionMode"] == "read_only"
    assert client.opens[0]["toolScope"] == "read_only"
    assert not client.live_sessions


def test_manual_managed_advance_bypasses_minimum_interval_wait(steward, tmp_path, monkeypatch):
    """Manual Workbench '推进一轮' (`_automatic=False`) bypasses `min_interval_minutes` cooldown cleanly."""
    from tests.test_native_steward_turn_host import cli, managed_fixture

    candidate = {
        "result_kind": "validated_progress",
        "classification": "implementation",
        "summary": "Executed manual advance inside automation cadence window.",
        "next_action": "Continue verification.",
        "delivery_batch_scale": "implementation",
        "delivery_outcome": "outcome_progress",
        "vision_unchanged_reason": "Route unchanged.",
        "work_evidence": ["artifact:manual-advance"],
        "validation_evidence": ["check:manual-advance"],
    }
    service, session, actor, todo_id, _observation, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider="sqlite", validator=False, candidate=candidate
    )
    store, runtime, *_ = steward
    store.update_session(session["session_id"], continue_goal=True)
    configured = configure_goal(
        registry_path=runtime.registry_path,
        goal_id=actor["goal_id"],
        write_scope=["**"],
        boundary_authority_scopes=["**"],
        boundary_authority_source="goal_creation_review",
        boundary_authority_decision_id="test-manual-bypass",
        boundary_authority_recorded_at="2026-01-01T00:00:00Z",
        execute=True,
    )
    assert configured["ok"], configured

    # Configure a 120-minute minimum interval and record an automatic start right now so automatic turns wait.
    cli(
        runtime,
        "automation-cadence",
        "--goal-id",
        actor["goal_id"],
        "--agent-id",
        actor["agent_id"],
        "--min-interval-minutes",
        "120",
        "--expected-revision",
        "0",
        "--owner-reference",
        "test-cadence",
        "--execute",
    )
    # 1) First automatic continuation turn runs and records the 120-minute cadence start.
    auto_first, created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id="auto-first-in-window",
        todo_id=todo_id,
        _automatic=True,
    )
    assert created and auto_first["_automatic_continuation"] is True
    assert finish(runtime, auto_first)["response"]["native_loopx"]["status"] == "committed"

    # 2) Immediate second automatic turn hits `interval_wait` and renders non-failure cooldown notice.
    auto_blocked, created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id="auto-second-blocked",
        todo_id=todo_id,
        _automatic=True,
    )
    assert created
    blocked_done = finish(runtime, auto_blocked)
    assert blocked_done["response"]["native_loopx"]["status"] == "interval_wait"
    assert blocked_done["response"]["message"] == "尚未到达自动续跑的最小运行间隔，本轮未启动执行器。"

    # 3) Manual "推进一轮" (`_automatic=False`) bypasses the 2h automatic cadence wait and commits!
    accepted, created = service.submit(
        session["session_id"],
        agent_id=actor["agent_id"],
        operation_id="manual-advance-inside-interval",
        todo_id=todo_id,
        _automatic=False,
    )
    assert created and accepted["_automatic_continuation"] is False
    finished = finish(runtime, accepted)
    native = finished["response"]["native_loopx"]
    assert native["status"] == "committed", native
    assert native["result_kind"] == "validated_progress", native


@pytest.mark.skipif(os.name != "posix", reason="native file delivery requires private storage")
@pytest.mark.parametrize(("unbound", "small"), [(True, False), (False, False), (False, True)])
def test_managed_opening_uses_current_outcome_index_across_cold_and_warm_turns(tmp_path, monkeypatch, unbound, small):
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery

    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    rows = [{"id": f"result-{i}", "objective": f"Target {i}", "revision": 3,
             "requirements": [{"description": "Check before changing. " * 480}]} for i in range(12)]
    if small:
        rows[4]["requirements"] = [{"description": "Stop if the change lacks approval."}]
    identity = {"goal_id": "g", "agent_id": "worker"}
    navigation = {**identity, "schema_version": "outcome_context_navigation_v1", "todo_id": "task",
        "coverage_complete": not unbound, "limitations": ["selected_work_unbound"] if unbound else [],
        "provider_revision": "rev", "outcome_revision": 3,
        "suggested_outcome_ids": [row["id"] for row in rows] if unbound else ["result-4"]}
    source = {"source": "goal_acceptance", "ordering": "before_work", "content": {
        "status": "loaded", "provider_revision": "rev", "decision_read_from_provider": True,
        "legacy_fallback_used": False, "outcome_context": navigation,
        "goal_acceptance_contract": {"goal_objective": "Stop before publishing.",
            "outcome_requirements": {"schema_version": "loopx_goal_outcomes_v0", "current_lifetime": True,
                                     "revision": 3, "outcomes": rows, "acceptance_gaps": ["open"]}}}}
    packet = {"turn_key": "example", "detail_ref": {"context_read": "read original"},
        "task_context": {**identity, "effective_action": "normal_run", "normal_delivery_allowed": True,
            "selected_todo": {"todo_id": "task", "text": "Keep current approvals."},
            "interaction_contract": {"agent_channel": {"delivery_allowed": True, "work_context": {"sources": [source]}}}}}
    before = copy.deepcopy(packet)
    instructions = "Observe the current boundary. " * 300 + "\n"
    full = instructions + "Turn request:\n" + json.dumps(packet)
    for i, epoch in enumerate(("start", "start", "reset")):
        render = managed_session_model_delivery(root=tmp_path / "delivery", host="codex", native_session="thread",
            session_id="member", identity=identity, policy={"type": "readOnly"}, capture_id=f"attempt-{i}", epoch=epoch)
        shown = render(instructions, packet, full)
        assert "Read all 12 outcomes" not in shown and "recover any missing required outcomes" not in shown
        assert "before dependent work" in shown and "result-11" in shown
        assert "Check before changing." not in shown
        assert packet == before
        if i == 1:
            delta = json.loads(shown.split("\n", 1)[1])
            assert delta["mode"] == "delta"
            reader = delta["recovery"]["command"]
        else:
            task = json.loads(shown.split("Turn request:\n", 1)[1])["task_context"]
            content = task["interaction_contract"]["agent_channel"]["work_context"]["sources"][0]["content"]
            contract = content["goal_acceptance_contract"]
            assert contract["goal_objective"] == "Stop before publishing."
            requirements = contract["outcome_requirements"]
            assert requirements["acceptance_gaps"] == ["open"] and "outcomes" not in requirements
            assert requirements.get("opening_outcomes", []) == ([rows[4]] if small else [])
            reader = requirements["read_command"]
        selector = "/request/task_context/interaction_contract/agent_channel/work_context/sources/0/" \
                   "content/goal_acceptance_contract/outcome_requirements/outcomes/4"
        assert (selector in shown) == (not unbound)
        if not unbound:
            assert "missing or uncertain" in shown
        assert _read_pinned_selection(shlex.split(reader) + ["--select", selector], selector, paginated=False) == rows[4]
