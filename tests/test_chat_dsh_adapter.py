"""The steward's managed-host transport runs single-track on OAR, strictly read-only."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from loopx.chat import dsh as chat_dsh
from loopx.chat import CHAT_REVIEW_CLOSE_TAG, CHAT_REVIEW_OPEN_TAG
from loopx.chat_agent import CodexChatAgentError
from loopx.chat.dsh import (
    HISTORY_LIMIT,
    MANAGED_HOST_CHAT_FAILED,
    MANAGED_HOST_CHAT_SEGMENT_IN_FLIGHT,
    MANAGED_HOST_CHAT_TIMEOUT,
    STEWARD_SEGMENT_ENV,
    DshChatAdapter,
)
from loopx.hosts.oar_client import OarHostError


class _FakeOarClient:
    """In-memory OAR client double recording open/prompt params and returning scripted results."""

    def __init__(self, result: Any) -> None:
        self.result = result
        self.opens: list[dict[str, Any]] = []
        self.prompts: list[dict[str, Any]] = []
        self.aborts: list[str] = []
        self.closed: list[str] = []

    def open_session(self, params: dict[str, Any], *, timeout: float | None = None) -> dict[str, Any]:
        del timeout
        self.opens.append(dict(params))
        return {
            "session_key": f"oar-dsh-{len(self.opens)}",
            "native_session_id": f"dsh-native-{len(self.opens)}",
        }

    def prompt_stream(
        self,
        params: Any,
        *,
        on_event: Any = None,
        timeout: float | None = None,
        idle_timeout: float | None = None,
    ) -> dict[str, Any]:
        del on_event, timeout, idle_timeout
        payload = params() if callable(params) else dict(params)
        self.prompts.append(dict(payload))
        outcome = self.result(payload) if callable(self.result) else self.result
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    def abort(self, session_key: str) -> dict[str, Any]:
        self.aborts.append(session_key)
        return {"outcome": {"kind": "accepted"}}

    def close_session(self, session_key: str, *, existing_host_only: bool = False, timeout: float | None = None) -> dict[str, Any]:
        del existing_host_only, timeout
        self.closed.append(session_key)
        return {"closed": True}


def _completed(text: str) -> dict[str, Any]:
    return {"kind": "ended", "outcome": {"kind": "completed"}, "text": text}


def _envelope(message: str) -> str:
    payload = {
        "message": message,
        "proposals": [],
        "protected_action": None,
        "context_handoff": None,
        "gate": None,
    }
    return (
        "visible answer\n"
        + CHAT_REVIEW_OPEN_TAG
        + json.dumps(payload)
        + CHAT_REVIEW_CLOSE_TAG
    )


def _adapter(client: _FakeOarClient, tmp_path: Path, **extra: Any) -> DshChatAdapter:
    return DshChatAdapter(
        objective="You are the LoopX manager.",
        work_dir=tmp_path,
        provider="deepseek-official",
        model="deepseek-v4-flash",
        reasoning_effort="high",
        oar_client=client,  # type: ignore[arg-type]
        **extra,
    )


def test_a_segment_carries_the_resolved_profile_and_a_read_only_boundary(
    tmp_path: Path,
) -> None:
    client = _FakeOarClient(_completed(_envelope("answer")))
    events: list[tuple[str, dict[str, Any]]] = []
    adapter = _adapter(client, tmp_path)

    response = adapter.start_turn(
        "status please", lambda kind, payload: events.append((kind, payload))
    )

    assert adapter.capabilities()["streaming"] is True
    assert adapter.capabilities()["interrupt"] is True
    opened = client.opens[0]
    assert opened["runtimeId"] == "dsh"
    assert opened["provider"] == "deepseek-official"
    assert opened["model"] == "deepseek-v4-flash"
    assert opened["effort"] == "high"
    assert opened["maxTokens"] == 16_384
    assert opened["permissionMode"] == "read_only"
    assert opened["env"]["DSH_PERMISSION_MODE"] == STEWARD_SEGMENT_ENV["DSH_PERMISSION_MODE"]
    assert opened["env"]["DSH_HOME"] == str((tmp_path / ".local" / ".dsh-sessions").resolve())
    assert response["message"] == "answer"
    assert [kind for kind, _payload in events] == [
        "turn.started",
        "agent.phase",
        "answer.delta",
        "answer.final",
    ]


def test_the_segment_input_keeps_the_channel_objective_and_turn_contract(
    tmp_path: Path,
) -> None:
    client = _FakeOarClient(_completed(_envelope("answer")))

    _adapter(client, tmp_path).start_turn("status please", lambda *_args: None)

    prompt = client.prompts[0]["input"]
    assert prompt.startswith("You are the LoopX manager.")
    assert "Operator user message:\nstatus please" in prompt
    assert CHAT_REVIEW_OPEN_TAG in prompt


def test_an_empty_final_message_fails_closed(tmp_path: Path) -> None:
    client = _FakeOarClient({"kind": "ended", "outcome": {"kind": "failed", "failure": "unknown"}, "text": ""})

    with pytest.raises(CodexChatAgentError) as raised:
        _adapter(client, tmp_path).start_turn("status please", lambda *_args: None)

    assert raised.value.error_code == MANAGED_HOST_CHAT_FAILED


@pytest.mark.parametrize("final_response", ["", _envelope("truncated answer")])
def test_token_exhaustion_never_publishes_a_segment_answer(
    tmp_path: Path, final_response: str,
) -> None:
    client = _FakeOarClient({
        "kind": "ended",
        "outcome": {"kind": "failed", "failure": "limit_reached"},
        "text": final_response,
    })
    adapter = _adapter(client, tmp_path)
    events: list[str] = []

    with pytest.raises(CodexChatAgentError) as raised:
        adapter.start_turn("status please", lambda kind, _payload: events.append(kind))

    suffix = "partial" if final_response else "no_final"
    assert raised.value.error_code == f"dsh_output_budget_exhausted_{suffix}"
    assert adapter.history == []
    assert not any(kind.startswith("answer.") for kind in events)
    assert len(client.prompts) == 1


@pytest.mark.parametrize("limit,expected", [(None, 16_384), (5_000, 5_000)])
def test_segment_budget_reaches_the_oar_session(tmp_path: Path, limit: int | None, expected: int) -> None:
    client = _FakeOarClient(_completed(_envelope("answer")))
    adapter = _adapter(client, tmp_path)
    adapter.max_tokens = limit
    adapter.start_turn("status please", lambda *_args: None)
    assert client.opens[0]["maxTokens"] == expected


@pytest.mark.parametrize("limit", [0, -1, True])
def test_invalid_segment_budget_does_not_launch(tmp_path: Path, limit: object) -> None:
    client = _FakeOarClient(_completed(_envelope("answer")))
    adapter = _adapter(client, tmp_path)
    adapter.max_tokens = limit  # type: ignore[assignment]
    with pytest.raises(CodexChatAgentError):
        adapter.start_turn("status please", lambda *_args: None)
    assert client.opens == []
    assert client.prompts == []


def test_an_empty_completed_segment_result_fails_closed(tmp_path: Path) -> None:
    client = _FakeOarClient(_completed("   "))

    with pytest.raises(CodexChatAgentError) as raised:
        _adapter(client, tmp_path).start_turn("status please", lambda *_args: None)

    assert raised.value.error_code == MANAGED_HOST_CHAT_FAILED


def test_a_raising_oar_client_surfaces_one_typed_failure(tmp_path: Path) -> None:
    client = _FakeOarClient(
        OarHostError("provider_detail_error", "provider detail that must not become the error code")
    )
    adapter = _adapter(client, tmp_path)

    with pytest.raises(CodexChatAgentError) as raised:
        adapter.start_turn("status please", lambda *_args: None)

    assert raised.value.error_code == MANAGED_HOST_CHAT_FAILED
    assert "provider detail" not in raised.value.error_code


def test_a_segment_that_exceeds_deadline_times_out(tmp_path: Path) -> None:
    client = _FakeOarClient(
        OarHostError("oar_prompt_timeout", "prompt timed out", failure_kind="executor_timeout")
    )
    adapter = _adapter(client, tmp_path, timeout_sec=0.05)

    with pytest.raises(CodexChatAgentError) as raised:
        adapter.start_turn("status please", lambda *_args: None)

    assert raised.value.error_code == MANAGED_HOST_CHAT_TIMEOUT


def test_visible_history_is_bounded_and_reuses_persistent_oar_session(
    tmp_path: Path,
) -> None:
    client = _FakeOarClient(_completed(_envelope("first answer")))
    adapter = _adapter(client, tmp_path)
    adapter.start_turn("first question", lambda *_args: None)
    client.result = _completed(_envelope("second answer"))

    adapter.start_turn("second question", lambda *_args: None)

    assert len(client.opens) == 1
    assert adapter.history == [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "second question"},
        {"role": "assistant", "content": "second answer"},
    ]
    assert len(adapter.history) <= HISTORY_LIMIT


def _blocking_adapter(
    tmp_path: Path,
    *,
    first_answer: str,
    second_answer: str,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[DshChatAdapter, _FakeOarClient, threading.Event, threading.Event]:
    """Build an adapter whose first segment blocks until the test releases it."""

    started = threading.Event()
    release = threading.Event()
    monkeypatch.setattr(chat_dsh, "SEGMENT_HANDOFF_GRACE_SEC", 0.05)

    call_count = 0

    def handle_prompt(_payload: dict[str, Any]) -> dict[str, Any]:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            started.set()
            release.wait(5)
            return _completed(_envelope(first_answer))
        return _completed(_envelope(second_answer))

    client = _FakeOarClient(handle_prompt)
    adapter = _adapter(client, tmp_path)
    return adapter, client, started, release


def test_a_second_segment_start_is_refused_while_one_is_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, client, started, release = _blocking_adapter(
        tmp_path,
        first_answer="first answer",
        second_answer="second answer",
        monkeypatch=monkeypatch,
    )
    finished: list[dict[str, Any]] = []
    worker = threading.Thread(
        target=lambda: finished.append(adapter.start_turn("first question", lambda *_a: None))
    )
    worker.start()
    try:
        assert started.wait(5)
        with pytest.raises(CodexChatAgentError) as raised:
            adapter.start_turn("second question", lambda *_a: None)
        # The refusal is the point: the second caller never reaches the host.
        assert raised.value.error_code == MANAGED_HOST_CHAT_SEGMENT_IN_FLIGHT
        assert len(client.prompts) == 1
    finally:
        release.set()
        worker.join(5)

    assert finished[0]["message"] == "first answer"


def test_an_interrupted_segment_answer_never_becomes_visible_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, client, started, release = _blocking_adapter(
        tmp_path,
        first_answer="discarded answer",
        second_answer="second answer",
        monkeypatch=monkeypatch,
    )
    events: list[tuple[str, dict[str, Any]]] = []
    finished: list[dict[str, Any]] = []
    worker = threading.Thread(
        target=lambda: finished.append(
            adapter.start_turn("first question", lambda kind, payload: events.append((kind, payload)))
        )
    )
    worker.start()
    try:
        assert started.wait(5)
        adapter.interrupt_turn()
    finally:
        release.set()
        worker.join(5)

    assert client.aborts == ["oar-dsh-1"]
    assert finished[0]["message"] == "discarded answer"
    # The channel discarded the turn, so neither the answer events nor the
    # visible history may carry its text forward.
    assert [kind for kind, _payload in events] == ["turn.started", "agent.phase"]
    assert adapter.history == []


def test_the_next_segment_starts_once_the_previous_segment_exited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, client, started, release = _blocking_adapter(
        tmp_path,
        first_answer="first answer",
        second_answer="second answer",
        monkeypatch=monkeypatch,
    )
    worker = threading.Thread(
        target=lambda: adapter.start_turn("first question", lambda *_a: None)
    )
    worker.start()
    assert started.wait(5)
    release.set()
    worker.join(5)

    response = adapter.start_turn("second question", lambda *_a: None)

    assert response["message"] == "second answer"
    assert len(client.prompts) == 2
    assert adapter.history == [
        {"role": "user", "content": "first question"},
        {"role": "assistant", "content": "first answer"},
        {"role": "user", "content": "second question"},
        {"role": "assistant", "content": "second answer"},
    ]
