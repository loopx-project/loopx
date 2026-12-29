"""Canonical provider-to-quota reads retain complete input and request fences."""
from copy import deepcopy

import pytest

from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.control_plane.coordination.local_authority import LocalCoordinationAuthorityUnavailable, read_canonical_todos_if_promoted
from loopx.control_plane.todos.goal_todo_projection import project_todo_read, todo_summaries_from_fields
from loopx.control_plane.todos.quota_selection import project_quota_planning
from loopx.control_plane.todos.quota_summary import select_quota_todo_contexts, select_quota_todo_summary, select_quota_todo_summaries_with_terminal, select_planning_inventory_source_items
from loopx.control_plane.todos.summary_item import canonical_todo_source_reference
from loopx.control_plane.todos.list_readback import list_goal_todos
from tests.control_plane import test_quota_settlement_cli as fixture


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_replan_transaction_retains_complete_terminal_rows_and_source_fences(tmp_path, monkeypatch, provider):
    from loopx.control_plane import effect_runtime as runtime_owner

    project, runtime, _ = fixture._write_fixture(tmp_path, claimed=False)
    state = project / f".codex/goals/{fixture.GOAL_ID}/ACTIVE_GOAL_STATE.md"
    with state.open("a") as file:
        for index in range(160):
            file.write(f"\n- [x] [P1] Completed synthetic work {index}\n"
                f"  <!-- loopx:todo todo_id=todo_terminal_{index:03d} status=done "
                f"task_class=advancement_task claimed_by={fixture.AGENT_ID} "
                f"successor_todo_ids=todo_terminal_{index + 1:03d} -->\n")
    fixture._initialize_fixture_authority(project, runtime, provider=provider)
    identity = {"agent_id": fixture.AGENT_ID}
    replies = []
    dispatch = runtime_owner.effect_runtime_request
    def observed(method, params, **kwargs):
        result = dispatch(method, params, **kwargs)
        if method == "todo.read" and params.get("kind") == "quota_projection":
            replies.append((params, result))
        return result
    monkeypatch.setattr(runtime_owner, "effect_runtime_request", observed)
    with effect_runtime_request_scope():
        before = read_canonical_todos_if_promoted(runtime_root=runtime,
            goal_id=fixture.GOAL_ID, include_summary=True)
        fields = before["_todo_fields"]
        user, agent = fields["user_todos"], fields["agent_todos"]
        expected = (select_quota_todo_summary(user, None, agent_identity=identity, filter_user_gate_blocks_agent=True),
            select_quota_todo_summary(agent, None, agent_identity=identity),
            select_planning_inventory_source_items(agent, None, include_terminal=True))
        replies.clear()
        actual = select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity)
        assert actual == expected
        assert len(actual[2]) == 161
        assert actual[2][-1]["successor_todo_ids"] == ["todo_terminal_160"]
        assert len(replies) == 1
        request, response = replies[0]
        assert all("source_reference" in row["summary_request"] for row in request["requests"])
        wires = response["result"]["quota_wires"]
        assert "display_views" not in wires[0]
        assert set(wires[1]["display_views"]) == {"terminal"}
        assert all("vision_wait_basis" not in wire for wire in wires)
        invalid = deepcopy(request)
        invalid["requests"][1]["summary_request"]["source_reference"]["field_sha256"] = "0" * 64
        with pytest.raises(ValueError, match="original complete read"):
            project_todo_read(invalid)
        stale = deepcopy(agent)
        stale.expected = {**stale.expected, "cursor": "foreign"}
        with pytest.raises(ValueError, match="canonical source changed"):
            select_quota_todo_summaries_with_terminal(user, stale, agent_identity=identity)
        directory = runtime / "authority" / f"{provider}-v0"
        retained = directory.with_name(directory.name + "-retained")
        directory.rename(retained)
        try:
            with pytest.raises(LocalCoordinationAuthorityUnavailable) as original:
                read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID)
            with pytest.raises(LocalCoordinationAuthorityUnavailable) as narrowed:
                select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity)
            assert narrowed.value.code == original.value.code
            assert narrowed.value.payload == original.value.payload
        finally:
            retained.rename(directory)
    # References leaving their request scope use the complete supplied codec.
    assert select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity) == expected
    after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID)
    assert after["provider_revision"] == before["provider_revision"]
    assert after["todos"] == before["todos"]


