"""Readback and explicit, one-binding rechecks of versioned member reports."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from loopx.chat import artifact_recheck
from test_chat_loopx_mode import apply, mode, project  # noqa: F401

SELECTION = {"source":"source", "revision":"revision", "consumer":"review", "binding":"review"}


@pytest.fixture
def graph(monkeypatch, tmp_path):
    def artifact(name):
        return {"ref": name, "sha256": ("abcdef"[len(name) % 6]) * 64}

    source, report, revision = artifact("v1"), artifact("old.json"), artifact("new")
    dependency = {"operation_id":"source","ref":source["ref"],"relation":"uses"}
    inputs = [{"ref":"copy","description":"source","sha256":source["sha256"],"delegation":dependency}]
    rows, results = {}, {}
    for key, agent, file in (("source","author",source),("review","reviewer",report),("revision","fixer",revision)):
        rows[key] = {"identity":{"operation_id":key}, "conversation":{"session_id":"current"}}
        results[key] = {"status":"accepted","operation_id":key,"agent_id":agent,
                        "todo_id":"old-" + agent, "artifacts":[file]}
        if key != "source":
            results[key]["current_use"] = {"state":"current"}
            results[key]["dependencies"] = [{
                **dependency, "relation":"uses" if key=="review" else "revises",
                "sha256":source["sha256"], "state":"current",
            }]
    target = {"id":"review","agent_id":"reviewer","todo_id":"review-task","workspace":str(tmp_path),"output_refs":["fresh.json"]}
    service = SimpleNamespace(inspect=lambda _: {"dispatch_allowed":True}, read=lambda op: results[op], path=lambda op: tmp_path/op,
        binding=lambda _,**kw: target, goal_id="research", registry=tmp_path)
    session = {"session_id":"current","loopx_deliveries":list(results.values())}
    monkeypatch.setattr(artifact_recheck, "_read_file", lambda path: rows[path.name])
    monkeypatch.setattr(artifact_recheck, "operation_brief", lambda *_: {"inputs":inputs})
    monkeypatch.setattr(artifact_recheck, "input_readiness", lambda *a, **kw: [{"status":"available"}]*2)
    return service, session, target, results, rows


def test_preview_captures_real_versions_and_never_trusts_model_supplied_links(graph):
    service, session, target, results, rows = graph
    plan = artifact_recheck.prepare(service, session, SELECTION)
    assert not service.path(plan["operation_id"]).exists()
    assert [r["delegation"]["relation"] for r in plan["inputs"]] == ["uses","revises"]
    assert [r["ref"] for r in plan["inputs"]] == ["new","old.json"]
    request = {"action":"start","binding_id":"review","operation_id":plan["operation_id"],"brief":{"inputs":[]}}
    assert artifact_recheck.guard(plan,request)["brief"]["inputs"] == plan["inputs"]
    assert request["brief"]["inputs"] == []
    for patch in [{"binding_id":"elsewhere"},{"operation_id":"duplicate"},
                  {"action":"resume","operation_id":"source"},{"action":"prepare_check"}]:
        with pytest.raises(ValueError):
            artifact_recheck.guard(plan,{**request,**patch})
    results["revision"]["artifacts"][0]["sha256"] = "1"*64
    assert artifact_recheck.prepare(service,session,SELECTION)["operation_id"] != plan["operation_id"]
    target["todo_id"] = results["review"]["todo_id"]
    with pytest.raises(ValueError, match="fresh"):
        artifact_recheck.prepare(service,session,SELECTION)


@pytest.mark.parametrize("delivery", ["revision", "review"])
def test_recheck_does_not_choose_between_multiple_outputs(graph, delivery):
    service, session, _, results, _ = graph
    results[delivery]["artifacts"].append({"ref": "second.json", "sha256": "9" * 64})
    with pytest.raises(ValueError, match="unambiguous"):
        artifact_recheck.prepare(service, session, SELECTION)


def test_recheck_refuses_drift_or_unrelated_records(graph, monkeypatch):
    service, session, target, results, rows = graph
    for item, key, changed in [
        (results["review"],"current_use",{"state":"unavailable"}),
        (results["revision"]["dependencies"][0],"relation","responds_to"),
        (results["revision"]["dependencies"][0],"sha256","9"*64),
        (rows["source"]["conversation"],"session_id","other"),
        (results["revision"],"status","rejected"),
        (target, "agent_id", "unrelated"),
        (target, "todo_id", results["source"]["todo_id"]),
        (results["review"]["artifacts"][0], "sha256", "invalid"),
        (target,"output_refs",["old.json"]),
    ]:
        before = deepcopy(item[key])
        item[key] = changed
        with pytest.raises(ValueError):
            artifact_recheck.prepare(service,session,SELECTION)
        item[key] = before
    service.inspect = lambda _: {"dispatch_allowed":False}
    with pytest.raises(ValueError,match="not ready"):
        artifact_recheck.prepare(service, session, SELECTION)
    monkeypatch.setattr(artifact_recheck,"input_readiness",lambda *a,**kw:[{"status":"changed"}]*2)
    with pytest.raises(ValueError, match="exact"):
        artifact_recheck.prepare(service,session,SELECTION)


@pytest.mark.parametrize("state,action",[("complete","start"),("blocked","resume")])
def test_recheck_start_is_bound_to_preview_and_idempotent(mode, monkeypatch, state, action):  # noqa: F811
    service,sid,repo,settings,calls = mode
    apply(mode,"configure",settings=settings)
    service.store.update_session(sid,native_goal={"status":state, "tokensUsed":2})
    plan = {"operation_id":"new-review","agent_id":"reviewer","todo_id":"review-task","selection":SELECTION}
    monkeypatch.setattr(artifact_recheck,"prepare",lambda *_:plan)
    preview = service.apply(
        sid, {"operation":"preview_recheck","selection":SELECTION},work_dir=repo,objective="Review")
    assert preview["operation_id"] == "new-review" and not calls
    with pytest.raises(ValueError, match="preview changed"):
        apply(mode,action,operation_id="wrong",settings=settings,recheck=SELECTION)
    first = apply(mode,action,operation_id="new-review",settings=settings,recheck=SELECTION)
    retry = apply(mode,action,operation_id="new-review",settings=settings,recheck=SELECTION)
    assert first["turn_id"] == retry["turn_id"] and len(calls)==1
    assert calls[0]["loopx_request"]["recheck"]==plan
    with pytest.raises(ValueError,match="identity conflict"):
        apply(mode,action,operation_id="new-review",settings=settings,recheck={**SELECTION,"binding":"other"})


def test_unavailable_branch_does_not_change_a_sibling_snapshot(mode, monkeypatch):  # noqa: F811
    service, sid, _, settings, _ = mode
    apply(mode, "configure", settings=settings)
    rows = [{"operation_id":op, "status":"accepted"} for op in ["failed","old","other"]]
    service.store.update_session(sid, loopx_deliveries=rows)

    def read(op):
        if op == "failed":
            raise ValueError("source changed")
        return {"status":"accepted", "current_use":{"state":"unavailable" if op == "old" else "current"}}

    monkeypatch.setattr(service,"_execution",lambda *_:(SimpleNamespace(read=read),None,None,None))
    assert [r["status"] for r in service.snapshot(sid)["deliveries"]] == ["unavailable","unavailable","accepted"]
    assert service.store.load_session(sid)["loopx_deliveries"] == rows


def test_unavailable_report_retains_its_links_but_never_exposes_old_bytes(graph):
    service, session, target, _, rows = graph
    target["agent_id"] = "reviewer"
    rows["review"].update(status="accepted", artifacts=[{"ref":"result", "sha256":"a"*64, "text":"private"}])
    service._bound = lambda _: target

    def missing(_):
        raise ValueError("private readback failure")

    service.read = missing
    result = artifact_recheck.lineage(service, session, "review")
    assert result["status"] == "unavailable" and "private" not in str(result)
    assert result["dependencies"][0]["operation_id"] == "source"
    assert "artifacts" not in result and result["historical"] == [{"ref":"result","sha256":"a"*64}]
    with pytest.raises(ValueError, match="outside"):
        artifact_recheck.lineage(service, {**session,"loopx_deliveries":[]}, "review")


def test_preview_uses_the_previous_operation_id_and_rejects_cross_binding_replay(graph):
    import hashlib
    import json

    service, session, target, _, _ = graph
    plan = artifact_recheck.prepare(service, session, SELECTION)
    identity = [session["session_id"], target, {k: v for k, v in plan.items() if k != "operation_id"}]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    assert plan["operation_id"] == "recheck-" + digest[:32]
    target["id"] = "other"
    with pytest.raises(ValueError, match="fresh"):
        artifact_recheck.prepare(service, session, SELECTION)


@pytest.mark.parametrize("wake_operation_id", ["other-op", "new-review"])
def test_recheck_wake_guidance_preserves_returning_operation_without_widening_dispatch(
    mode, monkeypatch, wake_operation_id  # noqa: F811
):
    import json

    from loopx.chat.loopx_mode import execution_guidance
    from loopx.collaboration_mcp import execution_row_path

    service, sid, repo, settings, calls = mode
    apply(mode, "configure", settings=settings)
    service.store.update_session(sid, native_goal={"status": "blocked", "tokensUsed": 2})
    plan = {
        "operation_id": "new-review",
        "agent_id": "reviewer",
        "todo_id": "review-task",
        "selection": SELECTION,
        "inputs": [],
    }
    monkeypatch.setattr(artifact_recheck, "prepare", lambda *_: plan)
    apply(mode, "resume", operation_id="new-review", settings=settings, recheck=SELECTION)
    service.store.update_session(
        sid, active_turn_id=None, native_goal={"status": "blocked", "tokensUsed": 2}
    )
    calls.clear()

    intent_id = ("b" if wake_operation_id == "other-op" else "c") * 64
    record = execution_row_path(service.store.root.parent, "research", "coordinator", wake_operation_id)
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({
        "operation_id": wake_operation_id,
        "status": "accepted",
        "wake": {
            "schema_version": "loopx_delegation_wake_intent_v0",
            "intent_id": intent_id,
            "requester": {"goal_id": "research", "agent_id": "coordinator", "goal_ref": None},
            "operation_id": wake_operation_id,
            "request_id": "request-wake",
            "conversation": {"session_id": sid, "turn_id": "lead-turn"},
            "state": "pending",
        },
    }))

    service.wake(sid, record, goal_context=lambda: {"project": repo, "objective": "Review"})
    assert len(calls) == 1
    turn = service.store.turn_for_client(sid, "wake-" + intent_id[:32])
    assert turn is not None
    text = execution_guidance(turn)
    wake_notice = (
        f"This Turn started because delegated operation {wake_operation_id} returned an accepted result. "
        "Read it with action=read before continuing; member acceptance is not Goal completion."
    )
    assert wake_notice in text
    recheck_notice = "The owner has confirmed a selective recheck."
    assert recheck_notice in text
    assert text.index(wake_notice) < text.index(recheck_notice)
    assert '"operation_id": "new-review"' in text

    assert artifact_recheck.guard(plan, {"action": "read", "operation_id": wake_operation_id}) == {
        "action": "read",
        "operation_id": wake_operation_id,
    }
    if wake_operation_id != plan["operation_id"]:
        for forbidden in (
            {"action": "start", "binding_id": "review", "operation_id": wake_operation_id, "brief": {"inputs": []}},
            {"action": "resume", "operation_id": wake_operation_id},
            {"action": "revalidate", "operation_id": wake_operation_id},
        ):
            with pytest.raises(ValueError):
                artifact_recheck.guard(plan, forbidden)
