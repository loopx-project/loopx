"""Real quota sources share an exact, effect-free full/delta presentation owner.

These tests qualify the CLI and RPC, not native Host retention observation.
"""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from canonical_authority_fixture import initialize_canonical_authority, isolate_sqlite_runtime, read_fixture_todos
from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
from loopx.control_plane.turn_driver.decision_capture import read_context_read_reference
from loopx.control_plane.quota.turn_envelope import (
    build_turn_envelope, prepare_context_delivery, restore_context_delivery,
)
from test_quota_settlement_cli import (
    AGENT_ID, GOAL_ID, REPO_ROOT, TODO_ID,
    _heartbeat_receipt_count, _run_cli as _run_cli_subprocess, _spend_run_count, _write_fixture,
)


def _run_cli(
    registry_path: Path,
    runtime: Path,
    *args: str,
    cwd: Path = REPO_ROOT,
    raw_guard: bool = True,
    via_subprocess: bool = False,
) -> tuple[int, dict]:
    if via_subprocess:
        return _run_cli_subprocess(registry_path, runtime, *args, cwd=cwd, raw_guard=raw_guard)
    from loopx.entrypoint import main as loopx_entrypoint_main

    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    argv = ["--registry", str(registry_path), "--runtime-root", str(runtime), "--format", "json", *args]
    stdout = io.StringIO()
    stderr = io.StringIO()
    previous = Path.cwd()
    os.chdir(cwd)
    try:
        with redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                rc = loopx_entrypoint_main(argv)
            except SystemExit as exc:
                rc = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    finally:
        os.chdir(previous)
    return rc, json.loads(stdout.getvalue())


def _native_reader_args(command):
    from loopx.cli import build_parser
    from loopx.command_invocation import current_loopx_cli_argv

    words, prefix = shlex.split(command), current_loopx_cli_argv()
    assert words[:len(prefix)] == prefix
    return build_parser().parse_args(words[len(prefix):])


def test_relocated_current_source_overlay_crosses_the_real_typed_codec(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    scope = dict(goal_id="fixture", agent_id="reader", session_id="native", context_epoch="epoch")
    acceptance = {"outcome_requirements": {"revision": 1, "outcomes": [{"id": "outcome",
        "requirements": [{"id": f"r{i}", "description": "Preserve exact evidence and the original stop. " * 8,
            "status": "unverified", "agent_review": {"conclusion": "uncertain", "basis_current": False,
                "note": "An observation is not acceptance. " * 8}} for i in range(24)]}]}}
    original = {"planning_horizon": {"core_goal": {"acceptance_contract": acceptance}}}
    current = {"interaction_contract": {"agent_channel": {"work_context": {"complete": True,
        "sources": [{"source": "goal_acceptance", "content": {
            "provider_revision": "current", "goal_acceptance_contract": deepcopy(acceptance)}}]}}}}
    args = dict(scope=scope, surface="quota_packet")
    first = prepare_context_delivery(original, capture_id="before", **args)
    full = prepare_context_delivery(current, capture_id="after", **args)
    delta = prepare_context_delivery(current, capture_id="after", baseline=first,
        retained={"complete": True, "target": first["target"]}, **args)
    assert delta["mode"] == "delta"
    overlays = []
    def visit(node):
        if not isinstance(node, dict) or "value" in node:
            return
        if "from" in node and "edit" in node:
            overlays.append(node)
        for child in node.get("changed", node.get("items", {})).values():
            visit(child)
    visit(delta["changes"])
    assert overlays, "Real RPC must carry the registered overlay, not silently downgrade it"
    assert restore_context_delivery(delta, baseline=first, current=full)["context"] == current
    # The same original capture is the fallback for unsupported/damaged edits.
    del overlays[0]["edit"]
    restored = restore_context_delivery(delta, baseline=first, current=full)
    assert restored["mode"] == "full" and restored["context"] == current
    assert first["context"] == original


@pytest.mark.parametrize("body", ["plain text " * 900, '汉🙂"\\\t\n' * 700])
def test_reader_rejects_budget_too_small_for_reader_program_metadata(
    tmp_path, monkeypatch, body,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    capture = tmp_path / "original.json"
    raw = (json.dumps({"requirements": body}, ensure_ascii=False) + "\n").encode()
    capture.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    # 1600 bytes can carry a small valid page, depending on command/path length.
    # This budget fits a rejection but not mandatory first-page metadata.
    limit = 512
    response = subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "quota",
         "context-read", "--capture-file", str(capture),
         "--capture-sha256", digest, "--page-bytes", "8192",
         "--max-page-output-bytes", str(limit)],
        capture_output=True, cwd=Path(__file__).resolve().parents[2], check=False,
    )
    assert response.returncode == 1
    assert len(response.stdout) <= limit
    rejected = json.loads(response.stdout)
    assert rejected["ok"] is False and "content" not in rejected
    assert "same capture" in rejected["reason"]
    assert capture.read_bytes() == raw
    assert _heartbeat_receipt_count(runtime, "reader-budget") == 0
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("body", ["plain text " * 900, '汉🙂"\\\t\n' * 700])
@pytest.mark.parametrize("limit", [4096, 7000])
def test_reader_bounds_actual_json_stdout_and_preserves_every_byte(tmp_path, monkeypatch, body, limit):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    capture = tmp_path / "original.json"
    raw = (json.dumps({"requirements": body}, ensure_ascii=False) + "\n").encode()
    capture.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    initial_command = [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "quota", "context-read",
        "--capture-file", str(capture), "--capture-sha256", digest, "--page-bytes", "8192",
        "--max-page-output-bytes", str(limit)]
    command = initial_command
    collected, offset, sizes = bytearray(), 0, []
    while True:
        response = subprocess.run(command, capture_output=True, cwd=Path(__file__).resolve().parents[2], check=False)
        assert response.returncode == 0, response.stderr or response.stdout
        assert len(response.stdout) <= limit
        page = json.loads(response.stdout)
        assert page["ok"] and page["sha256"] == digest and page["offset"] == offset
        content = page["content"].encode()
        assert content and raw[offset:offset + len(content)] == content
        collected.extend(content)
        sizes.append(len(content))
        offset += len(content)
        assert page["total_bytes"] == len(raw)
        assert page["next_offset"] == (None if page["eof"] else offset)
        if page["eof"]:
            break
        command = shlex.split(page["next_command"])
        assert command[command.index("--max-page-output-bytes") + 1] == str(limit)
    assert bytes(collected) == raw and capture.read_bytes() == raw
    if limit == 7000:
        assert max(sizes) > 3072
    # Page reads have no authority or settlement effects.
    assert _heartbeat_receipt_count(runtime, "reader-budget") == 0 and _spend_run_count(runtime) == 0
    rejected = subprocess.run([*initial_command[:-1], "1"], capture_output=True,
        cwd=Path(__file__).resolve().parents[2], check=False)
    assert rejected.returncode == 1 and rejected.stdout == b""
    assert b"same capture" in rejected.stderr
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("limit,fmt", [(0, "json"), (-1, "json"), (True, "json"), (1.2, "json"), (7000, "markdown")])
def test_reader_rejects_invalid_output_budget_before_capture_io(monkeypatch, limit, fmt):
    import argparse
    from loopx.cli_commands import quota_context_reader
    def unexpected(*args, **kwargs):
        pytest.fail("invalid output budget must fail before capture IO")
    monkeypatch.setattr(quota_context_reader, "_read_capture", unexpected)
    result = quota_context_reader.read_context_capture(argparse.Namespace(capture_file="missing", capture_sha256="0" * 64,
        offset=0, page_bytes=8192, max_page_output_bytes=limit, format=fmt))
    assert not result["ok"] and "positive integer" in result["reason"]