@pytest.mark.parametrize("names", [[], ["terminal", "terminal"], ["foreign"], [1], "terminal"])
def test_summary_display_view_selection_rejects_invalid_names(names):
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
    from loopx.control_plane.todos.handoff_note import todo_read_source

    source = {"items": [{"todo_id": "todo_a", "status": "done", "done": True}]}
    with pytest.raises(EffectRuntimeRejected, match="distinct supported views"):
        effect_runtime_result("todo.context.page", {"summary_display_views": {
            "source": todo_read_source(source), "view_names": names}})


def test_summary_display_default_parity_and_explicit_terminal_selection():
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.control_plane.todos.handoff_note import todo_read_source
    from loopx.control_plane.todos.summary_item import todo_source_display_views

    source = {"items": [{"todo_id": "todo_a", "text": "Completed work", "status": "done", "done": True,
        "task_class": "advancement_task", "successor_todo_ids": ["todo_b"]},
        {"todo_id": "todo_b", "text": "Successor work", "status": "open", "done": False, "task_class": "advancement_task"}]}
    request = {"source": todo_read_source(source)}
    default = effect_runtime_result("todo.context.page", {"summary_display_views": request})
    assert set(default) == {"summary", "planning", "terminal"}
    assert default == todo_source_display_views(source)
    selected = effect_runtime_result("todo.context.page", {"summary_display_views": {
        **request, "view_names": ["terminal"]}})
    assert selected == {"terminal": default["terminal"]}
    assert {row["todo_id"] for row in selected["terminal"]} == {"todo_a", "todo_b"}
    invalid = project_quota_planning(source, all_open_items=[], source_open_count=1,
        agent_identity={"agent_id": "agent-a"}, filter_user_gate_blocks_agent=False,
        available_capabilities=None, summary_kind="user", request_only=True,
        display_view_names=["terminal"])
    with pytest.raises(ValueError, match="require consumed display views"):
        project_todo_read({"kind": "quota_projection", "requests": [invalid]})


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_provider_projection_uses_complete_source_differences_and_scope_exit(tmp_path, provider):
    project, runtime, registry = fixture._write_fixture(tmp_path, claimed=False)
    fixture._initialize_fixture_authority(project, runtime, provider=provider)
    with effect_runtime_request_scope():
        canonical = read_canonical_todos_if_promoted(runtime_root=runtime,
            goal_id=fixture.GOAL_ID, include_summary=True)
        fields = canonical["_todo_fields"]
        source = fields["agent_todos"]
        reference = canonical_todo_source_reference(source)
        assert reference is not None, "the real native read must supply a validated reference"
        assert reference["changes"] == []
        # Mapping insertion order is not a caller change. Reordering a complete
        # native summary must retain its source without hiding scalar changes.
        reordered = deepcopy(source)
        entries = list(reordered.items())
        reordered.clear()
        reordered.update(reversed(entries))
        assert canonical_todo_source_reference(reordered) == reference
        reordered["items"][0]["done"] = 0
        assert canonical_todo_source_reference(reordered) is None
        copied = deepcopy(source)
        proof = {"agent_id": fixture.AGENT_ID, "state": "waiting", "evidence": {"revision": 9007199254740993, "ratio": -0.0}}
        copied["vision_wait_states"] = [proof]
        request = project_quota_planning(copied, all_open_items=[], source_open_count=1,
            agent_identity={"agent_id": fixture.AGENT_ID}, filter_user_gate_blocks_agent=False,
            available_capabilities=[], resolve_capacity=True, summary_kind="user", request_only=True)
        assert "source" not in request["summary_request"]
        assert "source_rows" not in request["summary_request"]
        assert request["resume"] is None
        assert request["summary_request"]["source_reference"]["changes"]
        user, agent, views, user_rows = select_quota_todo_contexts(fields["user_todos"], None, copied, None,
            agent_identity={"agent_id": fixture.AGENT_ID}, available_capabilities=[])
        assert user is not None and agent is not None
        assert views["terminal"][0]["text"] == copied["items"][0]["text"]
        assert agent["vision_wait_states"][0] is proof
        assert user_rows == []
        assert canonical_todo_source_reference(deepcopy(copied)) is not None
        invalid = deepcopy(request)
        invalid["summary_request"]["source_reference"]["expected_source"]["cursor"] = "foreign"
        with pytest.raises(ValueError, match="canonical source changed"):
            project_todo_read({"kind": "quota_projection", "requests": [invalid]})
        invalid = deepcopy(request)
        invalid["summary_request"]["source_reference"]["field_sha256"] = "0" * 64
        with pytest.raises(ValueError, match="original complete read"):
            project_todo_read({"kind": "quota_projection", "requests": [invalid]})
        invalid = deepcopy(request)
        invalid["summary_request"]["source_reference"]["changes"].append(
            {"path": ["items", 0, "required_write_scopes"], "value": ["foreign.json"]})
        with pytest.raises(ValueError, match="canonical Todo facts"):
            project_todo_read({"kind": "quota_projection", "requests": [invalid]})
        invalid = deepcopy(request)
        invalid["summary_request"]["source_reference"]["python_values"] = [
            [["items", 0, "claimed_by"], "forged-agent", "'forged-agent'", None]]
        with pytest.raises(ValueError, match="canonical Todo scalar facts"):
            project_todo_read({"kind": "quota_projection", "requests": [invalid]})
        transformed = deepcopy(source)
        transformed["items"][0]["note"] = "Explicit caller transformation"
        assert canonical_todo_source_reference(transformed) is None
        transformed = deepcopy(source)
        transformed["items"][0]["done"] = 0
        assert canonical_todo_source_reference(transformed) is None
        transformed = deepcopy(source)
        transformed["items"] = tuple(transformed["items"])
        assert canonical_todo_source_reference(transformed) is None
        selected = todo_summaries_from_fields(fields=fields, source=canonical["source_authority"],
            rollout_events=[], roles=["user", "agent"], status=None, todo_id=None,
            agent_id=fixture.AGENT_ID, limit=None)
        for role in ["user", "agent"]:
            selected_ref = canonical_todo_source_reference(selected.summaries[f"{role}_todos"])
            assert selected_ref is not None, "the production selector must retain native lineage"
            assert len(selected_ref["read"]["read_pipeline"]) == 1
        repeated = todo_summaries_from_fields(fields=selected.summaries, source=selected.source,
            rollout_events=[], roles=["user", "agent"], status=None, todo_id=None,
            agent_id=fixture.AGENT_ID, limit=None)
        assert len(canonical_todo_source_reference(repeated.summaries["agent_todos"])["read"]["read_pipeline"]) == 2
        _, selected_agent, _, _ = select_quota_todo_contexts(None, None, selected.summaries["agent_todos"], None,
            agent_identity={"agent_id": fixture.AGENT_ID}, available_capabilities=[])
        assert selected_agent is not None
        fresh = list_goal_todos(registry_path=registry, runtime_root_arg=str(runtime), goal_id=fixture.GOAL_ID)
        for role in ["user", "agent"]:
            assert canonical_todo_source_reference(fresh[f"{role}_todos"]) is not None
        user_request = project_quota_planning(fresh["user_todos"], all_open_items=[], source_open_count=0,
            agent_identity={"agent_id": fixture.AGENT_ID}, filter_user_gate_blocks_agent=True,
            available_capabilities=[], summary_kind="user", request_only=True)
        invalid = deepcopy(user_request)
        added = [{"todo_id": "todo_supplied_intent", "role": "user", "status": "open", "done": False,
            "text": "Independently supplied action", "task_class": "user_action"}]
        invalid["summary_request"]["source_reference"]["changes"] = [
            {"path": ["active_next_action_items"], "value": added}]
        with pytest.raises(ValueError, match="canonical Todo facts"):
            project_todo_read({"kind": "quota_projection", "requests": [invalid]})
        transformed = deepcopy(fresh["user_todos"])
        transformed["active_next_action_items"] = added
        assert canonical_todo_source_reference(transformed) is None
        _, fresh_agent, _, _ = select_quota_todo_contexts(fresh["user_todos"], None, fresh["agent_todos"], None,
            agent_identity={"agent_id": fixture.AGENT_ID}, available_capabilities=[])
        assert fresh_agent is not None
    assert canonical_todo_source_reference(source) is None
    assert canonical_todo_source_reference(copied) is None
    after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID)
    assert after["provider_revision"] == canonical["provider_revision"]
    assert after["todos"] == canonical["todos"], "source differences grant no provider write"


