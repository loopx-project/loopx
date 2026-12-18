"""Restart reattach and graceful shutdown helpers for Ark Managed Agent chat turns."""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path
import signal
import threading
import time
from typing import Any

from ..chat_agent import CodexChatAgentError, CodexChatTimeoutError
from ..chat_store import ChatSessionStore, utc_now
from ..file_lock import LockAcquireTimeoutError, try_exclusive_file_lock


def install_sigterm_shutdown_handler(server: Any) -> Any:
    """Install a SIGTERM handler that triggers ``server.shutdown()`` cleanly on the main thread."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "SIGTERM"):
        return None

    def _handle_sigterm(_signum: int, _frame: object) -> None:
        threading.Thread(target=server.shutdown, name="loopx-chat-sigterm", daemon=True).start()

    return signal.signal(signal.SIGTERM, _handle_sigterm)


def restore_sigterm_shutdown_handler(previous_handler: Any) -> None:
    """Restore a previously installed SIGTERM handler on the main thread."""
    if previous_handler is not None and threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, previous_handler)


def drain_active_turns_on_shutdown(controller: Any) -> None:
    """Wait up to ``LOOPX_CHAT_SHUTDOWN_DRAIN_SECONDS`` (max 300s) for active turns on shutdown."""
    raw_drain = str(os.environ.get("LOOPX_CHAT_SHUTDOWN_DRAIN_SECONDS") or "").strip()
    if not raw_drain:
        return
    try:
        drain_seconds = max(0.0, min(float(raw_drain), 300.0))
    except ValueError:
        return
    if drain_seconds <= 0:
        return
    deadline = time.monotonic() + drain_seconds
    with controller.lock:
        pending = list(controller.turn_done_events.values())
    for done in pending:
        rem = deadline - time.monotonic()
        if rem <= 0:
            break
        done.wait(timeout=rem)


def run_server_with_ark_ma_lifecycle(server: Any, start_services: Any) -> None:
    """Run a LoopX Chat server with SIGTERM handling, startup reattach, and shutdown drain."""
    prev_sigterm = install_sigterm_shutdown_handler(server)
    try:
        start_services()
        recover_active_ark_ma_sessions_on_startup(server.chat_store, server.runtime_controller)
        server.serve_forever()
    except KeyboardInterrupt:
        print("Stopping LoopX Chat", flush=True)
    finally:
        drain_active_turns_on_shutdown(server.runtime_controller)
        restore_sigterm_shutdown_handler(prev_sigterm)
        server.server_close()


def recover_active_ark_ma_sessions_on_startup(
    store: ChatSessionStore,
    controller: Any,
) -> list[str]:
    """Reattach in-flight Ark Managed Agent turns immediately after Core restart."""
    recovered: list[str] = []
    for _, session in store.iter_session_metadata():
        if session.get("adapter_kind") != "ark_managed_agent":
            continue
        active_turn_id = session.get("active_turn_id")
        session_id = str(session.get("session_id") or "").strip()
        if not session_id or not isinstance(active_turn_id, str) or not active_turn_id.strip():
            continue
        try:
            controller.recover_exited_turn(session_id, active_turn_id)
            recovered.append(session_id)
        except Exception:  # noqa: BLE001 - startup sweep must stay fail-open per session.
            continue
    return recovered


def ark_ma_reattach_target(
    controller: Any,
    session: Mapping[str, Any] | None,
    turn: Mapping[str, Any] | None,
) -> tuple[str, Path] | None:
    """Return ``(anchor_event_id, work_dir)`` when an Ark MA turn can reattach after restart."""
    if not session or not turn:
        return None
    if session.get("adapter_kind") != "ark_managed_agent":
        return None
    if turn.get("status") not in {"starting", "running"}:
        return None
    if turn.get("loopx_request") is not None:
        return None
    from .ark_ma_chat_adapter import ark_ma_chat_readiness, parse_ark_ma_upstream_turn_id

    parsed = parse_ark_ma_upstream_turn_id(turn.get("upstream_turn_id"))
    if parsed is None:
        return None
    upstream_session_id, anchor_event_id = parsed
    bound_upstream = str(session.get("upstream_thread_id") or "").strip()
    if not bound_upstream or upstream_session_id != bound_upstream:
        return None
    raw_managed_agent = session.get("managed_agent_id")
    managed_agent_id = str(raw_managed_agent).strip() if isinstance(raw_managed_agent, str) and raw_managed_agent.strip() else None
    readiness = ark_ma_chat_readiness(
        runtime_root=controller.coordination_runtime_root,
        managed_agent_id=managed_agent_id,
    )
    if not readiness.get("available") or readiness.get("transport") != "http":
        return None
    raw_workspace = str(session.get("managed_workspace_path") or "").strip()
    work_dir = Path(raw_workspace) if raw_workspace else None
    if managed_agent_id is not None:
        if work_dir is None or not work_dir.exists():
            return None
        if controller.registry_path is not None:
            from ..capabilities.native_chat.steward_managed_mode import (
                require_managed_agent_session,
            )

            try:
                require_managed_agent_session(controller, session, work_dir)
            except (KeyError, OSError, ValueError):
                return None
        return anchor_event_id, work_dir
    if work_dir is None or not work_dir.exists():
        if controller.registry_path is not None and session.get("goal_id"):
            try:
                from ..agent_registry import load_goal_from_registry

                goal = load_goal_from_registry(controller.registry_path, str(session["goal_id"]))
                candidate = str((goal or {}).get("repo") or "").strip()
                if candidate and Path(candidate).exists():
                    work_dir = Path(candidate)
            except Exception:
                work_dir = None
    if work_dir is None or not work_dir.exists():
        return None
    return anchor_event_id, work_dir


def start_ark_ma_reattach_worker(
    controller: Any,
    *,
    session_id: str,
    turn_id: str,
    anchor_event_id: str,
    work_dir: Path,
    event_buffer_cls: Any,
) -> bool:
    """Start a background worker thread to reattach an in-flight Ark MA turn."""
    key = (session_id, turn_id)
    with controller.lock:
        existing = controller.turn_done_events.get(key)
        if existing is not None and not existing.is_set():
            return False
        done_event = threading.Event()
        controller.turn_done_events[key] = done_event
    worker = threading.Thread(
        target=run_ark_ma_reattach,
        kwargs={
            "controller": controller,
            "session_id": session_id,
            "turn_id": turn_id,
            "anchor_event_id": anchor_event_id,
            "work_dir": work_dir,
            "done_event": done_event,
            "event_buffer_cls": event_buffer_cls,
        },
        name=f"loopx-ark-ma-reattach-{turn_id[:8]}",
        daemon=True,
    )
    worker.start()
    return True


def run_ark_ma_reattach(
    *,
    controller: Any,
    session_id: str,
    turn_id: str,
    anchor_event_id: str,
    work_dir: Path,
    done_event: threading.Event,
    event_buffer_cls: Any,
) -> None:
    """Reattach an upstream Ark MA turn and settle its completion durably."""
    key = (session_id, turn_id)
    event_buffer = event_buffer_cls(
        store=controller.store,
        session_id=session_id,
        turn_id=turn_id,
    )
    with controller.lock:
        controller.turn_event_buffers[key] = event_buffer

    def execution_ended() -> bool:
        from ..control_plane.chat_turn_acceptance import managed_turn_execution_allowed

        with controller.lock:
            if key in controller.cancelled_turns:
                controller.cancelled_turns.discard(key)
                return True
        return not managed_turn_execution_allowed(
            controller.store.load_session(session_id),
            controller.store.load_turn(session_id, turn_id),
        )

    def event_sink(kind: str, payload: dict[str, Any]) -> None:
        if kind == "turn.started" and payload.get("upstream_turn_id"):
            controller.store.update_turn(
                session_id,
                turn_id,
                expected_statuses={"starting", "running", "interrupting"},
                upstream_turn_id=payload["upstream_turn_id"],
            )
        with controller.lock:
            if key in controller.cancelled_turns:
                return
        event_buffer.emit(kind, payload)

    try:
        with try_exclusive_file_lock(
            controller.store.turn_execution_lock_path(session_id, turn_id),
            agent_id="loopx-chat",
            operation="execute_chat_turn",
        ) as ownership:
            if ownership is None or execution_ended():
                return
            session = controller.store.load_session(session_id)
            if session is None:
                return
            effective_work_dir = work_dir
            if session.get("managed_agent_id") is not None:
                if not work_dir.exists():
                    raise ValueError("the original managed Agent workspace changed")
                registered = str(session.get("managed_workspace_path") or "").strip()
                from ..capabilities.native_chat.steward_managed_mode import (
                    observed_worktree,
                )

                checkout = (
                    observed_worktree(controller.store, session)
                    if "managed_worktree" in session
                    else None
                )
                if not registered or registered != str(work_dir.resolve()):
                    if not registered or work_dir.resolve() != checkout:
                        raise ValueError("the original managed Agent workspace changed")
                if controller.registry_path is not None:
                    from ..capabilities.native_chat.steward_managed_mode import (
                        require_managed_agent_session,
                    )

                    require_managed_agent_session(controller, session, work_dir)
                if session.get("managed_worktree"):
                    if checkout is None or not checkout.exists():
                        raise ValueError("the original managed worktree changed")
                    effective_work_dir = checkout
            from .ark_ma_chat_adapter import ArkMaChatAdapter

            with controller._session_adapter_lock(session_id):
                with controller.lock:
                    existing_adapter = controller.adapters.get(session_id)
                existing_dir = getattr(existing_adapter, "work_dir", None)
                same_work_dir = (
                    existing_dir is not None
                    and Path(existing_dir).resolve() == effective_work_dir.resolve()
                )
                if (
                    isinstance(existing_adapter, ArkMaChatAdapter)
                    and same_work_dir
                    and existing_adapter.healthcheck()
                ):
                    adapter = existing_adapter
                else:
                    raw_managed_agent = session.get("managed_agent_id")
                    adapter = ArkMaChatAdapter.start(
                        work_dir=effective_work_dir,
                        resume_thread_id=str(session.get("upstream_thread_id") or "").strip() or None,
                        managed_agent_id=(
                            str(raw_managed_agent)
                            if isinstance(raw_managed_agent, str) and raw_managed_agent
                            else None
                        ),
                        runtime_root=controller.coordination_runtime_root,
                        timeout_sec=controller.hard_timeout_sec if controller.hard_timeout_sec is not None else 600.0,
                        tool_receipt_dir=controller.store.root / "ark-ma-tool-receipts",
                    )
                    with controller.lock:
                        controller.adapters[session_id] = adapter
            response = adapter.reattach_turn(
                anchor_event_id=anchor_event_id,
                event_sink=event_sink,
            )
            if execution_ended():
                event_buffer.close()
                return
            event_buffer.close()
            completed = utc_now()
            completed_turn = controller.store.update_turn(
                session_id,
                turn_id,
                expected_statuses={"starting", "running"},
                status="completing",
                response=response,
                completed_at=completed,
                last_activity_at=completed,
            )
            if completed_turn is None:
                return
            controller.store.finalize_managed_turn_completion(
                session_id,
                turn_id,
                coordination_runtime_root=controller.coordination_runtime_root,
            )
            current_session = controller.store.load_session(session_id) or session
            if current_session.get("continue_goal") is True:
                try:
                    from ..extensions.lark.managed_inbox_steering import (
                        finalize_managed_inbox_mention_turn,
                    )

                    finalize_managed_inbox_mention_turn(
                        controller,
                        session=current_session,
                        turn=completed_turn,
                        response=response,
                    )
                except Exception:  # noqa: BLE001
                    pass
    except Exception as exc:  # noqa: BLE001
        from .ark_ma_chat_adapter import ArkMaShutdownDetachedError

        if isinstance(exc, ArkMaShutdownDetachedError):
            event_buffer.close()
            return
        if isinstance(exc, CodexChatTimeoutError):
            event_buffer.close()
            controller._fail_turn(session_id, turn_id, exc.error_code, str(exc), status="timed_out")
            return
        if isinstance(exc, CodexChatAgentError):
            event_buffer.close()
            controller._fail_turn(session_id, turn_id, exc.error_code, str(exc), status="failed", gate=exc.gate)
            return
        event_buffer.close()
        error_code = exc.code if isinstance(exc, LockAcquireTimeoutError) else "runtime_error"
        controller._fail_turn(session_id, turn_id, error_code, str(exc), status="failed")
    finally:
        event_buffer.close()
        with controller.lock:
            controller.turn_event_buffers.pop(key, None)
        controller._release_done_event(key, done_event)
