from __future__ import annotations

import json
from pathlib import Path
import pytest

from loopx.capabilities.manager_context.chat_history import (
    MAX_KNOWN_HISTORY_MESSAGES,
    page_chat_messages,
)
from loopx.capabilities.manager_context.presentation import project_collaboration
from loopx.capabilities.manager_context.roundtrip import (
    parse_chat_history_selection,
    read_chat_history_selection,
)
from loopx.capabilities.native_chat.queue_api import ChatQueueRequestMixin
from loopx.chat.store import ChatSessionStore, utc_now
from loopx.control_plane.collaboration.source_chat_observation import original_turn_reader
from loopx.control_plane.effect_runtime import effect_runtime_request_scope
from loopx.extensions.lark.private_web_projection import PrivateUnsupportedMediaHistory
from loopx.presentation.request_control_api import RequestControlMixin


def _create_steward_session(tmp_path: Path) -> tuple[Path, Path, ChatSessionStore, str]:
    runtime_root = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}, ensure_ascii=False), encoding="utf-8")
    store = ChatSessionStore(runtime_root)
    binding_id = "b" * 24
    source_ref = "c" * 24
    saved = {
        "kind": "bound_steward",
        "project_ref": "a" * 24,
        "workspace_path": str(tmp_path),
        "audience": "bound_owner",
        "grant": "portfolio_read",
        "binding_id": binding_id,
        "provider_ref": "d" * 24,
        "operator_ref": "e" * 24,
        "source_ref": source_ref,
        "goal_ids": [],
    }
    session = store.create_session(
        goal_id="loopx-manager",
        agent_id="antigravity",
        adapter_kind="antigravity_ls",
        upstream_thread_id="steward-thread-scale",
        channel_id=f"manager.external.native.{binding_id}.{source_ref}",
        steward_context=saved,
    )
    return runtime_root, registry, store, str(session["session_id"])


def test_history_paging_and_known_history_resume_above_5000_messages(tmp_path: Path) -> None:
    runtime_root, registry, store, sid = _create_steward_session(tmp_path)
    journal_path = store.sessions_root / sid / "messages.jsonl"
    now = utc_now()
    initial_count = 5_205
    raw_lines = [
        json.dumps(
            {
                "schema_version": "loopx_chat_message_v1",
                "message_id": f"msg-{idx:05d}",
                "turn_id": None,
                "role": "user" if idx % 2 == 0 else "agent",
                "text": f"Historical entry {idx}",
                "created_at": now,
            },
            separators=(",", ":"),
        )
        for idx in range(initial_count)
    ]
    journal_path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    assert MAX_KNOWN_HISTORY_MESSAGES >= 50_000
    digests: list[str] = []
    collected: list[dict[str, object]] = []
    cursor: str | None = None
    with effect_runtime_request_scope():
        while True:
            query = {"message_limit": ["200"]}
            if cursor is not None:
                query["message_cursor"] = [cursor]
            selection = parse_chat_history_selection(query)
            payload = read_chat_history_selection(
                runtime_root,
                store,
                sid,
                registry=registry,
                selection=selection,
                project_provider=lambda rows: rows,
            )
            page = payload["message_page"]
            assert isinstance(page.get("visible_page_sha256"), str)
            digests.append(page["visible_page_sha256"])
            collected.extend(payload["messages"])
            cursor = page["next_cursor"]
            if cursor is None:
                break

    assert len(collected) == initial_count
    assert len(digests) == 27
    basis = f"{initial_count}:{''.join(digests)}"

    store.append_message(sid, role="user", message_id="msg-tail-1", text="Tail question")
    store.append_message(sid, role="agent", message_id="msg-tail-2", text="Tail answer")

    with effect_runtime_request_scope():
        resumed = read_chat_history_selection(
            runtime_root,
            store,
            sid,
            registry=registry,
            selection=parse_chat_history_selection({"message_limit": ["200"], "known_history": [basis]}),
            project_provider=lambda rows: rows,
        )
    assert [row["message_id"] for row in resumed["messages"]] == ["msg-tail-1", "msg-tail-2"]
    next_basis = resumed["history_resume"]["next"]
    assert next_basis.startswith(f"{initial_count + 2}:")

    # Mutating an earlier row on disk invalidates both cached journal rows and known_history proof.
    rewritten = journal_path.read_text(encoding="utf-8").replace("Historical entry 0", "Changed entry 0", 1)
    journal_path.write_text(rewritten, encoding="utf-8")
    with effect_runtime_request_scope():
        restarted = read_chat_history_selection(
            runtime_root,
            store,
            sid,
            registry=registry,
            selection=parse_chat_history_selection({"message_limit": ["200"], "known_history": [next_basis]}),
            project_provider=lambda rows: rows,
        )
    assert restarted == {
        "ok": True,
        "schema_version": "loopx_chat_history_resume_v1",
        "status": "restart",
    }