def test_reader_legacy_bytes_and_small_eof_budget(tmp_path):
    import argparse
    from loopx.cli_commands.quota_capture import read_context_capture
    from loopx.control_plane.turn_driver.decision_capture import context_capture_read_command
    capture = tmp_path / "original.json"
    raw = json.dumps({"late": "🙂" * 400}, ensure_ascii=False).encode()
    capture.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    args = argparse.Namespace(capture_file=str(capture), capture_sha256=digest, offset=0, page_bytes=256, format="json")
    page = read_context_capture(args)
    end = page["next_offset"]
    assert page == {"ok": True, "schema_version": "context_capture_page_v1", "sha256": digest,
        "offset": 0, "next_offset": end, "total_bytes": len(raw), "eof": False,
        "content": raw[:end].decode(), "next_command": context_capture_read_command(capture, digest, offset=end, page_bytes=256)}
    args.offset, args.page_bytes = len(raw) - 2, 8192
    eof = read_context_capture(args)
    # EOF has no next_command and can fit even when any continuation cannot.
    args.max_page_output_bytes = len(json.dumps(eof, ensure_ascii=False, separators=(",", ":")).encode()) + 1
    assert read_context_capture(args) == eof


def test_bounded_continuation_rechecks_original_capture_and_utf8_cursor(tmp_path):
    import argparse
    from loopx.cli_commands.quota_capture import read_context_capture
    capture = tmp_path / "original.json"
    raw = json.dumps({"requirements": "🙂" * 900}, ensure_ascii=False).encode()
    capture.write_bytes(raw)
    # Leave room for the pinned continuation command and still require paging.
    limit = 2400
    args = argparse.Namespace(capture_file=str(capture), capture_sha256=hashlib.sha256(raw).hexdigest(),
        offset=0, page_bytes=8192, max_page_output_bytes=limit, format="json")
    page = read_context_capture(args)
    assert page["ok"] and not page["eof"]
    assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= limit
    args.offset = page["next_offset"] + 1
    assert "UTF-8 boundary" in read_context_capture(args)["reason"]
    args.offset = page["next_offset"]
    capture.write_bytes(raw.replace(b"requirements", b"requirementX"))
    result = read_context_capture(args)
    assert not result["ok"] and "digest mismatch" in result["reason"]
    assert "no guard, admission or spend" in result["recovery"]


