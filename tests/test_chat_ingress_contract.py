"""Contract and boundary tests for the modular Zero-Any ``loopx.chat.ingress`` slice."""
from __future__ import annotations

import ast
import base64
from collections.abc import Mapping, Sequence
import importlib.util
import inspect
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.request import Request, urlopen

import pytest

from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.chat.ingress import (
    ChatIngressStore,
    chat_runtime_activation_state,
)
from loopx.chat.ingress_common import (
    AdmissionStoreProtocol,
    ConversationBindingsProtocol,
    IngressStoreHostProtocol,
    QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
    QUEUED_TURN_ATTACHMENTS_INVALID_ERROR,
    QueuedTurnAttachmentRecoveryError,
)
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MYPY_SUCCESS_RE = re.compile(r"^Success: no issues found in (\d+) source files?\s*$", re.MULTILINE)
_MYPY_FOUND_RE = re.compile(
    r"^Found (\d+) errors? in (\d+) files? \(checked (\d+) source files?\)\s*$",
    re.MULTILINE,
)

_INGRESS_MODULES = (
    "loopx/chat/ingress.py",
    "loopx/chat/ingress_common.py",
    "loopx/chat/ingress_admission.py",
    "loopx/chat/ingress_discovery.py",
    "loopx/chat/ingress_queue.py",
    "loopx/chat/ingress_receipts.py",
)


def _collect_mypy_contract_errors(
    proc: subprocess.CompletedProcess[str],
    *,
    probe: Path,
    callers: Sequence[str],
) -> tuple[list[str], dict[str, list[str]]]:
    expected_files = 1 + len(callers)
    details = f"rc={proc.returncode}\nSTDOUT:\n{proc.stdout.strip()}\nSTDERR:\n{proc.stderr.strip()}"
    if proc.returncode not in (0, 1):
        raise AssertionError(f"mypy exited unexpectedly:\n{details}")
    if proc.stderr.strip():
        raise AssertionError(f"mypy reported errors on stderr:\n{details}")
    if proc.returncode == 0:
        match = _MYPY_SUCCESS_RE.search(proc.stdout)
        if match is None or int(match.group(1)) != expected_files:
            raise AssertionError(f"mypy did not inspect all {expected_files} files:\n{details}")
    else:
        found = _MYPY_FOUND_RE.search(proc.stdout)
        if found is None or int(found.group(3)) != expected_files or int(found.group(1)) <= 0:
            raise AssertionError(f"mypy failed or aborted before checking {expected_files} files:\n{details}")

    probe_errors: list[str] = []
    caller_errors: dict[str, list[str]] = {path: [] for path in callers}
    probe_prefix = f"{probe}:"
    for line in proc.stdout.splitlines():
        if ": error:" not in line:
            continue
        if line.startswith(probe_prefix):
            probe_errors.append(line)
            continue
        for caller in callers:
            if line.startswith(f"{caller}:"):
                caller_errors[caller].append(line)
                break
    return probe_errors, caller_errors


def _run_mypy_contract_probe(
    tmp_path: Path,
    *,
    probe_lines: Sequence[str],
    callers: Sequence[str],
    extra_env: Mapping[str, str] | None = None,
) -> tuple[list[str], dict[str, list[str]]]:
    if importlib.util.find_spec("mypy") is None:
        pytest.skip("mypy optional test dependency is unavailable")
    probe = tmp_path / "ingress_contract_probe.py"
    probe.write_text("\n".join([*probe_lines, ""]), encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "mypy",
        "--config-file",
        str(_REPO_ROOT / "pyproject.toml"),
        "--no-incremental",
        "--follow-imports=silent",
        "--cache-dir",
        str(tmp_path / ".mypy_cache"),
        "--show-error-codes",
        str(probe),
        *callers,
    ]
    env = {**os.environ, **extra_env} if extra_env is not None else None
    proc = subprocess.run(cmd, cwd=_REPO_ROOT, env=env, capture_output=True, text=True, check=False)
    return _collect_mypy_contract_errors(proc, probe=probe, callers=callers)


def test_chat_ingress_modules_meet_loc_zero_any_and_layout_pins() -> None:
    assert ChatIngressStore.__module__ == "loopx.chat.ingress"
    assert importlib.util.find_spec("loopx.chat_ingress") is None

    for rel in (*_INGRESS_MODULES, "tests/test_chat_ingress_contract.py"):
        src = (_REPO_ROOT / rel).read_text(encoding="utf-8")
        tree = ast.parse(src)
        any_hits = sum(isinstance(node, ast.Name) and node.id == "Any" for node in ast.walk(tree))
        ignore_marker = "# " + "type: ignore"
        noqa_marker = "# " + "noqa"
        ignores = sum(ignore_marker in line for line in src.splitlines())
        noqas = sum(noqa_marker in line for line in src.splitlines())
        loc = len(src.splitlines())
        assert any_hits == 0, f"{rel} leaked AST Any"
        assert ignores == 0, f"{rel} leaked type-ignore comment"
        assert noqas == 0, f"{rel} leaked noqa comment"
        if rel == "loopx/chat/ingress.py":
            assert loc <= 550, f"{rel} exceeded 550 LOC ({loc})"
        elif rel.startswith("loopx/chat/"):
            assert loc < 750, f"{rel} exceeded 750 LOC ({loc})"