def test_cached_journal_rows_invalidate_on_marker_insertion_and_bytes_change(tmp_path: Path) -> None:
    _, _, store, sid = _create_steward_session(tmp_path)
    store.append_message(sid, role="user", message_id="m1", text="one")
    store.append_message(sid, role="agent", message_id="m2", text="two")
    store.append_message(sid, role="user", message_id="m3", text="three")

    cached = store.session_snapshot(sid, strict_messages=True, copy_messages=False)["messages"]
    first_page = page_chat_messages(sid, cached, limit=2)
    second_page = page_chat_messages(sid, cached, limit=2, cursor=first_page["message_page"]["next_cursor"])
    assert [row["message_id"] for row in second_page["messages"]] == ["m3"]

    markers = [
        {
            "schema_version": "loopx_chat_message_v1",
            "message_id": "lark.unsupported.000000000000000000000001",
            "turn_id": None,
            "role": "error",
            "origin": "lark",
            "text": "Unsupported media",
            "created_at": "2026-01-01T00:00:00.000000+00:00",
        }
    ]
    with_markers = PrivateUnsupportedMediaHistory.insert(cached, markers)
    with pytest.raises(ValueError, match="cursor"):
        page_chat_messages(sid, with_markers, limit=2, cursor=first_page["message_page"]["next_cursor"])


def test_managed_history_discovers_lost_requests_only_for_eligible_turns(tmp_path, monkeypatch):
    from loopx.capabilities.manager_context import presentation
    from loopx.capabilities.manager_context import _root

    root, registry, store, _ = _create_steward_session(tmp_path)
    session = store.create_session(
        goal_id="build", managed_agent_id="builder", managed_workspace_path=str(tmp_path),
        agent_id="codex", adapter_kind="codex_app_server", upstream_thread_id="original",
        channel_id="agent.builder",
    )
    sid = session["session_id"]
    turns = store.sessions_root / sid / "turns"
    turns.mkdir(exist_ok=True)
    routes = _root(root) / "roundtrips"
    routes.mkdir(parents=True, exist_ok=True)
    path = routes / ("a" * 64 + ".json")
    path.write_text(json.dumps({"session_id": "other", "client_turn_id": "unrelated"}))
    views = []
    reads = []
    read = presentation._read

    def observe(p):
        reads.append(p)
        return read(p)

    monkeypatch.setattr(presentation, "_read", observe)
    for tid, origin in (("auto", "native_loopx"), ("second", "native_loopx"), ("owner", "web"), ("legacy", None)):
        turn = {"schema_version": "loopx_chat_turn_state_v1", "turn_id": tid, "session_id": sid,
                "client_turn_id": tid, "status": "failed", "response": None}
        if origin:
            turn["origin"] = origin
        (turns / (tid + ".json")).write_text(json.dumps(turn))
        views.append({"turn_id": tid, "message_id": tid, "role": "user", "text": tid})

    def discover(rows):
        reads.clear()
        assert project_collaboration(store, root, sid, rows, registry=registry) == rows
        return path in reads

    with effect_runtime_request_scope():
        assert not discover(views[:2])
        assert discover(views[:3])
        if presentation.sys.platform != "win32":
            assert not discover(views[:3])  # Unrelated unchanged route stays out of the hot path.
        path.write_text(json.dumps({"session_id": sid, "client_turn_id": "legacy"}))
        assert discover(views[-1:])
        assert discover(views[-1:])  # Even an unchanged match is reopened.
        path.write_text("{")
        assert discover(views[:3])
        assert discover(views[:3])  # Unreadable is never evidence of absence.
        replacement = routes / "next.tmp"
        replacement.write_text(json.dumps({"session_id": sid, "client_turn_id": "owner"}))
        replacement.replace(path)
        assert discover(views[:3])
        assert discover(views[:3])