@pytest.mark.parametrize("extra,limit,reason", [
    ([], 7000, "only supported by JSON context-read"),
    (["--codex-app", "--context-delivery", "off"], 7000, "only supported by JSON context-read"),
    (["--codex-app", "--context-delivery", "on"], 0, "must be positive"),
    (["--codex-app", "--context-delivery", "on"], -1, "must be positive"),
])
def test_page_output_budget_rejects_guard_use_without_admission(tmp_path, monkeypatch, extra, limit, reason):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    code, result = _run_cli(registry, runtime, "quota", "should-run", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "invalid-page-budget-guard",
        "--max-page-output-bytes", str(limit), *extra, cwd=project)
    assert code == 1 and not result["ok"] and reason in result["reason"]
    assert _heartbeat_receipt_count(runtime, "invalid-page-budget-guard") == 0
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("profile", ["codex_app", "generic_cli"])
def test_resumed_task_keeps_its_condition_without_expanding_diagnostic_siblings(tmp_path, monkeypatch, provider, profile):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path, required_capability="shell")
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    template = read_fixture_todos(state)[0]
    todos = [{**deepcopy(template), "todo_id": TODO_ID if i == 0 else f"todo_work_{i}",
        "text": f"Work item {i}. " + "Keep the complete requirement. " * 20 + "Final condition: stop before publication.",
        "title": f"Work item {i}", "index": i} for i in range(8)]
    for item in todos:
        item["title"] = item["text"]
    todos[1]["resume_when"] = "todo_done:todo_dependency"
    todos.append({**deepcopy(template), "todo_id": "todo_dependency", "status": "done", "done": True,
        "text": "Dependency accepted.", "index": 8, "no_followup": True})
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos, handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    host = ["--codex-app"] if profile == "codex_app" else ["--runtime-profile", profile]
    before = state.read_bytes()
    code, guard = _run_cli(registry, runtime, "quota", "should-run", *host,
        "--context-delivery", "off",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
        "--turn-instance-id", "mixed-diagnostics", cwd=project)
    assert code == 0 and guard["should_run"], guard
    assert guard["schema_version"] == "loopx_turn_envelope_v1"
    summary = guard["agent_todo_summary"]
    # The complete writer retains the original bounded source rows. It no
    # longer emits the legacy display projection as its canonical decision.
    assert [item["todo_id"] for item in summary["backlog_items"]] == [TODO_ID, "todo_work_1"]
    condition = summary["backlog_items"][1]["resume_condition"]
    assert condition["satisfied"] and condition["target_todo_id"] == "todo_dependency"
    assert len(summary["first_executable_items"]) == 3
    candidates = guard["capability_gate"]["runnable_candidates"]
    assert {row["todo_id"] for row in candidates} == {row["todo_id"] for row in todos[:8]}
    assert all(row["title"].endswith("Final condition: stop before publication.") for row in candidates)
    # The shared historical display owner still isolates the exceptional row;
    # no resumed row expands known diagnostic siblings in that projection.
    from loopx.control_plane.quota.cli_projection import compact_quota_should_run_cli_payload
    displayed = compact_quota_should_run_cli_payload(deepcopy(guard))["agent_todo_summary"]
    assert [item["todo_id"] for item in displayed["backlog_items"]] == ["todo_work_1"]
    assert displayed["backlog_items"][0]["resume_condition"] == condition
    assert len(displayed["first_executable_items"]) == 3
    assert state.read_bytes() == before and _spend_run_count(runtime) == 0
    code, detailed = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID,
        "--todo-id", "todo_work_7", cwd=project)
    assert code == 0 and detailed["todo"]["text"] == todos[7]["text"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("profile", ["codex_app", "generic_cli"])
def test_cli_capture_exact_delta_and_same_capture_recovery(tmp_path: Path, monkeypatch, provider, profile):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    body = "Preserve every source row and cancellation condition. " * 500
    body += "FINAL CONDITION: stop before publication."
    todos = read_fixture_todos(state)
    todos[0].update(text=body, title=body, required_capabilities=["shell"])
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos, handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    before_source = state.read_bytes()
    host = ["--codex-app"] if profile == "codex_app" else ["--runtime-profile", profile]
    rc, guard = _run_cli(registry, runtime, "quota", "should-run", *host,
        "--context-delivery", "off",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
        "--turn-instance-id", "context-presentation", cwd=project)
    assert rc == 0 and guard["should_run"] is True, guard
    context = guard["interaction_contract"]["agent_channel"]["work_context"]
    selected = next(s["content"]["todo"] for s in context["sources"] if s.get("source") == "selected_todo")
    assert selected["text"] == body
    assert selected.get("title") != body  # only the exact duplicate is elided
    turn_context = build_turn_envelope(guard)["work_context"]
    assert turn_context["sources"] == context["sources"]
    assert turn_context["instruction"] == context["instruction"]
    original = deepcopy(guard)
    scope = dict(goal_id=GOAL_ID, agent_id=AGENT_ID, session_id=profile, context_epoch="epoch-a")
    full = prepare_context_delivery(context, scope=scope, capture_id="capture-a")
    assert full["mode"] == "full" and full["context"] == context
    assert json.dumps(full["context"], sort_keys=True) == json.dumps(context, sort_keys=True)
    warm = prepare_context_delivery(context, scope=scope, capture_id="capture-b",
        baseline=full, retained={"complete": True, "target": full["target"]})
    assert warm["mode"] == "delta"
    assert len(json.dumps(warm).encode()) < len(json.dumps(full).encode()) / 2
    current = prepare_context_delivery(context, scope=scope, capture_id="capture-b")
    restored = restore_context_delivery(warm, baseline=full, current=current)
    assert json.dumps(restored["context"], sort_keys=True) == json.dumps(context, sort_keys=True)
    turn_full = prepare_context_delivery(turn_context, scope=scope, capture_id="turn-capture")
    turn_delta = prepare_context_delivery(turn_context, scope=scope, capture_id="turn-capture",
        baseline=full, retained={"complete": True, "target": full["target"]})
    assert turn_delta["mode"] == "delta"
    assert restore_context_delivery(turn_delta, baseline=full, current=turn_full)["context"] == turn_context
    for baseline, delivery in [(None, warm), (full, {**warm, "changes": None})]:
        recovered = restore_context_delivery(delivery, baseline=baseline, current=current)
        assert recovered["mode"] == "full" and recovered["context"] == context
        assert recovered["target"] == current["target"]
    reset = prepare_context_delivery(context, scope={**scope, "context_epoch": "epoch-b"},
        capture_id="capture-b", baseline=full, retained={"complete": True, "target": full["target"]})
    assert reset["mode"] == "full" and reset["context"] == context
    # The same RPC now transports the whole ordinary quota packet and whole
    # Turn envelope, rather than assuming the common work_context is the packet.
    for surface, projection in [("quota_packet", guard), ("turn_envelope", build_turn_envelope(guard))]:
        first = prepare_context_delivery(projection, scope=scope, capture_id="whole-a", surface=surface)
        next_capture = prepare_context_delivery(projection, scope=scope, capture_id="whole-b", surface=surface)
        delta = prepare_context_delivery(projection, scope=scope, capture_id="whole-b", surface=surface,
            baseline=first, retained={"complete": True, "target": first["target"]})
        assert delta["mode"] == "delta"
        if surface == "quota_packet":
            candidates = projection["capability_gate"]["runnable_candidates"]
            assert any(row["todo_id"] == TODO_ID and row["title"] == body for row in candidates)
            # The real producer retains every candidate in the cold input. Its
            # unchanged full body must not recur in the warm model input.
            assert first["context"]["capability_gate"] == projection["capability_gate"]
            assert body not in json.dumps(delta["changes"], ensure_ascii=False)
        restored = restore_context_delivery(delta, baseline=first, current=next_capture)
        assert restored["mode"] == "delta" and restored["context"] == projection
        assert json.dumps(restored["context"], sort_keys=True) == json.dumps(projection, sort_keys=True)
        missing = restore_context_delivery(delta, baseline=None, current=next_capture)
        assert missing["mode"] == "full" and missing["context"] == projection
        assert json.dumps(missing["context"], sort_keys=True) == json.dumps(projection, sort_keys=True)
    # Neither native source state, the signed decision nor settlement is changed
    # by presentation, warm reuse or recovery. A new capture is not an admission.
    assert state.read_bytes() == before_source
    assert guard == original
    assert _spend_run_count(runtime) == 0
    rc, readback = _run_cli(registry, runtime, "todo", "list", "--goal-id", GOAL_ID, "--todo-id", TODO_ID)
    assert rc == 0 and readback["todo"]["text"] == body, readback
    assert readback["todo"]["status"] == "open"


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("surface", ["quota_packet", "turn_envelope"])
@pytest.mark.skipif(os.name != "posix", reason="Unix local Host transport")
def test_real_cli_host_rendezvous_sends_delta_and_keeps_same_capture_full(tmp_path, monkeypatch, provider, surface):
    """The ordinary CLI really uses the codec; the listener models a Host,
    not a claim that a particular installed Codex has observed retention."""
    import hashlib
    import socket
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    from test_quota_settlement_cli import _heartbeat_receipt_count

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    body = "Retain full task evidence and permission boundaries. " * 800 + "Stop before publication."
    todos = read_fixture_todos(state)
    todos[0].update(text=body, title=body)
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos, handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    state.write_text(state.read_text().replace("status: active-read-only", "status: active"))
    settings = json.loads(registry.read_text())
    settings["goals"][0]["status"] = "active"
    registry.write_text(json.dumps(settings))
    code, acceptance = _run_cli(registry, runtime, "goal-acceptance", "inspect", "--goal-id", GOAL_ID)
    assert code == 0, acceptance
    source_ref = "owner:validated-request-" + "original-scope-" * 4
    document = tmp_path / "outcome.json"
    document.write_text(json.dumps({"outcome_id": "delivery", "owner_agent_id": AGENT_ID,
        "objective": "Deliver the requested artifact", "todo_ids": [TODO_ID],
        "requirements": [{"id": "original", "description": "Retain evidence and stop before publication"}],
        "source": {"ref": source_ref, "summary": "The original owner requested the artifact."}}))
    code, declared = _run_cli(registry, runtime, "goal-acceptance", "refine", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--document", str(document), "--operation-id", "declare-outcome",
        "--expected-provider-revision", acceptance["provider_revision"], "--execute")
    assert code == 0, declared
    before_source = state.read_bytes()
    root = tmp_path / "captures"
    root.mkdir()
    native_directory = tmp_path / "unobserved-native-state"
    native_directory.mkdir(mode=0o700)
    scope = dict(goal_id=GOAL_ID, agent_id=AGENT_ID, session_id="host-session", context_epoch="epoch-1")
    saved = []

    def invoke(host_request, *, opt_in=True, native_context=False, setting="on", via_subprocess=False):
        with tempfile.TemporaryDirectory(prefix="context-host-", dir="/tmp") as short:
            endpoint = Path(short).resolve() / "host.sock"
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                server.bind(str(endpoint))
                server.listen(1)
                server.settimeout(30)
                def release():
                    connection, _ = server.accept()
                    with connection:
                        connection.settimeout(30)
                        with connection.makefile("rb") as stream:
                            observed = json.loads(stream.readline(4096))
                        path = Path(observed["path"])
                        raw = path.read_bytes()
                        assert hashlib.sha256(raw).hexdigest() == observed["sha256"]
                        if opt_in:
                            request = path.parent / "delivery-request.json"
                            request.write_text(host_request if isinstance(host_request, str) else json.dumps(host_request))
                            request.chmod(0o600)
                        response = {"released": True, "sha256": observed["sha256"]}
                        if opt_in:
                            response["context_delivery"] = True
                        connection.sendall(json.dumps(response).encode() + b"\n")
                        return path, raw
                with ThreadPoolExecutor(max_workers=1) as workers:
                    future = workers.submit(release)
                    code, wire = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
                        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
                        "--turn-instance-id", "host-context-delivery",
                        "--context-delivery", setting,
                        "--decision-output-root", str(root), "--decision-handoff-socket", str(endpoint),
                        *(["--codex-context-dir", str(native_directory)] if native_context else []),
                        cwd=project, via_subprocess=via_subprocess)
                    path, raw = future.result(timeout=30)
        assert code == 0, wire
        assert path.read_bytes() == raw
        saved.append((path, raw))
        return wire, path.parent

    cold, first = invoke({"scope": scope}, via_subprocess=True)
    assert cold["mode"] == "full"
    assert source_ref in json.dumps(cold["context"])
    assert json.loads((first / "projection.json").read_bytes()) == cold["context"]
    warm, second = invoke({"scope": scope, "baseline": cold,
        "retained": {"complete": True, "target": cold["target"]}}, via_subprocess=True)
    assert warm["mode"] == "delta"
    assert source_ref not in json.dumps(warm["changes"])
    projection = json.loads((second / "projection.json").read_bytes())
    current = prepare_context_delivery(projection, scope=scope,
        capture_id=warm["target"]["capture_id"], surface=surface)
    assert restore_context_delivery(warm, baseline=cold, current=current)["context"] == projection
    assert len(json.dumps(warm)) < len(json.dumps(current))
    assert warm["recovery"]["path"] == str(second / "projection.json")
    assert warm["target"]["capture_id"] == hashlib.sha256((second / "decision.json").read_bytes()).hexdigest()
    assert warm["recovery"]["sha256"] == hashlib.sha256((second / "projection.json").read_bytes()).hexdigest()
    # Two consumers cannot compose nested envelopes or transfer retention
    # authority. The explicitly selected native consumer has no proof here.
    no_native_proof, _ = invoke({"scope": scope, "baseline": cold,
        "retained": {"complete": True, "target": cold["target"]}}, native_context=True)
    assert "target" not in no_native_proof and "context" not in no_native_proof
    assert no_native_proof["ok"] and no_native_proof.get("schema_version") != "context_delivery_v1"
    before_receipts = _heartbeat_receipt_count(runtime, "host-context-delivery")
    # Compaction between preparation and dispatch: the Host can select the exact
    # full projection without a second CLI call, admission or state mutation.
    recovered = restore_context_delivery(warm, baseline=None, current=current)
    assert recovered["mode"] == "full" and recovered["context"] == projection
    assert _heartbeat_receipt_count(runtime, "host-context-delivery") == before_receipts
    reset, _ = invoke({"scope": {**scope, "context_epoch": "compacted"}, "baseline": cold,
        "retained": {"complete": True, "target": cold["target"]}})
    assert reset["mode"] == "full"
    no_retention, directory = invoke({"scope": scope, "baseline": cold, "retained": []})
    assert no_retention["schema_version"] == "context_delivery_v1"
    assert no_retention["mode"] == "full"
    current_capture = directory / "projection.json"
    current_bytes = current_capture.read_bytes()
    assert no_retention["context"] == json.loads(current_bytes)
    assert no_retention["recovery"]["path"] == str(current_capture)
    assert no_retention["recovery"]["sha256"] == hashlib.sha256(current_bytes).hexdigest()
    unobserved, directory = invoke({"scope": scope, "baseline": cold,
        "retained": {"complete": True, "target": cold["target"]}, "native_input": {}})
    assert unobserved["mode"] == "full" and unobserved["reason"] == "baseline_unavailable"
    assert unobserved["context"] == json.loads((directory / "projection.json").read_bytes())
    for malformed in ["{truncated", "[" * 2000 + "]" * 2000,
                      {"scope": {**scope, "agent_id": "another-agent"}}]:
        full, directory = invoke(malformed)
        assert "target" not in full  # Automatic ordinary full output, not a gate.
        assert full == json.loads((directory / "projection.json").read_bytes())
    # A host-side request cannot enable this feature when the caller is off.
    disabled, disabled_directory = invoke({"scope": scope, "baseline": cold,
        "retained": {"complete": True, "target": cold["target"]}}, setting="off")
    assert "target" not in disabled and not (disabled_directory / "projection.json").exists()
    ordinary, directory = invoke(None, opt_in=False)
    assert "target" not in ordinary and ordinary["mode"] == "full"
    assert (directory / "projection.json").exists(), "ordinary defaults present the current source without native continuity"
    assert state.read_bytes() == before_source and _spend_run_count(runtime) == 0
    assert all(path.read_bytes() == raw for path, raw in saved)


