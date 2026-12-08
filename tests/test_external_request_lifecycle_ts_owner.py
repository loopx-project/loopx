"""Real TS effect_runtime + ChatExternalConversations parity tests.

Verifies the three runtime contract defects surfaced during PR #9286 (missing
legacy `origin`/`command`/`source_created_at`, explicit `None` in optional keys
like `selection_order`/`context_recovery_history`/`origin`, and delivery receipt
/ recovery disposition routing through the TypeScript control-plane owner).
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.external_conversations import (
    ChatExternalConversations,
    _safe_history_list,
    _safe_origin,
)
from loopx.control_plane import effect_runtime


def _make_external(tmp_path: Path) -> tuple[ChatExternalConversations, list[tuple[str, dict]]]:
    calls: list[tuple[str, dict]] = []
    store = SimpleNamespace(
        root=tmp_path / "chat",
        load_turn=lambda sid, tid: {"status": "running"} if tid == "t-running" else {"status": "completed"},
        load_session=lambda sid: {"session_id": sid, "status": "active"},
    )
    bindings = SimpleNamespace(
        controller=None,
        resolve=lambda **kwargs: {"binding": {"binding_id": kwargs["binding_id"]}},
        resolve_agent_target=lambda selected, target: calls.append(("resolve_agent_target", {"target": target})),
    )
    project_contexts = SimpleNamespace(
        conversation_bindings=bindings,
        session_context=lambda session: {"project": str(tmp_path), "objective": "obj"},
    )
    controller = SimpleNamespace(
        store=store,
        project_contexts=project_contexts,
        resume_session_queue=lambda **kwargs: calls.append(("resume_session_queue", kwargs)),
    )
    ext = ChatExternalConversations(controller)
    ext.root.mkdir(parents=True, exist_ok=True)
    return ext, calls


def test_ts_effect_runtime_external_request_lifecycle_roundtrip() -> None:
    order = effect_runtime.effect_runtime_result(
        "collaboration.conversation.external_request_lifecycle",
        {
            "operation": "next_selection_order",
            "binding_id": "b-1",
            "source_ref": "src-1",
            "rows": [
                {"binding_id": "b-1", "source_ref": "src-1", "selection_order": None},
                {"binding_id": "b-1", "source_ref": "src-1", "selection_order": 2},
            ],
        },
    )
    assert order == {"selection_order": 3}

    norm = effect_runtime.effect_runtime_result(
        "collaboration.conversation.external_request_lifecycle",
        {
            "operation": "normalize_legacy_fields",
            "row": {"request_ref": "a" * 24, "created_at": "2026-11-10T00:00:00Z", "origin": None},
        },
    )
    assert norm["origin"] == "lark"
    assert norm["command"] is None
    assert norm["source_created_at"] == "2026-11-10T00:00:00Z"
    assert norm["context_recovery_history"] == []


def test_safe_helpers_preserve_explicit_values_and_guard_none() -> None:
    assert _safe_origin({}) == "lark"
    assert _safe_origin({"origin": None}) == "lark"
    assert _safe_origin({"origin": "   "}) == "lark"
    assert _safe_origin({"origin": "workbench"}) == "workbench"
    assert _safe_history_list({}) == []
    assert _safe_history_list({"context_recovery_history": None}) == []
    assert _safe_history_list({"context_recovery_history": [{"v": 1}]}) == [{"v": 1}]


def test_record_delivery_uses_ts_owner_and_preserves_explicit_nulls(tmp_path: Path) -> None:
    ext, _ = _make_external(tmp_path)
    ref = "a" * 24
    path = ext.root / f"{ref}.json"
    path.write_text(
        json.dumps(
            {
                "request_ref": ref,
                "binding_id": "b-1",
                "status": "accepted",
                "session_id": "s-1",
                "turn_id": "t-1",
                "origin": None,
                "native_result_recovery": {
                    "turn_id": "t-1",
                    "message_text": "done",
                    "delivery_verified": False,
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="delivery correlation changed"):
        ext.record_delivery(ref, session_id="s-1", turn_id="t-other", message_text="done")

    ext.record_delivery(ref, session_id="s-1", turn_id="t-1", message_text="done")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["delivery_verified"] is True
    assert saved["origin"] is None
    assert saved["native_result_recovery"]["delivery_verified"] is True


def test_recover_handles_legacy_prepared_journal_missing_origin_and_command(tmp_path: Path) -> None:
    ext, calls = _make_external(tmp_path)
    admitted: list[dict] = []
    ext.admit = lambda **kwargs: admitted.append(kwargs)  # type: ignore[method-assign]

    # Legacy prepared journal omitting `origin` and `command`.
    prep_ref = "b" * 24
    (ext.root / f"{prep_ref}.json").write_text(
        json.dumps(
            {
                "request_ref": prep_ref,
                "binding_id": "b-1",
                "source": {"source_ref": "chat-1"},
                "status": "prepared",
                "message": "ping",
                "created_at": "2026-11-10T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    # Accepted running turn resumes queue via TS recovery_disposition.
    acc_ref = "c" * 24
    (ext.root / f"{acc_ref}.json").write_text(
        json.dumps(
            {
                "request_ref": acc_ref,
                "binding_id": "b-1",
                "source": {"source_ref": "chat-1"},
                "status": "accepted",
                "session_id": "s-9",
                "turn_id": "t-running",
                "message": "work",
                "created_at": "2026-12-06T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    ext.recover(request_ref=prep_ref)
    assert len(admitted) == 1
    assert admitted[0]["origin"] == "lark"
    assert admitted[0]["command"] is None

    ext.recover(request_ref=acc_ref)
    assert calls == [
        ("resume_session_queue", {"session_id": "s-9", "work_dir": str(tmp_path), "objective": "obj"})
    ]
