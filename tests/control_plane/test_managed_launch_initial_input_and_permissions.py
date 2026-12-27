"""Tests for unified Core managed_runtime launch: initial_input, permission_mode, and claude-code OAR."""

from __future__ import annotations

import base64
import http.client
import json
import os
from pathlib import Path
import random
import runpy
import shutil
import struct
import sys
import threading
import zlib
from typing import Any

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.chat.endpoint_catalog import MANAGED_UNRESTRICTED_OAR_AGENT_IDS, builtin_chat_endpoints
from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.collaboration.action_store import ChatActionStore
from loopx.chat.actions import ChatActionService
from loopx.capabilities.native_chat.project_context import ChatProjectContexts

from test_managed_turn_oar_agy import _FakeOarClient
from test_native_steward_managed_mode import original
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import cli
from test_new_goal_storage_defaults import environment as environment_fixture

steward = steward_fixture
environment = environment_fixture


def _png_attachment(attachment_id: str = "launch-img-1") -> dict[str, object]:
    def _chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + kind
            + data
            + struct.pack(">I", zlib.crc32(kind + data))
        )

    pixels = random.Random(7).randbytes(32 * 32 * 3)
    scanlines = b"".join(
        b"\0" + pixels[row * 96 : (row + 1) * 96] for row in range(32)
    )
    png = b"\x89PNG\r\n\x1a\n" + _chunk(
        b"IHDR", struct.pack(">IIBBBBB", 32, 32, 8, 2, 0, 0, 0)
    )
    png += _chunk(b"IDAT", zlib.compress(scanlines)) + _chunk(b"IEND", b"")
    return {
        "id": attachment_id,
        "mime_type": "image/png",
        "name": f"{attachment_id}.png",
        "size": len(png),
        "data_url": "data:image/png;base64," + base64.b64encode(png).decode("ascii"),
    }


