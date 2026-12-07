from __future__ import annotations

import io
import queue

from loopx import chat_agent
from loopx.chat import codex_protocol
from loopx.hosts import errors as host_errors


def test_chat_agent_reexports_codex_protocol_symbols_with_exact_identity() -> None:
    assert (
        chat_agent.CodexChatAgentError
        is codex_protocol.CodexChatAgentError
        is host_errors.CodexChatAgentError
    )
    assert chat_agent.CodexChatTimeoutError is codex_protocol.CodexChatTimeoutError
    assert chat_agent.AGENT_ENDPOINT_UNAVAILABLE == codex_protocol.AGENT_ENDPOINT_UNAVAILABLE
    assert chat_agent.agent_endpoint_error is codex_protocol.agent_endpoint_error
    assert chat_agent._terminal_turn_error is codex_protocol._terminal_turn_error
    assert chat_agent._retry_error_details is codex_protocol._retry_error_details
    assert chat_agent._workspace_system_tools is codex_protocol._workspace_system_tools
    assert chat_agent._reader is codex_protocol._reader


def test_agent_endpoint_error_projects_typed_gate_and_unknown_fallback() -> None:
    typed = codex_protocol.agent_endpoint_error("antigravity", reason="antigravity_unavailable")
    assert isinstance(typed, codex_protocol.CodexChatAgentError)
    assert typed.error_code == codex_protocol.AGENT_ENDPOINT_UNAVAILABLE
    assert typed.gate is not None
    assert typed.gate["kind"] == "host_tool_gate"
    assert "Language Server" in typed.gate["next_action"]

    fallback = codex_protocol.agent_endpoint_error("unknown-agent")
    assert isinstance(fallback, ValueError)
    assert not isinstance(fallback, codex_protocol.CodexChatAgentError)


def test_stream_reader_and_event_extractors_handle_json_rpc_envelopes() -> None:
    stream = io.StringIO('\n{"method":"turn/started","params":{"threadId":"thr-1","turn":{"id":"turn-9"}}}\nnot-json\n')
    inbox: "queue.Queue[dict[str, object] | Exception]" = queue.Queue()
    codex_protocol._reader(stream, inbox, eof_message="eof-sentinel")

    first = inbox.get_nowait()
    second = inbox.get_nowait()
    third = inbox.get_nowait()

    assert isinstance(first, dict)
    assert codex_protocol._event_thread_id(first) == "thr-1"
    assert codex_protocol._event_turn_id(first) == "turn-9"
    assert isinstance(second, ValueError)
    assert isinstance(third, EOFError)
    assert str(third) == "eof-sentinel"

    assert codex_protocol._extract_id({"thread": {"id": "t-1"}}, "thread", "threadId") == "t-1"
    assert codex_protocol._extract_id({"threadId": "t-2"}, "thread", "threadId") == "t-2"
    assert codex_protocol._agent_item_text(
        {
            "params": {
                "item": {
                    "type": "agentMessage",
                    "content": [
                        {"type": "outputText", "text": "hello "},
                        {"type": "text", "text": "world"},
                    ],
                }
            }
        }
    ) == "hello world"
