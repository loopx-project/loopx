"""Native delivery assumptions, invalidation, recovery and scope isolation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.control_plane.turn_driver import codex_context as context


def test_shared_root_keeps_interleaved_native_sessions_independent(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.chdir(tmp_path)
    original = {}
    for session in ("one", "../../two"):
        directory = Path(context.codex_context_directory(root=str(tmp_path), session=session, create=True))
        assert directory.parent == tmp_path and directory.stat().st_mode & 0o077 == 0
        monkeypatch.setenv("CODEX_THREAD_ID", session)
        event = dict(session_id=session, cwd=str(tmp_path), hook_event_name="SessionStart", source="startup")
        context.codex_context_hook(str(directory), event)
        _, wire = project(directory)
        original[session] = (directory, wire["recovery"], (directory / "session.json").read_bytes())
    assert original["one"][0] != original["../../two"][0]
    for session, (directory, recovery, raw) in original.items():
        monkeypatch.setenv("CODEX_THREAD_ID", session)
        selected = context.codex_context_directory(root=str(tmp_path))
        assert selected == str(directory)
        assert context.read_codex_context_reference(selected, goal_id="fixture", agent_id="agent") == (
            recovery["path"], recovery["sha256"])
        assert (directory / "session.json").read_bytes() == raw


def test_native_journal_projects_one_host_execution_request(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {
        "ok": True,
        "goal_id": "fixture",
        "registry": str(tmp_path / "registry.json"),
        "runtime_root": str(tmp_path / "runtime"),
        "should_run": True,
        "agent_identity": {"runtime_available_capabilities": []},
        "selected_todo": {"todo_id": "todo_fixture", "claimed_by": "agent"},
        "execution_preparation": {
            "schema_version": "execution_preparation_v0",
            "state": "claim_required",
            "todo_id": "todo_fixture",
            "agent_id": "agent",
            "claim": {
                "host_execution_allowed": True,
                "cli_args": [
                    "todo", "claim", "--goal-id", "fixture",
                    "--todo-id", "todo_fixture", "--agent-id", "agent",
                    "--claimed-by", "agent",
                ],
            },
        },
        "heartbeat_receipt": {"turn_instance_id": "turn-fixture"},
    }
    _, wire = project(tmp_path, payload=payload)
    source_sha256 = wire["recovery"]["sha256"]
    eligible = {**event, "hook_event_name": "PostToolUse"}
    request = context.native_execution_preparation_request(str(tmp_path), eligible)
    assert request == {
        "goal_id": "fixture",
        "agent_id": "agent",
        "todo_id": "todo_fixture",
        "runtime_available_capabilities": [],
        "claim_workspace": {
            "path": str(tmp_path.resolve()), "device": tmp_path.stat().st_dev, "inode": tmp_path.stat().st_ino,
        },
        "claim_args": [
            *payload["execution_preparation"]["claim"]["cli_args"],
            "--claim-operation-id",
            f"todo-claim:codex-capture:{source_sha256}",
        ],
        "authority_route": {
            "registry_path": str(tmp_path / "registry.json"),
            "runtime_root": str(tmp_path / "runtime"),
        },
        "turn_instance_id": "turn-fixture",
        "claim_source_sha256": source_sha256,
        "source_sha256": source_sha256,
    }
    child_event = {**event, "hook_event_name": "PostToolUse", "agent_id": "child"}
    assert context.native_execution_preparation_request(str(tmp_path), child_event) is None
    assert context.native_execution_preparation_request(
        str(tmp_path), eligible, readback_for="0" * 64,
    ) is None
    assert context.native_execution_preparation_request(str(tmp_path), eligible) == {
        **request, "readback_only": True,
    }
    assert context.native_execution_preparation_request(
        str(tmp_path), {**event, "hook_event_name": "SessionStart"},
    ) == {
        **request, "readback_only": True,
    }
    ready_capture = tmp_path / "ready.json"
    ready_bytes = b'{"execution_preparation":{"state":"ready"}}'
    ready_capture.write_bytes(ready_bytes)
    ready_capture.chmod(0o600)
    ready_digest = hashlib.sha256(ready_bytes).hexdigest()
    receipt = {
        "event": "host_execution_prepared",
        "todo_id": "todo_fixture",
        "turn_instance_id": "turn-fixture",
        "capture_path": str(ready_capture),
        "capture_sha256": ready_digest,
        "claim_operation_id": f"todo-claim:codex-capture:{source_sha256}",
    }
    state_before_child = (tmp_path / "session.json").read_bytes()
    context.record_native_execution_preparation(
        str(tmp_path), child_event,
        source_sha256=request["source_sha256"], receipt=receipt,
    )
    assert (tmp_path / "session.json").read_bytes() == state_before_child
    context.record_native_execution_preparation(
        str(tmp_path), event,
        source_sha256=request["source_sha256"], receipt=receipt,
    )
    assert context.native_execution_preparation_request(str(tmp_path), eligible) == {
        **request,
        "readback_only": True,
        "claim_operation_id": f"todo-claim:codex-capture:{source_sha256}",
        "ready_capture": {"path": str(ready_capture), "sha256": ready_digest},
    }
    assert context.native_execution_preparation_request(
        str(tmp_path), {**event, "hook_event_name": "SessionStart"},
    ) == {
        **request,
        "readback_only": True,
        "claim_operation_id": f"todo-claim:codex-capture:{source_sha256}",
        "ready_capture": {"path": str(ready_capture), "sha256": ready_digest},
    }
    deliver(tmp_path, event, read_pages(tmp_path, wire))
    assert context.native_execution_preparation_request(str(tmp_path), eligible)["readback_only"] is True
    deliver(tmp_path, event, capture_pages(str(ready_capture), ready_digest))
    assert context.native_execution_preparation_request(str(tmp_path), eligible) is None
    assert context.native_execution_preparation_request(
        str(tmp_path), {**event, "hook_event_name": "SessionStart"},
    )["readback_only"] is True
    payload["heartbeat_receipt"] = {"turn_instance_id": "next-turn"}
    _, next_wire = project(tmp_path, capture_id="next", payload=payload)
    next_sha256 = next_wire["recovery"]["sha256"]
    assert next_sha256 != source_sha256
    assert context.native_execution_preparation_request(str(tmp_path), eligible) == {
        **request,
        "claim_args": [
            *payload["execution_preparation"]["claim"]["cli_args"],
            "--claim-operation-id",
            f"todo-claim:codex-capture:{next_sha256}",
        ],
        "turn_instance_id": "next-turn",
        "claim_source_sha256": next_sha256,
        "source_sha256": next_sha256,
    }


def test_shared_root_read_does_not_create_unknown_session_or_follow_alias(tmp_path, monkeypatch):
    tmp_path.chmod(0o700)
    monkeypatch.setenv("CODEX_THREAD_ID", "unknown")
    with pytest.raises(FileNotFoundError):
        context.codex_context_directory(root=str(tmp_path))
    assert list(tmp_path.iterdir()) == []
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    with pytest.raises(ValueError, match="native session"):
        context.codex_context_directory(root=str(tmp_path), create=True)
    import hashlib

    alias = tmp_path / hashlib.sha256(b"session").hexdigest()
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    alias.symlink_to(target, target_is_directory=True)
    with pytest.raises(ValueError, match="private"):
        context.codex_context_directory(root=str(tmp_path), session="session", create=True)
    assert not (target / "session.json").exists()


def test_native_configuration_cli_is_read_only_and_usable_without_registry(tmp_path):
    tmp_path.chmod(0o700)
    repo = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "quota", "context-config",
        "--context-delivery", "on", "--codex-app", "--codex-context-root", str(tmp_path), "--goal-id", "fixture", "--agent-id", "agent"]
    result = subprocess.run(command, cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(repo)},
        capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    native = payload["native_config"]
    assert set(native["hooks"]) == set(context.CONTEXT_LIFECYCLE_HOOKS)
    assert native["hooks"]["Interrupt"][0]["hooks"][0]["timeout"] == 3
    assert "model_provider" not in native and "model_providers" not in native
    assert "ROLLOUT_TRACE" not in json.dumps(payload)
    assert "--codex-context-root" in native["developer_instructions"]
    assert "context-read" in native["developer_instructions"]
    expected_overrides = {
        "tool_output_token_limit": 20000,
        "shell_environment_policy.set.LOOPX_CONTEXT_PAGE_OUTPUT_BYTES": "64000"}
    if os.name == "posix":
        expected_overrides["shell_environment_policy.set.LOOPX_EFFECT_RUNTIME_TRANSPORT"] = "stdio"
    assert native["config_overrides"] == expected_overrides
    assert "--max-page-output-bytes 64000" in native["developer_instructions"]
    assert "max_output_tokens=22000" in native["developer_instructions"]
    assert "max_output_tokens=24000" in native["developer_instructions"]
    assert "hooks.state" not in native and list(tmp_path.iterdir()) == []
    missing_identity = subprocess.run(command[:-2], cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(repo)}, capture_output=True, text=True, timeout=15)
    assert missing_identity.returncode == 1 and not json.loads(missing_identity.stdout)["ok"]


def setup(root, monkeypatch):
    root.chmod(0o700)
    monkeypatch.chdir(root)
    monkeypatch.setenv("CODEX_THREAD_ID", "session")
    monkeypatch.delenv("CODEX_ROLLOUT_TRACE_ROOT", raising=False)
    event = dict(session_id="session", cwd=str(root), hook_event_name="SessionStart", source="startup")
    assert context.codex_context_hook(str(root), event) == {}
    return event


def project(root, capture_id="one", *, payload=None, generation=None):
    directory = root / capture_id
    directory.mkdir(mode=0o700)
    if payload is None:
        payload = {"ok": True, "goal_id": "fixture", "requirements": "Preserve final stop condition."}
    result = context.prepare_codex_context(payload, directory=str(root), capture_directory=directory,
        goal_id="fixture", agent_id="agent", surface="quota_packet", capture_id=capture_id,
        continuity_generation=generation).delivery
    return payload, result


@pytest.mark.parametrize("event_name,source", [("SessionStart", "compact"),
    ("SessionStart", "startup"), ("PreCompact", None), ("PostCompact", None)])
def test_lifecycle_invalidates_and_recovers_current_capture_without_bodies(tmp_path, monkeypatch, event_name, source):
    event = setup(tmp_path, monkeypatch)
    payload, first = project(tmp_path)
    assert first["mode"] == "full" and first["context"] == payload
    before = context._state(tmp_path)
    result = context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": event_name, "source": source})
    after = context._state(tmp_path)
    assert before["context_epoch"] != after["context_epoch"] and "candidate" not in after
    assert after["recovery"] == before["recovery"]
    if event_name == "SessionStart":
        body = result["hookSpecificOutput"]["additionalContext"]
        assert first["recovery"]["sha256"] in body and "quota context-read" in body
        # Async handle/error preservation adds 212 characters to the shared
        # read guide. Retain the complete identity/retention clauses; this
        # synthetic allowance does not raise any host output/context limit.
        assert "max_output_tokens=22000" in body and "max_output_tokens=24000" in body
        assert "session_id" in body and "write_stdin" in body and "functions.wait" in body
        assert payload["requirements"] not in body and len(body) < 3350
    else:
        assert result == {}
    _, second = project(tmp_path, "two")
    assert second["mode"] == "full" and second["target"]["context_epoch"] == after["context_epoch"]


def read_pages(root, wire, *, size=3072):
    from loopx.cli_commands.quota_capture import native_context_capture_view

    view = native_context_capture_view(wire, Path(wire["recovery"]["path"]).parent,
                                      context_directory=str(root))
    return capture_pages(view["path"], view["sha256"], size=size)


def capture_pages(path, digest, *, size=3072):
    import argparse
    from loopx.cli_commands.quota_capture import read_context_capture

    pages = []
    offset = 0
    while True:
        page = read_context_capture(argparse.Namespace(capture_file=path,
            capture_sha256=digest, offset=offset, page_bytes=size))
        assert page["ok"]
        pages.append(page)
        if page["eof"]:
            break
        offset = page["next_offset"]
    return pages


def deliver(root, event, pages):
    for page in pages:
        assert context.codex_context_hook(str(root), {**event, "hook_event_name": "PostToolUse",
            "tool_use_id": f"page-{page.get('offset')}", "tool_response": json.dumps(page)}) == {}


@pytest.mark.parametrize("order", ["sequential", "terminal_first", "one_batch"])
def test_selected_read_can_defer_digests_without_losing_coverage(tmp_path, monkeypatch, order):
    from argparse import Namespace
    from loopx.cli_commands.quota_capture import read_context_capture
    from loopx.control_plane.quota import turn_envelope

    event = setup(tmp_path, monkeypatch)
    body = "Preserve this acceptance condition: 核对原始结果。\n" * 45
    _, wire = project(tmp_path, payload={"ok": True, "requirements": body})
    recovery = wire["recovery"]
    pages = []
    offset, selection_digest = 0, None
    while offset is not None:
        page = read_context_capture(Namespace(format="json", capture_file=recovery["path"],
            capture_sha256=recovery["sha256"], offset=offset, page_bytes=1024, select=["/requirements"],
            selection_sha256=selection_digest))
        assert page["ok"], page
        pages.append(page)
        offset = page["next_offset"]
        selection_digest = page["selection_sha256"]
    assert len(pages) == 3 and pages[-1]["eof"]

    calls = []
    run = turn_envelope._turn_envelope_result

    def track(operation, **kwargs):
        if operation == "context_read_sections":
            calls.append(operation)
        return run(operation, **kwargs)

    monkeypatch.setattr(turn_envelope, "_turn_envelope_result", track)
    if order == "sequential":
        deliver(tmp_path, event, pages[:-1])
        assert calls == []
        assert not context._state(tmp_path).get("consumed_pointers")
        deliver(tmp_path, event, pages[-1:])
        assert len(calls) == 1
    elif order == "terminal_first":
        deliver(tmp_path, event, [pages[-1], pages[0]])
        damaged = {**pages[1], "content": "!" + pages[1]["content"][1:]}
        deliver(tmp_path, event, [damaged])
        assert not context._state(tmp_path).get("consumed_pointers")
        deliver(tmp_path, event, pages[1:2])
    else:
        batch = {"content": [{"type": "text", "text": json.dumps(page)} for page in reversed(pages)]}
        assert context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostToolUse",
            "tool_use_id": "selected-pages", "tool_response": batch}) == {}
    state = context._state(tmp_path)
    expected = hashlib.sha256(json.dumps(body, ensure_ascii=False).encode("utf-8")).hexdigest()
    assert state["consumed_pointers"] == {"/requirements": expected}
    assert not state.get("section_reads")
    assert "candidate" not in state and "retained" not in state


@pytest.mark.parametrize("transition", ["same_todo", "other_todo", "compaction", "interrupt", "new_generation"])
def test_unbound_candidates_do_not_change_observed_work_scope(tmp_path, monkeypatch, transition):
    from argparse import Namespace
    from loopx.cli_commands.quota_capture import read_context_capture

    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "requirements": "Previously verified acceptance.",
               "selected_todo": {"todo_id": "todo_bound"}}

    def observe_selection(recovery):
        page = read_context_capture(Namespace(format="json", capture_file=recovery["path"],
            capture_sha256=recovery["sha256"], offset=0, page_bytes=3072, select=["/requirements"]))
        assert page["ok"] and page["eof"]
        deliver(tmp_path, event, [page])

    _, bound = project(tmp_path, payload=payload, generation="first")
    observe_selection(bound["recovery"])
    expected = context._state(tmp_path)["consumed_pointers"]
    assert list(expected) == ["/requirements"]

    _, preview = project(tmp_path, "preview", generation="first", payload={
        **payload, "requirements": "Different candidate acceptance.",
        "selected_todo": {"todo_id": "todo_alternative"},
        "heartbeat_receipt": {"selection_required": True},
    })
    observe_selection(preview["recovery"])
    deliver(tmp_path, event, read_pages(tmp_path, preview))
    state = context._state(tmp_path)
    assert state["read_scope"]["todo_id"] == "todo_bound"
    assert state["consumed_pointers"] == expected
    assert "candidate" not in state

    if transition in {"compaction", "interrupt"}:
        hook = "PreCompact" if transition == "compaction" else "Interrupt"
        context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": hook})
    if transition == "other_todo":
        payload["selected_todo"] = {"todo_id": "todo_alternative"}
    generation = "second" if transition == "new_generation" else "first"
    project(tmp_path, "bound-again", payload=payload, generation=generation)
    observed = context._state(tmp_path).get("consumed_pointers")
    assert observed == (expected if transition == "same_todo" else None)


def test_complete_reader_delivery_allows_delta_without_diagnostics_or_ack(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    assert "candidate" not in context._state(tmp_path)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    state = context._state(tmp_path)
    assert state["candidate"]["basis"] == "native_hook_assumption" and "pending" not in state
    assert "retained" not in state and "active_call" not in state
    # Ordinary tools and normal turn endings preserve the completed baseline.
    for name in ("PreToolUse", "PostToolUse", "Stop", "SessionEnd"):
        context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": name,
            "tool_response": "ordinary tool output"})
    assert context._state(tmp_path) == state
    context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostToolUse",
        "tool_response": {"isError": True, "content": [{"type": "text", "text": "Unrelated tool failed."}]}})
    assert context._state(tmp_path) == state
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == "delta" and second["continuity_basis"] == "captured_file"
    assert not (tmp_path / "traces").exists()
    deliver(tmp_path, event, read_pages(tmp_path, second))
    _, third = project(tmp_path, "three", payload=payload)
    assert third["mode"] == "delta"


@pytest.mark.parametrize("prefix", ["Pre-quota complete.\n", '{"ok":true}\n'])
def test_mixed_stdout_complete_records_establish_original_baseline(tmp_path, monkeypatch, prefix):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Retain complete requirements. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    pages = read_pages(tmp_path, first)
    original = Path(first["recovery"]["path"]).read_bytes()
    context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostToolUse",
        "tool_response": {"exit_code": 0, "output": prefix + json.dumps(pages[0])}})
    deliver(tmp_path, event, pages[1:])
    recovered = context._state(tmp_path)
    assert "pending" not in recovered and recovered["candidate"]["capture_bytes_verified"]
    assert recovered["candidate"]["capture_file"] == first["recovery"]["path"]
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == "delta" and second["base"] == first["target"]
    assert Path(first["recovery"]["path"]).read_bytes() == original


@pytest.mark.parametrize("damage", ["embedded", "quoted", "truncated", "wrong_bytes", "failed"])
def test_mixed_stdout_invalid_page_cannot_establish_baseline(tmp_path, monkeypatch, damage):
    event = setup(tmp_path, monkeypatch)
    _, first = project(tmp_path, payload={"ok": True, "requirements": "Complete original. " * 2000})
    pages = read_pages(tmp_path, first)
    page = dict(pages[0])
    if damage == "wrong_bytes":
        page["content"] = "x" + page["content"][1:]
    text = json.dumps(page)
    if damage == "embedded":
        text = "Quoted example: " + text
    elif damage == "quoted":
        text = json.dumps(text)
    elif damage == "truncated":
        text = text[:-20]
    context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostToolUse",
        "tool_response": {"exit_code": 1 if damage == "failed" else 0,
            "output": "Other command output.\n" + text}})
    deliver(tmp_path, event, pages[1:])
    assert "candidate" not in context._state(tmp_path)
    # Same original missing range restores eligibility without another guard.
    deliver(tmp_path, event, pages[:1])
    assert context._state(tmp_path)["candidate"]["capture_bytes_verified"]


def test_mixed_stdout_can_contain_multiple_complete_page_records(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    _, first = project(tmp_path, payload={"ok": True, "requirements": "Complete original. " * 2000})
    pages = read_pages(tmp_path, first)
    context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostToolUse",
        "tool_response": {"exit_code": 0,
            "output": "Pre-quota.\n" + "\n".join(json.dumps(page) for page in pages) + "\nFinished.\n"}})
    assert context._state(tmp_path)["candidate"]["capture_bytes_verified"]


@pytest.mark.parametrize("location", ["nested", "sibling"])
def test_command_workdir_preserves_native_session_delta_and_recovery(tmp_path, monkeypatch, location):
    event = setup(tmp_path, monkeypatch)
    workspace = tmp_path / "checkout"
    workspace.mkdir()
    command_cwd = workspace / "nested" if location == "nested" else tmp_path / "other-checkout"
    command_cwd.mkdir()
    event["cwd"] = str(workspace)
    context.codex_context_hook(str(tmp_path), event)
    monkeypatch.chdir(workspace)
    payload = {"ok": True, "plan_summary": {
        "requirements": "Keep the original acceptance and stop conditions. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    epoch = context._state(tmp_path)["context_epoch"]
    repo = Path(__file__).resolve().parents[2]
    env = {**os.environ, "PYTHONPATH": str(repo)}
    script = """
