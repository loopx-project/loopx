"""Source-reference guidance reaches ordinary project and returned answers."""

import json

from loopx.capabilities.manager_context.answer_contract import manager_answer_contract_instruction
from loopx.presentation.answer_instruction import collaboration_answer_instruction
from test_chat_ordinary_project import ordinary  # noqa: F401


def test_source_reference_contract_reaches_native_project_turn_without_expanding_authority(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, _, workspace = ordinary
    ref = contexts.available()[0]["project_ref"]
    status, opened = request("/api/chat/sessions", {"context_kind": "project", "project_ref": ref})
    assert status == 201
    session_id = opened["session_id"]
    question = (
        "Why did the export take longer even though its transfer shrank? "
        "Is that expected? Cite the source and identify what is still unknown."
    )
    status, accepted = request(f"/api/chat/sessions/{session_id}/turns", {
        "message": question, "client_turn_id": "source-reference",
    })
    assert status == 202
    assert runtime.wait_for_turn(session_id=session_id, turn_id=accepted["turn_id"], timeout_sec=10)["status"] == "completed"
    packets = [json.loads(line) for line in capture.read_text().splitlines()]
    start = next(row["params"] for row in packets if row.get("method") == "thread/start")
    turn = next(row["params"] for row in packets if row.get("method") == "turn/start")
    text = turn["input"][0]["text"]
    assert question in text
    assert "why a result occurred or whether it is expected" in text
    assert "evidence-supported mechanism and what matches or departs from expectations" in text
    assert "Separate confirmed causes from hypotheses and unresolved triggers" in text
    assert "Measurements support that explanation" in text
    assert "repository-relative Markdown destinations are not source URLs in chat" in text
    assert "canonical repository and the exact revision actually read" in text
    assert "private, ignored, unpublished or modified local content" in text
    assert "only when this channel can resolve that authorized artifact" in text
    assert "never upload or publish content merely to make a citation clickable" in text
    assert "Follow the user's language and stated reader preferences" in text
    assert "Explain unfamiliar terms on first use" in text
    assert "unknown costs or missing evidence" in text
    assert "never arbitrary length caps, truncation" in text
    assert "Do not add a second model rewrite" in text
    assert "complete goal, relevant corrections, intended reader, language and original result destination" in text
    # Citation usability is guidance, not an extra grant or hidden Goal.
    assert start["cwd"] == turn["cwd"] == str(workspace)
    assert start["sandbox"] == "read-only"
    assert start["approvalPolicy"] == turn["approvalPolicy"] == "never"
    assert store.load_session(session_id)["goal_id"] is None
    assert not any(row.get("method", "").startswith("thread/goal/") for row in packets)


def test_steward_and_collaboration_preserve_the_same_receiver_source_boundaries():
    from loopx.chat_manager import MANAGER_AGENT_OBJECTIVE

    steward = manager_answer_contract_instruction()
    collaboration = collaboration_answer_instruction()
    assert steward in collaboration
    assert "do not guess the hosting organization or substitute a moving branch" in steward
    assert "plain file/section reference" in steward
    assert "never upload or publish content merely to make a citation clickable" in steward
    assert steward in MANAGER_AGENT_OBJECTIVE
    assert "evidence-supported mechanism and what matches or departs from expectations" in steward
    assert "Separate confirmed causes from hypotheses and unresolved triggers" in steward
    assert "Measurements support that explanation" in collaboration
    assert "Preparation, saving, delivery, adoption, execution and acceptance are distinct" in steward
    assert "Preserve the original author, audience and facts" in steward


def test_project_model_discovery_uses_the_selected_workspace(ordinary, monkeypatch):  # noqa: F811
    store, runtime, contexts, request, _, _, workspace = ordinary
    ref = contexts.available()[0]["project_ref"]
    calls = []

    def discover(agent_id, *, work_dir):
        calls.append((agent_id, work_dir))
        return {"agent_id": agent_id, "supported": True}

    monkeypatch.setattr(runtime, "inspect_agent_model_options", discover)
    path = "/api/chat/agent-model-options"
    body = {"agent_id": "grok", "project_ref": ref}
    status, response = request(path, body)
    assert status == 200, response
    assert request(path, {**body, "project_ref": "unknown-project"})[0] == 400
    assert request(path, {**body, "goal_id": "goal"})[0] == 400
    assert calls == [("grok", workspace)]
    assert not store.list_sessions()