def test_optional_capture_projection_failure_falls_back_without_hiding_source(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver.decision_capture import project_captured_context
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.effect_runtime import EffectRuntimeStartupError
    payload = {"ok": True, "goal_id": "fixture", "requirements": "Keep late stop conditions."}
    (tmp_path / "decision.json").write_text(json.dumps(payload))
    def unavailable(*args, **kwargs):
        raise EffectRuntimeStartupError("synthetic unavailable codec")
    monkeypatch.setattr(turn_envelope, "prepare_context_delivery", unavailable)
    assert project_captured_context(payload, directory=tmp_path, request={"scope": {
        "goal_id": "fixture", "agent_id": "agent", "session_id": "session", "context_epoch": "epoch"}},
        goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id="fixture-capture") is payload
    assert json.loads((tmp_path / "projection.json").read_bytes()) == payload


@pytest.mark.parametrize("case", ["inline", "stateless_inline", "observed_schedule", "schedule_change", "large_todo", "small_output"])
def test_c1_work_opening_carries_current_inputs_or_preserves_the_reader(tmp_path, monkeypatch, case):
    from loopx.control_plane.turn_driver.codex_context import codex_context_hook
    from test_quota_settlement_cli import _initialize_fixture_authority

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    if case == "large_todo":
        source = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
        original = source.read_text(encoding="utf-8")
        source.write_text(original.replace("Validate and settle the selected delivery.",
            "Validate the current decision, then preserve each obligation. " * 60), encoding="utf-8")
    _initialize_fixture_authority(project, runtime, provider="sqlite", handoff_mode="hard_lease")
    binding = ("--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID)
    rc, claim = _run_cli(registry, runtime, "todo", "claim", *binding, "--claimed-by", AGENT_ID, cwd=project)
    assert rc == 0 and claim["ok"]
    native, captures = tmp_path / "native", tmp_path / "captured"
    native.mkdir(mode=0o700)
    captures.mkdir()
    session = "inline-work-session"
    profile = ("--runtime-profile", "generic_cli")
    if case in {"observed_schedule", "schedule_change"}:
        from examples.control_plane.quota_plan_fixtures import write_codex_heartbeat_fixture
        host_root = tmp_path / "host"
        monkeypatch.setenv("CODEX_HOME", str(host_root))
        session = "scheduler-fixture"
        profile = ("--codex-app",)
        interval = 3 if case == "observed_schedule" else 60
        write_codex_heartbeat_fixture(host_root, goal_id=GOAL_ID, agent_id=AGENT_ID,
            rrule=f"FREQ=MINUTELY;INTERVAL={interval}")
    monkeypatch.setenv("CODEX_THREAD_ID", session)
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "on" if case != "stateless_inline" else "auto")
    monkeypatch.setenv("LOOPX_EXECUTION_MODE", "heartbeat")
    codex_context_hook(str(native), {"session_id": session, "cwd": str(project),
        "hook_event_name": "SessionStart", "source": "startup"})
    turn = "inline-work"
    limit = ("--max-page-output-bytes", "5000") if case == "small_output" else ()
    delivery = ("--context-delivery", "auto") if case == "stateless_inline" else (
        "--context-delivery", "on", "--codex-context-dir", str(native))
    rc, view = _run_cli(registry, runtime, "quota", "should-run", *profile, *binding,
        "--turn-instance-id", turn, "--decision-output-root", str(captures), *delivery, *limit,
        cwd=project)
    assert rc == 0 and view["ok"], view
    original, = captures.rglob("decision.json")
    complete = json.loads(original.read_bytes())
    assert complete["normal_delivery_allowed"] and complete["heartbeat_receipt"]["turn_instance_id"] == turn
    recovery = read_context_read_reference(view["recovery"]["reference_file"])[1]
    assert hashlib.sha256(Path(recovery["path"]).read_bytes()).hexdigest() == recovery["sha256"]
    if case in {"inline", "stateless_inline", "observed_schedule"}:
        opening = view["work_opening"]
        interaction = complete["interaction_contract"]
        plan = interaction["cli_channel"]["settlement_plan"]
        # Follow the model-facing instruction using only the returned navigation.
        reader = shlex.split(view["recovery"]["command"])
        selector = view["settlement_plan_pointer"]
        assert "settlement_plan_pointer" in view["instruction"]
        rc, page = _run_cli(registry, runtime, *reader[reader.index("quota"):], "--select", selector, cwd=project)
        assert rc == 0 and page["eof"]
        selected = json.loads(page["content"])["selections"]
        assert selected == [{"pointer": selector, "value": plan}]
        writeback = next(step for step in plan["ordered_steps"] if step["kind"] == "durable_writeback")
        assert opening["selected_todo"] == complete["selected_todo"]
        assert opening["settlement_identity"] == plan["identity"]
        assert opening["settlement_command"] == writeback["semantic_closeout_command_template"]
        assert view["before_work"]["work_context"] == interaction["agent_channel"]["work_context"]
        assert view["before_work"]["execution_preparation"] == interaction["cli_channel"]["execution_preparation"]
        assert view["before_work"]["work_lane_contract"] == complete["work_lane_contract"]
        assert len(json.dumps(opening, ensure_ascii=False, separators=(",", ":")).encode()) <= 2048
        if case == "observed_schedule":
            schedule = view["before_work"]["app_automation"]
            assert schedule["host_action"] == "ack_observed_rrule_without_update"
            reader = shlex.split(view["recovery"]["command"])
            rc, page = _run_cli(registry, runtime, *reader[reader.index("quota"):],
                "--select", schedule["supporting_material_pointer"], cwd=project)
            assert rc == 0 and page["eof"]
            app = json.loads(page["content"])["selections"][0]["value"]
            assert app == complete["scheduler_hint"]["app_automation"]
            assert app["ack_hint"]["args"]["turn_instance_id"] == turn
    else:
        assert "work_opening" not in view and "before_work" not in view
        assert "context-read" in view["recovery"]["command"]
        if case == "schedule_change":
            app = complete["scheduler_hint"]["app_automation"]
            assert app["host_action"] == "update_current_heartbeat_rrule" and app["failure_hint"]["cli_args"]
        if case == "small_output":
            assert len(json.dumps(view, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 5000
    assert _heartbeat_receipt_count(runtime, turn) == 1 and _spend_run_count(runtime) == 0


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("output_limit", [None, 7900])
def test_native_context_cli_without_retention_exposes_files_and_preserves_receipt(tmp_path, monkeypatch, provider, output_limit):
    from loopx.control_plane.turn_driver.codex_context import codex_context_hook
    from test_quota_settlement_cli import _heartbeat_receipt_count

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_THREAD_ID", "native-session")
    monkeypatch.delenv("CODEX_ROLLOUT_TRACE_ROOT", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=read_fixture_todos(state), handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    original = state.read_bytes()
    root, captures = tmp_path / "context", tmp_path / "captures"
    root.mkdir(mode=0o700)
    captures.mkdir()
    projection_root = tmp_path / "projected"
    projection_root.mkdir(mode=0o700)
    event = dict(session_id="native-session", cwd=str(project), hook_event_name="SessionStart", source="startup")
    codex_context_hook(str(root), event)
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import read_context_capture
    import shlex

    limit = output_limit or 64000
    def consume(page):
        observed = b""
        while True:
            assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= limit
            assert page["offset"] == len(observed)
            observed += page["content"].encode()
            if page["eof"]:
                return observed
            args = build_parser().parse_args(shlex.split(page["next_command"])[1:])
            assert args.max_page_output_bytes == limit
            page = read_context_capture(args)
            assert page["ok"]

    for attempt in range(2):
        rc, wire = _run_cli(registry, runtime, "quota", "should-run", "--codex-app", "--goal-id", GOAL_ID,
            "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "native-full",
            "--decision-output-root", str(captures), "--context-delivery", "on", "--codex-context-dir", str(root),
            *([] if output_limit is None else ["--max-page-output-bytes", str(output_limit)]), cwd=project)
        assert rc == 0 and wire["ok"], wire
        assert len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 7900
        assert "content" not in wire and "eof" not in wire and "context" not in wire
        if attempt == 0:
            assert wire["mode"] == "full"
        # Autonomous readers can choose the current full file directly, whether
        # the advertised transport is full or delta. No hook/read ACK is needed.
        args = _native_reader_args(wire["recovery"]["command"])
        assert args.max_page_output_bytes == limit
        observed = consume(read_context_capture(args))
        recovery = read_context_read_reference(wire["recovery"]["reference_file"])[1]
        assert hashlib.sha256(observed).hexdigest() == recovery["sha256"]
        assert json.loads(observed)["heartbeat_receipt"]["turn_instance_id"] == "native-full"
        if output_limit is not None:
            rc, projected = _run_cli(registry, runtime, "quota", "context-project", "--codex-app",
                "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "native-full",
                "--capture-file", recovery["path"], "--capture-sha256", recovery["sha256"],
                "--decision-output-root", str(projection_root), "--context-delivery", "on",
                "--codex-context-dir", str(root), "--max-page-output-bytes", str(limit), cwd=project)
            assert rc == 0 and projected["ok"], projected
            args = _native_reader_args(projected["recovery"]["command"])
            assert consume(read_context_capture(args)) == observed
    assert _heartbeat_receipt_count(runtime, "native-full") == 1
    assert _spend_run_count(runtime) == 0 and state.read_bytes() == original


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_fresh_work_turn_reads_current_full_without_old_recovery(tmp_path, monkeypatch, provider):
    import shlex
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import read_context_capture
    from loopx.control_plane.turn_driver import codex_context as context

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    monkeypatch.setenv("CODEX_THREAD_ID", "native-fresh-session")
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    todos = read_fixture_todos(state)
    todos[0]["text"] = "Retain every original obligation. " * 500
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=todos, handoff_mode="soft_claim"),
        state_path=state, provider=provider)
    root, captures = tmp_path / "context", tmp_path / "captures"
    root.mkdir(mode=0o700)
    captures.mkdir()
    event = dict(session_id="native-fresh-session", cwd=str(project),
                 hook_event_name="SessionStart", source="startup")
    context.codex_context_hook(str(root), event)

    def guard(turn, cwd=project):
        rc, view = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
            "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID,
            "--turn-instance-id", turn, "--decision-output-root", str(captures),
            "--context-delivery", "on", "--codex-context-dir", str(root), cwd=cwd)
        assert rc == 0, view
        return view

    def consume(view):
        page = read_context_capture(_native_reader_args(view["recovery"]["command"]))
        observed = b""
        while True:
            assert page["offset"] == len(observed)
            observed += page["content"].encode()
            context.codex_context_hook(str(root), {**event, "hook_event_name": "PostToolUse",
                "tool_response": json.dumps(page)})
            if page["eof"]:
                break
            page = read_context_capture(build_parser().parse_args(shlex.split(page["next_command"])[1:]))
        recovery = read_context_read_reference(view["recovery"]["reference_file"])[1]
        assert hashlib.sha256(observed).hexdigest() == recovery["sha256"]
        return json.loads(observed)

    first = guard("native-work-first")
    assert first["mode"] == "full"
    consume(first)
    # End the earlier work Turn through its real owner. Fresh admission below
    # does not bypass an unfinished decision's original-context recovery.
    rc, refreshed = _run_cli(registry, runtime, "refresh-state", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "native-work-first",
        "--classification", "fixture_work_validated", "--delivery-batch-scale", "single_surface",
        "--delivery-outcome", "outcome_progress", "--delivery-boundary", "in_flight_continuation",
        "--progress-result-class", "advanced", "--progress-work-item-id", TODO_ID,
        "--progress-evidence-id", "evidence:fixture-work", cwd=project)
    assert rc == 0 and refreshed["ok"], refreshed
    rc, spent = _run_cli(registry, runtime, "quota", "spend-slot", "--goal-id", GOAL_ID,
        "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", "native-work-first",
        "--source", "heartbeat", "--execute", cwd=project)
    assert rc == 0 and spent["ok"], spent
    original_reference = read_context_read_reference(first["recovery"]["reference_file"])[1]
    original = Path(original_reference["path"]).read_bytes()
    context.codex_context_hook(str(root), {**event, "hook_event_name": "PreCompact"})
    context.codex_context_hook(str(root), {**event, "source": "compact"})
    assert "candidate" not in context._state(root)

    current = guard("native-work-next")
    assert current["mode"] == "full" and "candidate" not in context._state(root)
    body = consume(current)
    assert body["heartbeat_receipt"]["turn_instance_id"] == "native-work-next"
    current_machine = read_context_read_reference(current["reference_file"])[1]["navigation"]
    assert context._state(root)["candidate"]["target"] == current_machine["target"]
    assert Path(original_reference["path"]).read_bytes() == original
    command_workspace = tmp_path / "independent-checkout"
    command_workspace.mkdir()
    warm = guard("native-work-next", cwd=command_workspace)
    warm_machine = read_context_read_reference(warm["reference_file"])[1]["navigation"]
    assert warm["mode"] == "delta" and warm_machine["target"] != current_machine["target"]
    assert context._state(root)["cwd"] == str(project)
    assert _heartbeat_receipt_count(runtime, "native-work-first") == 1
    assert _heartbeat_receipt_count(runtime, "native-work-next") == 1
    assert _spend_run_count(runtime) == 1


@pytest.mark.parametrize("native_failure", [None, "projection", "directory", "reader_reference"])
def test_native_projection_never_layers_host_projection(tmp_path, monkeypatch, native_failure):
    from hashlib import sha256

    from loopx.cli import build_parser
    from loopx.cli_commands import quota, quota_context_reader, quota_result_delivery
    from loopx.control_plane.turn_driver import codex_context

    args = build_parser().parse_args(["--format", "json", "quota", "should-run",
        "--goal-id", "fixture", "--agent-id", "worker", "--context-delivery", "on", "--codex-app", "--codex-context-dir", str(tmp_path)])
    original = {"ok": True, "goal_id": "fixture", "agent_identity": {"agent_id": "worker"},
        "heartbeat_receipt": {"turn_instance_id": "original-turn", "status": "committed"}}
    monkeypatch.setattr(quota_result_delivery, "handoff_decision",
        lambda *args, capture_sha256: ({"scope": "host-request"}, capture_sha256))
    monkeypatch.setattr(quota_result_delivery, "compose_quota_work_contract", lambda payload, *args, **kwargs: payload)
    monkeypatch.setattr(quota_result_delivery, "_project_quota_cli_payload", lambda payload, *args, **kwargs: payload)

    def competing(*args, **kwargs):
        pytest.fail("explicit native observation must not compose two projection owners")

    def native(payload, **kwargs):
        assert payload == original
        if native_failure == "directory":
            pytest.fail("failed native directory preparation must not reach projection")
        if native_failure == "projection":
            raise OSError("native observation unavailable")
        return codex_context.NativeContextPreparation({"native_projection": payload})

    def unavailable_directory(**kwargs):
        raise OSError("native directory unavailable")

    reference_attempts = []

    def unavailable_reference(path, _digest, **kwargs):
        reference_attempts.append(path)
        raise OSError("synthetic reader metadata unavailable")

    monkeypatch.setattr(quota_result_delivery, "project_captured_context", competing)
    monkeypatch.setattr(codex_context, "prepare_codex_context", native)
    if native_failure == "directory":
        monkeypatch.setattr(codex_context, "codex_context_directory", unavailable_directory)
    elif native_failure == "reader_reference":
        monkeypatch.setattr(quota_context_reader, "write_context_read_reference", unavailable_reference)
    printed = []
    transport_failure = native_failure in {"projection", "directory"}
    assert quota._emit_quota_result(original, args, context=None, registry_path=tmp_path / "absent.json",
        heartbeat_turn_id=None, usage_quota_started=0, capture_directory=tmp_path,
        detail_sections=frozenset(), print_payload=lambda value, *args: printed.append(value)) == int(transport_failure)
    if transport_failure:
        assert len(printed) == 1 and printed[0]["ok"] is False
        assert printed[0]["error_code"] == "quota_decision_transport_failed"
        assert printed[0]["heartbeat_receipt"] == original["heartbeat_receipt"]
        saved = tmp_path / "decision.json"
        assert printed[0]["captured_decision"]["path"] == str(saved)
        assert printed[0]["captured_decision"]["sha256"] == sha256(saved.read_bytes()).hexdigest()
    elif native_failure == "reader_reference":
        assert reference_attempts == [tmp_path / "delivery.json"]
        [fallback] = printed
        assert fallback["ok"] and "reference_file" not in fallback
        assert fallback["sha256"] == sha256((tmp_path / "delivery.json").read_bytes()).hexdigest()
        reader = (
            ["pwsh", "-NoProfile", "-NonInteractive", "-Command", fallback["command"]]
            if os.name == "nt" else shlex.split(fallback["command"])
        )
        page = json.loads(subprocess.run(
            reader, capture_output=True, check=True, timeout=15,
        ).stdout)
        assert page["ok"] and page["eof"] and page["sha256"] == fallback["sha256"]
        assert json.loads(page["content"]) == {"native_projection": original}
    else:
        assert len(printed) == 1 and "content" not in printed[0]
        reference = read_context_read_reference(printed[0]["reference_file"])[1]
        assert json.loads(Path(reference["path"]).read_text()) == {"native_projection": original}
    assert json.loads((tmp_path / "decision.json").read_text()) == original


def test_explicit_off_returns_inline_guard_without_native_transport(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=read_fixture_todos(state), handoff_mode="soft_claim"),
        state_path=state, provider="file")
    native = tmp_path / "unused-native-root"
    turn = "explicit-off"
    code, result = _run_cli(registry, runtime, "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--todo-id", TODO_ID, "--turn-instance-id", turn,
        "--codex-context-root", str(native), "--context-delivery", "off", cwd=project, raw_guard=False)
    assert code == 0 and result["ok"], result
    assert result["goal_id"] == GOAL_ID and result["heartbeat_receipt"]["turn_instance_id"] == turn
    assert result["interaction_contract"]["cli_channel"]["settlement_plan"]
    assert "reference_file" not in result and not native.exists()
    assert _heartbeat_receipt_count(runtime, turn) == 1 and _spend_run_count(runtime) == 0


