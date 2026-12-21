"""Deterministic offline tests for loopx-supermemory Phase 1 (Issue #10850)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PKG_SRC = Path(__file__).resolve().parents[1] / "src"
if str(PKG_SRC) not in sys.path:
    sys.path.insert(0, str(PKG_SRC))

from loopx_supermemory import (  # noqa: E402
    PROTOCOL,
    MemoryRecord,
    SyntheticSupermemoryClient,
    derive_namespace,
    load_profile,
    run,
)
from loopx_supermemory.provider import doctor_report  # noqa: E402


def _req(operation: str, *, goal_id: str, agent_id: str, goal_instance_id: str | None = "inst-1", query: str = "draft language"):
    return {
        "schema_version": PROTOCOL,
        "operation": operation,
        "scope": {
            "goal_id": goal_id,
            "agent_id": agent_id,
            "goal_instance_id": goal_instance_id,
        },
        "session_key": "a" * 64,
        "event_id": "b" * 64,
        "request_id": "c" * 64,
        "content": {"query": query} if operation == "recall" else {"source": "managed_turn"},
    }


def test_cross_goal_and_recreated_goal_isolation(tmp_path: Path) -> None:
    ns_zh = derive_namespace("goal-zh", "inst-1", "agent-1")
    ns_en = derive_namespace("goal-en", "inst-1", "agent-1")
    ns_recreated = derive_namespace("goal-zh", "inst-2", "agent-1")
    assert len({ns_zh, ns_en, ns_recreated}) == 3

    records = [
        MemoryRecord("m-zh", ns_zh, "draft language preference: concise Chinese release notes", surface="content_ops.draft_language"),
        MemoryRecord("m-en", ns_en, "draft language preference: US English technical docs", surface="content_ops.draft_language"),
        MemoryRecord("m-old", ns_recreated, "draft language preference: legacy recreated goal", surface="content_ops.draft_language"),
    ]
    profile_zh = load_profile(tmp_path, "goal-zh", "agent-1", "inst-1")
    client_zh = SyntheticSupermemoryClient(profile_zh, records)
    res_zh = run(_req("recall", goal_id="goal-zh", agent_id="agent-1"), directory=tmp_path, client_override=client_zh)

    assert res_zh["ok"] is True
    assert res_zh["namespace"] == ns_zh
    assert [item["id"] for item in res_zh["items"]] == ["m-zh"]


def test_retired_and_superseded_advice_suppressed_immediately(tmp_path: Path) -> None:
    ns = derive_namespace("goal-1", "inst-1", "agent-1")
    records = [
        MemoryRecord("r-retired", ns, "release language old rule", retired=True, revision=1),
        MemoryRecord("r-old", ns, "release language superseded rule", superseded_by="r-new", revision=2),
        MemoryRecord("r-new", ns, "release language active rule: bilingual summary", revision=3),
    ]
    profile = load_profile(tmp_path, "goal-1", "agent-1", "inst-1")
    res = run(
        _req("recall", goal_id="goal-1", agent_id="agent-1", query="release language"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, records),
    )
    assert [item["id"] for item in res["items"]] == ["r-new"]


def test_token_budget_and_max_items_caps(tmp_path: Path) -> None:
    (tmp_path / "supermemory.json").write_text(
        json.dumps({"schema_version": "loopx_supermemory_profile_v1", "max_items": 2, "max_tokens": 40}),
        encoding="utf-8",
    )
    ns = derive_namespace("goal-b", "inst-1", "agent-1")
    records = [
        MemoryRecord("m1", ns, "alpha " + "x" * 70, revision=1),
        MemoryRecord("m2", ns, "alpha " + "y" * 70, revision=2),
        MemoryRecord("m3", ns, "alpha " + "z" * 20, revision=3),
    ]
    profile = load_profile(tmp_path, "goal-b", "agent-1", "inst-1")
    res = run(
        _req("recall", goal_id="goal-b", agent_id="agent-1", query="alpha"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, records),
    )
    assert len(res["items"]) <= 2
    assert res["items"][0]["id"] == "m3"


def test_capture_refuses_writes_in_phase1_recall_only_mode(tmp_path: Path) -> None:
    res = run(_req("capture", goal_id="goal-1", agent_id="agent-1"), directory=tmp_path)
    assert res["ok"] is True
    assert res["status"] == "recall_only_mode"
    assert res["external_writes_performed"] is False


def test_doctor_is_read_only_and_reports_protocol() -> None:
    doc = doctor_report()
    assert doc["ok"] is True
    assert doc["protocol"] == PROTOCOL
    assert doc["mode"] == "recall_only"
    assert doc["network_checked"] is False


def test_invalid_identity_rejected(tmp_path: Path) -> None:
    bad = _req("recall", goal_id="goal-1", agent_id="agent-1")
    bad["request_id"] = "short"
    with pytest.raises(ValueError):
        run(bad, directory=tmp_path)