def test_supplied_tuple_source_retains_the_legacy_list_requirement():
    source = {"schema_version": "todo_summary_v0", "items": (
        {"todo_id": "todo_container", "text": "Required action", "status": "open", "done": False,
         "task_class": "advancement_task"},), "open_count": 1}
    with pytest.raises(ValueError, match="quota summary source lane missing"):
        project_quota_planning(source, all_open_items=[], source_open_count=1,
            agent_identity={"agent_id": "agent-a"}, filter_user_gate_blocks_agent=False,
            available_capabilities=[], summary_kind="user")


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_replan_summary_pair_preserves_independent_inputs_and_freshness(tmp_path, monkeypatch, provider):
    from loopx.control_plane import effect_runtime as runtime_owner

    project, runtime, _ = fixture._write_fixture(tmp_path, claimed=False)
    fixture._initialize_fixture_authority(project, runtime, provider=provider)
    identity = {"agent_id": fixture.AGENT_ID}
    requests = []
    dispatch = runtime_owner.effect_runtime_request
    def observed(method, params, **kwargs):
        if method == "todo.read" and params.get("kind") == "quota_projection":
            requests.append(params)
        return dispatch(method, params, **kwargs)
    monkeypatch.setattr(runtime_owner, "effect_runtime_request", observed)
    with effect_runtime_request_scope():
        canonical = read_canonical_todos_if_promoted(runtime_root=runtime,
            goal_id=fixture.GOAL_ID, include_summary=True)
        fields = canonical["_todo_fields"]
        user, agent = deepcopy(fields["user_todos"]), deepcopy(fields["agent_todos"])
        proof = {"agent_id": fixture.AGENT_ID, "state": "waiting", "evidence": {"revision": 9007199254740993}}
        agent["vision_wait_states"] = [proof]
        expected = (select_quota_todo_summary(user, None, agent_identity=identity, filter_user_gate_blocks_agent=True),
                    select_quota_todo_summary(agent, None, agent_identity=identity))
        assert len(requests) == 2
        requests.clear()
        actual = select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity)[:2]
        assert actual == expected
        assert actual[1]["vision_wait_states"][0] is proof
        assert len(requests) == 1 and len(requests[0]["requests"]) == 2
        assert all("source_reference" in row["summary_request"] for row in requests[0]["requests"])
        assert [row["summary_request"]["consume_display_views"] for row in requests[0]["requests"]] == [False, True]
        # Each role must match its own freshly read full field, even when both
        # requests share one provider read. A rejected pair cannot poison reuse.
        invalid = deepcopy(requests[0])
        references = [row["summary_request"]["source_reference"] for row in invalid["requests"]]
        assert references[0]["field_sha256"] != references[1]["field_sha256"]
        references[1]["field_sha256"] = references[0]["field_sha256"]
        with pytest.raises(ValueError, match="original complete read"):
            project_todo_read(invalid)
        assert select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity)[:2] == expected
        # A single-role read must also reject an unexpected second result.
        def duplicate(request):
            reply = project_todo_read(request)
            return {**reply, "quota_wires": reply["quota_wires"] * 2}
        with monkeypatch.context() as patch:
            patch.setattr("loopx.control_plane.todos.goal_todo_projection.project_todo_read", duplicate)
            with pytest.raises(RuntimeError, match="invalid complete quota projection"):
                select_quota_todo_summary(agent, None, agent_identity=identity)
        stale = deepcopy(agent)
        stale.expected = {**stale.expected, "cursor": "foreign"}
        with pytest.raises(ValueError, match="canonical source changed"):
            select_quota_todo_summaries_with_terminal(user, stale, agent_identity=identity)
        directory = runtime / "authority" / f"{provider}-v0"
        retained = directory.with_name(directory.name + "-retained")
        directory.rename(retained)
        try:
            with pytest.raises(LocalCoordinationAuthorityUnavailable) as original:
                read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID)
            with pytest.raises(LocalCoordinationAuthorityUnavailable) as paired:
                select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity)
            assert paired.value.code == original.value.code
            assert paired.value.payload == original.value.payload
        finally:
            retained.rename(directory)
    expected = (select_quota_todo_summary(user, None, agent_identity=identity, filter_user_gate_blocks_agent=True),
                select_quota_todo_summary(agent, None, agent_identity=identity))
    assert select_quota_todo_summaries_with_terminal(user, agent, agent_identity=identity)[:2] == expected


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_quota_source_outage_preserves_the_canonical_read_diagnostics(tmp_path, provider):
    project, runtime, _ = fixture._write_fixture(tmp_path, claimed=False)
    fixture._initialize_fixture_authority(project, runtime, provider=provider)
    with effect_runtime_request_scope():
        canonical = read_canonical_todos_if_promoted(runtime_root=runtime,
            goal_id=fixture.GOAL_ID, include_summary=True)
        request = project_quota_planning(canonical["_todo_fields"]["agent_todos"],
            all_open_items=[], source_open_count=1, agent_identity={"agent_id": fixture.AGENT_ID},
            filter_user_gate_blocks_agent=False, available_capabilities=[],
            summary_kind="user", request_only=True)
        directory = runtime / "authority" / f"{provider}-v0"
        retained = directory.with_name(directory.name + "-retained")
        directory.rename(retained)
        try:
            with pytest.raises(LocalCoordinationAuthorityUnavailable) as original:
                read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID)
            with pytest.raises(LocalCoordinationAuthorityUnavailable) as bundled:
                project_todo_read({"kind": "quota_projection", "requests": [request]})
            assert bundled.value.code == original.value.code
            assert bundled.value.payload == original.value.payload
        finally:
            retained.rename(directory)


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("count", [2, 984, 7999])
def test_large_native_quota_reply_preserves_complete_views_without_snapshot_write(tmp_path, monkeypatch, provider, count):
    from loopx.control_plane import effect_runtime as runtime_owner
    from loopx.control_plane.todos.summary_item import todo_planning_source_items, todo_summary_source_items

    project, runtime, _ = fixture._write_fixture(tmp_path, claimed=False)
    state = project / f".codex/goals/{fixture.GOAL_ID}/ACTIVE_GOAL_STATE.md"
    with state.open("a") as file:
        for index in range(count):
            file.write(f"\n- [ ] [P1] Build synthetic work {index}\n"
                f"  <!-- loopx:todo todo_id=todo_native_{index:05d} status=open task_class=advancement_task -->\n")
    fixture._initialize_fixture_authority(project, runtime, provider=provider)
    snapshots, requests, responses = [], [], []
    read = runtime_owner._read_local_snapshot_response
    dispatch = runtime_owner.effect_runtime_request
    def observed(envelope, sink, **kwargs):
        snapshots.append(kwargs["method"])
        return read(envelope, sink, **kwargs)
    def requested(method, params, **kwargs):
        if method == "todo.read" and params.get("kind") == "quota_projection":
            requests.append(params)
            reply = dispatch(method, params, **kwargs)
            responses.append(reply["result"])
            return reply
        return dispatch(method, params, **kwargs)
    monkeypatch.setattr(runtime_owner, "_read_local_snapshot_response", observed)
    monkeypatch.setattr(runtime_owner, "effect_runtime_request", requested)
    with effect_runtime_request_scope():
        before = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID, include_summary=True)
        fields = before["_todo_fields"]
        source = fields["agent_todos"]
        expected = {"summary": todo_summary_source_items(source), "planning": todo_planning_source_items(source),
                    "terminal": todo_planning_source_items(source, include_terminal=True)}
        snapshots.clear()
        _, agent, views, _ = select_quota_todo_contexts(fields["user_todos"], None, source, None,
            agent_identity={"agent_id": fixture.AGENT_ID}, available_capabilities=["shell", "filesystem_write", "network"])
        assert agent is not None and all(len(rows) == count + 1 for rows in views.values())
        assert views == expected
        assert len(requests) == 1
        assert all("source_reference" in item["summary_request"] for item in requests[0]["requests"])
        assert "todo.read" not in snapshots
        if count == 2:
            assert "quota_wires" in responses[0]
        else:
            piece = responses[0]["result_piece"]
            assert piece["content_encoding"] == "gzip" and piece["next"] is None
            assert len(piece["data"]) < piece["decoded_byte_count"] // 2
    after = read_canonical_todos_if_promoted(runtime_root=runtime, goal_id=fixture.GOAL_ID)
    assert after["provider_revision"] == before["provider_revision"]
    assert after["todos"] == before["todos"]