@pytest.mark.parametrize("activation", [[], ["--context-delivery", "off"], ["--context-delivery", "on"]])
def test_off_keeps_full_but_explicit_unsupported_on_errors_before_admission(tmp_path, monkeypatch, activation):
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    monkeypatch.delenv("LOOPX_EXECUTION_MODE", raising=False)
    project, runtime, registry = _write_fixture(tmp_path)
    state = project / f".codex/goals/{GOAL_ID}/ACTIVE_GOAL_STATE.md"
    initialize_canonical_authority(runtime, GOAL_ID,
        build_todo_runtime_shadow_projection(goal_id=GOAL_ID, todos=read_fixture_todos(state), handoff_mode="soft_claim"),
        state_path=state, provider="file")
    root = tmp_path / "never-create"
    code, result = _run_cli(registry, runtime, "quota", "should-run", "--runtime-profile", "generic_cli",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "unsupported",
        "--codex-context-dir", str(root), *activation, cwd=project)
    assert not root.exists()
    if activation == ["--context-delivery", "on"]:
        assert code != 0 and result["ok"] is False, result
        assert "supported declared run mode" in result["reason"]
        assert _heartbeat_receipt_count(runtime, "unsupported") == 0
        assert _spend_run_count(runtime) == 0
    else:
        assert code == 0 and result["ok"] and result.get("schema_version") != "context_delivery_v1", result


