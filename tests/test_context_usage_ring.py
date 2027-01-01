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
        "cache_write_tokens": 0,
        "output_tokens": 9_000,
        "total_tokens": None,
        "usage_scope": "session",
    }


def test_oar_extraction_preserves_cache_write_and_session_scope() -> None:
    # Executable-probe shape from the blind review: gross input already includes
    # cacheRead + cacheWrite. Dropping cacheWrite would inflate uncached input.
    result = {
        "context_usage": {"tokens": 110_000, "contextWindow": 200_000},
        "usage": {"total": {
            "input": 520_000, "cacheRead": 420_000, "cacheWrite": 90_000,
            "output": 18_000,
        }},
    }
    usage = context_usage_from_oar_result(result)
    assert usage is not None
    assert usage["cache_write_tokens"] == 90_000
    assert usage["usage_scope"] == "session"
    # True uncached remainder is 520_000 - 420_000 - 90_000 = 10_000.
    assert usage["input_tokens"] - usage["cached_input_tokens"] - usage["cache_write_tokens"] == 10_000

    # Anthropic/OAR aliases (snake_case and cache_creation) all resolve.
    aliased = context_usage_from_oar_result({"usage": {"total": {
        "input_tokens": 100_500, "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 100_000, "output_tokens": 1_000,
    }}})
    assert aliased is not None
    assert aliased["cache_write_tokens"] == 100_000
    assert aliased["input_tokens"] == 100_500
    # Anthropic's cache_read_input_tokens (an explicit zero is a real report)
    # and the cacheReadTokens camel alias both resolve to cached_input_tokens.
    assert aliased["cached_input_tokens"] == 0
    aliased_read_tokens = context_usage_from_oar_result({"usage": {"total": {
        "cacheReadTokens": 12_345,
    }}})
    assert aliased_read_tokens is not None
    assert aliased_read_tokens["cached_input_tokens"] == 12_345


def test_first_present_falls_back_over_explicit_none() -> None:
    from loopx.chat.context_usage import _first_present

    assert _first_present({"modelContextWindow": None, "model_context_window": 200_000},
                          "modelContextWindow", "model_context_window") == 200_000
    assert _first_present({"input_tokens": None, "input": 400}, "input_tokens", "input") == 400
    assert _first_present({"a": 0, "b": 1}, "a", "b") == 0  # a real zero is present
    assert _first_present({"a": None}, "a", "b") is None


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
    assert unknown == {**{field: None for field in CONTEXT_USAGE_FIELDS},
                       "usage_scope": "session"}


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
        "cache_write_tokens": None,
        "output_tokens": 9_000,
        "total_tokens": 147_000,
        "usage_scope": "request",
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
                        "cache_write_tokens": None,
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


