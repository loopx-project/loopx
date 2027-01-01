"""Local POSIX Chat worker. The supervisor passes connected sockets, never HTTP payloads."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import queue
import select
import socket
import sys
import threading
import time
from typing import Any, Callable, TYPE_CHECKING

if TYPE_CHECKING:
    from ..chat.server import ChatHTTPServer

Message = dict[str, Any]
WORKER_FD = "LOOPX_CHAT_GENERATION_FD"


def send(channel: socket.socket, data: Message) -> None:
    body = json.dumps(data).encode()
    channel.sendall(len(body).to_bytes(4, "big") + body)


def receive(channel: socket.socket) -> Message:
    def read(size: int) -> bytes:
        buf = bytearray()
        while len(buf) < size:
            chunk = channel.recv(size - len(buf))
            if not chunk:
                raise EOFError
            buf.extend(chunk)
        return bytes(buf)

    size = int.from_bytes(read(4), "big")
    if size > 1024 * 1024:
        raise ValueError("oversized Chat generation message")
    result = json.loads(read(size))
    if not isinstance(result, dict):
        raise ValueError("invalid Chat generation message")
    return result


def _stop_background(server: ChatHTTPServer, stopped: threading.Event) -> None:
    from ..presentation.background_services_api import close_chat_background_services
    close_chat_background_services(server)
    server.delegation_wake_service.close()
    if hasattr(server, "conversation_transports"):
        server.conversation_transports.close()
    # close() has bounded joins. Don't overlap scheduled executions if an
    # in-flight callback outlasts that timeout.
    returns = server.manager_return_service
    for thread in (server.background_services._supervisor.thread,
                   server.delegation_wake_service.thread,
                   returns._execution_worker.thread, returns._return_worker.thread,
                   server.lark_goal_topic_runtime._delivery_worker.thread):
        if thread.ident is not None:
            thread.join()
    stopped.set()


def _resume(server: ChatHTTPServer, sid: str) -> None:
    from ..chat.session_open import session_context
    from ..chat.server import _goal_public_context, _load_registry_and_goal
    from ..capabilities.native_chat.creation_queue import queued_turn_unstarted
    session = server.chat_store.load_session(sid)
    if not session or session.get("status") == "closed":
        return
    # queued_turns excludes the active reservation. A worker can disappear
    # after claiming the head but before starting its adapter.
    active = session.get("active_turn_id")
    if active:
        # The existing execution lock decides whether a running Turn lost
        # its owner. Reconcile the original result without resubmitting it.
        server.runtime_controller.recover_exited_turn(sid, str(active))
    claim = server.chat_store.load_turn(sid, str(active)) if active else None
    claim_work = getattr(server.chat_store, "has_queued_claim_work", None)
    has_queued = (
        bool(claim_work(sid))
        if callable(claim_work)
        else bool(server.chat_store.queued_turns(sid))
    )
    if (claim and queued_turn_unstarted(claim)) or has_queued:
        context = session_context(server.runtime_controller, session,
            lambda goal: _goal_public_context(*_load_registry_and_goal(server.registry_path, goal)))
        server.runtime_controller.resume_session_queue(
            session_id=sid, work_dir=Path(str(context["project"])),
            objective=str(context["objective"] or context["title"]))


def _recover_queues(server: ChatHTTPServer) -> None:
    # One scan on cold start or worker loss, never per request or warm roll.
    # An accepted queued input may have outlived its only in-memory wakeup.
    for _, session in server.chat_store.iter_session_metadata():
        if server.runtime_controller.closed.is_set():
            break
        if session.get("status") != "closed":
            try:
                _resume(server, str(session["session_id"]))
            except (KeyError, ValueError, RuntimeError, OSError):
                continue


@contextmanager
def _interactive_scheduling():
    # A history page makes several short socket and file reads. Under a busy
    # Python background scan, each return to Python can cost a full GIL slice.
    # Only the dedicated worker owns this interpreter, never the supervisor.
    previous = sys.getswitchinterval()
    try:
        if previous > 0.0005:
            sys.setswitchinterval(0.0005)
        yield
    finally:
        if previous > 0.0005:
            sys.setswitchinterval(previous)


def serve_generation(server: ChatHTTPServer, fd: int, start: Callable[[], None]) -> None:
    """Prepare with no admissions, then follow the sole listener's ordered commands."""
    controller = server.runtime_controller
    stopped = threading.Event()
    hints: queue.SimpleQueue[str] | None = None
    started = stopping = False
    inbox: threading.Thread | None = None
    next_poll = 0.0
    # A handler can enqueue after the last adapter exits. Census and dispatch
    # share this single ordered command stream, including accepted SSE streams.
    handlers: set[threading.Thread] = set()
    with socket.socket(fileno=fd) as channel, _interactive_scheduling():
        send(channel, {"protocol": 1, "identity": server.runtime_identity})
        while True:
            if not select.select([channel], [], [], 0.5)[0]:
                if started and not stopping:
                    server.background_services.supervise()
                continue
            command, fds, _, _ = socket.recv_fds(channel, 1, 1)
            if not command:
                return
            if command == b"H":
                os.set_inheritable(fds[0], False)
                conn = socket.socket(fileno=fds[0])
                try:
                    handlers = {t for t in handlers if t.is_alive()}
                    thread = threading.Thread(target=server.process_request_thread,
                                              args=(conn, conn.getpeername()), daemon=True)
                    thread.start()
                    handlers.add(thread)
                except OSError:
                    conn.close()
                # The listener can close its descriptor after the receiver
                # owns this connection. A failed transfer is never replayed.
                channel.sendall(b"H")
                continue
            if command in (b"A", b"I", b"F") and not started:
                if command == b"I":
                    server.chat_store._recover_turn_completions()
                start()
                started = True
                if command != b"A":
                    # A scan can discover a reserved queue after retirement.
                    # Keep its wake channel alive just like a late HTTP handler.
                    scan = threading.Thread(target=_recover_queues, args=(server,), daemon=True)
                    scan.start()
                    handlers.add(scan)
            elif command == b"D" and started and not stopping:
                stopping = True
                threading.Thread(target=_stop_background, args=(server, stopped), daemon=True).start()
            elif command == b"R" and stopped.is_set():
                hints = controller.retire_session_queues()
                observations = getattr(controller, "_managed_inbox_live_observations", {})
            elif command == b"W" and started and hints is None:
                failed = []
                for sid in receive(channel)["sessions"]:
                    try:
                        _resume(server, sid)
                    except (KeyError, ValueError, RuntimeError, OSError):
                        failed.append(sid)
                send(channel, {"retry": failed})
                continue
            elif command != b"S":
                raise ValueError("unexpected Chat generation command")
            # Before retirement the listener only needs the stop barrier.
            # A callback draining under controller.lock must not block HTTP
            # dispatch on a census the listener discards.
            if hints is None:
                send(channel, {"background_stopped": stopped.is_set()})
                continue
            busy = any(t.is_alive() for t in handlers)
            if controller.queue_claims is not None and controller.queue_claims.draining:
                busy = True
            with controller.lock:
                turns = tuple(controller.turn_done_events)
                owned = sorted(set(controller.session_queue_threads) | {sid for sid, _ in turns})
            wake: set[str] = set()
            # Piggyback on the existing census. Never block control traffic on
            # external delivery, or start another scheduler on a retired worker.
            if turns and (inbox is None or not inbox.is_alive()) and time.monotonic() >= next_poll:
                from ..managed_runtime.session_poll import poll_retiring_inbox

                inbox = threading.Thread(
                    target=poll_retiring_inbox, args=(controller, turns, observations), daemon=True,
                )
                inbox.start()
                next_poll = time.monotonic() + 5
            busy = busy or (inbox is not None and inbox.is_alive())
            while len(wake) < 128:
                try:
                    wake.add(hints.get_nowait())
                except queue.Empty:
                    break
            send(channel, {"owned": owned, "wake": sorted(wake), "busy": busy or len(wake) == 128,
                           "background_stopped": stopped.is_set()})