@pytest.mark.parametrize("command", ["context-config", "context-hook", "context-project", "should-run"])
@pytest.mark.parametrize("host", [[], ["--host-surface", "codex_app"], ["--runtime-profile", "claude_code"]])
def test_unsupported_native_commands_fail_without_creating_transport_or_authority(tmp_path, command, host):
    # A missing registry/capture must not hide this explicit configuration error
    # or turn it into an optional-transport full fallback (including hooks).
    runtime, registry = tmp_path / "runtime", tmp_path / "missing-registry.json"
    native, captures = tmp_path / "native", tmp_path / "captures"
    code, result = _run_cli(registry, runtime, "quota", command, *host, "--context-delivery", "on",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID, "--turn-instance-id", "unqualified",
        "--codex-context-dir", str(native), "--decision-output-root", str(captures), cwd=tmp_path)
    assert code != 0 and result["ok"] is False, result
    assert "supported declared run mode" in result["reason"]
    assert not native.exists() and not captures.exists() and not registry.exists()
    assert _heartbeat_receipt_count(runtime, "unqualified") == 0
    assert _spend_run_count(runtime) == 0


@pytest.mark.parametrize("limit", [7900, 32000])
def test_larger_pages_need_explicit_output_budget_and_preserve_every_byte(tmp_path, limit):
    import shlex
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import read_context_capture
    raw = json.dumps({"requirements": ('汉🙂"\\\t' * 15000), "last": "Stop before publication."},
        ensure_ascii=False).encode()
    capture = tmp_path / "capture.json"
    capture.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    args = build_parser().parse_args(["--format", "json", "quota", "context-read",
        "--capture-file", str(capture), "--capture-sha256", digest,
        "--page-bytes", str(max(8192, limit)), "--max-page-output-bytes", str(limit)])
    observed, calls = b"", 0
    while True:
        page = read_context_capture(args)
        assert page["ok"] and page["offset"] == len(observed)
        assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= limit
        observed += page["content"].encode()
        calls += 1
        if page["eof"]:
            break
        args = build_parser().parse_args(shlex.split(page["next_command"])[1:])
        assert args.max_page_output_bytes == limit
    assert observed == raw and hashlib.sha256(observed).hexdigest() == digest
    assert calls < len(raw) / (limit / 2)
    # Raising a read size without the matching stdout budget stays fail-closed.
    args.offset, args.page_bytes, args.max_page_output_bytes = 0, 32000, None
    assert not read_context_capture(args)["ok"]
    args.max_page_output_bytes = 7900
    assert not read_context_capture(args)["ok"]