def test_codex_send_does_not_emit_context_usage_for_unattributed_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # Blind-review P1 #4: tokenUsage notifications missing threadId/turnId are
    # same_turn=False and must not emit (or persist) a context_usage.updated.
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
            "tokenUsage": {"modelContextWindow": 1_000_000, "last": {
                "totalTokens": 888_000, "inputTokens": 888_000}}}},
        {"method": "thread/tokenUsage/updated", "params": {
            "tokenUsage": {"modelContextWindow": 1_000_000, "last": {
                "totalTokens": 444_000, "inputTokens": 444_000}}}},
        {"method": "turn/completed", "params": {"threadId": "thread-fixture",
                                                "turn": {"id": "turn-fixture", "status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events: list[tuple[str, dict[str, Any]]] = []
    session.send("Reply briefly.", on_event=lambda kind, payload: events.append((kind, payload)))
    assert [kind for kind, _ in events if kind == "context_usage.updated"] == []


def _stale_reading() -> dict[str, Any]:
    return {
        "context_tokens": 920_000, "context_window": 1_000_000,
        "input_tokens": 900_000, "cached_input_tokens": 800_000,
        "cache_write_tokens": None, "output_tokens": 20_000, "total_tokens": 920_000,
        "usage_scope": "request",
    }


def test_replacement_session_drops_stale_context_usage() -> None:
    from loopx.capabilities.native_chat.managed_handoff import replacement_session
    from loopx.chat.store import CHAT_SESSION_MODE_MANAGED

    row = {
        "session_id": "s1",
        "session_mode": CHAT_SESSION_MODE_MANAGED,
        "managed_agent_id": "writer",
        "agent_id": "codex",
        "status": "ready",
        "upstream_thread_id": "thread-old",
        "agent_model_id": "gpt-1m",
        "latest_context_usage": _stale_reading(),
        "upstream_context_history": [],
    }
    binding = {
        "agent_id": "claude-code",
        "upstream_thread_id": "thread-new",
        "agent_model_id": "sonnet",
        "agent_reasoning_effort": None,
        "agent_service_tier": None,
        "requested_agent_model_id": None,
        "requested_agent_reasoning_effort": None,
    }
    updated = replacement_session(None, row, binding)
    assert "latest_context_usage" not in updated
    # The source row is untouched (the caller persists the returned dict).
    assert row["latest_context_usage"]["context_tokens"] == 920_000

    # The permission-only update on the same thread is not an executor/thread
    # replacement and must preserve the reading.
    from loopx.capabilities.native_chat.machine_defaults import MANAGED_CODEX_MODES

    mode = next(iter(MANAGED_CODEX_MODES))
    perm_row = {**row, "agent_id": "codex"}
    perm_updated = replacement_session(
        None, perm_row, {"managed_permission_mode": mode},
    )
    assert perm_updated["latest_context_usage"] == _stale_reading()


def test_update_session_clears_context_usage_on_identity_change(tmp_path: Path) -> None:
    store, session_id = _store_with_session(tmp_path)
    record_context_usage(store, session_id, _stale_reading())

    # Thread rotation / quota fallback to a fresh upstream thread.
    store.update_session(session_id, upstream_thread_id="thread-rotated")
    assert "latest_context_usage" not in store.load_session(session_id)
    assert "context_usage" not in store.public_session(store.load_session(session_id))

    # A real model switch (1M -> 200K) invalidates the old ring.
    record_context_usage(store, session_id, _stale_reading())
    store.update_session(session_id, agent_model_id="gpt-200k")
    assert "latest_context_usage" not in store.load_session(session_id)

    # Re-recording and applying the same model value must not clear it.
    record_context_usage(store, session_id, _stale_reading())
    store.update_session(session_id, agent_model_id="gpt-200k")
    assert store.load_session(session_id)["latest_context_usage"]["context_tokens"] == 920_000


def test_restore_managed_session_clears_stale_usage_only_on_thread_change(tmp_path: Path) -> None:
    store, session_id = _store_with_session(tmp_path)
    record_context_usage(store, session_id, _stale_reading())

    # Restoring onto a different upstream thread invalidates the old ring.
    restored = store.restore_managed_session_if_idle(
        session_id, upstream_thread_id="thread-restored")
    assert restored["upstream_thread_id"] == "thread-restored"
    assert "latest_context_usage" not in store.load_session(session_id)
    assert "context_usage" not in store.public_session(store.load_session(session_id))

    # Restoring with the same thread id preserves a freshly recorded reading.
    record_context_usage(store, session_id, _stale_reading())
    store.restore_managed_session_if_idle(session_id, upstream_thread_id="thread-restored")
    assert store.load_session(session_id)["latest_context_usage"]["context_tokens"] == 920_000

    # Omitting the thread id leaves identity and the ring untouched.
    store.restore_managed_session_if_idle(session_id, upstream_mode="chat")
    assert store.load_session(session_id)["latest_context_usage"]["context_tokens"] == 920_000

    # The active-turn restore path applies the same invalidation rule.
    active_turn, _ = store.create_turn(session_id, client_turn_id="active-one", message="Keep working.")
    assert store.load_session(session_id)["active_turn_id"] == active_turn["turn_id"]
    record_context_usage(store, session_id, _stale_reading())
    store.restore_managed_session_if_idle(session_id, upstream_thread_id="thread-again")
    assert "latest_context_usage" not in store.load_session(session_id)


def test_oar_codex_chat_emits_context_usage_updated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    from loopx.chat import oar_codex_chat
    import loopx.capabilities.native_chat.codex_adapter as codex_adapter

    prompt_result = {
        "kind": "ended",
        "outcome": {"kind": "completed"},
        "text": "Done.",
        "context_usage": {"tokens": 110_000, "contextWindow": 200_000},
        "usage": {"total": {
            "input": 520_000, "cacheRead": 420_000, "cacheWrite": 90_000,
            "output": 18_000,
        }},
    }

    class _FakeClient:
        pass

    session = SimpleNamespace(
        _oar_client=_FakeClient(), _oar_session_key="key-1",
        hard_timeout_sec=10, idle_timeout_sec=5, work_dir=tmp_path,
        context_summary="", execution_mode=None, runtime_profile=None,
        project_context=None, sandbox="read-only",
        _public_source_read_context="", current_turn_id=None, thread_id="thread-1",
    )
    monkeypatch.setattr(oar_codex_chat, "run_guarded_oar_turn", lambda *a, **k: prompt_result)
    monkeypatch.setattr(codex_adapter, "prepare_native_turn_text", lambda *a, **k: ("hello", None))
    monkeypatch.setattr(codex_adapter, "native_turn_response", lambda *a, **k: {"message": "Done."})
    events: list[tuple[str, dict[str, Any]]] = []
    oar_codex_chat.send_oar_codex_chat_turn(
        session, "hi", on_event=lambda kind, payload: events.append((kind, payload)),
        output_schema=None, project_collaboration=False, on_native_item=None,
        turn_start_guard=None, check_running=None, reply_image_turn_id=None,
        reply_documents=False, envelope_intents=None, native_task=False,
        sandbox_policy=None, error_cls=Exception, timeout_error_cls=Exception,
        gate_fn=lambda *a: {},
    )
    usage_events = [p["context_usage"] for kind, p in events if kind == "context_usage.updated"]
    assert len(usage_events) == 1
    assert usage_events[0]["usage_scope"] == "session"
    assert usage_events[0]["cache_write_tokens"] == 90_000
    assert usage_events[0]["context_window"] == 200_000


def test_claude_code_adapter_emits_context_usage_updated(tmp_path: Path) -> None:
    from loopx.chat.providers import ClaudeCodeAdapter

    prompt_result = {
        "kind": "ended",
        "outcome": {"kind": "completed"},
        "text": "Completed.",
        "context_usage": {"tokens": 101_000, "contextWindow": 200_000},
        "usage": {"total": {
            "input": 100_500, "cacheRead": 0, "cacheWrite": 100_000, "output": 1_000,
        }},
    }

    class _FakeTurn:
        id = "turn-1"

        def prompt(self, client: Any, session_key: str, payload_fn: Any, **kwargs: Any) -> dict[str, Any]:
            return prompt_result

    adapter = ClaudeCodeAdapter(claude_bin="claude", work_dir=tmp_path, session_id="sess-1")
    adapter._ensure_oar_session = lambda: (object(), "key-1")  # type: ignore[method-assign]
    events: list[tuple[str, dict[str, Any]]] = []
    adapter._start_turn_oar("Reply.", lambda kind, payload: events.append((kind, payload)), _FakeTurn())
    usage_events = [p["context_usage"] for kind, p in events if kind == "context_usage.updated"]
    assert len(usage_events) == 1
    assert usage_events[0]["usage_scope"] == "session"
    assert usage_events[0]["cache_write_tokens"] == 100_000
    assert usage_events[0]["context_tokens"] == 101_000


@pytest.mark.parametrize("fault", [None, "stream", "busy", "binding", "lost"])
def test_run_turn_first_native_thread_binding_preserves_turn_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str | None,
) -> None:
    """Turn 1's placeholder -> native thread sync must not wipe its own ring.

    ClaudeCodeAdapter / OarChatAdapter start with a placeholder session key and
    only learn the real native id during the first turn. The end-of-turn
    upstream_thread_id write intentionally clears stale rings via
    update_session; the usage recorded during this same turn must be restored.
    """
    from loopx.chat.runtime import ChatRuntimeController

    from loopx.control_plane import effect_runtime
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeLockTimeout, EffectRuntimeResponseAmbiguous

    execute = effect_runtime.effect_runtime_result
    readings = []

    def transact(method, params, **kwargs):
        if method == "chat.store.transact" and params["op"] == "session.record_context_usage":
            readings.append(params["value"]["context_tokens"])
            if fault == "busy" and len(readings) == 1:
                # A live provider must not borrow a lock across the RPC.
                assert not params.get("held_locks")
                assert params["turn_id"] == turn["turn_id"]
                with store._locked_session_path(session_id, "competing_writer"):
                    with pytest.raises(EffectRuntimeLockTimeout) as busy:
                        execute(method, params, **kwargs)
                    raise busy.value
            if (fault == "stream" and len(readings) == 1) or (fault == "binding" and len(readings) == 2):
                raise EffectRuntimeResponseAmbiguous(method, timeout=10)
            if fault == "lost" and len(readings) == 2:
                execute(method, params, **kwargs)
                raise EffectRuntimeResponseAmbiguous(method, timeout=10)
        return execute(method, params, **kwargs)

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", transact)
    store = ChatSessionStore(tmp_path)
    placeholder = "11111111-2222-4333-8444-555555555555"
    session_id = store.create_session(
        goal_id="goal-one", agent_id="claude-code",
        adapter_kind="claude_code", upstream_thread_id=placeholder,
        upstream_mode="chat",
    )["session_id"]
    turn, _ = store.create_turn(
        session_id, client_turn_id="turn-one", message="First request.",
    )

    class _FirstBindingAdapter:
        def __init__(self) -> None:
            self.upstream_thread_id = placeholder

        def capabilities(self) -> dict[str, Any]:
            return {}

        def healthcheck(self) -> bool:
            return True

        def interrupt_turn(self) -> None:
            pass

        def close_session(self) -> None:
            pass

        def start_turn(self, message: str, event_sink: Any, **kwargs: Any) -> dict[str, Any]:
            # The provider reports usage while the adapter still holds the
            # placeholder key; only afterwards is the native id bound.
            event_sink("context_usage.updated", {"context_usage": {
                "context_tokens": 120_000,
                "context_window": 200_000,
                "input_tokens": 118_000,
                "cached_input_tokens": 100_000,
                "cache_write_tokens": 0,
                "output_tokens": 2_000,
                "total_tokens": 120_000,
                "usage_scope": "request",
            }})
            self.upstream_thread_id = "native-session-id-0001"
            return {"message": "Turn one answer."}

    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    try:
        runtime._run_turn(
            session_id=session_id, turn_id=turn["turn_id"],
            message=turn["message"], attachments=[],
            adapter=_FirstBindingAdapter(),
        )
    finally:
        runtime.close()

    session = store.load_session(session_id)
    saved = store.load_turn(session_id, turn["turn_id"])
    assert saved["status"] == "completed"
    assert saved["response"]["message"] == "Turn one answer."
    assert readings == [120_000, 120_000]
    assert session["upstream_thread_id"] == "native-session-id-0001"
    if fault == "binding":
        assert store.public_session(session).get("context_usage") is None
        return
    assert session["latest_context_usage"]["context_tokens"] == 120_000
    public = store.public_session(session)
    assert public["context_usage"]["context_tokens"] == 120_000
    assert public["context_usage"]["cached_input_tokens"] == 100_000


def test_transport_retry_binding_ignores_mid_turn_context_usage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    """Telemetry-only usage writes must not change the bounded-retry hash.

    A Codex turn records ``latest_context_usage`` mid-stream. The retry gate in
    ``_prepare_transport_retry`` compares the binding captured before the
    transport failure with a freshly recomputed one; excluding the telemetry
    key keeps that equality true so the bounded retry is never silently blocked.
    """
    from loopx.chat.runtime import ChatRuntimeController

    monkeypatch.setenv("LOOPX_CHAT_CODEX_HOME", str(tmp_path / "codex-home"))
    store, session_id = _store_with_session(tmp_path)
    turn, _ = store.create_turn(
        session_id, client_turn_id="turn-retry-binding", message="Retry the transport.",
    )
    reading = context_usage_from_codex_token_usage({
        "modelContextWindow": 1_000_000,
        "last": {"totalTokens": 147_000, "inputTokens": 146_000,
                 "cachedInputTokens": 128_000, "outputTokens": 9_000},
    })
    adapter = SimpleNamespace(session=SimpleNamespace(
        thread_id="thread-one",
        model="gpt-test",
        reasoning_effort="medium",
        sandbox="workspace-write",
        permissions_profile="default",
        runtime_profile=None,
        project_context=None,
        execution_mode="chat",
    ))

    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    try:
        binding_before = runtime._transport_retry_binding(
            session_id, turn["turn_id"], adapter,
        )
        record_context_usage(store, session_id, reading)
        # The telemetry write really landed on the session row.
        assert store.load_session(session_id)["latest_context_usage"] == reading
        binding_after = runtime._transport_retry_binding(
            session_id, turn["turn_id"], adapter,
        )
        assert binding_after == binding_before
        # The exact predicate _prepare_transport_retry's current() uses.
        assert {"sha256": binding_before}["sha256"] == binding_after
    finally:
        runtime.close()
