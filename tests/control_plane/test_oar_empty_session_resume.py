"""Fail-closed recovery for zero-prompt OAR sessions omitted from ACP listing."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

import loopx.chat.oar_chat_adapter as oar_adapter
import loopx.chat.session_open as session_open
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.coordination import PROJECT_CONTEXT_VERSION
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.hosts.oar_client import OarHostError, _decode_error


class _ResumeCwdClient:
    def __init__(self, reason: str | None = "not_listed", *, fail_once: bool = True) -> None:
        self.reason = reason
        self.fail_once = fail_once
        self.failed = False
        self.opens: list[dict[str, object]] = []
        self.prompts: list[dict[str, object]] = []
        self.closed: list[str] = []
        self._native_ids: dict[str, str] = {}

    def open_session(self, params: dict[str, object], **_kwargs: object) -> dict[str, object]:
        self.opens.append(dict(params))
        if params.get("resume") and (not self.fail_once or not self.failed):
            self.failed = True
            raise OarHostError(
                "oar_resume_cwd_mismatch",
                "cannot confirm the saved directory",
                failure_kind="session_missing",
                reason=self.reason,
            )
        number = len(self.opens)
        native_id = str(params.get("resume") or f"fresh-native-{number}")
        key = f"oar-key-{number}"
        self._native_ids[key] = native_id
        return {
            "session_key": key,
            "native_session_id": native_id,
            "model": params.get("model") or "fixture-model",
            "effort": params.get("effort") or "high",
        }

    def prompt_stream(
        self,
        params: Any,
        *,
        on_event: Any,
        timeout: float | None = None,
        launch_guard: Any = None,
    ) -> dict[str, object]:
        resolved = params() if callable(params) else dict(params)
        self.prompts.append(dict(resolved))
        key = str(resolved.get("sessionKey") or "")
        native_id = self._native_ids[key]
        on_event({"kind": "turn_started", "sessionId": native_id, "agentPath": []})
        on_event({
            "kind": "text_delta", "sessionId": native_id, "agentPath": [], "text": "Recovered reply.",
        })
        return {
            "kind": "ended",
            "outcome": {"kind": "completed"},
            "text": "Recovered reply.",
            "native_session_id": native_id,
        }

    def session_telemetry(self, session_key: str, **_kwargs: object) -> dict[str, object]:
        return {"session_key": session_key, "status": {"kind": "idle"}}

    def close_session(self, session_key: str, **_kwargs: object) -> None:
        self.closed.append(session_key)


@pytest.fixture
def empty_resume_runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    executable = bin_dir / "agy"
    executable.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))

    store = ChatSessionStore(tmp_path / "runtime")
    registry_path = tmp_path / "registry.json"
    registry_path.write_text('{"schema_version":"0.1","goals":[]}\n')
    runtime = ChatRuntimeController(
        store=store, codex_bin="unavailable-fixture-codex", registry_path=registry_path,
    )
    # These focused tests use a synthetic managed identity; registration is
    # covered by the existing managed-agent suite.
    monkeypatch.setattr(session_open, "require_managed_agent_session", lambda *_a, **_k: None)
    yield store, runtime, work_dir
    runtime.close()


def _create_session(store: ChatSessionStore, work_dir: Path, *, thread_id: str = "old-empty-thread"):
    session = store.create_session(
        goal_id="goal-empty-resume",
        agent_id="agy-cli",
        adapter_kind="oar_runtime",
        upstream_thread_id=thread_id,
        channel_id="agent.agent-empty-resume",
        managed_agent_id="agent-empty-resume",
        managed_workspace_path=str(work_dir),
        requested_agent_model_id="fixture-model",
        requested_agent_reasoning_effort="high",
    )
    return store.update_session(
        session["session_id"], coordination_context_version=PROJECT_CONTEXT_VERSION,
    )


def _admit_turn(store: ChatSessionStore, session: dict[str, Any], client_turn_id: str) -> dict[str, Any]:
    turn, _ = store.create_turn(
        session["session_id"], client_turn_id=client_turn_id, message="Advance one round",
    )
    store.update_session(
        session["session_id"], status="busy", active_turn_id=turn["turn_id"], last_error_code=None,
    )
    return turn


def _finish_prior_turn(
    store: ChatSessionStore, session: dict[str, Any], turn: dict[str, Any], evidence: str,
) -> None:
    sid, turn_id = session["session_id"], turn["turn_id"]
    store.update_turn(sid, turn_id, status="running")
    if evidence == "completed":
        store.update_turn(
            sid, turn_id, status="completed", completed_at="2026-12-20T00:00:00Z",
            response={"message": "Prior upstream answer"},
        )
        store.append_message(sid, role="agent", text="Prior upstream answer", turn_id=turn_id)
    elif evidence == "assistant":
        store.update_turn(
            sid, turn_id, status="failed", error_code="resume_failed", error="restore failed",
            completed_at="2026-12-20T00:00:00Z",
        )
        store.append_message(sid, role="error", text="restore failed", turn_id=turn_id)
        store.append_message(sid, role="agent", text="Earlier partial answer", turn_id=turn_id)
    elif evidence == "upstream_turn":
        store.update_turn(
            sid, turn_id, status="failed", error_code="runtime_error", error="lost worker",
            upstream_turn_id="upstream-turn-already-started",
            first_event_at="2026-12-20T00:00:00Z",
            completed_at="2026-12-20T00:00:01Z",
        )
    else:  # pragma: no cover - test programming error
        raise AssertionError(evidence)
    store.release_active_turn(sid, turn_id)


def test_not_listed_empty_oar_session_reopens_fresh_thread_and_resumes_it_next_time(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    # Turn 1 failed while preparing the adapter: no start/upstream/event proof,
    # but Core did persist its user request and a role=error failure notice.
    first = _admit_turn(store, session, "turn-1-pre-prompt-failure")
    store.update_turn(
        sid, first["turn_id"], status="failed", error_code="resume_failed",
        error="The previous Agent conversation could not be restored.",
        completed_at="2026-12-20T00:00:00Z",
    )
    store.append_message(
        sid, role="error", text="The previous Agent conversation could not be restored.",
        turn_id=first["turn_id"],
    )
    store.release_active_turn(sid, first["turn_id"])
    accepted = _admit_turn(store, store.load_session(sid), "turn-after-empty-resume")
    client = _ResumeCwdClient("not_listed")
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    start_calls: list[dict[str, Any]] = []
    original_start = runtime._start_adapter

    def record_start(**kwargs: Any):
        start_calls.append(dict(kwargs))
        return original_start(**kwargs)

    monkeypatch.setattr(runtime, "_start_adapter", record_start)
    adapter = runtime._ensure_adapter_locked(
        session, work_dir=work_dir, objective="Advance", accepted_turn_id=accepted["turn_id"],
    )

    assert [row.get("resume") for row in client.opens[:2]] == ["old-empty-thread", None]
    assert client.opens[0]["cwd"] == client.opens[1]["cwd"] == str(work_dir)
    assert client.opens[0]["permissionMode"] == client.opens[1]["permissionMode"] == "unrestricted_explicit"
    assert client.opens[0]["model"] == client.opens[1]["model"] == "fixture-model"
    assert client.opens[0]["effort"] == client.opens[1]["effort"] == "high"
    assert len(start_calls) == 2
    assert all(call["managed_agent_id"] == "agent-empty-resume" for call in start_calls)
    assert all(call["oar_permission_mode"] == "unrestricted_explicit" for call in start_calls)
    assert all(call["agent_config"]["model"] == "fixture-model" for call in start_calls)
    assert all(call["agent_config"]["reasoning_effort"] == "high" for call in start_calls)

    saved = store.load_session(sid)
    new_thread = adapter.upstream_thread_id
    assert new_thread != "old-empty-thread"
    assert saved["upstream_thread_id"] == new_thread
    assert saved["last_error_code"] is None
    assert saved["active_turn_id"] == accepted["turn_id"]

    response = adapter.start_turn("Advance one round")
    assert response["message"] == "Recovered reply."
    prompt_key = str(client.prompts[-1]["sessionKey"])
    assert client._native_ids[prompt_key] == new_thread

    # A later cold restore must resume the replacement, not the discarded id.
    runtime.adapters.pop(sid, None)
    adapter.close_session()
    restored = runtime._ensure_adapter_locked(
        store.load_session(sid), work_dir=work_dir, objective="Advance again",
        accepted_turn_id=accepted["turn_id"],
    )
    assert client.opens[-1]["resume"] == new_thread
    assert restored.upstream_thread_id == new_thread
    assert store.load_session(sid)["upstream_thread_id"] == new_thread


def _fail_first_turn_before_upstream(
    store: ChatSessionStore,
    session: dict[str, Any],
    turn: dict[str, Any],
    *,
    case: str,
) -> None:
    sid, turn_id = session["session_id"], turn["turn_id"]
    if case == "native_preparation":
        store.append_event(sid, turn_id, kind="agent.phase", payload={"phase": "native_loopx_preparation"})
        store.append_event(sid, turn_id, kind="turn.failed", payload={"error_code": "resume_failed"})
    elif case == "missing_events":
        event_path = store._session_dir(sid) / "turns" / f"{turn_id}.events.jsonl"
        event_path.unlink(missing_ok=True)
    else:
        store.append_event(sid, turn_id, kind="agent.phase", payload={
            "phase": "manager_context", "label": "Reading Goal context",
        })
        if case != "interrupted":
            store.append_event(sid, turn_id, kind="manager.context", payload={
                "schema_version": "manager_turn_context_v1",
            })
        if case == "turn_started":
            # Deliberately leave turn.upstream_turn_id null: the event evidence
            # alone must be enough to refuse a silent thread replacement.
            store.append_event(sid, turn_id, kind="turn.started", payload={
                "upstream_turn_id": "provider-turn-from-event",
            })
        if case != "interrupted":
            store.append_event(sid, turn_id, kind="turn.failed", payload={
                "error_code": "resume_failed", "message": "early Core failure",
            })
    status = "interrupted" if case == "interrupted" else "failed"
    store.update_turn(
        sid, turn_id, status=status,
        started_at="2026-12-20T00:00:00Z",
        first_event_at="2026-12-20T00:00:00Z",
        completed_at="2026-12-20T00:00:01Z",
        error_code="resume_failed", error="early Core failure",
    )
    store.release_active_turn(sid, turn_id)


@pytest.mark.parametrize("case", ["core_events", "native_preparation"])
def test_started_failed_turn_with_strict_core_preparation_events_still_recovers(
    case,
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.chat.oar_resume_recovery import has_prior_upstream_activity

    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    first = _admit_turn(store, session, "turn-1-manager-context-crash")
    _fail_first_turn_before_upstream(store, session, first, case=case)
    assert has_prior_upstream_activity(store, sid) is False

    accepted = _admit_turn(store, store.load_session(sid), "turn-2-after-context-crash")
    assert has_prior_upstream_activity(
        store, sid, excluded_turn_id=accepted["turn_id"],
    ) is False
    client = _ResumeCwdClient("not_listed")
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    adapter = runtime._ensure_adapter_locked(
        store.load_session(sid), work_dir=work_dir, objective="Advance",
        accepted_turn_id=accepted["turn_id"],
    )

    assert [row.get("resume") for row in client.opens[:2]] == ["old-empty-thread", None]
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] == adapter.upstream_thread_id != "old-empty-thread"
    assert saved["last_error_code"] is None


@pytest.mark.parametrize("case", ["missing_events", "turn_started", "interrupted"])
def test_started_turn_without_complete_pre_delivery_proof_fails_closed(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    from loopx.chat.oar_resume_recovery import has_prior_upstream_activity

    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    first = _admit_turn(store, session, f"turn-1-{case}")
    _fail_first_turn_before_upstream(store, session, first, case=case)
    assert has_prior_upstream_activity(store, sid) is True

    accepted = _admit_turn(store, store.load_session(sid), f"turn-2-{case}")
    client = _ResumeCwdClient("not_listed", fail_once=False)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    with pytest.raises(CodexChatAgentError) as exc_info:
        runtime._ensure_adapter_locked(
            store.load_session(sid), work_dir=work_dir, objective="Advance",
            accepted_turn_id=accepted["turn_id"],
        )

    assert exc_info.value.error_code == "resume_failed"
    assert exc_info.value.gate and exc_info.value.gate["error_code"] == "oar_resume_cwd_unlisted"
    assert len(client.opens) == 1 and client.opens[0]["resume"] == "old-empty-thread"
    assert store.load_session(sid)["upstream_thread_id"] == "old-empty-thread"


@pytest.mark.parametrize("evidence", ["completed", "assistant", "upstream_turn"])
def test_not_listed_with_prior_upstream_activity_fails_closed(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch, evidence: str,
) -> None:
    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    prior = _admit_turn(store, session, "prior-turn")
    _finish_prior_turn(store, session, prior, evidence)
    accepted = _admit_turn(store, store.load_session(sid), "later-turn")
    client = _ResumeCwdClient("not_listed", fail_once=False)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    with pytest.raises(CodexChatAgentError) as exc_info:
        runtime._ensure_adapter_locked(
            store.load_session(sid), work_dir=work_dir, objective="Advance",
            accepted_turn_id=accepted["turn_id"],
        )

    assert exc_info.value.error_code == "resume_failed"
    assert "Handoff" in str(exc_info.value)
    assert len(client.opens) == 1 and client.opens[0]["resume"] == "old-empty-thread"
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] == "old-empty-thread"
    assert saved["last_error_code"] == "resume_failed"
    assert sid not in runtime.adapters


@pytest.mark.parametrize("case", ["earlier-reply", "late-reply", "missing-id", "original-id"])
def test_manual_resume_refuses_unproven_replacement(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch, case: str,
) -> None:
    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    client = _ResumeCwdClient()
    open_session = client.open_session

    def add_reply() -> None:
        store.append_message(sid, role="agent", text="Earlier answer")

    def handshake(params, **kwargs):
        opened = open_session(params, **kwargs)
        if case == "late-reply":
            add_reply()
        elif case == "missing-id":
            opened.pop("native_session_id")
        elif case == "original-id":
            opened["native_session_id"] = session["upstream_thread_id"]
        return opened

    if case == "earlier-reply":
        add_reply()
    monkeypatch.setattr(client, "open_session", handshake)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)
    with pytest.raises(CodexChatAgentError, match="Handoff") as caught:
        runtime._ensure_adapter_locked(session, work_dir=work_dir, objective="Resume")

    assert caught.value.error_code == "resume_failed"
    assert len(client.opens) == (1 if case == "earlier-reply" else 2)
    assert store.load_session(sid)["upstream_thread_id"] == "old-empty-thread"
    if case in {"earlier-reply", "late-reply"}:
        assert store.messages(sid)[-1]["text"] == "Earlier answer"
    assert sid not in runtime.adapters
    assert not client.prompts


@pytest.mark.parametrize("reason", ["other_cwd", None])
def test_directory_mismatch_never_resets_even_for_empty_session(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch, reason: str | None,
) -> None:
    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    accepted = _admit_turn(store, session, "empty-other-cwd")
    client = _ResumeCwdClient(reason, fail_once=False)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    with pytest.raises(CodexChatAgentError) as exc_info:
        runtime._ensure_adapter_locked(
            session, work_dir=work_dir, objective="Advance", accepted_turn_id=accepted["turn_id"],
        )

    assert exc_info.value.error_code == "resume_failed"
    assert "Handoff" in str(exc_info.value)
    assert exc_info.value.gate and exc_info.value.gate.get("resume_cwd_reason") == reason
    assert len(client.opens) == 1 and "resume" in client.opens[0]
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] == "old-empty-thread"
    assert saved["last_error_code"] == "resume_failed"


def test_existing_context_provenance_blocks_empty_ledger_reset(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    store.update_session(
        sid,
        upstream_context_history=[{
            "thread_id": "earlier-native-thread", "manager_context_version": None,
        }],
    )
    accepted = _admit_turn(store, store.load_session(sid), "provenance-turn")
    client = _ResumeCwdClient("not_listed", fail_once=False)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    with pytest.raises(CodexChatAgentError, match="Handoff"):
        runtime._ensure_adapter_locked(
            store.load_session(sid), work_dir=work_dir, objective="Advance",
            accepted_turn_id=accepted["turn_id"],
        )

    assert len(client.opens) == 1 and client.opens[0]["resume"] == "old-empty-thread"
    assert store.load_session(sid)["upstream_thread_id"] == "old-empty-thread"


@pytest.mark.parametrize("shape", ["top_level", "alias", "details"])
def test_oar_client_decodes_typed_resume_cwd_reason(shape: str) -> None:
    error: dict[str, object] = {
        "code": "oar_resume_cwd_mismatch", "message": "cannot confirm",
    }
    if shape == "top_level":
        error["reason"] = "not_listed"
    elif shape == "alias":
        error["resume_cwd_reason"] = "other_cwd"
    else:
        error["details"] = {"reason": "cwd_unreported"}

    decoded = _decode_error({"ok": False, "error": error})

    expected = {"top_level": "not_listed", "alias": "other_cwd", "details": "cwd_unreported"}
    assert decoded.resume_cwd_reason == decoded.reason == expected[shape]


def test_conflicting_or_unrelated_reason_cannot_replace_a_thread() -> None:
    error = _decode_error({"error": {
        "code": "oar_resume_cwd_unlisted", "reason": "not_listed", "details": {"reason": "other_cwd"},
    }})
    assert session_open._oar_resume_cwd_failure(error) == (True, "listing_unavailable")
    unrelated = OarHostError("oar_session_not_found", "not_listed", reason="not_listed")
    assert session_open._oar_resume_cwd_failure(unrelated) == (False, None)


def test_oar_client_decodes_saved_and_requested_cwd_paths() -> None:
    decoded = _decode_error({"ok": False, "error": {
        "code": "oar_resume_cwd_mismatch",
        "message": "saved elsewhere",
        "reason": "other_cwd",
        "saved_cwd": "/repo/original",
        "requested_cwd": "/repo/worktree",
    }})
    assert decoded.saved_cwd == "/repo/original"
    assert decoded.requested_cwd == "/repo/worktree"

    conflicting = _decode_error({"ok": False, "error": {
        "code": "oar_resume_cwd_mismatch",
        "message": "saved elsewhere",
        "reason": "other_cwd",
        "saved_cwd": "/repo/a",
        "details": {"savedCwd": "/repo/b"},
    }})
    assert conflicting.saved_cwd is None


def test_other_cwd_with_saved_cwd_stays_fail_closed_for_explicit_handoff(
    empty_resume_runtime, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, runtime, work_dir = empty_resume_runtime
    prior_workspace = tmp_path / "prior-workspace"
    prior_workspace.mkdir()
    session = _create_session(store, work_dir)
    sid = session["session_id"]

    class _OtherCwdClient(_ResumeCwdClient):
        def open_session(self, params: dict[str, object], **_kwargs: object) -> dict[str, object]:
            self.opens.append(dict(params))
            raise OarHostError(
                "oar_resume_cwd_mismatch",
                "session lives in prior workspace",
                failure_kind="session_missing",
                reason="other_cwd",
                saved_cwd=str(prior_workspace),
                requested_cwd=str(params.get("cwd")),
            )

    client = _OtherCwdClient("other_cwd", fail_once=False)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)
    with pytest.raises(CodexChatAgentError, match="Handoff") as caught:
        runtime._ensure_adapter_locked(store.load_session(sid), work_dir=work_dir, objective="Resume")
    assert caught.value.error_code == "resume_failed"
    assert caught.value.gate and caught.value.gate["error_code"] == "oar_resume_cwd_mismatch"
    assert caught.value.gate["resume_cwd_reason"] == "other_cwd"
    assert len(client.opens) == 1 and client.opens[0].get("resume") == "old-empty-thread"
    saved = store.load_session(sid)
    assert saved["upstream_thread_id"] == "old-empty-thread"
    assert saved["last_error_code"] == "resume_failed"


def test_unverified_resume_cwd_surfaces_typed_code_and_projects_legacy_error_rows(
    empty_resume_runtime, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.native_chat.turn_feedback import project_native_turn_feedback

    store, runtime, work_dir = empty_resume_runtime
    session = _create_session(store, work_dir)
    sid = session["session_id"]
    accepted = _admit_turn(store, session, "unverified-turn")
    client = _ResumeCwdClient("listing_unavailable", fail_once=False)
    monkeypatch.setattr(oar_adapter, "default_oar_client", lambda: client)

    with pytest.raises(CodexChatAgentError) as exc_info:
        runtime._ensure_adapter_locked(
            store.load_session(sid), work_dir=work_dir, objective="Advance",
            accepted_turn_id=accepted["turn_id"],
        )
    assert exc_info.value.error_code == "resume_failed"
    assert exc_info.value.gate and exc_info.value.gate["error_code"] == "oar_resume_cwd_unverified"
    assert exc_info.value.gate["resume_cwd_reason"] == "listing_unavailable"

    # _fail_turn persists error_code directly on role="error" messages.
    runtime._fail_turn(
        sid, accepted["turn_id"], exc_info.value.error_code, str(exc_info.value),
        status="failed", gate=exc_info.value.gate, expected_statuses={"queued"},
    )
    persisted = store.messages(sid)[-1]
    assert persisted["role"] == "error" and persisted["error_code"] == "oar_resume_cwd_unverified"

    assert store.load_turn(sid, accepted["turn_id"])["error_code"] == "resume_failed"
    assert store.load_session(sid)["last_error_code"] == "resume_failed"

    # Old messages used the same sentence for all three cases. History must
    # never synthesize a mismatch or disallow a retry based on that prose.
    legacy = store.append_message(
        sid, role="error", text=session_open.OAR_RESUME_CWD_FAIL_CLOSED_MESSAGE, turn_id="legacy-turn-1",
    )
    assert "error_code" not in legacy
    projected = project_native_turn_feedback([legacy], sid, store=store)
    assert projected == [legacy]