@pytest.mark.parametrize("declaration", [None, "64000", "7900", "999999", "unknown"])
def test_native_large_pages_do_not_depend_on_shell_environment(tmp_path, monkeypatch, declaration):
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import native_context_capture_view, read_context_capture

    if declaration is None:
        monkeypatch.delenv("LOOPX_CONTEXT_PAGE_OUTPUT_BYTES", raising=False)
    else:
        monkeypatch.setenv("LOOPX_CONTEXT_PAGE_OUTPUT_BYTES", declaration)
    page = native_context_capture_view({"requirements": '汉🙂"\\\t\n' * 12000,
        "last": "Stop before publication."}, tmp_path)
    original = Path(page["path"]).read_bytes()
    assert "content" not in page
    assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= 7900
    page = read_context_capture(build_parser().parse_args(shlex.split(page["command"])[1:]))
    limit = 64000
    assert len(page["content"].encode()) > 32000
    assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= limit
    collected, sizes = b"", []
    while True:
        assert page["ok"] and page["offset"] == len(collected)
        collected += page["content"].encode()
        sizes.append(len(page["content"].encode()))
        if page["eof"]:
            break
        args = build_parser().parse_args(shlex.split(page["next_command"])[1:])
        assert args.max_page_output_bytes == limit
        page = read_context_capture(args)
        assert len(json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()) + 1 <= limit
    assert collected == original and hashlib.sha256(collected).hexdigest() == page["sha256"]
    assert max(sizes) > 32000 and len(sizes) < len(original) / 20000


@pytest.mark.parametrize("output_limit", [0, -1])
def test_native_frame_rejects_non_positive_output_before_wire_io(tmp_path, output_limit):
    from loopx.cli_commands.quota_capture import native_context_capture_view, QuotaDecisionTransportError

    with pytest.raises(QuotaDecisionTransportError):
        native_context_capture_view({"requirements": "Keep the complete original."},
            tmp_path, max_page_output_bytes=output_limit)
    assert not list(tmp_path.iterdir())


def test_default_json_reader_and_generated_recovery_use_large_pages(tmp_path):
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import read_context_capture
    from loopx.control_plane.turn_driver.decision_capture import context_capture_read_command

    raw = json.dumps({"requirements": "完整要求🙂 " * 30000}, ensure_ascii=False).encode()
    capture = tmp_path / "capture.json"
    capture.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    parser = build_parser()
    default = parser.parse_args(["--format", "json", "quota", "context-read",
        "--capture-file", str(capture), "--capture-sha256", digest])
    generated = parser.parse_args(shlex.split(context_capture_read_command(capture, digest))[1:])
    for args in (default, generated):
        collected, calls = b"", 0
        while True:
            page = read_context_capture(args)
            assert page["ok"] and page["offset"] == len(collected)
            collected += page["content"].encode()
            calls += 1
            if page["eof"]:
                break
            assert len(page["content"].encode()) > 32000
            args = parser.parse_args(shlex.split(page["next_command"])[1:])
        assert collected == raw and calls <= 10


@pytest.mark.parametrize("number", [1, 1.0, -0.0, 2**60 + 1, float(2**60),
    1e-7, 1e-6, 0.1, 1.0000000000000002, 5e-324, -5e-324,
    sys.float_info.min, sys.float_info.max])
def test_context_codec_keeps_original_numbers_through_full_delta_and_recovery(tmp_path, monkeypatch, number):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    scope = dict(goal_id="fixture", agent_id="reader", session_id="native", context_epoch="epoch")
    original = {"registry": {"body": "Preserve original evidence. " * 600, "measurement": number},
        "current_control": {"measurement": number, "state": "original"}}
    current = deepcopy(original)
    current["current_control"]["state"] = "current"
    args = dict(scope=scope, surface="quota_packet")
    first = prepare_context_delivery(original, capture_id="before", **args)
    assert json.dumps(first["context"], sort_keys=True) == json.dumps(original, sort_keys=True)
    full = prepare_context_delivery(current, capture_id="after", **args)
    warm = prepare_context_delivery(current, capture_id="after", baseline=first,
        retained={"complete": True, "target": first["target"]}, **args)
    assert warm["mode"] == "delta"
    for baseline in [first, None]:
        restored = restore_context_delivery(warm, baseline=baseline, current=full)
        assert json.dumps(restored["context"], sort_keys=True) == json.dumps(current, sort_keys=True)
    assert json.dumps(first["context"], sort_keys=True) == json.dumps(original, sort_keys=True)


