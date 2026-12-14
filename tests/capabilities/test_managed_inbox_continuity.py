"""The managed worker can read a complete current Inbox without another receipt."""
from functools import partial
import json
from pathlib import Path
import shlex

import pytest

from loopx.cli_commands.manager_inbox import _read_markdown
from loopx.control_plane.collaboration.peers import request
from loopx.control_plane.turn_driver.decision_capture import read_context_capture_file
from loopx.control_plane.turn_driver.session_context import managed_session_inbox_delivery
from test_managed_turn_operator_inbox import _deliver
from test_native_steward_private import finish, steward as steward_fixture
from test_native_steward_turn_host import managed_fixture

steward = steward_fixture


def _read(command, digest):
    parts = shlex.split(command)
    assert parts[parts.index("--capture-sha256") + 1] == digest
    return read_context_capture_file(parts[parts.index("--capture-file") + 1], digest, private=True)


def _document(markdown):
    opening = json.loads(markdown.split("# Manager Inbox\n")[-1].split("```json\n")[1].split("\n```")[0])
    if opening.get("read_complete") is False:
        _, _, doc = _read(opening.get("recovery_command", opening["command"]), opening["sha256"])
        return doc, opening["sha256"]
    return opening, None


def _render(root, turn, snapshot, **overrides):
    settings = dict(root=root / "context-delivery", host="codex", session_id="session", native_session="thread",
                    identity={"agent_id": "member", "goal_id": "goal"}, policy={"type": "readOnly"},
                    capture_id=turn, epoch="v1", goal_instance_id="original")
    prepare = partial(managed_session_inbox_delivery, **{**settings, **overrides})
    body, ok = _read_markdown(snapshot, runtime_root=root, max_inline_output_bytes=5000, cursors_followed=True,
                              prepare_context=prepare)
    assert ok and len(body.encode()) < 5000
    return _document(body)


def _snapshot(note):
    return {"pages": [{"ok": True, "items": [{"brief": "verified " * 3000}], "next_cursor": "next"},
                      {"ok": True, "items": [{"brief": note}]}]}


@pytest.mark.parametrize("change", [
    {"session_id": "elsewhere"}, {"native_session": "other-thread"}, {"epoch": "compacted"},
    {"policy": {"type": "workspaceWrite"}}, {"goal_instance_id": "replacement"},
    {"identity": {"agent_id": "other-member", "goal_id": "goal"}},
])
def test_continuity_requires_the_same_member_session_grant_and_epoch(tmp_path, change):
    snapshot = _snapshot("earlier")
    assert _render(tmp_path, "first", snapshot)[0] == snapshot
    current = _snapshot("current")
    assert _render(tmp_path, "second", current, **change)[0] == current


@pytest.mark.parametrize("missing", [True, False])
def test_changed_tail_is_inline_and_missing_or_modified_files_start_cold(tmp_path, monkeypatch, missing):
    original = _snapshot("first")
    full, digest = _render(tmp_path, "one", original)
    assert full == original
    changed = _snapshot("last part of the latest page")
    wire, inline = _render(tmp_path, "two", changed)
    assert inline is None and wire["base"]["sha256"] == digest
    assert wire["continuity_basis"] == "captured_file"
    assert "last part of the latest page" in json.dumps(wire["changes"])
    assert "verified " not in json.dumps(wire)
    recovery = wire["recovery"]
    path, _, payload = _read(recovery["command"], recovery["sha256"])
    assert payload == changed
    if missing:
        path.unlink()
    else:
        path.write_text("{}")
    assert _render(tmp_path, "three", original)[0] == original
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY", "off")
    assert _render(tmp_path, "four", changed)[0] == changed


def test_non_inline_changes_and_their_full_current_recovery_share_one_private_capture(tmp_path):
    original = _snapshot("old")
    _, digest = _render(tmp_path, "before", original)
    changed = _snapshot("new supporting material" * 380)
    wire, stamp = _render(tmp_path, "after", changed)
    assert stamp and wire["mode"] == "delta" and wire["base"]["sha256"] == digest
    path, _, payload = _read(wire["recovery"]["command"], wire["recovery"]["sha256"])
    assert payload == changed
    assert sum(file.is_file() and file.read_bytes().count(b"verified ") == 3000
               for file in path.parent.glob("*.json")) == 1
    assert _render(tmp_path, "another", original)[0]["base"]["sha256"] == wire["recovery"]["sha256"]


