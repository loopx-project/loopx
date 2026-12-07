"""Focused contract tests for ExternalConversationReviewMixin extraction."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.capabilities.native_chat.external_conversation_reviews import ExternalConversationReviewMixin
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.chat_agent import CodexChatAgentError


class _StubStore:
    def __init__(self, *, messages: list[dict[str, Any]] | None = None, turns: dict[str, dict[str, Any]] | None = None) -> None:
        self._messages = messages or []
        self._turns = turns or {}

    def messages(self, _session_id: str, *, strict: bool = False) -> list[dict[str, Any]]:
        return list(self._messages)

    def load_turn(self, _session_id: str, turn_id: str) -> dict[str, Any] | None:
        return self._turns.get(turn_id)


class _StubReviewHost(ExternalConversationReviewMixin):
    def __init__(
        self,
        *,
        store: _StubStore | None = None,
        requests: dict[str, dict[str, Any]] | None = None,
        recovery: dict[str, Any] | None = None,
        metadata_review: dict[str, Any] | None = None,
    ) -> None:
        self.controller = SimpleNamespace(store=store or _StubStore())
        self.bindings = SimpleNamespace()
        self._requests = requests or {}
        self._recovery = recovery
        self._metadata_review = metadata_review

    def read_request(self, request_ref: str) -> dict[str, Any]:
        return self._requests[request_ref]

    def recovery_context(self, _session: dict[str, Any], _turn: dict[str, Any]) -> dict[str, Any] | None:
        return self._recovery

    def _checked_metadata_review(
        self, _session: dict[str, Any], _turn: dict[str, Any], *, observe_native: bool = False,
    ) -> dict[str, Any] | None:
        return self._metadata_review


def test_chat_external_conversations_inherits_review_mixin_and_preserves_staticmethod() -> None:
    assert issubclass(ChatExternalConversations, ExternalConversationReviewMixin)
    assert isinstance(ExternalConversationReviewMixin.__dict__["execute_turn"], staticmethod)
    assert callable(ChatExternalConversations.execute_turn)
    assert callable(ChatExternalConversations.history_answer_context)
    assert callable(ChatExternalConversations.queued_recovery_context)


def test_queued_recovery_context_enforces_status_turn_id_and_codex_read_only_flag() -> None:
    codex_host = _StubReviewHost(recovery={"metadata_review": True, "metadata_executor": "codex", "request_ref": "r1"})
    queued = {"turn_id": "turn-1", "status": "queued"}

    assert codex_host.queued_recovery_context({"session_id": "s1"}, queued, "turn-1") == {
        "metadata_review": True,
        "metadata_executor": "codex",
        "request_ref": "r1",
        "read_only_review": True,
    }
    assert codex_host.queued_recovery_context({"session_id": "s1"}, queued, "turn-other") == {}
    assert codex_host.queued_recovery_context({"session_id": "s1"}, {"turn_id": "turn-1", "status": "running"}, "turn-1") == {}
    assert codex_host.queued_recovery_context({"session_id": "s1"}, None, "turn-1") == {}

    native_host = _StubReviewHost(recovery={"metadata_review": True, "metadata_executor": "antigravity"})
    assert native_host.queued_recovery_context({"session_id": "s1"}, queued, "turn-1") == {
        "metadata_review": True,
        "metadata_executor": "antigravity",
    }


def test_history_answer_context_filters_sorts_truncates_and_rejects_naive_timestamps() -> None:
    messages = [
        {
            "message_id": f"m-{idx:02d}",
            "role": "user" if idx % 2 == 0 else "agent",
            "text": f"msg-{idx:02d}",
            "created_at": f"2026-12-07T10:{idx:02d}:00+00:00",
            **({"attachments": [{"name": "a.png"}]} if idx == 13 else {}),
        }
        for idx in range(14, -1, -1)
    ]
    # Add one system role message and one message at/after cutoff that must be excluded.
    messages.append({"message_id": "sys-1", "role": "system", "text": "ignore", "created_at": "2026-12-07T09:00:00+00:00"})
    messages.append({"message_id": "later", "role": "user", "text": "after", "created_at": "2026-12-07T10:15:00+00:00"})

    host = _StubReviewHost(
        store=_StubStore(messages=messages),
        requests={"req-1": {"source_created_at": "2026-12-07T10:15:00+00:00"}},
    )
    ctx = host.history_answer_context({"session_id": "s1"}, {"request_ref": "req-1"})
    assert ctx["available_core_messages"] == 15
    assert ctx["earlier_messages_omitted"] is True
    assert len(ctx["messages"]) == 12
    assert [m["message_id"] for m in ctx["messages"][:2]] == ["m-03", "m-04"]
    assert ctx["messages"][-2]["attachments_unread"] is True
    assert ctx["messages"][-1]["message_id"] == "m-14"

    naive_source = _StubReviewHost(
        store=_StubStore(messages=[]),
        requests={"req-naive": {"source_created_at": "2026-12-07T10:15:00"}},
    )
    with pytest.raises(ValueError, match="original timezone"):
        naive_source.history_answer_context({"session_id": "s1"}, {"request_ref": "req-naive"})

    naive_message = _StubReviewHost(
        store=_StubStore(messages=[{"message_id": "m1", "role": "user", "text": "x", "created_at": "2026-12-07T10:00:00"}]),
        requests={"req-ok": {"source_created_at": "2026-12-07T10:15:00+00:00"}},
    )
    with pytest.raises(ValueError, match="original history time is unavailable"):
        naive_message.history_answer_context({"session_id": "s1"}, {"request_ref": "req-ok"})


def test_validate_metadata_review_response_enforces_exact_handoff_preservation() -> None:
    expected = [{"goal_id": "g1", "agent_id": "a1", "brief": "keep exact brief"}]
    host = _StubReviewHost(metadata_review={"metadata_handoffs": expected})

    valid = {
        "message": "model text ignored",
        "context_handoff": [
            {"goal_id": "g1", "agent_id": "a1", "brief": {"context": "keep exact brief", "purpose": "ok"}},
        ],
    }
    validated = host.validate_metadata_review_response({"session_id": "s1"}, {"turn_id": "t1"}, valid)
    assert validated["message"] == "原委派格式已复核，以下为实际提交回执；接收者结论仍待回传。"
    assert validated["context_handoff"] == valid["context_handoff"]

    # Mutated brief context must fail closed.
    mutated = {
        "context_handoff": [
            {"goal_id": "g1", "agent_id": "a1", "brief": {"context": "altered brief"}},
        ],
    }
    with pytest.raises(CodexChatAgentError) as exc_info:
        host.validate_metadata_review_response({"session_id": "s1"}, {"turn_id": "t1"}, mutated)
    assert exc_info.value.error_code == "host_gate"

    # Extra disallowed action field must fail closed.
    with_proposals = {**valid, "proposals": [{"kind": "write"}]}
    with pytest.raises(CodexChatAgentError) as exc_info:
        host.validate_metadata_review_response({"session_id": "s1"}, {"turn_id": "t1"}, with_proposals)
    assert exc_info.value.error_code == "host_gate"

    # Non-metadata-review turn passes through untouched.
    passthrough_host = _StubReviewHost(metadata_review=None)
    raw = {"message": "ordinary"}
    assert passthrough_host.validate_metadata_review_response({"session_id": "s1"}, {"turn_id": "t1"}, raw) is raw


def test_settled_native_turn_ids_respects_include_interrupted_flag() -> None:
    store = _StubStore(
        messages=[
            {"role": "user", "turn_id": "t1"},
            {"role": "user", "turn_id": "t2"},
            {"role": "user", "turn_id": "t3"},
            {"role": "user", "turn_id": "t4"},
            {"role": "agent", "turn_id": "t5"},
        ],
        turns={
            "t1": {"status": "completed", "upstream_turn_id": "u-1"},
            "t2": {"status": "failed", "upstream_turn_id": "u-2"},
            "t3": {"status": "interrupted", "upstream_turn_id": "u-3"},
            "t4": {"status": "running", "upstream_turn_id": "u-4"},
            "t5": {"status": "completed", "upstream_turn_id": "u-5"},
        },
    )
    host = _StubReviewHost(store=store)
    assert host._settled_native_turn_ids("s1") == {"u-1", "u-2"}
    assert host._settled_native_turn_ids("s1", include_interrupted=True) == {"u-1", "u-2", "u-3"}


def test_external_conversations_maintains_comfortable_headroom_below_ratchet() -> None:
    root = Path(__file__).resolve().parents[2]
    ext_lines = len((root / "loopx/capabilities/native_chat/external_conversations.py").read_text(encoding="utf-8").splitlines())
    rev_lines = len((root / "loopx/capabilities/native_chat/external_conversation_reviews.py").read_text(encoding="utf-8").splitlines())
    assert ext_lines < 1800, f"external_conversations.py grew too close to 2000-line ratchet: {ext_lines}"
    assert rev_lines < 700, f"external_conversation_reviews.py should remain cohesive and bounded: {rev_lines}"