def _install_fake_cli(tmp_path: Path, name: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    binary = tmp_path / (f"{name}.exe" if sys.platform == "win32" else name)
    binary.write_text("#!/bin/sh\necho 'claude 1.0.0'\n", encoding="utf-8")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    return binary


@pytest.mark.parametrize("oar_accepts_images", [True, False])
def test_claude_code_managed_oar_endpoint_and_session_lifecycle(
    steward: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, oar_accepts_images: bool
) -> None:
    """Managed claude-code opens OarChatAdapter(runtime_id='claude', unrestricted_explicit) while non-managed stays read-only."""
    assert "claude-code" in MANAGED_UNRESTRICTED_OAR_AGENT_IDS
    claude_ep = next(
        ep
        for ep in builtin_chat_endpoints(codex_bin="codex", claude_bin="claude", kiro_cli_bin="kiro-cli")
        if ep["agent_id"] == "claude-code"
    )
    assert claude_ep["oar_runtime_id"] == "claude"
    assert claude_ep["managed_handoff_permission"] == "unrestricted_explicit"

    claude_bin = _install_fake_cli(tmp_path, "claude", monkeypatch)
    original_id, managed = original(steward)
    store, runtime, _, _, binding, *_ = steward
    runtime.claude_bin = str(claude_bin)

    plan = managed.prepare(binding["binding_id"], session_id=original_id)["plan"]
    actor = managed.prepare(
        binding["binding_id"], session_id=original_id, expected_plan_id=plan["plan_id"], execute=True,
    )["actor"]
    workspace = Path(load_goal_from_registry(runtime.registry_path, actor["goal_id"])["repo"])

    fake_client = _FakeOarClient(
        capabilities={"images": True},
        responses=[
            json.dumps(
                {
                    "result_kind": "validated_progress",
                    "classification": "claude_oar_turn",
                    "summary": "Executed first managed Claude OAR turn with verbatim launch context.",
                    "next_action": "Proceed to verification.",
                    "delivery_batch_scale": "implementation",
                    "delivery_outcome": "outcome_progress",
                    "work_evidence": ["Inspected workspace under managed OAR claude runtime."],
                    "validation_evidence": ["Verified OAR session telemetry and attachment delivery."],
                    "vision_unchanged_reason": "Initial launch objective unchanged.",
                }
            ),
            json.dumps(
                {
                    "result_kind": "wait",
                    "classification": "claude_oar_turn_2",
                    "summary": "Second turn confirmed initial_input is not replayed.",
                    "next_action": "Await next task.",
                }
            ),
        ]
    )
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: fake_client)

    long_prompt = ("详细需求段落：保持换行与完整上下文，不因 1000 字元数据上限降级。\n" * 45) + "【末尾唯一锚点：CLAUDE_FULL_PROMPT_TAIL】"
    assert len(long_prompt) > 1500
    png = _png_attachment("claude-design")
    launch = dict(
        initial_input={"text": long_prompt, "attachments": [png]},
        goal_id=actor["goal_id"],
        agent_id="claude-code",
        work_dir=workspace,
        objective="Short bounded summary",
        channel_id=f"agent.{actor['agent_id']}",
        mode="new",
        managed_agent_id=actor["agent_id"],
        agent_model_id="claude-sonnet-4-6",
        agent_reasoning_effort="high",
    )
    if not oar_accepts_images:
        fake_client.capabilities = {"images": False}
        with pytest.raises(ValueError, match="image input support"):
            runtime.open_session(**launch)
        assert not fake_client.live_sessions
        assert not store.list_sessions(goal_id=actor["goal_id"], channel_id=launch["channel_id"])
        fake_client.capabilities = {"images": True}
    session, resumed = runtime.open_session(**launch)
    assert not resumed
    sid = session["session_id"]
    assert session["adapter_kind"] == "oar_runtime"
    assert session["agent_model_id"] == "claude-sonnet-4-6"
    assert session["agent_reasoning_effort"] == "high"
    adapter = runtime.adapters[sid]
    assert isinstance(adapter, OarChatAdapter)
    assert adapter.runtime_id == "claude"
    assert fake_client.opens[0]["runtimeId"] == "claude"
    assert fake_client.opens[0]["permissionMode"] == "unrestricted_explicit"

    # Dispatch still supports fallback when the capability changes after admission.
    monkeypatch.setattr(adapter, "_accepts_images", oar_accepts_images)
    assert store.load_unconsumed_initial_input(sid) is not None

    # Configure Goal write scope and add an open todo for actor
    cli(
        runtime,
        "configure-goal",
        "--goal-id",
        actor["goal_id"],
        "--write-scope",
        "**",
        "--boundary-authority-scope",
        "**",
        "--boundary-authority-source",
        "owner-approved-exercise",
        "--boundary-authority-decision-id",
        "claude-workspace",
        "--execute",
    )
    added = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P0",
        "--task-class",
        "advancement_task",
        "--action-kind",
        "advance",
        "--required-write-scope",
        "**",
        "--text",
        "Execute Claude managed OAR turn.",
        "--execute",
    )
    todo_id = str(added["todo_id"])

    service = ManagedSessionTurn(runtime)
    turn1, created1 = service.submit(
        sid, agent_id=actor["agent_id"], operation_id="claude-initial-1", todo_id=todo_id,
    )
    assert created1
    done1 = finish(runtime, turn1)
    assert done1["response"]["native_loopx"]["ok"] is True, done1["response"]["native_loopx"]
    assert len(fake_client.prompts) == 1
    first_prompt_payload = fake_client.prompts[0]
    assert "CLAUDE_FULL_PROMPT_TAIL" in str(first_prompt_payload["input"])
    if oar_accepts_images:
        assert isinstance(first_prompt_payload.get("images"), list)
        assert len(first_prompt_payload["images"]) == 1
        assert first_prompt_payload["images"][0]["mediaType"] == "image/png"
    else:
        assert "images" not in first_prompt_payload
        assert "Attached image files materialized locally for this Turn" in str(first_prompt_payload["input"])
    assert store.load_unconsumed_initial_input(sid) is None

    # Turn 2 must NOT replay initial_input text or attachments.
    turn2, created2 = service.submit(
        sid, agent_id=actor["agent_id"], operation_id="claude-initial-2", todo_id=todo_id,
    )
    assert created2
    done2 = finish(runtime, turn2)
    assert done2["response"]["native_loopx"]["ok"] is True
    assert len(fake_client.prompts) == 2
    second_prompt_payload = fake_client.prompts[1]
    assert "CLAUDE_FULL_PROMPT_TAIL" not in str(second_prompt_payload["input"])
    assert "images" not in second_prompt_payload

    # Cold restore reopens OarChatAdapter(runtime_id="claude") cleanly.
    runtime.adapters.pop(sid).close_session()
    restored = runtime._ensure_adapter(store.load_session(sid), work_dir=workspace, objective="Resume")
    assert isinstance(restored, OarChatAdapter)
    assert restored.runtime_id == "claude"