def test_comparison_publication_failure_reuses_the_current_full_snapshot(tmp_path, monkeypatch):
    from loopx.control_plane.turn_driver import codex_context, decision_capture

    _render(tmp_path, "before", _snapshot("old"))
    publish = decision_capture.capture_context_projection
    attempts = []

    def refuse_comparison(payload, **kwargs):
        attempts.append(payload.get("mode", "source"))
        if payload.get("mode") == "delta":
            raise OSError("comparison storage unavailable")
        return publish(payload, **kwargs)

    monkeypatch.setattr(codex_context, "capture_context_projection", refuse_comparison)
    monkeypatch.setattr(decision_capture, "capture_context_projection", refuse_comparison)
    current = _snapshot("large change" * 700)
    assert _render(tmp_path, "after", current)[0] == current
    assert attempts == ["source", "delta"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_required_inbox_and_work_prompt_resume_independently(steward, tmp_path, monkeypatch, provider):
    service, session, actor, todo, _, capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider=provider, validator=False,
        candidate={"result_kind": "wait", "classification": "observation",
                   "summary": "Recorded one observation.", "next_action": "Continue observing."})
    runtime = steward[1]
    rid = _deliver(runtime, actor)["request_id"]
    for index in range(6):
        request(runtime.coordination_runtime_root, runtime.registry_path, actor["goal_id"], "peer",
                actor["agent_id"], f"inspect-{index}", {
                    "schema_version": "collaboration_brief_v0", "purpose": f"Inspect row {index}",
                    "context": "Independent observations. " * 24, "constraints": [], "inputs": [],
                    "acceptance": ["Report findings."], "return_requirement": "Return to requester.",
                })
    # The fake native server reports compaction while completing the second
    # request. Both independent input streams must retire their baselines.
    server = Path(runtime.codex_bin)
    marker = "        response = 'Visible runtime response."
    server.write_text(server.read_text().replace(marker, """
        if turn_count == 2:
            for event in ("item/started", "item/completed"):
                print(json.dumps({"method": event, "params": {
                    "threadId": "durable-thread", "turnId": active_turn,
                    "item": {"id": "compact", "type": "contextCompaction"}}}), flush=True)
""" + marker, 1))
    offset = capture.stat().st_size
    for operation in ("first", "second", "after-compaction", "resumed"):
        turn, created = service.submit(session["session_id"], agent_id=actor["agent_id"],
                                       operation_id=operation, todo_id=todo)
        assert created and finish(runtime, turn)["response"]["native_loopx"]["effects"]["host_invoked"]
    calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
    first, second, cold, resumed = [
        row["params"]["input"][0]["text"] for row in calls if row["method"] == "turn/start"
    ]
    replacement, fresh_digest = _document(cold)
    following, _ = _document(resumed)
    assert fresh_digest and len(replacement["items"]) == 7
    assert following["mode"] == "delta" and following["base"]["sha256"] == fresh_digest
    assert '"continuity_basis":"captured_file"' not in cold.split("# Manager Inbox")[0]
    assert '"continuity_basis":"captured_file"' in resumed.split("# Manager Inbox")[0]
    prior, digest = _document(first)
    delta, _ = _document(second)
    assert digest and delta["mode"] == "delta" and delta["base"]["sha256"] == digest
    assert '"continuity_basis":"captured_file"' in second.split("# Manager Inbox")[0]
    _, _, snapshot = _read(delta["recovery"]["command"], delta["recovery"]["sha256"])
    for view in (prior, snapshot):
        assert len(view["items"]) == 7
        assert any(item["request_id"] == rid and item["recorded_decision"] is None for item in view["items"])


def _large_inbox(note="Original source", generation=1):
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Check the receipt",
             "context": "Compare against the previous receipt. " * 100,
             "inputs": [], "acceptance": ["Return the evidence."], "constraints": ["Keep the owner."],
             "return_requirement": "Return to sender."}
    incoming = {"schema_version": "loopx_manager_context_entry_v1", "request_id": "a" * 64,
                "agent_id": "member", "goal_id": "goal", "brief": brief, "message": note * 200,
                "inbox_state": "awaiting_conclusion", "receiver_decision_recorded": True,
                "recorded_decision": "adopt", "receiver_followthrough": {
                    "recorded_decision": "adopt", "assessment_required": False, "answer_owed": True,
                    "step": "review_request_work", "linked_todos": [], "evidence_refs": []}}
    peer = {"request_id": "b" * 64, "agent_id": "peer", "text": "One condition is outstanding.",
            "brief": brief, "result_key": "conclusion", "read_token": str(generation) * 64}
    return {"pages": [
        {"ok": True, "items": [incoming], "open_request_summaries": [{"request_id": "c" * 64}]},
        {"ok": True, "items": [], "peer_returns": {"items": [peer], "next_cursor": None}},
    ]}


