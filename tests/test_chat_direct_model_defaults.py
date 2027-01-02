"""Direct provider adapters keep healthy defaults while honoring overrides."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from loopx.chat import providers
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.providers import DirectModelAdapter, direct_model_from_environment
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore


PROVIDERS = (
    ("anthropic", "ANTHROPIC_API_KEY", "LOOPX_ANTHROPIC_MODEL", "claude-sonnet-5-5"),
    ("openai", "OPENAI_API_KEY", "LOOPX_OPENAI_MODEL", "gpt-6.1-sol"),
)


@pytest.mark.parametrize(("provider", "key_name", "model_name", "expected"), PROVIDERS)
def test_direct_model_uses_current_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    key_name: str,
    model_name: str,
    expected: str,
) -> None:
    monkeypatch.setenv(key_name, "fake-key")
    monkeypatch.delenv(model_name, raising=False)

    adapter = direct_model_from_environment(provider=provider, work_dir=tmp_path)

    assert adapter.model == expected


@pytest.mark.parametrize(("provider", "key_name", "model_name", "_expected"), PROVIDERS)
def test_direct_model_honors_environment_override(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    key_name: str,
    model_name: str,
    _expected: str,
) -> None:
    monkeypatch.setenv(key_name, "fake-key")
    monkeypatch.setenv(model_name, "operator-selected-model")

    adapter = direct_model_from_environment(provider=provider, work_dir=tmp_path)

    assert adapter.model == "operator-selected-model"


@pytest.mark.parametrize(("provider", "key_name", "model_name", "expected"), PROVIDERS)
def test_direct_model_sends_current_default(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    provider: str,
    key_name: str,
    model_name: str,
    expected: str,
) -> None:
    monkeypatch.setenv(key_name, "fake-key")
    monkeypatch.delenv(model_name, raising=False)
    bodies: list[dict[str, Any]] = []

    def fake_post(
        _adapter: DirectModelAdapter,
        _url: str,
        body: dict[str, Any],
        _headers: dict[str, str],
    ) -> dict[str, Any]:
        bodies.append(body)
        if provider == "anthropic":
            return {"content": [{"type": "text", "text": "ok"}]}
        return {"output_text": "ok"}

    monkeypatch.setattr(DirectModelAdapter, "_post", fake_post)
    adapter = direct_model_from_environment(provider=provider, work_dir=tmp_path)

    adapter.start_turn("hello", lambda _kind, _payload: None)

    assert bodies[0]["model"] == expected
    if provider == "anthropic":
        assert bodies[0]["max_tokens"] == 8192


def _anthropic_adapter(tmp_path: Path) -> DirectModelAdapter:
    return DirectModelAdapter(
        provider="anthropic",
        model="claude-sonnet-5-5",
        api_key="fake-key",
        work_dir=tmp_path,
    )


def test_anthropic_thinking_only_output_limit_raises_without_final_answer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    adapter = _anthropic_adapter(tmp_path)
    monkeypatch.setattr(
        adapter,
        "_post",
        lambda *_args: {
            "content": [{"type": "thinking", "thinking": "Working..."}],
            "stop_reason": "max_tokens",
        },
    )
    events: list[str] = []

    with pytest.raises(CodexChatAgentError, match="Anthropic is unavailable") as caught:
        adapter.start_turn("hello", lambda kind, _payload: events.append(kind))

    assert caught.value.error_code == "provider_unavailable"
    assert "output limit" in caught.value.gate["next_action"]
    assert "answer.final" not in events


def test_anthropic_partial_text_output_limit_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    adapter = _anthropic_adapter(tmp_path)
    monkeypatch.setattr(
        adapter,
        "_post",
        lambda *_args: {
            "content": [{"type": "text", "text": "Incomplete answer"}],
            "stop_reason": "max_tokens",
        },
    )

    with pytest.raises(CodexChatAgentError, match="Anthropic is unavailable"):
        adapter.start_turn("hello", lambda _kind, _payload: None)


def test_anthropic_tool_use_output_limit_stops_before_tool_execution(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    adapter = _anthropic_adapter(tmp_path)
    posts: list[dict[str, Any]] = []
    tool_calls: list[tuple[Any, ...]] = []

    def fake_post(
        _url: str,
        body: dict[str, Any],
        _headers: dict[str, str],
    ) -> dict[str, Any]:
        posts.append(body)
        return {
            "content": [
                {
                    "type": "tool_use",
                    "id": "tool-1",
                    "name": "list_files",
                    "input": {"pattern": ["incomplete"]},
                }
            ],
            "stop_reason": "max_tokens",
        }

    monkeypatch.setattr(adapter, "_post", fake_post)
    monkeypatch.setattr(
        providers,
        "_execute_read_only_tool",
        lambda *args: tool_calls.append(args),
    )

    with pytest.raises(CodexChatAgentError, match="Anthropic is unavailable") as caught:
        adapter.start_turn("hello", lambda _kind, _payload: None)

    assert "output limit" in caught.value.gate["next_action"]
    assert len(posts) == 1
    assert tool_calls == []


def test_anthropic_end_turn_returns_text(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    adapter = _anthropic_adapter(tmp_path)
    monkeypatch.setattr(
        adapter,
        "_post",
        lambda *_args: {
            "content": [{"type": "text", "text": "Complete answer"}],
            "stop_reason": "end_turn",
        },
    )

    response = adapter.start_turn("hello", lambda _kind, _payload: None)

    assert response["message"] == "Complete answer"


def test_anthropic_tool_use_continues_to_end_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    adapter = _anthropic_adapter(tmp_path)
    payloads = iter(
        [
            {
                "content": [
                    {
                        "type": "tool_use",
                        "id": "tool-1",
                        "name": "list_files",
                        "input": {"pattern": "*.txt"},
                    }
                ],
                "stop_reason": "tool_use",
            },
            {
                "content": [{"type": "text", "text": "Final answer"}],
                "stop_reason": "end_turn",
            },
        ]
    )
    bodies: list[dict[str, Any]] = []

    def fake_post(
        _url: str,
        body: dict[str, Any],
        _headers: dict[str, str],
    ) -> dict[str, Any]:
        bodies.append(body)
        return next(payloads)

    monkeypatch.setattr(adapter, "_post", fake_post)

    response = adapter.start_turn("hello", lambda _kind, _payload: None)

    assert response["message"] == "Final answer"
    assert len(bodies) == 2
    assert bodies[1]["messages"][-1]["content"][0]["type"] == "tool_result"


@pytest.mark.parametrize(
    ("content", "client_turn_id"),
    [
        (
            [{"type": "thinking", "thinking": "Working..."}],
            "thinking-only-limit",
        ),
        (
            [
                {
                    "type": "tool_use",
                    "id": "tool-1",
                    "name": "list_files",
                    "input": {"pattern": ["incomplete"]},
                }
            ],
            "tool-use-limit",
        ),
    ],
    ids=("thinking-only", "tool-use"),
)
def test_anthropic_output_limit_persists_failed_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    content: list[dict[str, Any]],
    client_turn_id: str,
) -> None:
    from loopx.chat import runtime as chat_runtime
    from loopx.chat import session_open
    from loopx.control_plane import chat_turn_acceptance

    def accept_fresh_turn(_method: str, request: dict[str, Any]) -> dict[str, Any]:
        candidate = request["candidate"]
        return {
            "schema_version": chat_turn_acceptance.CHAT_TURN_ACCEPTANCE_RESULT_SCHEMA,
            "kind": "accepted",
            "disposition": "created",
            "turn_id": candidate["turn_id"],
            "message_id": candidate["message_id"],
            "request_sha256": "sha256:" + "0" * 64,
            "created": True,
            "writes": {
                "prepare_turn": True,
                "activate_session": True,
                "append_message": True,
                "append_queued_event": True,
                "settle_turn": True,
            },
            "dispatch": {"kind": "required", "reason": None},
        }

    monkeypatch.setattr(
        chat_turn_acceptance, "effect_runtime_result", accept_fresh_turn
    )
    monkeypatch.setattr(
        chat_turn_acceptance, "managed_turn_execution_allowed", lambda *_args: True
    )
    monkeypatch.setattr(
        chat_runtime,
        "conversation_scope",
        lambda *_args, **_kwargs: {"kind": "fixture"},
    )
    monkeypatch.setattr(
        session_open,
        "conversation_scope",
        lambda *_args, **_kwargs: {"kind": "fixture"},
    )
    store = ChatSessionStore(tmp_path / "runtime")
    adapter = _anthropic_adapter(tmp_path)
    posts: list[dict[str, Any]] = []

    def fake_post(
        _url: str,
        body: dict[str, Any],
        _headers: dict[str, str],
    ) -> dict[str, Any]:
        posts.append(body)
        if len(posts) == 1:
            return {"content": content, "stop_reason": "max_tokens"}
        return {
            "content": [{"type": "text", "text": "Should not complete"}],
            "stop_reason": "end_turn",
        }

    monkeypatch.setattr(adapter, "_post", fake_post)
    session = store.create_session(
        goal_id="fixture",
        agent_id="anthropic-api",
        adapter_kind="anthropic_messages_api",
        upstream_thread_id=adapter.upstream_thread_id,
        upstream_mode="chat",
    )
    runtime = ChatRuntimeController(store=store, codex_bin="missing-codex")
    runtime.adapters[session["session_id"]] = adapter

    try:
        turn, created = runtime.submit_turn(
            session_id=session["session_id"],
            client_turn_id=client_turn_id,
            message="Use the full output budget.",
            work_dir=tmp_path,
            objective="Exercise the direct Anthropic Chat path.",
        )
        assert created is True
        ended = runtime.wait_for_turn(
            session_id=session["session_id"],
            turn_id=turn["turn_id"],
            timeout_sec=10,
        )
    finally:
        runtime.close()

    reopened = ChatSessionStore(store.root.parent)
    persisted = reopened.load_turn(session["session_id"], turn["turn_id"])
    events = reopened.events_after(session["session_id"], turn["turn_id"], None)

    assert ended["status"] == "failed"
    assert len(posts) == 1
    assert persisted is not None
    assert persisted["status"] == "failed"
    assert persisted["error_code"] == "provider_unavailable"
    assert "Anthropic is unavailable" in persisted["error"]
    failed_event = next(event for event in events if event["kind"] == "turn.failed")
    assert "output limit" in failed_event["payload"]["gate"]["next_action"]
    assert not any(
        event["kind"] in {"answer.final", "turn.completed"} for event in events
    )
    assert any(
        message["role"] == "error" and "Anthropic is unavailable" in message["text"]
        for message in reopened.messages(session["session_id"])
    )


@pytest.mark.parametrize(
    ("output", "details", "hint"),
    [
        ([{"type": "reasoning", "summary": []}], {"reason": "max_output_tokens"}, "output limit"),
        (
            [{"type": "message", "content": [{"type": "output_text", "text": "Partial reply"}]}],
            {"reason": "content_filter"},
            "content filter",
        ),
        ([], None, "incomplete"),
    ],
    ids=("reasoning-only", "partial-text", "no-details"),
)
def test_openai_incomplete_persists_failed_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output: list[dict[str, Any]],
    details: dict[str, str] | None,
    hint: str,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fake-key")
    monkeypatch.setattr(DirectModelAdapter, "_post", lambda *_: {
        "status": "incomplete", "incomplete_details": details, "output": output,
    })
    store = ChatSessionStore(tmp_path / "runtime")
    runtime = ChatRuntimeController(store=store, codex_bin="missing-codex")
    try:
        session, _ = runtime.open_session(
            goal_id="fixture", agent_id="openai-api", work_dir=tmp_path, objective="Answer", mode="new",
        )
        sid = session["session_id"]
        turn, _ = runtime.submit_turn(
            session_id=sid, client_turn_id="incomplete", message="hello", work_dir=tmp_path, objective="Answer",
        )
        tid = turn["turn_id"]
        runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
    finally:
        runtime.close()

    reopened = ChatSessionStore(store.root.parent)
    persisted = reopened.load_turn(sid, tid)
    assert persisted is not None and persisted["status"] == "failed"
    assert persisted["error_code"] == "provider_unavailable"
    events = reopened.events_after(sid, tid, None)
    failed = next(event for event in events if event["kind"] == "turn.failed")
    assert hint in failed["payload"]["gate"]["next_action"]
    assert not any(event["kind"] in {"answer.delta", "answer.final", "turn.completed"} for event in events)
    assert [row["role"] for row in reopened.messages(sid)] == ["user", "error"]


def test_openai_incomplete_stops_before_tool_call_and_preserves_history(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    adapter = DirectModelAdapter(provider="openai", model="fixture", api_key="fake-key", work_dir=tmp_path)
    payloads = iter([
        {
            "status": "incomplete",
            "output": [{"type": "function_call", "call_id": "call-1", "name": "list_files", "arguments": "{}"}],
        },
        {"status": "completed", "output_text": "Complete answer"},
    ])
    monkeypatch.setattr(adapter, "_post", lambda *_: next(payloads))
    monkeypatch.setattr(providers, "_execute_read_only_tool", lambda *_: pytest.fail("unexpected tool call"))

    with pytest.raises(CodexChatAgentError, match="OpenAI is unavailable"):
        adapter.start_turn("first", lambda *_: None)

    assert adapter.history == []
    response = adapter.start_turn("second", lambda *_: None)
    assert response["message"] == "Complete answer"


def test_search_text_does_not_enter_private_directories(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    private = ("node_modules", ".git", ".env.d", "packages/app/node_modules")
    for directory in (*private, "src", "packages/app/src", ".github"):
        (tmp_path / directory / "nested").mkdir(parents=True)
        (tmp_path / directory / "nested" / "file.txt").write_text("needle\n", encoding="utf-8")
    (tmp_path / ".env").write_text("needle\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("first\nneedle here\n", encoding="utf-8")

    scanned: list[str] = []
    real_scandir = os.scandir

    def recording_scandir(path: Any = ".") -> Any:
        scanned.append(Path(path).relative_to(tmp_path).as_posix())
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", recording_scandir)
    result = json.loads(providers._execute_read_only_tool(tmp_path, "search_text", {"query": "needle"}))

    assert result["ok"] is True
    assert sorted((row["file"], row["line"]) for row in result["matches"]) == [
        (".github/nested/file.txt", 1),
        ("README.md", 2),
        ("packages/app/src/nested/file.txt", 1),
        ("src/nested/file.txt", 1),
    ]
    assert "src/nested" in scanned
    assert not [path for path in scanned if path in private or path.startswith(tuple(f"{name}/" for name in private))]