@pytest.mark.parametrize("before,after", [(1, 1.0), (0, -0.0), (2**60, 2**60 + 1)])
def test_context_codec_rejects_numeric_delta_collisions(tmp_path, monkeypatch, before, after):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    scope = dict(goal_id="fixture", agent_id="reader", session_id="native", context_epoch="epoch")
    original = {"registry": {"body": "Keep numeric evidence distinct. " * 600, "measurement": before}}
    current = deepcopy(original)
    current["registry"]["measurement"] = after
    args = dict(scope=scope, surface="quota_packet")
    first = prepare_context_delivery(original, capture_id="before", **args)
    full = prepare_context_delivery(current, capture_id="after", **args)
    warm = prepare_context_delivery(current, capture_id="after", baseline=first,
        retained={"complete": True, "target": first["target"]}, **args)
    assert warm["mode"] == "delta"
    assert warm["changes"] is not None
    restored = restore_context_delivery(warm, baseline=first, current=full)
    assert restored["mode"] == "delta"
    assert json.dumps(restored["context"], sort_keys=True) == json.dumps(current, sort_keys=True)
    # Neither omission nor a normalized-equivalent numeric literal is the
    # exact current evidence, even when the legacy JS digest is unchanged.
    for replacement in [None, {"changed": {"registry": {"changed": {"measurement": {"value": before}}}}}]:
        damaged = deepcopy(warm)
        damaged["changes"] = replacement
        recovered = restore_context_delivery(damaged, baseline=first, current=full)
        assert recovered["mode"] == "full"
        assert json.dumps(recovered["context"], sort_keys=True) == json.dumps(current, sort_keys=True)


@pytest.mark.parametrize("continuity", ["native_hook_assumption", "captured_file"])
def test_context_numeric_source_reordering_and_grouped_literals(tmp_path, monkeypatch, continuity):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    scope = dict(goal_id="fixture", agent_id="reader", session_id="native", context_epoch="epoch")
    body = "Keep source numbers, original ordering and metadata. " * 400
    original = {"registry": {"body": body, "observations": [1.0, -0.0, 2**60 + 1]},
        "current_control": {"a": 1.0, "b": -0.0, "c": 2**60 + 1}}
    current = {"registry": {"body": body, "observations": [2**60 + 1, 1.0, -0.0]},
        "current_control": {"a": -0.0, "b": 2**60 + 1, "c": 1.0}}
    args = dict(scope=scope, surface="quota_packet")
    first = prepare_context_delivery(original, capture_id="before", **args)
    full = prepare_context_delivery(current, capture_id="after", **args)
    delta = prepare_context_delivery(current, capture_id="after", baseline=first,
        continuity={"basis": continuity, "capture_bytes_verified": True, "target": first["target"]}, **args)
    assert delta["mode"] == "delta" and delta["continuity_basis"] == continuity
    restored = restore_context_delivery(delta, baseline=first, current=full)
    assert restored["mode"] == "delta"
    assert json.dumps(restored["context"], sort_keys=True) == json.dumps(current, sort_keys=True)
    assert json.dumps(first["context"], sort_keys=True) == json.dumps(original, sort_keys=True)


@pytest.mark.parametrize("number", [float("nan"), float("inf"), -float("inf")])
def test_context_nonfinite_numbers_are_rejected_before_rpc(monkeypatch, number):
    from loopx.control_plane.quota import turn_envelope

    def unexpected(*args, **kwargs):
        pytest.fail("Non-finite evidence must not enter the codec")

    monkeypatch.setattr(turn_envelope, "effect_runtime_projection_result", unexpected)
    with pytest.raises(ValueError, match="finite"):
        prepare_context_delivery({"nested": [{"measurement": number}]},
            scope={}, capture_id="invalid")


def test_fractional_observations_keep_complete_codec_cost_proportional(tmp_path, monkeypatch):
    """Count both sides of the real RPC, including full and recovery paths."""
    from loopx.control_plane.quota import turn_envelope

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    original_rpc = turn_envelope.effect_runtime_projection_result
    costs = []

    def size(value):
        return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"),
            allow_nan=False).encode())

    def measured_rpc(method, params, **kwargs):
        result = original_rpc(method, params, **kwargs)
        costs.append(size(params) + size(result))
        return result

    monkeypatch.setattr(turn_envelope, "effect_runtime_projection_result", measured_rpc)
    totals, source_sizes = [], []
    for fraction in (False, True):
        costs.clear()
        before = {"registry": {"values": [i + 0.5 if fraction else i for i in range(1000)]}}
        after = deepcopy(before)
        after["registry"]["values"][-1] += 1
        args = dict(scope=dict(goal_id="fixture", agent_id="reader", session_id="native",
            context_epoch="epoch"), surface="quota_packet")
        first = prepare_context_delivery(before, capture_id="before", **args)
        current = prepare_context_delivery(after, capture_id="after", **args)
        delta = prepare_context_delivery(after, capture_id="after", baseline=first,
            continuity={"basis": "captured_file", "capture_bytes_verified": True,
                "target": first["target"]}, **args)
        assert delta["mode"] == "delta"
        assert json.dumps(first["context"]) == json.dumps(before)
        for baseline in (first, None):
            restored = restore_context_delivery(delta, baseline=baseline, current=current)
            assert json.dumps(restored["context"]) == json.dumps(after)
        assert len(costs) == 5
        totals.append(sum(costs))
        source_sizes.append(size(before) + size(after))
    # Fractions need more JSON digits, not per-element identity metadata.
    # Allow payload growth plus 25% structural headroom over the matched
    # safe-integer workload; count complete requests and results, not deltas alone.
    assert totals[1] / totals[0] <= 1.25 * source_sizes[1] / source_sizes[0]


def test_file_delta_requires_a_different_source_even_for_identical_content():
    from loopx.control_plane.quota.turn_envelope import prepare_context_delivery, restore_context_delivery

    scope = dict(goal_id="g", agent_id="a", session_id="s", context_epoch="e")
    body = {"requirement": "Identical content can belong to two independent captures. " * 1200}
    def capture(identity, base=None):
        return prepare_context_delivery(body, scope=scope, capture_id=identity, baseline=base,
            continuity={"basis": "captured_file", "target": base["target"], "capture_bytes_verified": True}
            if base else None)
    old, current = capture("a"), capture("b")
    warm = capture("b", old)
    assert warm["mode"] == "delta"
    assert capture("b", current)["mode"] == "full"
    # Old producers could emit the same valid empty change tree referencing
    # the target itself. The receiver has an independent, pinned current file.
    legacy = {**warm, "base": current["target"]}
    recovered = restore_context_delivery(legacy, baseline=current, current=current)
    assert recovered["mode"] == "full" and recovered["context"] == body


def test_project_captured_context_preserves_full_view_and_recovery_when_retained_empty(tmp_path):
    from loopx.control_plane.turn_driver.decision_capture import project_captured_context

    scope = {"goal_id": "fixture", "agent_id": "agent", "session_id": "session", "context_epoch": "epoch"}
    payload = {"ok": True, "goal_id": "fixture", "requirements": "Keep full recovery view."}
    cold_dir = tmp_path / "cold"
    cold_dir.mkdir()
    cold = project_captured_context(payload, directory=cold_dir, request={"scope": scope},
        goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id="capture-1")
    assert cold["schema_version"] == "context_delivery_v1" and cold["mode"] == "full"
    assert cold["context"] == payload
    assert cold["recovery"]["path"] == str(cold_dir / "projection.json")

    for index, request in enumerate((
        {"scope": scope, "retained": []},
        {"scope": scope, "baseline": cold, "retained": []},
    )):
        req_dir = tmp_path / f"req-{index}"
        req_dir.mkdir()
        projected = project_captured_context(payload, directory=req_dir, request=request,
            goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=f"capture-{index + 2}")
        assert projected["schema_version"] == "context_delivery_v1"
        assert projected["mode"] == "full"
        assert projected["context"] == payload
        assert projected["recovery"]["path"] == str(req_dir / "projection.json")
        assert projected["recovery"]["sha256"] == hashlib.sha256((req_dir / "projection.json").read_bytes()).hexdigest()
