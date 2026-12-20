"""Focused tests for the context/cache usage ring data path.

Covers truthful provider extraction (OAR + Codex), None preservation,
bounded validation, session persistence and snapshot projection, plus the
Codex app-server event emission that feeds the runtime.
"""

from __future__ import annotations

import queue
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.chat import agent as chat_agent
from loopx.chat.context_usage import (
    CONTEXT_USAGE_FIELDS,
    context_usage_from_codex_token_usage,
    context_usage_from_oar_result,
    project_context_usage,
    record_context_usage,
    token_count,
)
from loopx.chat.store import ChatSessionStore


def test_token_count_is_truthful_and_bounded() -> None:
    assert token_count(147_000) == 147_000
    assert token_count(0) == 0
    assert token_count(147_000.0) == 147_000
    # bool is not a count; negative/fractional/out-of-range/missing stay None.
    assert token_count(True) is None
    assert token_count(False) is None
    assert token_count(-1) is None
    assert token_count(1.5) is None
    assert token_count("147000") is None
    assert token_count(None) is None
    assert token_count(2**53) is None


def test_oar_extraction_maps_context_and_latest_request() -> None:
    result = {
        "kind": "ended",
        "context_usage": {"tokens": 147_000, "contextWindow": 1_020_000, "percent": 14},
        "usage": {
            "seq": 3,
            "total": {
                "input": 146_000,
                "output": 9_000,
                "cacheRead": 128_000,
                "cacheWrite": 0,
                "reasoning": 1_200,
            },
        },
    }
    usage = context_usage_from_oar_result(result)
    assert usage == {
        "context_tokens": 147_000,
        "context_window": 1_020_000,
        "input_tokens": 146_000,
        "cached_input_tokens": 128_000,
        "output_tokens": 9_000,
        "total_tokens": None,
    }


def test_oar_extraction_preserves_unreported_fields_as_none() -> None:
    # Context known, but the session usage totals have not arrived yet.
    usage = context_usage_from_oar_result(
        {"context_usage": {"tokens": 1200, "contextWindow": 200_000, "percent": 1}}
    )
    assert usage is not None
    assert usage["context_tokens"] == 1200
    assert usage["context_window"] == 200_000
    assert usage["input_tokens"] is None
    assert usage["cached_input_tokens"] is None
    assert usage["output_tokens"] is None
    assert usage["total_tokens"] is None

    # Post-compaction OAR explicitly reports unknown context: keep the None.
    unknown = context_usage_from_oar_result(
        {"context_usage": {"tokens": None, "contextWindow": None, "percent": None},
         "usage": {"total": None}}
    )
    assert unknown == {field: None for field in CONTEXT_USAGE_FIELDS}


def test_oar_extraction_supports_legacy_tokens_wrapper_and_snake_case() -> None:
    usage = context_usage_from_oar_result({
        "context_usage": {"tokens": 500, "contextWindow": 1000},
        "usage": {"tokens": {"input_tokens": 400, "output_tokens": 90,
                             "cached_input_tokens": 300, "total_tokens": 490}},
    })
    assert usage["context_tokens"] == 500
    assert usage["context_window"] == 1000
    assert usage["input_tokens"] == 400
    assert usage["cached_input_tokens"] == 300
    assert usage["output_tokens"] == 90
    assert usage["total_tokens"] == 490


def test_oar_extraction_returns_none_for_host_without_reports() -> None:
    assert context_usage_from_oar_result({"kind": "ended"}) is None
    assert context_usage_from_oar_result(None) is None
    assert context_usage_from_oar_result("nope") is None


def test_codex_extraction_maps_last_request_and_window() -> None:
    params = {
        "modelContextWindow": 1_000_000,
        "last": {
            "totalTokens": 147_000,
            "inputTokens": 146_000,
            "cachedInputTokens": 128_000,
            "outputTokens": 9_000,
            "reasoningOutputTokens": 1_200,
        },
    }
    usage = context_usage_from_codex_token_usage(params)
    assert usage == {
        "context_tokens": 147_000,
        "context_window": 1_000_000,
        "input_tokens": 146_000,
        "cached_input_tokens": 128_000,
        "output_tokens": 9_000,
        "total_tokens": 147_000,
    }