def test_real_store_and_bindings_match_ingress_protocols(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
    bindings = ChatConversationBindings(
        root=tmp_path / "runtime" / "chat",
        project_contexts=object(),
        observe=lambda _ref: {},
    )
    assert isinstance(store, ChatIngressStore)
    assert bindings.controller is None

    method_checks: tuple[tuple[type[object], type[object], str], ...] = (
        (IngressStoreHostProtocol, ChatSessionStore, "load_session"),
        (IngressStoreHostProtocol, ChatSessionStore, "load_turn"),
        (IngressStoreHostProtocol, ChatSessionStore, "events_after"),
        (IngressStoreHostProtocol, ChatSessionStore, "messages"),
        (IngressStoreHostProtocol, ChatSessionStore, "append_event"),
        (IngressStoreHostProtocol, ChatSessionStore, "append_message"),
        (IngressStoreHostProtocol, ChatSessionStore, "release_active_turn"),
        (IngressStoreHostProtocol, ChatSessionStore, "flush_events"),
        (AdmissionStoreProtocol, ChatSessionStore, "resumable_session_candidates"),
        (ConversationBindingsProtocol, ChatConversationBindings, "read"),
        (ConversationBindingsProtocol, ChatConversationBindings, "resolve"),
        (ConversationBindingsProtocol, ChatConversationBindings, "ensure_delivery_scope"),
        (ConversationBindingsProtocol, ChatConversationBindings, "_ensure_delivery_scope"),
    )
    for proto_cls, real_cls, name in method_checks:
        proto_params = list(inspect.signature(getattr(proto_cls, name)).parameters.items())[1:]
        real_params = inspect.signature(getattr(real_cls, name)).parameters
        for param_name, proto_param in proto_params:
            if proto_param.kind is inspect.Parameter.VAR_KEYWORD:
                assert any(p.kind is inspect.Parameter.VAR_KEYWORD for p in real_params.values())
                continue
            assert param_name in real_params, f"{real_cls.__name__}.{name} missing {param_name!r}"


def test_real_store_and_callers_mypy_contract(tmp_path: Path) -> None:
    callers = [
        "loopx/chat/store.py",
        "loopx/runtime_activation.py",
        "loopx/capabilities/native_chat/external_conversations.py",
        "loopx/capabilities/native_chat/external_mention_recovery.py",
        "loopx/extensions/lark/goal_topic_runtime.py",
        "loopx/extensions/lark/goal_topic_runtime_service.py",
        "loopx/extensions/lark/private_topic_lanes.py",
    ]
    probe_errors, caller_errors = _run_mypy_contract_probe(
        tmp_path,
        probe_lines=[
            "from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings",
            "from loopx.chat.ingress_common import ConversationBindingsProtocol, IngressStoreHostProtocol",
            "from loopx.chat.store import ChatSessionStore",
            "",
            "def bind_store(store: ChatSessionStore) -> IngressStoreHostProtocol:",
            "    return store",
            "",
            "def bind_bindings(bindings: ChatConversationBindings) -> ConversationBindingsProtocol:",
            "    return bindings",
        ],
        callers=callers,
    )
    assert not probe_errors, f"Ingress protocol probe errors: {probe_errors}"
    assert len(caller_errors["loopx/chat/store.py"]) <= 4
    assert len(caller_errors["loopx/runtime_activation.py"]) <= 2
    assert len(caller_errors["loopx/capabilities/native_chat/external_conversations.py"]) <= 33
    assert caller_errors["loopx/capabilities/native_chat/external_mention_recovery.py"] == []
    assert caller_errors["loopx/extensions/lark/goal_topic_runtime.py"] == []
    assert caller_errors["loopx/extensions/lark/goal_topic_runtime_service.py"] == []
    assert caller_errors["loopx/extensions/lark/private_topic_lanes.py"] == []


def test_ingress_receipts_queue_and_strict_activation_contracts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = tmp_path / "runtime"
    store = ChatSessionStore(runtime, startup_maintenance=False)
    created_session = store.create_session(
        goal_id="g-ingress",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-1",
    )
    sid = str(created_session["session_id"])

    monkeypatch.setattr("loopx.chat.ingress.SESSION_QUEUE_MAX_PENDING", 1)
    queued_one, created_flag = store.create_queued_turn(
        sid,
        client_turn_id="q-1",
        message="first item",
        origin="external",
    )
    assert created_flag is True
    replay_one, replay_flag = store.create_queued_turn(
        sid,
        client_turn_id="q-1",
        message="first item",
        origin="external",
    )
    assert replay_flag is False
    assert replay_one["turn_id"] == queued_one["turn_id"]
    with pytest.raises(ValueError, match="client_turn_id already belongs to a different request"):
        store.create_queued_turn(sid, client_turn_id="q-1", message="mutated", origin="external")
    with pytest.raises(RuntimeError, match="session_queue_full"):
        store.create_queued_turn(sid, client_turn_id="q-2", message="overflow", origin="external")

    active_ids: list[str] = []
    counts = chat_runtime_activation_state(runtime, active_session_ids=active_ids)
    assert counts == {"sessions": 1, "nonterminal_turns": 1}
    assert active_ids == []

    receipt, receipt_created = store.create_ingress_receipt(
        sid,
        client_ingress_id="ing-1",
        mode="loopx_queue",
        message="hello",
    )
    assert receipt_created is True and receipt["status"] == "pending"
    updated = store.update_ingress_receipt(sid, "ing-1", status="delivered")
    assert updated["status"] == "delivered"
    with pytest.raises(ValueError, match="unsupported chat ingress fields"):
        store.update_ingress_receipt(sid, "ing-1", lock_fn="unexpected")
    assert [row["client_ingress_id"] for row in store.loopx_ingress(sid)] == ["ing-1"]

    dangling = store._ingress_path(sid, "ing-dangling")
    dangling.parent.mkdir(parents=True, exist_ok=True)
    dangling.symlink_to(tmp_path / "missing-target.json")
    with pytest.raises(OSError, match="Ingress receipt is unreadable"):
        store.steering_receipt(sid, "ing-dangling")

    turn_path = store._turn_path(sid, str(queued_one["turn_id"]))
    bad_turn = dict(queued_one)
    bad_turn["status"] = "corrupt_status"
    turn_path.write_text(json.dumps(bad_turn), encoding="utf-8")
    with pytest.raises(OSError, match="Queued Turn state is invalid"):
        store.queued_turns(sid, strict=True)
    with pytest.raises(ValueError, match="unreadable Chat Turn state"):
        chat_runtime_activation_state(runtime)


def test_recover_queued_turn_input_preserves_valid_and_rejects_malformed_attachments(
    tmp_path: Path,
) -> None:
    store = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
    created_session = store.create_session(
        goal_id="g-recover",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-recover",
    )
    sid = str(created_session["session_id"])

    # 1) Interrupted write with valid list attachments preserves exact list and recovers claim.
    spec_bytes = b"# Spec\n"
    valid_att = [{
        "id": "att-1",
        "mime_type": "text/markdown",
        "name": "spec.md",
        "size": len(spec_bytes),
        "data_url": f"data:text/markdown;base64,{base64.b64encode(spec_bytes).decode('ascii')}",
    }]
    valid_turn, created = store.create_queued_turn(
        sid,
        client_turn_id="q-valid-att",
        message="with attachment",
        attachments=valid_att,
        origin="web",
    )
    assert created is True
    valid_tid = str(valid_turn["turn_id"])
    messages_path = store._session_dir(sid) / "messages.jsonl"
    assert not messages_path.exists()
    store._event_path(sid, valid_tid).unlink()
    claimed = store.claim_next_queued_turn(sid, host_claim_id="claim-valid")
    assert claimed is not None and str(claimed["turn_id"]) == valid_tid
    msgs = [m for m in store.messages(sid) if m.get("turn_id") == valid_tid]
    assert len(msgs) == 1 and msgs[0].get("attachments") == valid_att
    assert any(e.get("kind") == "turn.queued" for e in store.events_after(sid, valid_tid, None))
    assert store.release_active_turn(sid, valid_tid)
    store.update_turn(sid, valid_tid, status="completed")

    # 2) Pre-transcript interrupted turn with malformed non-list/non-dict attachments:
    # direct recovery fails closed BEFORE writing messages.jsonl or turn.queued, while
    # claim_next_queued_turn quarantines that turn to a readable failed state preserving
    # the raw attachment payload without blocking subsequent claims.
    for idx, bad_att in enumerate(({"name": "legacy-att"}, "persisted.txt", ["bad-item"])):
        queued, _ = store.create_queued_turn(
            sid,
            client_turn_id=f"q-bad-{idx}",
            message=f"bad {idx}",
            origin="web",
        )
        tid = str(queued["turn_id"])
        turn_path = store._turn_path(sid, tid)
        raw_turn = json.loads(turn_path.read_text(encoding="utf-8"))
        raw_turn["attachments"] = bad_att
        turn_path.write_text(json.dumps(raw_turn), encoding="utf-8")
        messages_path = store._session_dir(sid) / "messages.jsonl"
        filtered_rows = [
            row
            for row in (
                json.loads(line)
                for line in messages_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
            if row.get("turn_id") != tid
        ] if messages_path.exists() else []
        messages_path.write_text(
            "".join(json.dumps(row) + "\n" for row in filtered_rows),
            encoding="utf-8",
        )
        prior_msgs = messages_path.read_text(encoding="utf-8")
        store._event_path(sid, tid).unlink()
        with pytest.raises(QueuedTurnAttachmentRecoveryError, match="attachments"):
            store._recover_queued_turn_input(sid, raw_turn)
        assert messages_path.read_text(encoding="utf-8") == prior_msgs
        assert not store._event_path(sid, tid).exists()
        assert store.claim_next_queued_turn(sid, host_claim_id=f"claim-bad-{idx}") is None
        assert messages_path.read_text(encoding="utf-8") == prior_msgs
        reloaded = store.load_turn(sid, tid)
        assert reloaded is not None
        assert reloaded["status"] == "failed"
        assert reloaded["error_code"] == "queued_turn_attachments_invalid"
        assert reloaded["attachments"] == bad_att
        assert reloaded["completed_at"] is not None
        events = store.events_after(sid, tid, None)
        assert [e.get("kind") for e in events] == ["turn.failed"]
        assert events[0]["payload"]["error_code"] == "queued_turn_attachments_invalid"
        assert store.claim_next_queued_turn(sid, host_claim_id=f"claim-bad-retry-{idx}") is None

    # 3) Interrupted event flush when messages.jsonl already recorded the input replays cleanly.
    legacy_att: object = {"name": "legacy-att"}
    replayed, _ = store.create_queued_turn(
        sid,
        client_turn_id="q-legacy-replay",
        message="legacy replay",
        origin="web",
    )
    replay_tid = str(replayed["turn_id"])
    turn_path = store._turn_path(sid, replay_tid)
    raw_replay = json.loads(turn_path.read_text(encoding="utf-8"))
    raw_replay["attachments"] = legacy_att
    turn_path.write_text(json.dumps(raw_replay), encoding="utf-8")
    store._event_path(sid, replay_tid).unlink()
    messages_path = store._session_dir(sid) / "messages.jsonl"
    msg_rows = [json.loads(line) for line in messages_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    msg_rows.append({
        "schema_version": "loopx_chat_message_v1",
        "message_id": f"legacy-{replay_tid}",
        "turn_id": replay_tid,
        "role": "user",
        "text": "legacy replay",
        "origin": "web",
        "attachments": legacy_att,
        "created_at": raw_replay["created_at"],
    })
    messages_path.write_text(
        "".join(json.dumps(row) + "\n" for row in msg_rows),
        encoding="utf-8",
    )
    claimed_replay = store.claim_next_queued_turn(sid, host_claim_id="claim-legacy-replay")
    assert claimed_replay is not None and str(claimed_replay["turn_id"]) == replay_tid
    assert any(e.get("kind") == "turn.queued" for e in store.events_after(sid, replay_tid, None))
    assert store.release_active_turn(sid, replay_tid)
    store.update_turn(sid, replay_tid, status="completed")

    # 4) Turn discovery read error populates host._last_read_error_paths[session_id].
    corrupt_path = store._turn_path(sid, "corruptturn001")
    corrupt_path.write_text("{not-json", encoding="utf-8")
    with pytest.raises(OSError, match="Queued Turn state is unreadable"):
        store.queued_turns(sid, strict=True)
    failed_map = getattr(store, "_last_read_error_paths", None)
    assert isinstance(failed_map, dict) and failed_map.get(sid) == corrupt_path


def _seed_dual_queued_turns_with_malformed_head(
    runtime: Path,
    *,
    session_label: str,
    legacy_attachment: dict[str, object],
    remove_messages_file: bool = False,
    session_mode: str = "managed_runtime",
) -> tuple[str, str, str]:
    store = ChatSessionStore(runtime, startup_maintenance=False)
    session = store.create_session(
        goal_id=f"g-{session_label}",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id=f"thread-{session_label}",
        session_mode=session_mode,
        host_surface="codex_app" if session_mode == "attached_host" else None,
    )
    sid = str(session["session_id"])
    first, _ = store.create_queued_turn(
        sid,
        client_turn_id=f"{session_label}-first",
        message="legacy malformed head",
        origin="web",
    )
    first_id = str(first["turn_id"])
    second, _ = store.create_queued_turn(
        sid,
        client_turn_id=f"{session_label}-second",
        message="valid follow-up",
        origin="web",
    )
    second_id = str(second["turn_id"])

    # Simulate pre-transcript interruption on the 1st turn with a legacy non-list attachment
    # object and default no-expiry (expires_at=None).
    first_path = store._turn_path(sid, first_id)
    raw_first = json.loads(first_path.read_text(encoding="utf-8"))
    raw_first["attachments"] = legacy_attachment
    raw_first["created_at"] = "2026-11-27T10:00:00Z"
    raw_first["expires_at"] = None
    first_path.write_text(json.dumps(raw_first), encoding="utf-8")

    second_path = store._turn_path(sid, second_id)
    raw_second = json.loads(second_path.read_text(encoding="utf-8"))
    raw_second["created_at"] = "2026-11-27T10:00:01Z"
    second_path.write_text(json.dumps(raw_second), encoding="utf-8")

    store._event_path(sid, first_id).unlink()
    messages_path = store._session_dir(sid) / "messages.jsonl"
    if remove_messages_file:
        if messages_path.exists():
            messages_path.unlink()
    elif messages_path.exists():
        kept = [
            row
            for row in (
                json.loads(line)
                for line in messages_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
            if row.get("turn_id") != first_id
        ]
        messages_path.write_text(
            "".join(json.dumps(row) + "\n" for row in kept),
            encoding="utf-8",
        )
    return sid, first_id, second_id


@pytest.mark.parametrize("host_claim_id", [None, "claim-dual-host"])
def test_malformed_legacy_head_quarantines_and_advances_next_valid_turn(
    tmp_path: Path,
    host_claim_id: str | None,
) -> None:
    runtime = tmp_path / "runtime"
    legacy_att: dict[str, object] = {"name": "legacy-note.txt", "mime_type": "text/plain"}
    sid, first_id, second_id = _seed_dual_queued_turns_with_malformed_head(
        runtime,
        session_label="dual-claim",
        legacy_attachment=legacy_att,
    )

    reopened = ChatSessionStore(runtime, startup_maintenance=False)
    claimed = reopened.claim_next_queued_turn(sid, host_claim_id=host_claim_id)
    assert claimed is not None and str(claimed["turn_id"]) == second_id

    quarantined = reopened.load_turn(sid, first_id)
    assert quarantined is not None
    assert quarantined["status"] == "failed"
    assert quarantined["error_code"] == "queued_turn_attachments_invalid"
    assert quarantined["error"] == "queued Turn attachments must be null or a list of objects"
    assert quarantined["completed_at"] is not None
    assert quarantined["attachments"] == legacy_att

    first_events = reopened.events_after(sid, first_id, None)
    assert [e.get("kind") for e in first_events] == ["turn.failed"]
    assert first_events[0]["payload"] == {
        "error_code": "queued_turn_attachments_invalid",
        "message": "queued Turn attachments must be null or a list of objects",
    }
    user_messages = [m for m in reopened.messages(sid) if m.get("role") == "user"]
    assert [m.get("turn_id") for m in user_messages] == [second_id]
    assert reopened.queued_turns(sid) == []
    session = reopened.load_session(sid)
    assert session is not None and session.get("active_turn_id") == second_id

    assert reopened.release_active_turn(sid, second_id)
    reopened.update_turn(sid, second_id, status="completed")
    assert reopened.claim_next_queued_turn(sid, host_claim_id=host_claim_id) is None


def test_malformed_legacy_head_allows_cancel_receipt_and_unblocks_next_valid_turn(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    legacy_att: dict[str, object] = {"name": "legacy-cancel.txt", "id": "legacy-1"}
    sid, first_id, second_id = _seed_dual_queued_turns_with_malformed_head(
        runtime,
        session_label="dual-cancel",
        legacy_attachment=legacy_att,
    )

    reopened = ChatSessionStore(runtime, startup_maintenance=False)
    # Editing an unrecoverable pre-transcript turn still fails closed without dropping attachments.
    with pytest.raises(QueuedTurnAttachmentRecoveryError, match="attachments"):
        reopened.mutate_queued_input(
            sid,
            first_id,
            {
                "action": "edit",
                "expected_revision": 0,
                "operation_id": "edit-bad-1",
                "message": "edited text",
            },
        )
    untouched = reopened.load_turn(sid, first_id)
    assert untouched is not None and untouched["status"] == "queued"
    assert untouched["attachments"] == legacy_att

    cancel_req: dict[str, object] = {
        "action": "cancel",
        "expected_revision": 0,
        "operation_id": "cancel-bad-1",
    }
    receipt = reopened.mutate_queued_input(sid, first_id, cancel_req)
    assert receipt == {
        "session_id": sid,
        "queued_turn_id": first_id,
        "operation_id": "cancel-bad-1",
        "action": "cancel",
        "input_revision": 1,
        "status": "applied",
    }
    # Replaying the same cancellation identity is idempotent.
    assert reopened.mutate_queued_input(sid, first_id, cancel_req) == receipt

    cancelled = reopened.load_turn(sid, first_id)
    assert cancelled is not None
    assert cancelled["status"] == "interrupted"
    assert cancelled["input_revision"] == 1
    assert cancelled["completed_at"] is not None
    assert cancelled["attachments"] == legacy_att
    assert "_queue_mutation" not in cancelled
    ops = cancelled.get("_queue_operations")
    assert isinstance(ops, list) and len(ops) == 1 and ops[0]["operation_id"] == "cancel-bad-1"

    first_events = reopened.events_after(sid, first_id, None)
    assert [e.get("kind") for e in first_events] == ["turn.interrupted"]
    assert first_events[0]["payload"] == {
        "reason": "queued_input_cancelled",
        "operation_id": "cancel-bad-1",
    }
    user_messages = [m for m in reopened.messages(sid) if m.get("role") == "user"]
    assert user_messages == []
    assert [t["turn_id"] for t in reopened.queued_turns(sid)] == [second_id]

    claimed = reopened.claim_next_queued_turn(sid, host_claim_id="claim-after-cancel")
    assert claimed is not None and str(claimed["turn_id"]) == second_id
    user_messages_after = [m for m in reopened.messages(sid) if m.get("role") == "user"]
    assert [m.get("turn_id") for m in user_messages_after] == [second_id]


def test_malformed_legacy_head_cancel_recovers_pending_mutation_without_messages_file(
    tmp_path: Path,
) -> None:
    runtime = tmp_path / "runtime"
    legacy_att: dict[str, object] = {"name": "legacy-crash-retry.txt"}
    sid, first_id, _second_id = _seed_dual_queued_turns_with_malformed_head(
        runtime,
        session_label="cancel-retry",
        legacy_attachment=legacy_att,
        remove_messages_file=True,
    )
    reopened = ChatSessionStore(runtime, startup_maintenance=False)
    first_path = reopened._turn_path(sid, first_id)
    pending = json.loads(first_path.read_text(encoding="utf-8"))
    pending["_queue_mutation"] = {
        "action": "cancel",
        "expected_revision": 0,
        "operation_id": "cancel-resume-1",
        "input_revision": 1,
    }
    first_path.write_text(json.dumps(pending), encoding="utf-8")

    receipt = reopened.mutate_queued_input(
        sid,
        first_id,
        {"action": "cancel", "expected_revision": 0, "operation_id": "cancel-resume-1"},
    )
    assert receipt["status"] == "applied" and receipt["input_revision"] == 1
    cancelled = reopened.load_turn(sid, first_id)
    assert cancelled is not None
    assert cancelled["status"] == "interrupted"
    assert cancelled["attachments"] == legacy_att
    assert not (reopened._session_dir(sid) / "messages.jsonl").exists()


def _read_sse_events(url: str) -> tuple[int, list[dict[str, object]]]:
    request = Request(url)
    with urlopen(request, timeout=5) as response:
        status_code = int(response.status)
        events: list[dict[str, object]] = []
        for raw_line in response:
            if raw_line.startswith(b"data: "):
                parsed: object = json.loads(raw_line[6:].decode("utf-8"))
                assert isinstance(parsed, dict)
                events.append(parsed)
                assert len(events) <= 3, "SSE stream repeated a saved event"
        return status_code, events


@pytest.mark.parametrize("first_sse_path", ["regular_first", "recover_terminal_first"])
@pytest.mark.parametrize("session_mode", ["managed_runtime", "attached_host"])
def test_quarantined_queued_head_recovers_missing_failed_event_across_restart_and_sse(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_sse_path: str,
    session_mode: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    legacy_att: dict[str, object] = {"name": "legacy-sse-crash.txt", "mime_type": "text/plain"}
    sid, first_id, second_id = _seed_dual_queued_turns_with_malformed_head(
        runtime_root,
        session_label=f"sse-crash-{session_mode}-{first_sse_path}",
        legacy_attachment=legacy_att,
        session_mode=session_mode,
    )
    host_claim_id = "claim-attached-host" if session_mode == "attached_host" else None

    crashed_store = ChatSessionStore(runtime_root, startup_maintenance=False)
    # Simulate a crash right after persisting status="failed" and before appending turn.failed.
    import loopx.chat.store as store_mod

    real_transact = store_mod.chat_store_transact
    injected_fault = {"raised": False}

    def fail_on_quarantine(runtime_root: Path, op: str, params=None, **kwargs):
        if op == "session.claim_next_queued_turn" and not injected_fault["raised"]:
            p = params or {}
            if p.get("session_id") == sid:
                injected_fault["raised"] = True
                turn_path = crashed_store._turn_path(sid, first_id)
                doc = json.loads(turn_path.read_text(encoding="utf-8"))
                doc.update({
                    "status": "failed",
                    "error_code": QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
                    "error": QUEUED_TURN_ATTACHMENTS_INVALID_ERROR,
                    "completed_at": "2026-10-01T00:00:00Z",
                    "last_activity_at": "2026-10-01T00:00:00Z",
                })
                turn_path.write_text(json.dumps(doc) + "\n", encoding="utf-8")
                raise OSError("simulated I/O interruption after persisting failed status")
        return real_transact(runtime_root, op, params, **kwargs)

    monkeypatch.setattr(store_mod, "chat_store_transact", fail_on_quarantine)
    with pytest.raises(OSError, match="simulated I/O interruption"):
        crashed_store.claim_next_queued_turn(sid, host_claim_id=host_claim_id)
    assert injected_fault["raised"] is True

    # Crash landed right after persisting failed status and before writing turn.failed.
    crashed_head = crashed_store.load_turn(sid, first_id)
    assert crashed_head is not None
    assert crashed_head["status"] == "failed"
    assert crashed_head["error_code"] == QUEUED_TURN_ATTACHMENTS_INVALID_CODE
    assert crashed_head["error"] == QUEUED_TURN_ATTACHMENTS_INVALID_ERROR
    assert crashed_head["attachments"] == legacy_att
    assert crashed_head["completed_at"] is not None
    assert crashed_store.events_after(sid, first_id, None) == []
    assert [t["turn_id"] for t in crashed_store.queued_turns(sid)] == [second_id]

    # Restart against the real File store, real runtime controller, and real HTTP/SSE server.
    reopened_store = ChatSessionStore(runtime_root, compact_on_init=False)
    reopened_runtime = ChatRuntimeController(store=reopened_store, codex_bin="unused")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store = reopened_store
    server.runtime_controller = reopened_runtime
    server.verbose = False
    server.runtime_root = runtime_root
    server.registry_path = runtime_root / "registry.json"
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    base_url = f"http://127.0.0.1:{server.server_port}/api/chat/sessions/{sid}/turns/{first_id}/events"
    expected_payload = {
        "error_code": QUEUED_TURN_ATTACHMENTS_INVALID_CODE,
        "message": QUEUED_TURN_ATTACHMENTS_INVALID_ERROR,
    }
    try:
        claimed = reopened_store.claim_next_queued_turn(sid, host_claim_id=host_claim_id)
        assert claimed is not None and str(claimed["turn_id"]) == second_id
        restarted_session = reopened_store.load_session(sid)
        assert restarted_session is not None and restarted_session.get("active_turn_id") == second_id
        assert reopened_store.queued_turns(sid) == []

        if first_sse_path == "regular_first":
            status_regular, regular_events = _read_sse_events(base_url)
            status_recover, recover_events = _read_sse_events(base_url + "?after=1&recover=terminal")
        else:
            status_recover, recover_events = _read_sse_events(base_url + "?after=1&recover=terminal")
            status_regular, regular_events = _read_sse_events(base_url)

        assert status_regular == 200
        assert len(regular_events) == 1
        assert regular_events[0]["kind"] == "turn.failed"
        assert regular_events[0]["event_id"] == "1"
        assert regular_events[0]["payload"] == expected_payload
        assert "replay_after" not in regular_events[0]

        assert status_recover == 200
        assert len(recover_events) == 1
        assert recover_events[0]["kind"] == "turn.failed"
        assert recover_events[0]["event_id"] == "1"
        assert recover_events[0]["replay_after"] == "1"
        assert recover_events[0]["payload"] == expected_payload

        # Repeated SSE reads and direct recovery calls must remain strictly idempotent.
        _, repeat_regular = _read_sse_events(base_url)
        _, repeat_recover = _read_sse_events(base_url + "?after=1&recover=terminal")
        reopened_runtime.recover_exited_turn(sid, first_id)
        assert repeat_regular == regular_events
        assert repeat_recover == recover_events

        persisted_events = reopened_store.events_after(sid, first_id, None)
        assert len(persisted_events) == 1
        assert persisted_events[0]["kind"] == "turn.failed"
        assert persisted_events[0]["payload"] == expected_payload

        # Transcript stays clean (no fabricated error row) and original attachments remain intact.
        messages = reopened_store.messages(sid)
        assert [m.get("turn_id") for m in messages if m.get("role") == "user"] == [second_id]
        assert [m for m in messages if m.get("role") == "error"] == []
        recovered_head = reopened_store.load_turn(sid, first_id)
        assert recovered_head is not None and recovered_head["attachments"] == legacy_att

        # Valid successor completes cleanly and leaves no pending queue items.
        assert reopened_store.release_active_turn(sid, second_id)
        reopened_store.update_turn(sid, second_id, status="completed")
        assert reopened_store.claim_next_queued_turn(sid, host_claim_id=host_claim_id) is None

        # Negative guard: arbitrary failed turns without an execution fence are not fabricated.
        other_turn, _ = reopened_store.create_queued_turn(
            sid,
            client_turn_id="other-arbitrary-fail",
            message="arbitrary failure",
            origin="web",
        )
        other_id = str(other_turn["turn_id"])
        reopened_store._event_path(sid, other_id).unlink()
        reopened_store.update_turn(
            sid,
            other_id,
            status="failed",
            error_code="runtime_error",
            error="arbitrary failure message",
        )
        reopened_runtime.recover_exited_turn(sid, other_id)
        assert reopened_store.events_after(sid, other_id, None) == []
    finally:
        server.shutdown()
        serving.join(timeout=5)
        server.server_close()
        reopened_runtime.close()


def test_reorder_queued_turns_persists_fifo_claim_order_and_rejects_conflicts(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path / "chat")
    session = store.create_session(
        goal_id="g-reorder",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-reorder",
    )
    sid = str(session["session_id"])

    active, _ = store.create_queued_turn(sid, client_turn_id="active", message="running", origin="web")
    active_id = str(active["turn_id"])
    claimed_active = store.claim_next_queued_turn(sid, host_claim_id="claim-active")
    assert claimed_active is not None and claimed_active["turn_id"] == active_id

    first, _ = store.create_queued_turn(sid, client_turn_id="q1", message="first", origin="web")
    second, _ = store.create_queued_turn(sid, client_turn_id="q2", message="second", origin="web")
    third, _ = store.create_queued_turn(sid, client_turn_id="q3", message="third", origin="web")
    id1, id2, id3 = str(first["turn_id"]), str(second["turn_id"]), str(third["turn_id"])
    assert [row["turn_id"] for row in store.queued_turns(sid)] == [id1, id2, id3]

    # Reorder [id3, id1, id2]; verify queued_turns and claim_next_queued_turn honor it.
    res = store.reorder_queued_turns(sid, {"turn_ids": [id3, id1, id2]})
    assert res == {"session_id": sid, "turn_ids": [id3, id1, id2]}
    assert [row["turn_id"] for row in store.queued_turns(sid)] == [id3, id1, id2]

    # A newly enqueued turn lands after the reordered prefix.
    fourth, _ = store.create_queued_turn(sid, client_turn_id="q4", message="fourth", origin="web")
    id4 = str(fourth["turn_id"])
    assert [row["turn_id"] for row in store.queued_turns(sid)] == [id3, id1, id2, id4]

    # Partial reorder request keeps concurrently arrived trailing turns at the tail.
    res2 = store.reorder_queued_turns(sid, {"turn_ids": [id2, id3, id1]})
    assert res2 == {"session_id": sid, "turn_ids": [id2, id3, id1, id4]}

    # Invalid payloads raise ValueError; already-started turn raises RuntimeError.
    with pytest.raises(ValueError):
        store.reorder_queued_turns(sid, {"turn_ids": [id2, id2]})
    with pytest.raises(RuntimeError, match="queue_turn_already_started"):
        store.reorder_queued_turns(sid, {"turn_ids": [active_id, id2]})

    # Finish active turn and verify claim_next_queued_turn pops id2 first.
    assert store.release_active_turn(sid, active_id)
    store.update_turn(sid, active_id, status="completed")
    next_claimed = store.claim_next_queued_turn(sid, host_claim_id="claim-next")
    assert next_claimed is not None and next_claimed["turn_id"] == id2
    assert [row["turn_id"] for row in store.queued_turns(sid)] == [id3, id1, id4]


def test_http_queue_reorder_endpoint_roundtrips_and_enforces_errors(tmp_path: Path) -> None:
    from urllib.error import HTTPError

    runtime_root = tmp_path / "chat"
    store = ChatSessionStore(runtime_root)
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    session = store.create_session(
        goal_id="g-http-reorder",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-http-reorder",
    )
    sid = str(session["session_id"])
    active, _ = store.create_queued_turn(sid, client_turn_id="a1", message="active", origin="web")
    active_id = str(active["turn_id"])
    assert store.claim_next_queued_turn(sid, host_claim_id="claim-a1") is not None
    q1, _ = store.create_queued_turn(sid, client_turn_id="q1", message="first", origin="web")
    q2, _ = store.create_queued_turn(sid, client_turn_id="q2", message="second", origin="web")
    id1, id2 = str(q1["turn_id"]), str(q2["turn_id"])

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store = store
    server.runtime_controller = runtime
    server.verbose = False
    server.runtime_root = runtime_root
    server.registry_path = runtime_root / "registry.json"
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    base = f"http://127.0.0.1:{server.server_port}/api/chat/sessions/{sid}/queue"
    try:
        req = Request(
            f"{base}/reorder",
            data=json.dumps({"turn_ids": [id2, id1]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=5) as resp:
            assert resp.status == 200
            body = json.loads(resp.read().decode("utf-8"))
            assert body == {"ok": True, "session_id": sid, "turn_ids": [id2, id1]}
        assert [row["turn_id"] for row in store.queued_turns(sid, strict=True, include_reserved=True)] == [id2, id1]

        bad_req = Request(
            f"{base}/reorder",
            data=json.dumps({"turn_ids": [id1, id1]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(HTTPError) as bad_exc:
            urlopen(bad_req, timeout=5)
        assert bad_exc.value.code == 400

        conflict_req = Request(
            f"{base}/reorder",
            data=json.dumps({"turn_ids": [active_id, id1]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(HTTPError) as conflict_exc:
            urlopen(conflict_req, timeout=5)
        assert conflict_exc.value.code == 409
    finally:
        server.shutdown()
        serving.join(timeout=5)
        server.server_close()
        runtime.close()
