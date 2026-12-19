"""Owner-only squad history reads aggregate observations, never runner commands."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from loopx.chat import squad_performance as panel
from loopx.chat.loopx_mode import ChatLoopXMode


def artifact(report):
    raw = json.dumps({"evaluation": report, "unrelated": "not part of the projection"})
    return {"ref": "report.json", "text": raw, "sha256": hashlib.sha256(raw.encode()).hexdigest()}


def test_report_coverage_counts_covered_checks_not_observed_faults():
    report = {"suite": "basic", "checks": {"near": False, "equal": True}}
    item = artifact(report)
    summary = panel._coverage([item])
    assert summary["covered"] == 1 and summary["possible"] == 2
    assert panel._coverage([artifact({"suite":"basic", "checks":{"equal":False, "near":False}})])["basis"] == summary["basis"]
    assert panel._coverage([artifact({**report, "suite":"other"})])["basis"] != summary["basis"]
    assert panel._coverage([artifact({"suite":"basic","checks":{"equal":1}})]) is None
    assert panel._coverage([item, item]) is None
    assert panel._coverage([{**item,"text":"{}"}]) is None
    assert panel._coverage([]) is None


def test_cost_needs_a_single_native_task_with_matching_identity_and_interval(tmp_path, monkeypatch):
    path = tmp_path / "fixture.jsonl"
    start = "2026-01-01T00:00:00Z"
    end = "2026-01-01T00:00:02Z"
    records = [
        {"type":"session_meta","timestamp":start,"payload":{"id":"thread"}},
        {"type":"event_msg","timestamp":start,"payload":{"type":"task_started","turn_id":"one"}},
        {"type":"turn_context","timestamp":start,"payload":{"model":"fixture"}},
        {"type":"event_msg","timestamp":end,"payload":{"type":"token_count","info":{
            "total_token_usage":{"input_tokens":120,"cached_input_tokens":90,"output_tokens":12}}}},
        {"type":"event_msg","timestamp":end,"payload":{"type":"task_complete","turn_id":"one"}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    monkeypatch.setattr(panel, "indexed_active_codex_rollout", lambda *_:path)
    lo, hi = panel._time(start),panel._time(end)
    assert panel._usage(tmp_path,"thread",lo,hi,expected_turn="one") == {"total":132,"uncached":42}
    with path.open("a") as stream:
        stream.write(json.dumps({"type": "event_msg", "timestamp": end,
                                 "payload": {"type": "token_count", "info": None}}) + "\n")
    assert panel._usage(tmp_path, "thread", lo, hi) == {"total": 132, "uncached": 42}
    assert panel._usage(tmp_path,"wrong",lo,hi) is None
    assert panel._usage(tmp_path,"thread",lo,hi,expected_turn="two") is None
    assert panel._usage(tmp_path,"thread",lo+1,hi) is None
    path.write_text(path.read_text()*2)
    assert panel._usage(tmp_path,"thread",lo,hi) is None


@pytest.mark.parametrize("source", ["lead", "member"])
@pytest.mark.parametrize("case", [
    "later_increment", "appended_same_time", "before_start", "late_timestamp",
    "early_timestamp", "wrong_turn", "wrong_context", "second_task", "reversed_counts",
    "unknown_timestamp", "wrong_envelope", "wrong_info", "aborted",
])
def test_squad_usage_rejects_unbound_counters(tmp_path, monkeypatch, source, case):
    path = tmp_path / "capture.jsonl"
    monkeypatch.setattr(panel, "indexed_active_codex_rollout", lambda *_: path)
    start, end = "2026-01-01T00:00:00Z", "2026-01-01T00:00:02Z"
    middle, later = "2026-01-01T00:00:01Z", "2026-01-01T00:10:00Z"

    def event(kind, timestamp, **fields):
        return {"type": "event_msg", "timestamp": timestamp, "payload": {"type": kind, **fields}}

    def count(timestamp, inputs, cached, outputs, **fields):
        return event("token_count", timestamp, info={"total_token_usage": {
            "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": outputs,
        }}, **fields)

    records = [
        {"type": "session_meta", "timestamp": start, "payload": {"id": "thread"}},
        event("task_started", start, turn_id="one"),
        {"type": "turn_context", "timestamp": start, "payload": {"model": "fixture", "turn_id": "one"}},
        count(start, 12, 3, 1),
        count(middle, 120, 90, 12, turn_id="one"),
        event("task_completed", end, turn_id="one"),
    ]

    def read():
        path.write_text("".join(json.dumps(record) + "\n" for record in records))
        return panel._usage(tmp_path, "thread", panel._time(start), panel._time(later),
                            expected_turn="one" if source == "lead" else None)

    assert read() == {"total": 132, "uncached": 42}
    if case == "later_increment":
        records.append(count(later, 700, 100, 120))
    elif case == "appended_same_time":
        records.append(count(end, 700, 100, 120))
    elif case == "before_start":
        records.insert(1, count(start, 5, 1, 0))
    elif case == "late_timestamp":
        records[4]["timestamp"] = later
    elif case == "early_timestamp":
        records[3]["timestamp"] = "2025-12-31T23:59:59Z"
    elif case == "wrong_turn":
        records[3]["payload"]["turn_id"] = "other"
    elif case == "wrong_context":
        records[2]["payload"]["turn_id"] = "other"
    elif case == "second_task":
        records.extend([event("task_started", end, turn_id="two"),
                        event("task_complete", later, turn_id="two")])
    elif case == "reversed_counts":
        records[3]["timestamp"] = end
    elif case == "unknown_timestamp":
        del records[4]["timestamp"]
    elif case == "wrong_envelope":
        records[4]["turn_id"] = "other"
    elif case == "wrong_info":
        records[4]["payload"]["info"]["turn_id"] = "other"
    elif case == "aborted":
        records[-1]["payload"]["type"] = "turn_aborted"
    assert read() is None


def test_library_scope_is_server_selected_and_no_squad_never_reads_history():
    store = SimpleNamespace(root=None,load_session=lambda _: {
        "agent_id":"codex","goal_id":"goal","channel_id":"goal.goal","session_id":"abc",
    })
    service = ChatLoopXMode(SimpleNamespace(store=store))
    for extra in ({}, {"name":"other"}, {"session_id":"someone"}):
        with pytest.raises(ValueError):
            service.apply("abc", {"operation":"squad_performance",**extra},work_dir=None,objective="")


def test_misattributed_delivery_cannot_contribute_to_a_squad(monkeypatch,tmp_path):
    monkeypatch.setattr(panel,"_read_file",lambda _: {"identity":{"operation_id":"x"},
        "conversation":{"session_id":"old","turn_id":"t"}})
    with pytest.raises(ValueError,match="unrelated"):
        panel._member(SimpleNamespace(path=lambda _:tmp_path),{"operation_id":"x"},
                      {"session_id":"current"},{"turn_id":"t"},"",1,2)


def test_history_requires_the_original_session_and_only_projects_same_named_completed_starts(tmp_path, monkeypatch):
    from loopx.chat_store import ChatSessionStore

    store = ChatSessionStore(tmp_path)
    source = {}
    for i, (name, status, operation) in enumerate([
        ("A", "completed", "start"), ("B", "completed", "start"),
        ("A", "running", "start"), ("A", "completed", "resume"),
    ]):
        session = store.create_session(goal_id="test", agent_id="codex", channel_id="goal.test",
            upstream_thread_id=f"thread-{i}", upstream_mode="chat", adapter_kind="codex_app_server")
        sid = session["session_id"]
        store.update_session(sid, loopx_mode={"squad_name":name})
        turn = store.accept_managed_turn(sid, client_turn_id=f"test-{i}", message="private content",
            origin="web", attachments=[], loopx_execution=True, loopx_request={
                "operation":operation, "squad":{"name":name},
            }).turn
        store.update_turn(sid, turn["turn_id"], status=status)
        if i == 0:
            source = store.load_session(sid)
    monkeypatch.setattr(panel, "_run", lambda _, session, turn, squad: {"same":session["session_id"] == source["session_id"]})
    result = panel.performance(SimpleNamespace(store=store), source)
    assert result["runs"] == [{"same":True}] and result["skipped"] == 0
    assert "private content" not in json.dumps(result)