def test_codex_extraction_preserves_missing_fields_as_none() -> None:
    usage = context_usage_from_codex_token_usage({"modelContextWindow": 200_000})
    assert usage["context_window"] == 200_000
    assert usage["context_tokens"] is None
    assert usage["input_tokens"] is None
    assert usage["cached_input_tokens"] is None
    assert usage["output_tokens"] is None
    assert usage["total_tokens"] is None
    assert context_usage_from_codex_token_usage(None) is None
    assert context_usage_from_codex_token_usage({}) is not None


def test_project_keeps_only_measurements() -> None:
    assert project_context_usage(None) is None
    assert project_context_usage("bad") is None
    assert project_context_usage({field: None for field in CONTEXT_USAGE_FIELDS}) is None
    projected = project_context_usage({"context_tokens": 10, "context_window": 100, "bogus": 9})
    assert projected == {"context_tokens": 10, "context_window": 100,
                        "input_tokens": None, "cached_input_tokens": None,
                        "output_tokens": None, "total_tokens": None}


def _store_with_session(tmp_path: Path) -> tuple[ChatSessionStore, str]:
    store = ChatSessionStore(tmp_path)
    session_id = store.create_session(
        goal_id="goal-one", agent_id="codex", executor_endpoint_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="thread-one",
        upstream_mode="chat",
    )["session_id"]
    return store, session_id


def test_store_persists_and_projects_context_usage(tmp_path: Path) -> None:
    store, session_id = _store_with_session(tmp_path)
    reading = context_usage_from_codex_token_usage({
        "modelContextWindow": 1_000_000,
        "last": {"totalTokens": 147_000, "inputTokens": 146_000,
                 "cachedInputTokens": 128_000, "outputTokens": 9_000},
    })
    record_context_usage(store, session_id, reading)

    record = store.load_session(session_id)
    assert record["latest_context_usage"] == reading
    public = store.public_session(record)
    assert public["context_usage"] == reading

    # The full snapshot JSON response carries the projection under session.
    snapshot = store.session_snapshot(session_id)
    assert snapshot["session"]["context_usage"] == reading

    # Identical readings do not rewrite (updated_at stays stable).
    before = record["updated_at"]
    record_context_usage(store, session_id, dict(reading))
    assert store.load_session(session_id)["updated_at"] == before

    # An all-unknown reading is stored truthfully but projected as absent.
    unknown = {field: None for field in CONTEXT_USAGE_FIELDS}
    record_context_usage(store, session_id, unknown)
    assert store.load_session(session_id)["latest_context_usage"] == unknown
    assert "context_usage" not in store.public_session(store.load_session(session_id))


def test_store_rejects_invalid_context_usage(tmp_path: Path) -> None:
    store, session_id = _store_with_session(tmp_path)
    with pytest.raises(ValueError):
        record_context_usage(store, session_id, "not-a-mapping")  # type: ignore[arg-type]
    with pytest.raises(KeyError):
        record_context_usage(store, "missing-session", {"context_tokens": 1})


def test_codex_send_emits_context_usage_event(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    session = chat_agent.CodexChatAgentSession(
        process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(),
        thread_id="thread-fixture",
        work_dir=tmp_path,
        response_timeout_sec=1,
    )
    upstream = iter([
        {"method": "turn/started", "params": {"threadId": "thread-fixture",
                                              "turn": {"id": "turn-fixture"}}},
        {"method": "thread/tokenUsage/updated", "params": {
            "threadId": "thread-fixture", "turnId": "turn-fixture",
            "tokenUsage": {"modelContextWindow": 1_000_000, "last": {
                "totalTokens": 147_000, "inputTokens": 146_000,
                "cachedInputTokens": 128_000, "outputTokens": 9_000}}}},
        {"method": "item/agentMessage/delta", "params": {"delta": "Ready."}},
        {"method": "turn/completed", "params": {"threadId": "thread-fixture",
                                                "turn": {"id": "turn-fixture", "status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events: list[tuple[str, dict[str, Any]]] = []
    session.send("Reply briefly.", on_event=lambda kind, payload: events.append((kind, payload)))
    usage_events = [p["context_usage"] for kind, p in events if kind == "context_usage.updated"]
    assert len(usage_events) == 1
    assert usage_events[0]["context_tokens"] == 147_000
    assert usage_events[0]["context_window"] == 1_000_000
    assert usage_events[0]["cached_input_tokens"] == 128_000