import json, sys
from pathlib import Path
from loopx.control_plane.turn_driver.codex_context import prepare_codex_context
root = Path(sys.argv[1])
capture = root / 'two'
capture.mkdir(mode=0o700)
print(json.dumps(prepare_codex_context(json.load(sys.stdin), directory=str(root),
    capture_directory=capture, goal_id='fixture', agent_id='agent',
    surface='quota_packet', capture_id='two').delivery))
"""
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)],
        input=json.dumps(payload), text=True, capture_output=True,
        cwd=command_cwd, env=env, timeout=30, check=True)
    second = json.loads(result.stdout)
    assert second.get("mode") == "delta"
    assert second["target"]["context_epoch"] == epoch
    assert context._state(tmp_path)["cwd"] == str(workspace)
    journal = (tmp_path / "session.json").read_bytes()
    for cwd in (command_cwd, workspace):
        read = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--format", "json", "quota", "context-read",
            "--codex-context-dir", str(tmp_path), "--goal-id", "fixture", "--agent-id", "agent"],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=30, check=True)
        page = json.loads(read.stdout)
        assert page["ok"] and page["sha256"] == second["recovery"]["sha256"]
    assert (tmp_path / "session.json").read_bytes() == journal
    deliver(tmp_path, event, read_pages(tmp_path, second))
    _, third = project(tmp_path, "three", payload=payload)
    assert third["mode"] == "delta"


def test_native_workspace_change_retires_previous_recovery(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"requirements": "Retain authority boundaries. " * 1000}
    _, first = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    epoch = context._state(tmp_path)["context_epoch"]
    workspace = tmp_path / "changed-workspace"
    workspace.mkdir()
    context.codex_context_hook(str(tmp_path), {**event, "cwd": str(workspace), "source": "resume"})
    # A real native workspace transition resets the owning lifecycle, even if
    # the next CLI still happens to run in the old command directory.
    state = context._state(tmp_path)
    assert state["context_epoch"] != epoch
    assert "candidate" not in state and "recovery" not in state
    with pytest.raises(ValueError):
        context.read_codex_context_reference(str(tmp_path), goal_id="fixture", agent_id="agent")
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == "full" and second["context"] == payload


def test_native_reference_exposes_file_continuity_and_preserves_full_recovery(tmp_path, monkeypatch):
    from argparse import Namespace
    from loopx.cli_commands.quota_capture import native_context_capture_view, read_context_capture

    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Keep all requirements. " * 1000},
        "current_control": {"status": "Current controls remain inline. " * 240}}
    _, first = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == "delta" and second["continuity_basis"] == "captured_file"
    view = native_context_capture_view(second, tmp_path / "two", context_directory=str(tmp_path))
    # The default names the files without forcing either body into history.
    assert "content" not in view
    assert view["continuity_basis"] == "captured_file"
    assert view["baseline_reference"]["path"] == first["recovery"]["path"]
    assert view["recovery"]["path"] == second["recovery"]["path"]
    assert [field["pointer"] for field in view["field_index"]] == list("/" + key for key in payload)
    assert "/changes" not in [field["pointer"] for field in view["field_index"]], "index addresses current recovery, never the delta wire"
    for instruction in (view["instruction"], second["recovery"]["instruction"]):
        assert "Native input observation independently verifies" not in instruction
    deliver(tmp_path, event, capture_pages(view["path"], view["sha256"]))
    before = (tmp_path / "session.json").read_bytes()
    # Explicit loss recovery stays available even after a complete delta. Do
    # not turn the engineering assumption into a denial of a full original read.
    page = read_context_capture(Namespace(codex_context_dir=str(tmp_path),
        goal_id="fixture", agent_id="agent", offset=0, page_bytes=3072))
    assert page["ok"] and page["sha256"] == second["recovery"]["sha256"]
    pages = capture_pages(second["recovery"]["path"], page["sha256"])
    assert json.loads("".join(p["content"] for p in pages)) == payload
    assert (tmp_path / "session.json").read_bytes() == before


def test_native_page_zero_without_metadata_room_retains_original_recovery(tmp_path, monkeypatch):
    from loopx.cli_commands import quota_capture
    from loopx.control_plane.quota.error_codes import QuotaDecisionTransportError

    setup(tmp_path, monkeypatch)
    _, wire = project(tmp_path, payload={"ok": True, "requirements": "完整要求🙂" * 1000})
    before = context._state(tmp_path)
    monkeypatch.setattr(quota_capture, "native_context_page_budget", lambda: (64000, 1))
    with pytest.raises(QuotaDecisionTransportError, match="saved original decision"):
        quota_capture.native_context_capture_view(wire, Path(wire["recovery"]["path"]).parent,
            context_directory=str(tmp_path))
    assert context._state(tmp_path) == before
    raw = Path(wire["recovery"]["path"]).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == wire["recovery"]["sha256"]


@pytest.mark.parametrize("mode", ["full", "delta"])
def test_resume_partial_read_does_not_claim_full_model_retention(tmp_path, monkeypatch, mode):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, wire = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, wire))
    if mode == "delta":
        _, wire = project(tmp_path, "two", payload=payload)
        deliver(tmp_path, event, read_pages(tmp_path, wire))
    before = context._state(tmp_path)
    recovery = before["recovery"]
    original = Path(recovery["path"]).read_bytes()
    resumed = {**event, "source": "resume"}
    result = context.codex_context_hook(str(tmp_path), resumed)
    after = context._state(tmp_path)
    assert "candidate" not in after and after["context_epoch"] == before["context_epoch"]
    assert after["recovery"] == recovery
    assert result == {}  # Ordinary resume must not induce a recovery/read loop.
    # Repeated notifications do not rotate the epoch or replace the recovery.
    context.codex_context_hook(str(tmp_path), resumed)
    assert context._state(tmp_path) == after
    pages = capture_pages(recovery["path"], recovery["sha256"])
    assert len(pages) > 1
    deliver(tmp_path, event, pages[:1])
    assert "candidate" not in context._state(tmp_path)
    deliver(tmp_path, event, pages[1:])
    assert Path(recovery["path"]).read_bytes() == original
    assert context._state(tmp_path)["candidate"]["target"]["context_epoch"] == after["context_epoch"]
    _, next_wire = project(tmp_path, "post-resume", payload=payload)
    assert next_wire["mode"] == "delta"  # Ordinary resume keeps this file epoch.


@pytest.mark.parametrize("mode", ["full", "delta"])
def test_fresh_capture_after_resume_does_not_require_reading_old_original(tmp_path, monkeypatch, mode):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, wire = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, wire))
    if mode == "delta":
        _, wire = project(tmp_path, "two", payload=payload)
        deliver(tmp_path, event, read_pages(tmp_path, wire))
    original = wire["recovery"]
    before = Path(original["path"]).read_bytes()
    resumed = context.codex_context_hook(str(tmp_path), {**event, "source": "resume"})
    assert resumed == {}
    assert "candidate" not in context._state(tmp_path)

    # Ordinary resume preserves the file epoch without old-file rereads.
    # Actual compaction is tested separately and starts a fresh full baseline.
    current = {**payload, "current_requirement": "Stop before publishing this new result."}
    _, fresh = project(tmp_path, "fresh", payload=current)
    assert fresh["mode"] == "delta" and fresh["continuity_basis"] == "captured_file"
    assert json.loads(Path(fresh["recovery"]["path"]).read_bytes()) == current
    assert "candidate" not in context._state(tmp_path)
    _, next_wire = project(tmp_path, "after-fresh", payload=current)
    assert next_wire["mode"] == "delta" and next_wire["base"] == fresh["target"]
    assert Path(original["path"]).read_bytes() == before
    assert json.loads("".join(p["content"] for p in capture_pages(
        original["path"], original["sha256"]))) == payload


@pytest.mark.parametrize("failure", ["tail_only", "gap", "truncated", "interrupted", "reader_error", "failed_tool"])
def test_known_incomplete_delivery_cannot_establish_baseline(tmp_path, monkeypatch, failure):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    pages = read_pages(tmp_path, first)
    if failure == "tail_only":
        deliver(tmp_path, event, pages[-1:])  # EOF alone is insufficient
    elif failure == "gap":
        deliver(tmp_path, event, pages[:1] + pages[2:])
    elif failure == "truncated":
        deliver(tmp_path, event, [{**pages[0], "content": pages[0]["content"][:-1]}])
    elif failure == "interrupted":
        deliver(tmp_path, event, pages[:1])
        context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "Interrupt"})
    elif failure == "failed_tool":
        context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PostToolUse",
            "tool_response": {"exit_code": 1, "output": json.dumps(pages[0])}})
    else:
        deliver(tmp_path, event, [{"ok": False, "schema_version": "context_capture_page_v1"}])
    assert "candidate" not in context._state(tmp_path)
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == ("delta" if failure in ("tail_only", "gap") else "full")
    assert "candidate" not in context._state(tmp_path)
    assert second["recovery"]["path"] != first["recovery"]["path"]
    assert json.loads(Path(first["recovery"]["path"]).read_bytes()) == payload


@pytest.mark.parametrize("mode", ["full", "delta"])
@pytest.mark.parametrize("damage", ["changed_bytes", "missing_file", "changed_file", "symlink",
    "failed_mcp", "failed_mcp_nested"])
def test_hook_cli_rejects_changed_page_bytes_and_recovers_original(tmp_path, monkeypatch, mode, damage):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, wire = project(tmp_path, payload=payload)
    if mode == "delta":
        deliver(tmp_path, event, read_pages(tmp_path, wire))
        _, wire = project(tmp_path, "two", payload=payload)
    assert wire["mode"] == mode
    pages = read_pages(tmp_path, wire, size=8192)
    before = context._state(tmp_path)
    recovery = before["recovery"]
    raw = Path(recovery["path"]).read_bytes()
    source = Path(before["pending"]["path"])
    source_raw = source.read_bytes()
    changed = [dict(page) for page in pages]
    # Keep valid JSON, every byte offset and the self-reported digest unchanged.
    # Page coverage and byte length alone cannot distinguish this wrong body.
    first = changed[0]["content"]
    index = next(i for i, char in enumerate(first) if char.isascii() and char.isalpha())
    if damage == "changed_bytes":
        changed[0]["content"] = first[:index] + ("X" if first[index] != "X" else "Y") + first[index + 1:]
        assert len(changed[0]["content"].encode()) == len(first.encode())
        assert json.loads("".join(page["content"] for page in changed))
    elif damage == "changed_file":
        source.write_bytes(source_raw + b" ")  # valid JSON, different pinned digest
    elif damage in {"missing_file", "symlink"}:
        source.unlink()
        if damage == "symlink":
            alias_target = tmp_path / "same-bytes.json"
            alias_target.write_bytes(source_raw)
            source.symlink_to(alias_target)
    repo = Path(__file__).resolve().parents[2]
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    cmd = [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry), "--runtime-root", str(runtime),
        "--format", "json", "quota", "context-hook", "--context-delivery", "on", "--codex-app",
        "--codex-context-dir", str(tmp_path)]

    def hook(values, *, failed=False, nested=False):
        response = {"isError": failed,
            "content": [{"type": "text", "text": json.dumps(page)} for page in values]}
        if nested:
            response = {"exit_code": 0, "output": json.dumps(response)}
        result = subprocess.run(cmd, input=json.dumps({**event, "hook_event_name": "PostToolUse",
            "tool_use_id": "capture-read", "tool_response": response}), capture_output=True, text=True,
            cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(repo)}, timeout=20)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {}

    hook(changed, failed=damage.startswith("failed_mcp"), nested=damage == "failed_mcp_nested")
    assert "candidate" not in context._state(tmp_path)
    assert context._state(tmp_path)["recovery"] == recovery
    if damage in {"missing_file", "changed_file", "symlink"}:
        source.unlink(missing_ok=True)
        source.write_bytes(source_raw)
        source.chmod(0o600)
    assert Path(recovery["path"]).read_bytes() == raw
    # Recover the same full capture, including after a damaged delta. Never
    # reuse the incomplete wire or collect/admit another business decision.
    hook(capture_pages(recovery["path"], recovery["sha256"], size=8192))
    assert context._state(tmp_path)["candidate"]["capture_sha256"] == recovery["sha256"]
    _, after = project(tmp_path, "three", payload=payload)
    assert after["mode"] == "full"  # The failed hook retired the old baseline epoch.
    assert not registry.exists() and not runtime.exists()


def test_legacy_delta_without_pinned_path_recovers_only_from_known_full_capture(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, full = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, full))
    _, delta = project(tmp_path, "two", payload=payload)
    assert delta["mode"] == "delta"
    pages = read_pages(tmp_path, delta)
    state = context._state(tmp_path)
    # An older/incomplete journal has no trusted path for this wire. A path
    # supplied by the tool output cannot repair that missing local reference.
    path = state["pending"].pop("path")
    recovery = state["recovery"]
    context._save(tmp_path, state)
    deliver(tmp_path, event, [{**page, "path": path} for page in pages])
    assert "candidate" not in context._state(tmp_path)
    assert context._state(tmp_path)["recovery"] == recovery
    deliver(tmp_path, event, capture_pages(recovery["path"], recovery["sha256"]))
    assert context._state(tmp_path)["candidate"]["capture_sha256"] == recovery["sha256"]


def test_unverified_page_facts_cannot_promote_through_the_shared_owner(tmp_path, monkeypatch):
    from loopx.control_plane.quota.turn_envelope import update_native_context_lifecycle

    event = setup(tmp_path, monkeypatch)
    _, wire = project(tmp_path)
    pages = read_pages(tmp_path, wire)
    before = context._state(tmp_path)
    updated = update_native_context_lifecycle(before, {**event, "hook_event_name": "PostToolUse"},
        new_epoch="unverified-pages", pages=pages)
    assert "candidate" not in updated and "pending" not in updated
    assert updated["recovery"] == before["recovery"]


@pytest.mark.parametrize("route", ["resume", "projection"])
def test_metadata_only_model_candidate_does_not_prevent_verified_file_diff(tmp_path, monkeypatch, route):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, wire = project(tmp_path, payload=payload)
    pages = read_pages(tmp_path, wire)
    deliver(tmp_path, event, pages)
    before = context._state(tmp_path)
    assert before["candidate"].pop("capture_bytes_verified") is True
    context._save(tmp_path, before)
    if route == "projection":
        _, next_wire = project(tmp_path, "two", payload=payload)
        assert next_wire["mode"] == "delta" and next_wire["continuity_basis"] == "captured_file"
    else:
        context.codex_context_hook(str(tmp_path), {**event, "source": "resume"})
        assert "candidate" not in context._state(tmp_path)
        assert context._state(tmp_path)["recovery"] == before["recovery"]
        deliver(tmp_path, event, pages)
        assert context._state(tmp_path)["candidate"]["capture_bytes_verified"] is True


@pytest.mark.parametrize("damage", ["whitespace", "public_mode"])
def test_verified_candidate_requires_unchanged_private_capture(tmp_path, monkeypatch, damage):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, wire = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, wire))
    candidate = context._state(tmp_path)["candidate"]
    assert candidate["capture_bytes_verified"] is True
    path = Path(candidate["capture_file"])
    if damage == "whitespace":
        path.write_bytes(path.read_bytes() + b" ")  # identical decoded context, different original bytes
    else:
        path.chmod(0o644)
    _, next_wire = project(tmp_path, "two", payload=payload)
    assert next_wire["mode"] == "full" and next_wire["reason"] == "baseline_unavailable"


def test_parallel_and_duplicate_pages_are_idempotent_and_cannot_borrow_other_scope(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    pages = read_pages(tmp_path, first)
    # A subagent's parent session id and another native session never promote it.
    for extra in ({"agent_id": "child"}, {"session_id": "other"}, {"cwd": str(tmp_path.parent)}):
        deliver(tmp_path, {**event, **extra}, pages)
    assert "candidate" not in context._state(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda page: deliver(tmp_path, event, [page]), reversed(pages)))
    state = context._state(tmp_path)
    assert state["candidate"]["basis"] == "native_hook_assumption"
    deliver(tmp_path, event, pages)
    assert context._state(tmp_path) == state
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == "delta"


def test_compaction_reset_recovers_the_same_original_before_new_delta(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    pages = read_pages(tmp_path, first)
    deliver(tmp_path, event, pages)
    old_epoch = context._state(tmp_path)["context_epoch"]
    for name in ("PreCompact", "PostCompact", "SessionStart"):
        reply = context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": name, "source": "compact"})
    reset = context._state(tmp_path)
    assert reset["context_epoch"] != old_epoch and "candidate" not in reset
    assert first["recovery"]["sha256"] in reply["hookSpecificOutput"]["additionalContext"]
    # An optional old-file read can restore understanding, not the new epoch baseline.
    deliver(tmp_path, event, pages)
    assert context._state(tmp_path)["candidate"]["target"]["context_epoch"] == reset["context_epoch"]
    _, second = project(tmp_path, "two", payload=payload)
    assert second["mode"] == "full"


def test_configuration_round_trip_requires_a_new_full_baseline(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload, generation="enabled-before-off")
    deliver(tmp_path, event, read_pages(tmp_path, first))
    _, second = project(tmp_path, "two", payload=payload, generation="enabled-after-off")
    assert second["mode"] == "full" and second["reason"] == "baseline_unavailable"
    deliver(tmp_path, event, read_pages(tmp_path, second))
    _, third = project(tmp_path, "three", payload=payload, generation="enabled-after-off")
    assert third["mode"] == "delta"



def test_primary_write_failure_preserves_small_recovery_and_does_not_create_ack(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    _, wire = project(tmp_path)
    def unavailable(*args, **kwargs):
        raise OSError("synthetic journal unavailable")
    monkeypatch.setattr(context, "_save", unavailable)
    result = context.codex_context_hook(str(tmp_path), {**event, "source": "compact"})
    assert wire["recovery"]["sha256"] in result["hookSpecificOutput"]["additionalContext"]
    assert not (tmp_path / "session.json").exists()
    assert Path(wire["recovery"]["path"]).exists()


@pytest.mark.parametrize("event_name", ["SessionStart", "PreCompact", "PostCompact"])
@pytest.mark.parametrize("failure", ["read", "reduction", "invalid_edits"])
def test_hook_failure_under_lock_cannot_resurrect_a_completed_baseline(tmp_path, monkeypatch, event_name, failure):
    from loopx.cli_commands.quota_capture import read_context_capture
    from argparse import Namespace

    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    assert context._state(tmp_path)["candidate"]["capture_bytes_verified"] is True
    recovery = first["recovery"]
    original = Path(recovery["path"]).read_bytes()

    def unavailable(*args, **kwargs):
        raise OSError("synthetic journal read unavailable") if failure == "read" else ValueError("invalid lifecycle result")

    with monkeypatch.context() as failed:
        if failure == "read":
            failed.setattr(context, "_state", unavailable)
        elif failure == "invalid_edits":
            failed.setattr("loopx.control_plane.quota.turn_envelope._turn_envelope_result",
                           lambda *args, **kwargs: {"changes": [{"path": ["missing", "key"], "value": True}]})
        else:
            failed.setattr("loopx.control_plane.quota.turn_envelope.update_native_context_lifecycle", unavailable)
        result = context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": event_name, "source": "compact"})
    if event_name == "SessionStart" and failure != "read":
        assert recovery["command"] in result["hookSpecificOutput"]["additionalContext"]
    else:
        assert result == {}

    # The read/reducer can recover on the very next call. That must not revive
    # the candidate that missed this known invalidation. The immutable original
    # remains available through the already-delivered explicit reference.
    page = read_context_capture(Namespace(capture_file=recovery["path"], capture_sha256=recovery["sha256"],
                                         offset=0, page_bytes=8192))
    assert page["ok"] and original.startswith(page["content"].encode())
    assert Path(recovery["path"]).read_bytes() == original
    _, fallback = project(tmp_path, "after-failure", payload=payload)
    assert fallback.get("mode", "full") == "full" and fallback.get("context", fallback) == payload
    context.codex_context_hook(str(tmp_path), event)
    _, next_wire = project(tmp_path, "after-restart", payload=payload)
    assert next_wire["mode"] == "full"


def _assert_recovery_after_fallback(root, event, source, capture):
    import argparse
    import hashlib
    from loopx.cli_commands.quota_capture import read_context_capture

    hook = context.codex_context_hook(str(root), {**event, "source": source})
    args = argparse.Namespace(codex_context_dir=str(root), goal_id="fixture", agent_id="agent",
                              offset=0, page_bytes=8192)
    page = read_context_capture(args)
    if capture is None:
        assert hook == {} and page["ok"] is False and "content" not in page
        return
    raw = capture.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    assert page["ok"] is True and page["sha256"] == digest
    assert page["content"].encode() == raw[:len(page["content"].encode())]
    if hook:
        assert digest in hook["hookSpecificOutput"]["additionalContext"]
    else:
        assert source == "resume"  # The exact recovery remains available without a reread prompt.


@pytest.mark.parametrize("source", ["compact", "resume"])
def test_large_capture_keeps_current_full_recovery(tmp_path, monkeypatch, source):
    from loopx.control_plane.effect_runtime import MAX_REQUEST_BYTES

    event = setup(tmp_path, monkeypatch)
    before = {"ok": True, "goal_id": "fixture", "stop": "Stop before publication.",
              "plan_summary": {"requirements": "x" * (MAX_REQUEST_BYTES // 2 + 8192)}}
    after = {**before, "stop": "Stop before publication or deployment."}
    _, first = project(tmp_path, payload=before)
    original = Path(first["recovery"]["path"]).read_bytes()
    assert len(original) < MAX_REQUEST_BYTES
    deliver(tmp_path, event, read_pages(tmp_path, first, size=8192))
    _, delivered = project(tmp_path, "two", payload=after)
    assert delivered["mode"] == "delta"
    current_capture = tmp_path / "two/projection.json"
    assert json.loads(current_capture.read_bytes()) == after
    _assert_recovery_after_fallback(tmp_path, event, source, current_capture)
    assert Path(first["recovery"]["path"]).read_bytes() == original


@pytest.mark.parametrize("source", ["compact", "resume"])
@pytest.mark.parametrize("failed_write", ["recovery", "candidate"])
def test_journal_failure_never_recovers_previous_capture(tmp_path, monkeypatch, source, failed_write):
    event = setup(tmp_path, monkeypatch)
    _, first = project(tmp_path)
    original = Path(first["recovery"]["path"]).read_bytes()
    current_capture = tmp_path / "two/projection.json"
    original_save, failures = context._save, []

    def fail_current_write(root, state):
        current_recovery = state.get("recovery", {}).get("sha256") not in (None, first["recovery"]["sha256"])
        current_candidate = isinstance(state.get("recovery", {}).get("target"), dict)
        if current_recovery and (failed_write == "recovery" or current_candidate):
            failures.append(failed_write)
            raise OSError("synthetic current publication unavailable")
        original_save(root, state)

    with monkeypatch.context() as publication:
        publication.setattr(context, "_save", fail_current_write)
        payload, delivered = project(tmp_path, "two", payload={"ok": True, "goal_id": "fixture",
            "requirements": "Preserve the changed source and stop before deployment."})
    assert failures and delivered.get("context", delivered) == payload
    assert json.loads(current_capture.read_bytes()) == payload
    _assert_recovery_after_fallback(tmp_path, event, source,
                                   current_capture if failed_write == "candidate" else None)
    assert Path(first["recovery"]["path"]).read_bytes() == original


@pytest.mark.parametrize("source", ["compact", "resume"])
@pytest.mark.parametrize("caller", ["missing_session", "foreign_session"])
def test_fallback_identity_restoration_keeps_recovery_scoped(tmp_path, monkeypatch, source, caller):
    event = setup(tmp_path, monkeypatch)
    _, first = project(tmp_path)
    original_capture = Path(first["recovery"]["path"])
    original = original_capture.read_bytes()
    context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "PreToolUse", "tool_use_id": "guard"})
    with monkeypatch.context() as native_tool:
        if caller == "missing_session":
            native_tool.delenv("CODEX_THREAD_ID")
        else:
            native_tool.setenv("CODEX_THREAD_ID", "foreign-session")
        payload, delivered = project(tmp_path, "two", payload={"ok": True, "goal_id": "fixture",
            "requirements": "Changed source; stop before deployment."})
    assert delivered == payload
    _assert_recovery_after_fallback(tmp_path, event, source,
        original_capture if caller == "foreign_session" else None)
    assert original_capture.read_bytes() == original


@pytest.mark.parametrize("failure", ["invalidation", "lock"])
def test_unavailable_recovery_boundary_refuses_current_publication(tmp_path, monkeypatch, failure):
    from loopx.control_plane.quota.error_codes import QuotaDecisionTransportError

    setup(tmp_path, monkeypatch)
    _, first = project(tmp_path)
    journal = tmp_path / "session.json"
    original = journal.read_bytes()
    unlink = Path.unlink

    def unavailable(*args, **kwargs):
        raise OSError("synthetic journal publication unavailable")

    def cannot_invalidate(path, *args, **kwargs):
        if path == journal:
            raise OSError("synthetic journal invalidation unavailable")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as publication:
        publication.setattr(context, "_save", unavailable)
        publication.setattr(Path, "unlink", cannot_invalidate)
        if failure == "lock":
            publication.setattr(context, "_locked", unavailable)
        with pytest.raises(QuotaDecisionTransportError):
            project(tmp_path, "two", payload={"ok": True, "goal_id": "fixture", "requirements": "Current source."})
    assert journal.read_bytes() == original
    assert json.loads(Path(first["recovery"]["path"]).read_bytes())["requirements"] == "Preserve final stop condition."


@pytest.mark.parametrize("damage", ["missing", "corrupt", "symlink", "public", "invalid_workspace",
    "missing_epoch", "invalid_epoch", "read_failure", "projection_failure"])
def test_invalid_journal_falls_back_to_original_full(tmp_path, monkeypatch, damage):
    event = setup(tmp_path, monkeypatch)
    project(tmp_path)
    path = tmp_path / "session.json"
    before = path.read_bytes()
    if damage == "missing":
        path.unlink()
    elif damage == "corrupt":
        path.write_text("{partial")
    elif damage == "symlink":
        other = tmp_path / "other.json"
        path.rename(other)
        path.symlink_to(other)
    elif damage == "public":
        path.chmod(0o644)
    elif damage == "invalid_workspace":
        state = context._state(tmp_path)
        state["cwd"] = None
        context._save(tmp_path, state)
    elif damage in {"missing_epoch", "invalid_epoch"}:
        state = context._state(tmp_path)
        state.pop("context_epoch")
        if damage == "invalid_epoch":
            state["context_epoch"] = 3
        context._save(tmp_path, state)
    with monkeypatch.context() as failed:
        if damage in {"read_failure", "projection_failure"}:
            def unavailable(*args, **kwargs):
                raise OSError("synthetic pre-publication IO unavailable")
            failed.setattr(context, "_state" if damage == "read_failure" else "capture_context_projection", unavailable)
        payload, full = project(tmp_path, "two")
    assert full == payload
    if damage == "symlink":
        assert other.read_bytes() == before
    _assert_recovery_after_fallback(tmp_path, event, "compact", None)


@pytest.mark.skipif(os.name != "posix", reason="Codex App lifecycle hooks require POSIX")
def test_installed_delta_hook_requires_current_session_binding(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    registry = tmp_path / ".loopx" / "registry.json"
    registry.parent.mkdir()
    binding = dict(host_surface="codex-app", agent_id="member", thread_id="work")
    event = dict(session_id="work", cwd=str(tmp_path.resolve()), hook_event_name="SessionStart", source="startup")
    env = {key: os.environ[key] for key in ("PATH", "HOME", "TMPDIR") if key in os.environ}
    env.update(LOOPX_USAGE_PING="0", PYTHONPATH=str(Path(__file__).resolve().parents[2]))

    def emit(*bindings, extra=None, stopped=False, options=()):
        goal = {"id": "one", "coordination": {
            "registered_agents": ["member", "peer"], "thread_agent_bindings": bindings}}
        if stopped:
            goal["activation"] = {"state": "stopped"}
        registry.write_text(json.dumps({"schema_version": "0.1", "common_runtime_root": str(runtime), "goals": [goal]}))
        original = registry.read_bytes()
        result = subprocess.run([sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
            "--format", "json", "quota", "context-hook", "--codex-app", "--delta-hook-only", *options],
            cwd=tmp_path, env=env, input=json.dumps({**event, **(extra or {})}), text=True, capture_output=True, timeout=30)
        assert result.returncode == 0 and json.loads(result.stdout) == {}, result.stderr
        assert registry.read_bytes() == original

    for name in ("SessionStart", "PreCompact", "PostCompact"):
        emit(binding, extra={"session_id": "ordinary", "hook_event_name": name})
        assert not (runtime / "context-delivery").exists()
    emit()
    emit({**binding, "host_surface": "codex-cli-tui"})
    emit({**binding, "agent_id": "removed"})
    emit(binding, {**binding, "agent_id": "peer"})
    emit(binding, stopped=True)
    emit(binding, extra={"agent_id": "child"})
    emit(binding, extra={"cwd": str(tmp_path.parent)})
    emit(binding, extra={"session_id": " work "})
    emit(binding, options=("--codex-context-root", str(tmp_path)))
    assert not (runtime / "context-delivery").exists()
    assert not (tmp_path / hashlib.sha256(b"work").hexdigest()).exists()

    emit(binding)
    journal, = (runtime / "context-delivery").glob("*/session.json")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_THREAD_ID", "work")
    project(journal.parent)
    before = journal.read_bytes()
    assert json.loads(before)["session_id"] == "work"
    emit(extra={"hook_event_name": "SessionStart", "source": "resume"})
    emit(extra={"hook_event_name": "PostCompact"})
    assert journal.read_bytes() == before
    emit(binding, extra={"hook_event_name": "PostCompact"})
    assert json.loads(journal.read_bytes())["context_epoch"] != json.loads(before)["context_epoch"]


def test_real_hook_cli_is_transport_only_without_registry_or_installation(tmp_path):
    directory = tmp_path / "native"
    directory.mkdir(mode=0o700)
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    cmd = [sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry), "--runtime-root", str(runtime),
        "quota", "context-hook", "--context-delivery", "on", "--codex-app", "--codex-context-dir", str(directory)]
    event = dict(session_id="session", cwd=str(tmp_path), hook_event_name="SessionStart", source="startup")
    result = subprocess.run(cmd, input=json.dumps(event), capture_output=True, text=True, timeout=20,
        cwd=Path(__file__).resolve().parents[2])
    assert result.returncode == 0 and json.loads(result.stdout) == {}, result.stderr
    assert context._state(directory)["session_id"] == "session"
    assert not registry.exists() and not runtime.exists()


def test_real_hook_cli_handles_standalone_and_late_postcompact(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Keep every accepted requirement. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    journal = tmp_path / "session.json"
    before = json.loads(journal.read_bytes())
    assert "candidate" in before
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    installed_cli = os.environ.get("LOOPX_NATIVE_CONTEXT_CLI")
    cli = [installed_cli] if installed_cli else [sys.executable, "-m", "loopx.entrypoint"]

    def hook(name, *, enabled=True, **fields):
        result = subprocess.run([*cli, "--registry", str(registry), "--runtime-root", str(runtime),
            "quota", "context-hook", "--context-delivery", "on" if enabled else "off", "--codex-app",
            "--codex-context-dir", str(tmp_path)], input=json.dumps({**event, "hook_event_name": name, **fields}),
            capture_output=True, text=True, timeout=20, cwd=Path(__file__).resolve().parents[2])
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    original = journal.read_bytes()
    for name, fields in [("PostCompact", {"session_id": "foreign"}),
                         ("PostCompact", {"cwd": str(tmp_path.parent)}),
                         ("PostToolUse", {"tool_response": "ordinary tool output"}), ("Stop", {})]:
        assert hook(name, **fields) == {}
        assert journal.read_bytes() == original
    assert hook("PostCompact", enabled=False) == {}
    assert journal.read_bytes() == original

    # PostCompact must invalidate on its own, without an earlier PreCompact or
    # SessionStart hiding an ignored public event. Reordered duplicates converge.
    reset_epoch = None
    for name in ("PostCompact", "PreCompact", "SessionStart", "PostCompact"):
        hook(name, source="compact")
        after = json.loads(journal.read_bytes())
        assert "candidate" not in after and "pending" not in after
        assert after["recovery"] == before["recovery"]
        assert after["context_epoch"] != before["context_epoch"]
        reset_epoch = reset_epoch or after["context_epoch"]
        assert after["context_epoch"] == reset_epoch

    _, current = project(tmp_path, "after-compact", payload=payload)
    assert current["mode"] == "full"
    deliver(tmp_path, event, read_pages(tmp_path, current))
    before_late = json.loads(journal.read_bytes())
    assert "candidate" in before_late
    assert hook("PostCompact") == {}
    after_late = json.loads(journal.read_bytes())
    assert "candidate" not in after_late and after_late["context_epoch"] != before_late["context_epoch"]
    assert after_late["recovery"] == before_late["recovery"]
    assert json.loads(Path(current["recovery"]["path"]).read_bytes()) == payload
    # These public transport commands must not perform guard/admission/spend.
    assert not registry.exists() and not runtime.exists()


@pytest.mark.parametrize(
    "prefetch_overrides",
    [
        pytest.param({"max_output_bytes": 127}, id="byte-cap-too-small"),
        pytest.param({"max_output_bytes": 65537}, id="byte-cap-too-large"),
        pytest.param({"reclaimed_turns": "unknown"}, id="invalid-reclaimed-turns"),
        pytest.param({"open_obligations": 12}, id="invalid-obligations"),
    ],
)
def test_real_hook_cli_retains_original_capture_when_prefetch_is_rejected(tmp_path, monkeypatch, prefetch_overrides):
    event = setup(tmp_path, monkeypatch)
    original, first = project(tmp_path)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    installed_cli = os.environ.get("LOOPX_NATIVE_CONTEXT_CLI")
    cli = [installed_cli] if installed_cli else [sys.executable, "-m", "loopx.entrypoint"]
    command = [*cli, "--registry", str(registry), "--runtime-root", str(runtime),
        "quota", "context-hook", "--context-delivery", "on", "--codex-app",
        "--codex-context-dir", str(tmp_path)]
    event.update(source="compact", epoch_prefetch={
        "enabled": True,
        "initiator": "turn_driver",
        "max_output_bytes": 256,
        "prefetch_command": ["cat", first["recovery"]["path"]],
        **prefetch_overrides,
    })
    for _ in range(2):
        result = subprocess.run(command, input=json.dumps(event), capture_output=True, text=True, timeout=20,
            cwd=Path(__file__).resolve().parents[2])
        assert result.returncode == 0, result.stderr
        output = json.loads(result.stdout)["hookSpecificOutput"]
        assert first["recovery"]["sha256"] in output["additionalContext"]
        assert "quota context-read" in output["additionalContext"]
        assert "epochPrefetch" not in output
    recovery = first["recovery"]
    pages = capture_pages(recovery["path"], recovery["sha256"])
    assert json.loads("".join(page["content"] for page in pages)) == original
    assert not (tmp_path / "epoch_prefetch.sqlite").exists()
    assert not registry.exists() and not runtime.exists()


def test_real_hook_cli_retires_unreadable_journal_before_io_recovers(tmp_path, monkeypatch):
    event = setup(tmp_path, monkeypatch)
    payload = {"ok": True, "plan_summary": {"requirements": "Preserve every obligation. " * 1000}}
    _, first = project(tmp_path, payload=payload)
    deliver(tmp_path, event, read_pages(tmp_path, first))
    journal = tmp_path / "session.json"
    original = Path(first["recovery"]["path"]).read_bytes()
    journal.chmod(0o644)  # The real reader must reject a non-private journal.
    registry, runtime = tmp_path / "absent-registry.json", tmp_path / "absent-runtime"
    installed_cli = os.environ.get("LOOPX_NATIVE_CONTEXT_CLI")
    cli = [installed_cli] if installed_cli else [sys.executable, "-m", "loopx.entrypoint"]
    result = subprocess.run([*cli, "--registry", str(registry),
        "--runtime-root", str(runtime), "quota", "context-hook", "--context-delivery", "on", "--codex-app",
        "--codex-context-dir", str(tmp_path)], input=json.dumps({**event, "hook_event_name": "PreCompact"}),
        capture_output=True, text=True, timeout=20, cwd=Path(__file__).resolve().parents[2])
    assert result.returncode == 0 and json.loads(result.stdout) == {}, result.stderr
    if journal.exists():
        journal.chmod(0o600)  # Simulate IO recovery; never rewrite the candidate.
    _, fallback = project(tmp_path, "after-cli-failure", payload=payload)
    assert fallback.get("mode", "full") == "full" and fallback.get("context", fallback) == payload
    assert Path(first["recovery"]["path"]).read_bytes() == original
    assert not registry.exists() and not runtime.exists()


@pytest.mark.parametrize("damage", [None, "session", "workspace", "goal", "agent", "missing_scope", "missing", "corrupt", "public", "symlink"])
def test_lost_hook_reference_is_scoped_read_only_and_pins_later_pages(tmp_path, monkeypatch, damage):
    import argparse
    from loopx.cli_commands.quota_capture import read_context_capture

    event = setup(tmp_path, monkeypatch)
    _, first = project(tmp_path, payload={"goal_id": "fixture", "requirements": "保留🙂" * 400})
    journal = tmp_path / "session.json"
    args = argparse.Namespace(codex_context_dir=str(tmp_path), goal_id="fixture", agent_id="agent",
                              offset=0, page_bytes=256)
    if damage == "session":
        monkeypatch.setenv("CODEX_THREAD_ID", "other")
    elif damage == "workspace":
        context.codex_context_hook(str(tmp_path), {**event, "cwd": str(tmp_path.parent), "source": "resume"})
    elif damage in {"goal", "agent"}:
        setattr(args, damage + "_id", "other")
    elif damage == "missing_scope":
        state = context._state(tmp_path)
        state["recovery"].pop("goal_id")
        context._save(tmp_path, state)
    elif damage == "missing":
        journal.unlink()
    elif damage == "corrupt":
        journal.write_text("{broken")
    elif damage == "public":
        journal.chmod(0o644)
    elif damage == "symlink":
        original = tmp_path / "original.json"
        journal.rename(original)
        journal.symlink_to(original)
    before = journal.read_bytes() if journal.exists() else None
    page = read_context_capture(args)
    assert (journal.read_bytes() if journal.exists() else None) == before
    assert page["ok"] is (damage is None)
    if damage:
        assert "content" not in page
        return
    assert page["sha256"] == first["recovery"]["sha256"] and page["offset"] == 0
    assert "--codex-context-dir" not in page["next_command"]
    assert first["recovery"]["sha256"] in page["next_command"]
    # Publication can move the selector; the first page's explicit next command
    # must continue the original capture, never silently switch to the new one.
    _, second = project(tmp_path, "two", payload={"goal_id": "fixture", "requirements": "changed " * 400})
    assert second["recovery"]["sha256"] != page["sha256"]
    args.capture_file = first["recovery"]["path"]
    args.capture_sha256 = first["recovery"]["sha256"]
    args.codex_context_dir = None
    args.offset = page["next_offset"]
    rest = read_context_capture(args)
    assert rest["ok"] and rest["sha256"] == page["sha256"]
    assert rest["content"] == Path(args.capture_file).read_bytes()[args.offset:args.offset + len(rest["content"].encode())].decode()
    args.codex_context_dir = str(tmp_path)
    assert not read_context_capture(args)["ok"]  # no mixed moving and pinned selectors



@pytest.mark.parametrize(("setting", "host_args", "expected"), [
    # Automatic delivery exercises every declaration through the common resolver.
    (None, [], None),
    (None, ["--codex-app"], "codex_app_heartbeat"),
    (None, ["--runtime-profile", "codex_app_heartbeat"], "codex_app_heartbeat"),
    (None, ["--runtime-profile", "codex_app_ssh_goal"], "codex_app_ssh_goal"),
    (None, ["--host-surface", "codex_app_ssh", "--scheduler-owner", "agent_cli_loop", "--execution-mode", "interactive"], "codex_app_ssh_goal"),
    (None, ["--host-surface", "codex_app_ssh", "--scheduler-owner", "host_automation", "--execution-mode", "hosted_automation"], None),
    (None, ["--host-surface", "codex_app", "--scheduler-owner", "host_automation", "--execution-mode", "hosted_automation"], "codex_app_heartbeat"),
    (None, ["--host-surface", "codex_cli", "--scheduler-owner", "outer_controller", "--execution-mode", "isolated_headless"], None),
    (None, ["--runtime-profile", "generic_cli"], None),
    (None, ["--runtime-profile", "claude_code"], None),
    (None, ["--runtime-profile", "codex_cli"], None),
    (None, ["--host-surface", "codex_app"], None),
    (None, ["--codex-app", "--host-surface", "codex_cli"], None),
    (None, ["--codex-app", "--runtime-profile", "generic_cli"], None),
    (None, ["--codex-app", "--trae_app"], None),
    # Explicit on requires a supported mode. Off bypasses resolution here
    # because these cases do not request delta delivery separately.
    ("on", [], None),
    ("on", ["--codex-app"], "codex_app_heartbeat"),
    ("on", ["--runtime-profile", "codex_app_ssh_goal"], "codex_app_ssh_goal"),
    ("on", ["--runtime-profile", "generic_cli"], None),
    ("on", ["--codex-app", "--host-surface", "codex_cli"], None),
    ("on", ["--codex-app", "--trae_app"], None),
    ("off", ["--codex-app"], None),
    ("off", ["--runtime-profile", "codex_app_ssh_goal"], None),
    ("off", ["--codex-app", "--trae_app"], None),
])
def test_activation_reuses_declared_host_mode_and_off_is_inert(tmp_path, monkeypatch, setting, host_args, expected):
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import handle_native_context_command

    # Ambient native environment is not an independent activation or mode proof.
    monkeypatch.setenv("CODEX_THREAD_ID", "ambient-native-session")
    monkeypatch.delenv("LOOPX_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY", raising=False)
    tmp_path.chmod(0o700)
    args = ["--format", "json", "quota", "context-config", "--codex-context-dir", str(tmp_path),
            "--goal-id", "fixture", "--agent-id", "agent", *host_args]
    if setting is not None:
        args += ["--context-delivery", setting]
    results = []
    parsed = build_parser().parse_args(args)
    code = handle_native_context_command(parsed, print_payload=lambda value, *_: results.append(value))
    result = results[0]
    if setting == "on" and expected is None:
        assert code == 1 and result["ok"] is False
        assert "supported declared run mode" in result["reason"]
        assert "--context-delivery off" in result["reason"]
        assert "native_config" not in result and list(tmp_path.iterdir()) == []
        return
    assert code == 0 and result["ok"] is True
    activation = result["context_delivery"]
    expected = expected if setting != "off" else None
    assert activation["requested"] == (setting or "auto")
    assert activation["enabled"] is (expected is not None) and activation["scenario"] == expected
    assert activation["supported_scenarios"] == ["codex_benchmark_heartbeat", "codex_app_heartbeat", "codex_app_ssh_goal"]
    if expected is None:
        assert "native_config" not in result
    else:
        for entries in result["native_config"]["hooks"].values():
            assert "--context-delivery on" in entries[0]["hooks"][0]["command"]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("setting", ["true", "generic_cli", "claude_code", "all", "codex_app_heartbeat"])
def test_context_activation_rejects_non_binary_settings(setting):
    from loopx.cli import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["quota", "context-config", "--context-delivery", setting])


@pytest.mark.parametrize("mode,setting,expected", [("heartbeat", "on", True), ("plain", "on", False),
    (None, "on", False), ("heartbeat", "off", False)])
def test_benchmark_activation_uses_existing_explicit_worker_declaration(monkeypatch, mode, setting, expected):
    from loopx.cli import build_parser
    from loopx.cli_commands.quota_capture import native_context_activation

    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "on")
    if mode is not None:
        monkeypatch.setenv("LOOPX_EXECUTION_MODE", mode)
    else:
        monkeypatch.delenv("LOOPX_EXECUTION_MODE", raising=False)
    args = build_parser().parse_args(["quota", "context-config", "--runtime-profile", "generic_cli",
        "--context-delivery", setting])
    if setting == "on" and not expected:
        with pytest.raises(ValueError, match="supported declared run mode"):
            native_context_activation(args)
        return
    result = native_context_activation(args)
    assert result["enabled"] is expected
    assert result["scenario"] == ("codex_benchmark_heartbeat" if expected else None)


@pytest.mark.parametrize("read_mode", ["none", "index", "selected"])
def test_new_compaction_cycle_gets_full_file_then_unread_file_deltas(tmp_path, monkeypatch, read_mode):
    from argparse import Namespace
    from loopx.cli_commands.quota_capture import read_context_capture, native_context_capture_view

    event = setup(tmp_path, monkeypatch)
    original = {"ok": True, "requirements": {"stop": False, "text": "Keep all requirements. " * 2000},
        "evidence": {"notes": "Optional historical material. " * 2000}}
    _, first = project(tmp_path, payload=original)
    if read_mode != "none":
        page = read_context_capture(Namespace(capture_file=first["recovery"]["path"],
            capture_sha256=first["recovery"]["sha256"], format="json", offset=0,
            select=None if read_mode == "index" else ["/requirements/stop"],
            list_fields=read_mode == "index", page_bytes=8192, max_page_output_bytes=24000))
        assert page["ok"] and page["eof"]
        deliver(tmp_path, event, [page])
    assert "candidate" not in context._state(tmp_path)
    reply = context.codex_context_hook(str(tmp_path), {**event, "source": "compact"})
    assert "full-file traversal is not a prerequisite" in reply["hookSpecificOutput"]["additionalContext"]
    revised = {**original, "requirements": {**original["requirements"], "stop": True}}
    _, new_base = project(tmp_path, "after-compact", payload=revised)
    assert new_base["mode"] == "full" and new_base["context"] == revised
    assert new_base["target"]["context_epoch"] != first["target"]["context_epoch"]
    # No full read of this new base is required to compare the next version.
    _, next_wire = project(tmp_path, "next-turn", payload=revised)
    assert next_wire["mode"] == "delta" and next_wire["continuity_basis"] == "captured_file"
    assert next_wire["base"] == new_base["target"]
    view = native_context_capture_view(next_wire, tmp_path / "next-turn", context_directory=str(tmp_path))
    assert "content" not in view and "offset" not in view
    assert len(json.dumps(view).encode()) < 8192
    assert view["baseline_reference"]["sha256"] == new_base["recovery"]["sha256"]
    assert json.loads(Path(view["recovery"]["path"]).read_bytes()) == revised
    assert "candidate" not in context._state(tmp_path)
    assert hashlib.sha256(Path(view["path"]).read_bytes()).hexdigest() == view["sha256"]


@pytest.mark.parametrize("damage", ["deleted", "changed", "symlink", "scope"])
def test_unread_file_baseline_must_still_be_available_exact_and_scoped(tmp_path, monkeypatch, damage):
    setup(tmp_path, monkeypatch)
    original = {"requirements": "Keep every constraint. " * 2000}
    _, first = project(tmp_path, payload=original)
    path = Path(first["recovery"]["path"])
    if damage == "deleted":
        path.unlink()
    elif damage == "changed":
        path.write_bytes(path.read_bytes() + b" ")
    elif damage == "symlink":
        moved = path.with_suffix(".moved")
        path.rename(moved)
        path.symlink_to(moved)
    else:
        state = context._state(tmp_path)
        state["recovery"]["target"]["agent_id"] = "foreign-agent"
        context._save(tmp_path, state)
    _, second = project(tmp_path, "two", payload=original)
    assert second["mode"] == "full" and second["context"] == original
    assert "baseline_reference" not in second


@pytest.mark.parametrize("before,after", [
    (9007199254740992, 9007199254740993), (1, 9007199254740993), (9007199254740993, 1),
    (1, 1.0), (1.0, 1), (0.0, -0.0), (-0.0, 0.0),
    ({"nested": [1]}, {"nested": [1.0]}),
])
def test_file_delta_falls_back_before_numeric_normalization_can_hide_changes(tmp_path, monkeypatch, before, after):
    from argparse import Namespace
    from loopx.cli_commands.quota_capture import native_context_capture_view, read_context_capture

    setup(tmp_path, monkeypatch)
    body = "Same unchanged requirements. " * 1000
    project(tmp_path, payload={"body": body, "counter": before})
    _, result = project(tmp_path, "two", payload={"body": body, "counter": after})
    assert result["mode"] == "full"
    assert "baseline_reference" not in result
    view = native_context_capture_view(result, tmp_path / "two", context_directory=str(tmp_path))
    assert view["path"] == result["recovery"]["path"]
    assert hashlib.sha256(Path(view["path"]).read_bytes()).hexdigest() == view["sha256"]
    page = read_context_capture(Namespace(capture_file=view["path"], capture_sha256=view["sha256"],
        format="json", offset=0, page_bytes=64000, max_page_output_bytes=64000))
    assert page["eof"]
    # Numeric equality conflates integer/float types and the sign of zero.
    # The public reader must preserve the independently supplied source value.
    assert json.dumps(json.loads(page["content"])["counter"]) == json.dumps(after)


@pytest.mark.parametrize("before,after", [(1, 2), (True, 1), (0.25, 0.5)])
def test_exact_bridge_numbers_still_use_file_deltas(tmp_path, monkeypatch, before, after):
    setup(tmp_path, monkeypatch)
    body = "Same unchanged requirements. " * 1000
    project(tmp_path, payload={"body": body, "counter": before})
    _, result = project(tmp_path, "two", payload={"body": body, "counter": after})
    assert result["mode"] == "delta" and result["continuity_basis"] == "captured_file"
    assert "baseline_reference" in result
    assert json.dumps(result["changes"]["changed"]["counter"]["value"]) == json.dumps(after)


def test_unchanged_integral_floats_inherit_without_rewriting_their_parent(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    original = {"body": "Same unchanged requirements. " * 1000,
        "state": {"number": 1.0, "a": False, "b": False, "c": False}, "array": [-0.0, "old"]}
    current = {**original, "state": {**original["state"], "a": True, "b": True, "c": True},
        "array": [-0.0, "new"]}
    _, first = project(tmp_path, payload=original)
    _, result = project(tmp_path, "two", payload=current)
    assert result["mode"] == "delta"
    edits = result["changes"]["changed"]
    # A short parent replacement would normalize both original numeric values.
    # These literals update only independently specified nonnumeric children.
    assert edits["state"] == {"values": {key: True for key in ("a", "b", "c")}}
    assert edits["array"] == {"items": {"1": {"value": "new"}}}
    saved = json.loads(Path(first["recovery"]["path"]).read_bytes())
    saved["state"].update({key: True for key in ("a", "b", "c")})
    saved["array"][1] = "new"
    assert json.dumps(saved, sort_keys=True) == json.dumps(current, sort_keys=True)


def test_numeric_subtree_cannot_relocate_a_float_into_an_integer_field(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    original = {"source": {"number": 1.0, "description": "Same source text. " * 2000}}
    current = {**original, "destination": {**original["source"], "number": 1}}
    project(tmp_path, payload=original)
    _, result = project(tmp_path, "two", payload=current)
    assert result["mode"] == "delta"
    destination = result["changes"]["changed"]["destination"]
    assert "from" not in destination  # Whole-subtree reuse would copy 1.0.
    assert json.dumps(destination["changed"]["number"]["value"]) == "1"


def test_codex_context_hook_shares_effect_runtime_request_scope(tmp_path, monkeypatch):
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.quota import turn_envelope
    from loopx.control_plane.turn_driver import semantic_unit_hook

    event = setup(tmp_path, monkeypatch)
    project(tmp_path)

    seen: list[object | None] = []
    orig_update = turn_envelope.update_native_context_lifecycle
    orig_semantic = semantic_unit_hook.run_locked_semantic_unit_hook
    orig_resolve = context._resolve_codex_context_hook_output

    def spy_update(*args, **kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_update(*args, **kwargs)

    def spy_semantic(*args, **kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_semantic(*args, **kwargs)

    def spy_resolve(*args, **kwargs):
        seen.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return orig_resolve(*args, **kwargs)

    monkeypatch.setattr(turn_envelope, "update_native_context_lifecycle", spy_update)
    monkeypatch.setattr(semantic_unit_hook, "run_locked_semantic_unit_hook", spy_semantic)
    monkeypatch.setattr(context, "_resolve_codex_context_hook_output", spy_resolve)

    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    context.codex_context_hook(str(tmp_path), {**event, "hook_event_name": "SessionStart", "source": "compact"})
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    assert len(seen) == 3
    assert all(token is not None for token in seen)
    assert len({id(token) for token in seen}) == 1
