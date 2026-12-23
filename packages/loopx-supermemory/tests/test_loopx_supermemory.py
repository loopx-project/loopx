"""Deterministic offline tests for loopx-supermemory Phase 1 (Issue #10850)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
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
from loopx_supermemory.transport import PROTOCOL_MAX_ITEMS_BYTES, derive_source_ref  # noqa: E402

ENVELOPED_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


def _assert_turn_memory_recall_contract(res: dict, expected_request_id: str) -> str:
    """Mirror loopx/control_plane/capabilities/turn_memory.ts projectRecall() exactly."""
    assert set(res.keys()) == {"ok", "schema_version", "operation", "request_id", "items"}
    assert len(res) == 5
    assert res["ok"] is True
    assert res["schema_version"] == PROTOCOL
    assert res["operation"] == "recall"
    assert res["request_id"] == expected_request_id
    items = res["items"]
    assert isinstance(items, list)
    assert len(items) <= 5
    assert len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= PROTOCOL_MAX_ITEMS_BYTES
    seen: set[str] = set()
    for item in items:
        assert set(item.keys()) == {"source_ref", "text"}
        assert len(item) == 2
        assert isinstance(item["source_ref"], str) and ENVELOPED_SHA256_RE.match(item["source_ref"])
        assert item["source_ref"] not in seen
        seen.add(item["source_ref"])
        assert isinstance(item["text"], str) and item["text"].strip() and "\0" not in item["text"]
    return "recalled" if items else "empty"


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

    assert _assert_turn_memory_recall_contract(res_zh, "c" * 64) == "recalled"
    assert [item["source_ref"] for item in res_zh["items"]] == [
        derive_source_ref(ns_zh, "m-zh", 1, records[0].text)
    ]


def test_empty_single_six_and_oversized_first_item_projection(tmp_path: Path) -> None:
    ns = derive_namespace("goal-p", "inst-1", "agent-1")
    profile = load_profile(tmp_path, "goal-p", "agent-1", "inst-1")

    # Empty (0 records) -> valid empty projection
    empty = run(
        _req("recall", goal_id="goal-p", agent_id="agent-1", query="match"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, []),
    )
    assert _assert_turn_memory_recall_contract(empty, "c" * 64) == "empty"

    # Single (1 record) -> valid recalled projection
    single_rec = [MemoryRecord("m1", ns, "match one", revision=1)]
    single = run(
        _req("recall", goal_id="goal-p", agent_id="agent-1", query="match"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, single_rec),
    )
    assert _assert_turn_memory_recall_contract(single, "c" * 64) == "recalled"
    assert len(single["items"]) == 1

    # Six (6 records) -> capped to 5 by protocol limit
    six_recs = [MemoryRecord(f"m{i}", ns, f"match item {i}", revision=i) for i in range(6)]
    six = run(
        _req("recall", goal_id="goal-p", agent_id="agent-1", query="match"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, six_recs),
    )
    assert _assert_turn_memory_recall_contract(six, "c" * 64) == "recalled"
    assert len(six["items"]) == 5

    # Oversized first item (default budget 400 tokens, estimate > 500 tokens) -> dropped, returns empty
    oversized = [MemoryRecord("big", ns, "match " + "x" * 1500, revision=1)]
    over_res = run(
        _req("recall", goal_id="goal-p", agent_id="agent-1", query="match"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, oversized),
    )
    assert _assert_turn_memory_recall_contract(over_res, "c" * 64) == "empty"


def test_utf8_byte_upper_bound_rejects_multilingual_token_overflow(tmp_path: Path) -> None:
    (tmp_path / "supermemory.json").write_text(
        json.dumps({"schema_version": "loopx_supermemory_profile_v1", "max_items": 5, "max_tokens": 40}),
        encoding="utf-8",
    )
    ns = derive_namespace("goal-ml", "inst-1", "agent-1")
    profile = load_profile(tmp_path, "goal-ml", "agent-1", "inst-1")

    # 112 Chinese chars (~336 UTF-8 bytes >> 40 budget, even though len/3 was only 38!) -> dropped
    cjk_phrase = "请核对当前任务的提交、测试结果与剩余风险，确认后再继续。" * 4
    cjk_first = run(
        _req("recall", goal_id="goal-ml", agent_id="agent-1", query="请核对"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, [MemoryRecord("cjk-big", ns, cjk_phrase, revision=1)]),
    )
    assert _assert_turn_memory_recall_contract(cjk_first, "c" * 64) == "empty"

    # Multi-item cumulative overflow: each item is 24 UTF-8 bytes, max_tokens=40 admits only the first
    recs = [
        MemoryRecord("ml-1", ns, "note " + "a" * 19, revision=2),
        MemoryRecord("ml-2", ns, "note " + "b" * 19, revision=1),
        MemoryRecord("ml-short", ns, "note ok", revision=0),
    ]
    cum = run(
        _req("recall", goal_id="goal-ml", agent_id="agent-1", query="note"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, recs),
    )
    assert _assert_turn_memory_recall_contract(cum, "c" * 64) == "recalled"
    assert [item["text"] for item in cum["items"]] == ["note " + "a" * 19, "note ok"]

    # Short ASCII text recalls normally
    short = run(
        _req("recall", goal_id="goal-ml", agent_id="agent-1", query="hello"),
        directory=tmp_path,
        client_override=SyntheticSupermemoryClient(profile, [MemoryRecord("h1", ns, "hello", revision=1)]),
    )
    assert _assert_turn_memory_recall_contract(short, "c" * 64) == "recalled"
    assert [item["text"] for item in short["items"]] == ["hello"]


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
    assert _assert_turn_memory_recall_contract(res, "c" * 64) == "recalled"
    assert [item["text"] for item in res["items"]] == ["release language active rule: bilingual summary"]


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
    assert _assert_turn_memory_recall_contract(res, "c" * 64) == "recalled"
    assert len(res["items"]) <= 2
    assert res["items"][0]["text"] == "alpha " + "z" * 20


def test_restricted_subprocess_env_private_config_and_safe_degrade(tmp_path: Path) -> None:
    base_env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "LANG": "C.UTF-8",
        "PYTHONPATH": str(PKG_SRC),
        "LOOPX_EXTENSION_DATA": str(tmp_path),
    }

    # Unconfigured directory -> safe empty degradation (exit 0)
    req_bytes = json.dumps(_req("recall", goal_id="goal-s", agent_id="agent-1", query="hello")).encode("utf-8")
    proc_empty = subprocess.run(
        [sys.executable, "-m", "loopx_supermemory.provider"],
        input=req_bytes,
        capture_output=True,
        env=base_env,
        check=True,
    )
    assert proc_empty.stderr == b""
    assert _assert_turn_memory_recall_contract(json.loads(proc_empty.stdout), "c" * 64) == "empty"

    # Private extension config + local synthetic HTTP transport (no SUPERMEMORY_API_KEY env var)
    expected_ns = derive_namespace("goal-s", "inst-1", "agent-1")
    seen_auth: list[str] = []
    response_payload: object = {"results": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            seen_auth.append(self.headers.get("Authorization", ""))
            _ = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            data = json.dumps(response_payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        (tmp_path / "supermemory.key").write_text("synthetic-private-key\n", encoding="utf-8")
        (tmp_path / "supermemory.json").write_text(
            json.dumps(
                {
                    "schema_version": "loopx_supermemory_profile_v1",
                    "endpoint": f"http://127.0.0.1:{port}",
                }
            ),
            encoding="utf-8",
        )
        # 1) Supported tagged response (using documentId + chunks + echoed containerTag) -> recalled
        response_payload = {
            "results": [
                {
                    "documentId": "doc-1",
                    "containerTag": expected_ns,
                    "chunks": [{"content": "hello from private config"}],
                    "score": 0.95,
                    "metadata": {"revision": 1},
                }
            ]
        }
        proc_ok = subprocess.run(
            [sys.executable, "-m", "loopx_supermemory.provider"],
            input=req_bytes,
            capture_output=True,
            env=base_env,
            check=True,
        )
        parsed = json.loads(proc_ok.stdout)
        assert _assert_turn_memory_recall_contract(parsed, "c" * 64) == "recalled"
        assert parsed["items"][0]["text"] == "hello from private config"
        assert seen_auth == ["Bearer synthetic-private-key"]

        # 2) Mismatched containerTag -> cross-scope rejected as empty
        response_payload = {
            "results": [
                {
                    "documentId": "doc-other",
                    "containerTag": "lx-sm-other-goal",
                    "content": "should not leak",
                    "score": 0.99,
                }
            ]
        }
        proc_cross = subprocess.run(
            [sys.executable, "-m", "loopx_supermemory.provider"],
            input=req_bytes,
            capture_output=True,
            env=base_env,
            check=True,
        )
        assert _assert_turn_memory_recall_contract(json.loads(proc_cross.stdout), "c" * 64) == "empty"

        # 3) Genuine empty results list -> ok:true, empty
        response_payload = {"results": []}
        proc_zero = subprocess.run(
            [sys.executable, "-m", "loopx_supermemory.provider"],
            input=req_bytes,
            capture_output=True,
            env=base_env,
            check=True,
        )
        assert _assert_turn_memory_recall_contract(json.loads(proc_zero.stdout), "c" * 64) == "empty"

        # 4) Untagged v3 results (no per-row containerTag) -> fail closed (ok:false, exit 1)
        response_payload = {
            "results": [
                {
                    "documentId": "doc-untagged",
                    "chunks": [{"content": "unverifiable scope row"}],
                    "content": "unverifiable scope row",
                    "score": 0.95,
                }
            ]
        }
        proc_untagged = subprocess.run(
            [sys.executable, "-m", "loopx_supermemory.provider"],
            input=req_bytes,
            capture_output=True,
            env=base_env,
            check=False,
        )
        assert proc_untagged.returncode == 1
        assert json.loads(proc_untagged.stdout) == {"ok": False}

        # 5) Malformed / application-error HTTP 200 payloads -> fail closed (ok:false, exit 1)
        for bad_payload in (
            {"results": None},
            {"error": "backend unavailable"},
            {},
        ):
            response_payload = bad_payload
            proc_bad = subprocess.run(
                [sys.executable, "-m", "loopx_supermemory.provider"],
                input=req_bytes,
                capture_output=True,
                env=base_env,
                check=False,
            )
            assert proc_bad.returncode == 1, bad_payload
            assert json.loads(proc_bad.stdout) == {"ok": False}, bad_payload
    finally:
        server.shutdown()
        server.server_close()


def test_capture_refuses_writes_in_phase1_recall_only_mode(tmp_path: Path) -> None:
    res = run(_req("capture", goal_id="goal-1", agent_id="agent-1"), directory=tmp_path)
    assert res["ok"] is True
    assert res["status"] == "recall_only_mode"
    assert res["external_writes_performed"] is False


def test_doctor_is_read_only_and_has_no_duplicate_import_warning() -> None:
    doc = doctor_report()
    assert doc["ok"] is True
    assert doc["protocol"] == PROTOCOL
    assert doc["mode"] == "recall_only"
    assert doc["network_checked"] is False

    env = dict(os.environ)
    env["PYTHONPATH"] = str(PKG_SRC)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx_supermemory.provider", "--doctor"],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    assert "RuntimeWarning" not in proc.stderr
    assert json.loads(proc.stdout)["ok"] is True


def test_invalid_identity_rejected(tmp_path: Path) -> None:
    bad = _req("recall", goal_id="goal-1", agent_id="agent-1")
    bad["request_id"] = "short"
    with pytest.raises(ValueError):
        run(bad, directory=tmp_path)