def _check_opening(view, source):
    first, last = view["pages"]
    assessed, = first["items"]
    peer, = last["peer_returns"]["items"]
    assert assessed["recorded_decision"] == "adopt" and "message" not in assessed
    assert assessed["brief"]["constraints"] == ["Keep the owner."] and "context" not in assessed["brief"]
    assert first["open_request_summaries"] == source["pages"][0]["open_request_summaries"]
    assert peer["text"] == "One condition is outstanding." and "read_token" not in peer
    details = view["context_details"]
    assert details["unread_context_index"]["coverage_confirmed"] is False
    pointers = [assessed["supporting_material_pointer"], peer["supporting_material_pointer"]]
    assert pointers == ["/pages/0/items/0", "/pages/1/peer_returns/items/0"]
    assert details["unread_context_index"]["pointers"] == pointers
    _, _, original = _read(details["command_template"], details["sha256"])
    assert original == source
    return pointers


def test_current_inbox_rebuilds_once_after_compaction_then_compares_the_new_opening(tmp_path):
    original = _large_inbox()
    first, _ = _render(tmp_path, "one", original)
    _check_opening(first, original)
    current = _large_inbox("New source", 2)
    second, digest = _render(tmp_path, "two", current, epoch="compacted")
    _check_opening(second, current)
    before = second["pages"][0]["items"][0]["supporting_material_digest"]
    assert before != first["pages"][0]["items"][0]["supporting_material_digest"]
    updated = _large_inbox("Changed again", 3)
    wire, _ = _render(tmp_path, "three", updated, epoch="compacted")
    assert wire["mode"] == "delta" and wire["base"]["sha256"] == digest
    recovery = wire["recovery"]
    _, _, opening = _read(recovery["command"], recovery["sha256"])
    _check_opening(opening, updated)
    after = opening["pages"][0]["items"][0]["supporting_material_digest"]
    assert before != after and after in json.dumps(wire["changes"])
    assert opening["context_details"]["sha256"] in json.dumps(wire["changes"])
    assert "Changed again" not in json.dumps(wire)


def test_large_delta_never_replaces_either_current_inbox_file(tmp_path):
    original = _large_inbox()
    _render(tmp_path, "before", original)
    current = _large_inbox()
    current["pages"][0]["items"][0]["remaining_work"] = {"summary": "Pending new evidence. " * 390}
    wire, stamp = _render(tmp_path, "after", current)
    assert stamp and wire["mode"] == "delta"
    recovery = wire["recovery"]
    current_file, _, opening = _read(recovery["command"], recovery["sha256"])
    _check_opening(opening, current)
    assert {p.name for p in current_file.parent.glob("*.json") if ".reader." not in p.name} == {
        "projection.json", "required-context.json", "delivery.json"}
    assert opening["pages"][0]["items"][0]["remaining_work"] == current["pages"][0]["items"][0]["remaining_work"]
    again, _ = _render(tmp_path, "another", current)
    assert again["base"]["sha256"] == recovery["sha256"]


def test_initial_and_uncertain_requests_keep_complete_source_on_each_page(tmp_path):
    source = _large_inbox()
    row = source["pages"][0]["items"][0]
    for i, extra in enumerate([
        {"inbox_state": "pending", "recorded_decision": None}, {"warnings": ["Recover original receipt"]},
        {"receiver_followthrough": {"assessment_required": True}}, {"request_revision": 2},
        {"schema_version": "future"}, {"return_replies": [{}]}, {"future_control": True},
        {"brief": {**row["brief"], "new_condition": True}},
    ]):
        page = {"ok": True, "items": [{**row, **extra}]}
        assert _render(tmp_path / str(i), "one", page)[0] == page
    assert _render(tmp_path, "single", source["pages"][0])[0]["items"][0]["supporting_material_pointer"] == "/items/0"