def test_plain_terminal_turn_cache_and_original_turn_reader_reuse_stat_fingerprints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root, registry, store, _ = _create_steward_session(tmp_path)
    manager_session = store.create_session(
        goal_id="loopx-manager",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="manager-thread-scale",
        channel_id="manager",
    )
    sid = str(manager_session["session_id"])
    turns_dir = store.sessions_root / sid / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    now = utc_now()
    for idx in range(6):
        tid = f"turn-{idx}"
        (turns_dir / f"{tid}.json").write_text(
            json.dumps(
                {
                    "schema_version": "loopx_chat_turn_state_v1",
                    "session_id": sid,
                    "turn_id": tid,
                    "client_turn_id": f"client-{idx}",
                    "status": "completed",
                    "message": f"question {idx}",
                    "response": {"message": f"answer {idx}", "proposals": []},
                    "created_at": now,
                    "completed_at": now,
                }
            ),
            encoding="utf-8",
        )
        store.append_message(sid, role="agent", turn_id=tid, message_id=f"ans-{idx}", text=f"answer {idx}")

    messages = store.messages(sid, strict=True)
    from loopx.chat import store_turns

    batches = []
    transact = store_turns.chat_store_transact

    def count(root, operation, params):
        if operation == "turn.history" and params.get("collaboration"):
            batches.append(params["turn_ids"])
        return transact(root, operation, params)

    monkeypatch.setattr(store_turns, "chat_store_transact", count)
    with effect_runtime_request_scope():
        project_collaboration(store, runtime_root, sid, messages, registry=registry)
        assert batches == [[f"turn-{i}" for i in range(6)]]
        batches.clear()
        project_collaboration(store, runtime_root, sid, messages, registry=registry)
        assert not batches
        changed = turns_dir / "turn-1.json"
        row = json.loads(changed.read_text())
        row["response"]["context_handoff_receipts"] = []
        changed.write_text(json.dumps(row))
        for _ in range(2):
            project_collaboration(store, runtime_root, sid, messages, registry=registry)
        assert batches == [["turn-1"], ["turn-1"]]
        row["response"]["context_handoff_receipts"] = [{"value": 1.0}]
        changed.write_text(json.dumps(row))
        page = store.collaboration_turns(sid, ["turn-0", "absent", "turn-1"])
        assert page["absent"] == {} and page["turn-0"]["response"] == {}
        assert "message" not in page["turn-1"]
        assert page["turn-1"]["response"] == {"context_handoff_receipts": [{"value": 1.0}]}
        assert isinstance(page["turn-1"]["response"]["context_handoff_receipts"][0]["value"], float)
        changed.write_text(json.dumps(dict(row, session_id="another")))
        with pytest.raises(ValueError, match="identity"):
            store.collaboration_turns(sid, ["turn-0", "turn-1"])
        changed.write_text(json.dumps(row))

    # Warm terminal turn discovery avoids re-parsing unchanged turn JSON files while re-reading matched turns fresh.
    reader_cold = original_turn_reader(store, sid)
    assert reader_cold("client-3") is not None
    reader_warm = original_turn_reader(store, sid)
    assert reader_warm("client-3") is not None