@pytest.mark.parametrize("permission_mode,expected_sandbox_type", [
    ("unrestricted_explicit", "dangerFullAccess"),
    ("read_only", "readOnly"),
    ("workspace_write", "workspaceWrite"),
])
def test_http_managed_codex_session_uses_guarded_permission_and_delivers_initial_input_once(
    environment: Any,
    monkeypatch: pytest.MonkeyPatch,
    permission_mode: str,
    expected_sandbox_type: str,
) -> None:
    """Use the existing revision-checked permission route before dispatching the first managed Turn."""
    configure, bootstrap, _, project, runtime_dir = environment
    bootstrap("workspace", in_process=True)
    configure("sqlite")
    exercise = Path(__file__).parents[2] / "examples/bugfix-loop"
    for name in ("checks.py", "cart.py", "README.md"):
        shutil.copy2(exercise / name, project / name)

    capture = runtime_dir / f"codex-requests-{permission_mode}.jsonl"
    source = runpy.run_path(
        str(Path(__file__).parents[2] / "examples/loopx-chat-runtime-smoke.py")
    )["FAKE_CODEX"]
    # Advertise network eligibility on the synthetic host. Full access still
    # requires the canonical owned Task and the live session permission.
    source = source.replace('    if method == "initialize":',
                            '    if method == "config/read":\n        result = {"config": {}}\n    elif method == "initialize":')
    source = source.replace(
        '    method = request.get("method")',
        f'    with open({str(capture)!r}, "a") as stream:\n'
        '        stream.write(json.dumps(request) + "\\n")\n'
        '    method = request.get("method")',
    )
    reply_payload = (
        {
            "result_kind": "wait",
            "classification": "read_only_observation",
            "summary": "Observed read-only launch input and screenshot without mutating files.",
            "next_action": "Await write permission or owner follow-up.",
        }
        if permission_mode == "read_only"
        else {
            "result_kind": "validated_progress",
            "classification": "implementation",
            "summary": "Processed initial multimodal launch request under explicit sandbox policy.",
            "next_action": "Continue verification.",
            "delivery_batch_scale": "implementation",
            "delivery_outcome": "outcome_progress",
            "vision_unchanged_reason": "Continuing initial Goal objective.",
            "work_evidence": ["Inspected cart.py under configured Codex sandbox policy."],
            "validation_evidence": ["Verified sandboxPolicy and multimodal input items."],
        }
    )
    source = source.replace('"message": "Runtime response."', '"message": ' + repr(json.dumps(reply_payload)))
    binary = runtime_dir / f"synthetic-codex-{permission_mode}"
    binary.write_text(source, encoding="utf-8")
    binary.chmod(0o700)

    store = ChatSessionStore(runtime_dir / "chat")
    registry = project / ".loopx/registry.json"
    controller = ChatRuntimeController(
        store=store,
        codex_bin=str(binary),
        registry_path=registry,
        project_contexts=ChatProjectContexts([project]),
    )
    actions = ChatActionStore(runtime_dir / "chat/actions")
    action_service = ChatActionService(
        store=actions,
        registry_path=registry,
        runtime_controller=controller,
        chat_store=store,
    )
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.registry_path, server.runtime_root = registry, runtime_dir
    server.chat_store = store
    server.runtime_controller, server.action_store, server.action_service = (
        controller,
        actions,
        action_service,
    )
    worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.025}, daemon=True)
    worker.start()

    def request_json(path: str, body: dict[str, object] | None = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection(*server.server_address, timeout=30)
        try:
            conn.request(
                "GET" if body is None else "POST",
                path,
                None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
                {"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    try:
        goal_id = f"launch-{permission_mode.replace('_', '-')}"
        core_perm = "read_only" if permission_mode == "read_only" else "workspace_write_on_confirmation"
        status, preview = request_json(
            "/api/actions/preview",
            {
                "action_kind": "goal.create",
                "summary": "Create Goal without Attached local session",
                "idempotency_key": f"create-{goal_id}",
                "context": {"kind": "goal_channel", "goal_id": "workspace"},
                "normalized_parameters": {
                    "goal_id": goal_id,
                    "title": "Unified Managed Launch",
                    "objective": "Bounded single-line summary for Goal metadata.",
                    "agent_id": "codex",
                    "managed_agent_id": "codex",
                    "workspace_ref": "current",
                    "permission": core_perm,
                    "open_session": False,
                    "heartbeat": {"enabled": False},
                    "initial_todos": ["Inspect launch request and screenshot."],
                },
            },
        )
        assert status == 201, preview
        proposal_id = preview["proposal"]["proposal_id"]
        status, applied = request_json(f"/api/actions/{proposal_id}/apply", {})
        assert status in (200, 202), applied
        ids = applied["proposal"]["receipt"]["resource_ids"]
        goal_instance_id = ids["goal_instance_id"]
        todo_id = ids["todo_ids"][0]

        # Use a narrow coordination scope for writable Loops and broad paths
        # for read-only. Neither may override the session at launch or resume.
        fixture = json.loads(registry.read_text())
        goal = next(item for item in fixture["goals"] if item["id"] == goal_id)
        goal["coordination"].pop("checkpointed_boundary_authority", None)
        goal["coordination"]["write_scope"] = ["**"] if permission_mode == "read_only" else ["docs/**"]
        registry.write_text(json.dumps(fixture))

        # Creation cannot bypass the dedicated owner permission route.
        for invalid in ({"permission_mode": "unrestricted_explicit", "managed_agent_id": "codex"},
                        {"initial_input": {"text": "Missing managed member"}}):
            status, _ = request_json("/api/chat/sessions", {
                "mode": "new", "goal_id": goal_id, "agent_id": "codex", **invalid,
            })
            assert status == 400

        long_text = (
            "第一部分：多行超长启动说明，验证 >1000 字完整直达受控 Turn 1。\n" * 40
        ) + f"【末尾标记：CODEX_{permission_mode}_TAIL】\n[附件路径] /tmp/staged-video.mp4"
        assert len(long_text) > 1500
        screenshot = _png_attachment("codex-ui-mock")

        launch = {
            "mode": "new", "goal_id": goal_id, "agent_id": "codex", "managed_agent_id": "codex",
            "if_no_managed_session": {"goal_instance_id": goal_instance_id, "subscription_slot": None},
            "initial_input": {"text": long_text, "attachments": [screenshot]},
        }
        # Rejections must leave the same Goal and conditional open available to retry.
        for invalid in ({"attachments": [{"data_url": "bad"}]}, {"text": ["not text"]}, {"text": "字" * 22_000}):
            rejected, _ = request_json("/api/chat/sessions", {**launch, "initial_input": invalid})
            assert rejected == 400
            assert store.list_sessions(goal_id=goal_id) == []

        if permission_mode == "workspace_write":
            from loopx.chat import store as storage
            real_tx = storage.chat_store_transact

            def fail_create(runtime_root: Path, op: str, params: Any = None, **kwargs: Any) -> Any:
                if op == "session.create":
                    raise OSError(f"injected launch write failure ({failed_file})")
                return real_tx(runtime_root, op, params, **kwargs)

            for failed_file in ("initial_input.json", "session.json"):
                with monkeypatch.context() as fault:
                    fault.setattr(storage, "chat_store_transact", fail_create)
                    failed, _ = request_json("/api/chat/sessions", launch)
                    assert failed >= 400
                assert store.list_sessions(goal_id=goal_id) == []

        status, created = request_json("/api/chat/sessions", launch)
        assert status in (200, 201), created
        sid = created["session_id"]
        assert "initial_input" not in created["session"]
        assert created["session"]["managed_permission"]["required_mode"] == "workspace_write"
        if permission_mode != "workspace_write":
            changed, reply = request_json(f"/api/chat/sessions/{sid}/managed-handoff", {
                "goal_id": goal_id, "goal_instance_id": goal_instance_id, "managed_agent_id": "codex",
                "if_session_updated_at": created["session"]["updated_at"], "permission_only": True,
                "from_executor": "codex", "executor": "codex", "if_permission_mode": permission_mode,
                "confirm_unrestricted": permission_mode == "unrestricted_explicit",
            })
            assert changed == 200, reply
            assert reply["session"]["updated_at"] != created["session"]["updated_at"]
        for path in (f"/api/chat/sessions/{sid}?message_order=tail&message_limit=8",
                     f"/api/chat/sessions?goal_id={goal_id}&managed_agent_id=codex&session_id={sid}"):
            status, view = request_json(path)
            assert status == 200, view
            public = view["session"] if "session" in view else view["sessions"][0]
            assert public["managed_permission"] == {"required_mode": permission_mode, "adapter_mode": None}
            assert "initial_input" not in public
        status, _ = request_json("/api/chat/sessions", launch)
        assert status == 409
        assert [row["session_id"] for row in store.list_sessions(goal_id=goal_id)] == [sid]

        service = ManagedSessionTurn(controller)
        turn1, ok1 = service.submit(
            sid, agent_id="codex", operation_id=f"turn1-{permission_mode}", todo_id=todo_id,
        )
        assert ok1
        done1 = finish(controller, turn1)
        assert done1["response"]["native_loopx"]["ok"] is True, done1["response"]["native_loopx"]

        requests = [
            json.loads(line)
            for line in capture.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        turn_starts = [r for r in requests if r.get("method") == "turn/start"]
        assert len(turn_starts) == 1
        params1 = turn_starts[0]["params"]
        assert params1["sandboxPolicy"]["type"] == expected_sandbox_type
        input_items1 = params1["input"]
        text_items1 = [i["text"] for i in input_items1 if i.get("type") == "text"]
        image_items1 = [i for i in input_items1 if i.get("type") == "image"]
        assert any(f"CODEX_{permission_mode}_TAIL" in t for t in text_items1)
        assert len(image_items1) == 1
        assert image_items1[0]["url"] == screenshot["data_url"]
        assert store.load_unconsumed_initial_input(sid) is None

        receipt = json.loads((store._session_dir(sid) / "initial_input.json").read_text())
        assert receipt["consumed_turn_id"] == turn1["turn_id"]
        assert "text" not in receipt and "attachments" not in receipt

        # Turn 2 must NOT resend initial_input text or image attachments.
        turn2, ok2 = service.submit(
            sid, agent_id="codex", operation_id=f"turn2-{permission_mode}", todo_id=todo_id,
        )
        assert ok2
        done2 = finish(controller, turn2)
        assert done2["response"]["native_loopx"]["ok"] is True, done2["response"]["native_loopx"]
        requests_after = [
            json.loads(line)
            for line in capture.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        turn_starts_after = [r for r in requests_after if r.get("method") == "turn/start"]
        assert len(turn_starts_after) == 2
        params2 = turn_starts_after[1]["params"]
        assert params2["sandboxPolicy"]["type"] == expected_sandbox_type
        text_items2 = [i["text"] for i in params2["input"] if i.get("type") == "text"]
        image_items2 = [i for i in params2["input"] if i.get("type") == "image"]
        assert not any(f"CODEX_{permission_mode}_TAIL" in t for t in text_items2)
        assert len(image_items2) == 0
    finally:
        server.shutdown()
        worker.join(timeout=5)
        server.server_close()
        controller.close()