def test_socket_disconnect_during_response_does_not_emit_secondary_503() -> None:
    errors: list[tuple[str, int]] = []

    class DummyQueueHandler(ChatQueueRequestMixin):
        class server:
            class chat_store:
                @staticmethod
                def load_session(_sid: str) -> dict[str, object]:
                    return {"session_id": "s1", "active_turn_id": None}

                @staticmethod
                def queued_turns_with_mutation_allowed(_sid: str, **_kwargs: object):
                    return [], set()

                @staticmethod
                def queued_turns_with_mutation_allowed(
                    _sid: str, **_kwargs: object
                ) -> tuple[list[dict[str, object]], set[str]]:
                    return [], set()

            class runtime_controller:
                project_contexts = None

        @staticmethod
        def _session_context(_session: object) -> None:
            return None

        @staticmethod
        def _send_json(_payload: object, status: int = 200) -> None:
            raise ConnectionResetError(f"reset on {status}")

        @staticmethod
        def _send_error(message: str, status: int = 400, **_kwargs: object) -> None:
            errors.append((message, status))

    DummyQueueHandler()._session_queue("s1")
    assert errors == []
    assert hasattr(RequestControlMixin, "_request_inventory_read")


def test_tail_paged_history_returns_latest_chronological_window_and_steps_backward(tmp_path: Path) -> None:
    runtime_root, registry, store, sid = _create_steward_session(tmp_path)
    for idx in range(7):
        store.append_message(sid, role="user" if idx % 2 == 0 else "agent", message_id=f"m{idx}", text=f"msg {idx}")

    with effect_runtime_request_scope():
        sel_latest = parse_chat_history_selection({"message_limit": ["3"], "message_order": ["tail"]})
        page1 = read_chat_history_selection(
            runtime_root,
            store,
            sid,
            registry=registry,
            selection=sel_latest,
            project_provider=lambda rows: rows,
        )
    assert [row["message_id"] for row in page1["messages"]] == ["m4", "m5", "m6"]
    assert page1["message_page"]["offset"] == 4
    assert page1["message_page"]["total"] == 7
    assert page1["message_page"]["order"] == "tail"
    assert page1["message_page"]["next_cursor"] is None
    prev1 = page1["message_page"]["prev_cursor"]
    assert isinstance(prev1, str) and prev1

    with effect_runtime_request_scope():
        sel_older = parse_chat_history_selection(
            {"message_limit": ["3"], "message_order": ["tail"], "message_cursor": [prev1]}
        )
        page2 = read_chat_history_selection(
            runtime_root,
            store,
            sid,
            registry=registry,
            selection=sel_older,
            project_provider=lambda rows: rows,
        )
    assert [row["message_id"] for row in page2["messages"]] == ["m1", "m2", "m3"]
    assert page2["message_page"]["offset"] == 1
    prev2 = page2["message_page"]["prev_cursor"]
    assert isinstance(prev2, str) and prev2

    with effect_runtime_request_scope():
        sel_oldest = parse_chat_history_selection(
            {"message_limit": ["3"], "message_order": ["tail"], "message_cursor": [prev2]}
        )
        page3 = read_chat_history_selection(
            runtime_root,
            store,
            sid,
            registry=registry,
            selection=sel_oldest,
            project_provider=lambda rows: rows,
        )
    assert [row["message_id"] for row in page3["messages"]] == ["m0"]
    assert page3["message_page"]["offset"] == 0
    assert page3["message_page"]["prev_cursor"] is None

    # Negative validation cases: invalid order, tail without limit, tail with known_history, cross-mode cursor.
    with pytest.raises(ValueError, match="order"):
        parse_chat_history_selection({"message_limit": ["3"], "message_order": ["reverse"]})
    with pytest.raises(ValueError, match="page arguments"):
        parse_chat_history_selection({"message_order": ["tail"]})
    with pytest.raises(ValueError, match="resume"):
        parse_chat_history_selection(
            {"message_limit": ["200"], "message_order": ["tail"], "known_history": ["1:" + "a" * 64]}
        )
    cached = store.session_snapshot(sid, strict_messages=True, copy_messages=False)["messages"]
    fwd_cursor = page_chat_messages(sid, cached, limit=3)["message_page"]["next_cursor"]
    with pytest.raises(ValueError, match="cursor"):
        page_chat_messages(sid, cached, limit=3, cursor=fwd_cursor, tail=True)
    with pytest.raises(ValueError, match="cursor"):
        page_chat_messages(sid, cached, limit=3, cursor=prev1, tail=False)
