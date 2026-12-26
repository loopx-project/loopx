from __future__ import annotations

from contextlib import ExitStack
import json
from pathlib import Path
import sys
import tempfile
import threading
from typing import Any, Callable
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore


class _HealthyAdapter:
    upstream_thread_id = "fixture-upstream"

    def __init__(self, complete: Callable[[], dict[str, Any]] | None = None) -> None:
        self.complete = complete

    def capabilities(self) -> dict[str, Any]:
        return {}

    def start_turn(
        self,
        message: str,
        event_sink: Any,
    ) -> dict[str, Any]:
        del message, event_sink
        if self.complete is None:
            raise AssertionError("the fixture replaces runtime dispatch")
        return self.complete()

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        del turn_id

    def healthcheck(self) -> bool:
        return True

    def close_session(self) -> None:
        return None


def _turn_count(store: ChatSessionStore, session_id: str) -> int:
    count = 0
    for path in (store.sessions_root / session_id / "turns").glob("*.json"):
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("persisted turn-directory JSON must be an object")
        if payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION:
            count += 1
    return count


def run(scenario: str, root: Path) -> int:
    project = root / "project"
    project.mkdir()
    registry_path = root / "registry.json"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "common_runtime_root": str(root),
                "goals": [
                    {
                        "id": "goal-one",
                        "repo": str(project),
                        "status": "active",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    store = ChatSessionStore(root / "runtime")
    runtime = ChatRuntimeController(
        store=store,
        codex_bin="missing-codex",
        registry_path=registry_path,
    )
    session_id = str(
        store.create_session(
            goal_id="goal-one",
            agent_id="codex",
            executor_endpoint_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="fixture-upstream",
            upstream_mode="chat",
            codex_home=str(runtime.codex_home),
        )["session_id"]
    )
    mismatched_session_id = str(
        store.create_session(
            goal_id="goal-one",
            agent_id="codex",
            executor_endpoint_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="other-upstream",
            upstream_mode="chat",
            codex_home=str(root / "other-codex-home"),
        )["session_id"]
    )
    dispatch_started = threading.Event()
    dispatch_release = threading.Event()
    dispatch_count = 0

    def complete_turn() -> dict[str, Any]:
        nonlocal dispatch_count
        dispatch_count += 1
        dispatch_started.set()
        return {"ok": True, "text": "Fixture reply."}

    def blocked_run_turn(**kwargs: object) -> None:
        nonlocal dispatch_count
        dispatch_count += 1
        dispatch_started.set()
        dispatch_release.wait(timeout=10)
        done_event = kwargs["done_event"]
        if not isinstance(done_event, threading.Event):
            raise TypeError("turn dispatch must carry a completion event")
        with runtime.lock:
            runtime.turn_done_events.pop(
                (session_id, str(kwargs["turn_id"])),
                None,
            )
        done_event.set()

    runtime.adapters[session_id] = _HealthyAdapter(
        complete_turn if scenario == "readback" else None,
    )
    if scenario != "readback":
        runtime._run_turn = blocked_run_turn

    failed = False
    if scenario == "before_transcript":
        original_accept_managed_turn = store.accept_managed_turn
        messages_path = store.sessions_root / session_id / "messages.jsonl"

        def fail_before_transcript(*args: Any, **kwargs: Any) -> Any:
            nonlocal failed
            if not failed and args and args[0] == session_id:
                failed = True
                messages_path.mkdir()
                try:
                    return original_accept_managed_turn(*args, **kwargs)
                finally:
                    if messages_path.is_dir():
                        messages_path.rmdir()
            return original_accept_managed_turn(*args, **kwargs)

        store.accept_managed_turn = fail_before_transcript
    elif scenario == "after_queued":
        original_accept_managed_turn = store.accept_managed_turn

        def fail_after_queued(*args: Any, **kwargs: Any) -> Any:
            nonlocal failed
            result = original_accept_managed_turn(*args, **kwargs)
            if not failed and args and args[0] == session_id:
                failed = True
                raise OSError("private queued event fault detail")
            return result

        store.accept_managed_turn = fail_after_queued

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.registry_path = registry_path
    server.chat_store = store
    server.runtime_controller = runtime
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    print(
        json.dumps(
            {
                "origin": f"http://127.0.0.1:{server.server_port}",
                "session_id": session_id,
                "mismatched_session_id": mismatched_session_id,
            }
        ),
        flush=True,
    )

    try:
        original = None
        with ExitStack() as fault:
            if scenario == "readback":
                if sys.stdin.readline().strip() != "arm":
                    raise ValueError("fixture did not receive a readback request")
                first = store.turn_for_client(session_id, "recoverable-request")
                if first is None:
                    raise AssertionError("original accepted Turn is missing")
                turn_id = str(first["turn_id"])
                settled = runtime.wait_for_turn(session_id=session_id, turn_id=turn_id, timeout_sec=10)
                if settled["status"] != "completed":
                    raise AssertionError("original Turn did not complete")
                with runtime.lock:
                    queue_worker = runtime.session_queue_threads.get(session_id)
                if queue_worker is not None:
                    queue_worker.join(timeout=5)
                    if queue_worker.is_alive():
                        raise TimeoutError("original queue dispatch did not finish")

                path = store._turn_path(session_id, turn_id)
                original = path, path.read_bytes(), store.messages(session_id)
                store.__dict__.pop("_terminal_turn_discovery", None)
                store._forget_client_turn_hint(session_id, "recoverable-request")
                original_bytes = original[1]
                original_accept_managed_turn = store.accept_managed_turn
                original_create_queued_turn = store.create_queued_turn

                def fail_readback_once(
                    original_fn: Callable[..., Any],
                ) -> Callable[..., Any]:
                    def wrapped(*args: Any, **kwargs: Any) -> Any:
                        nonlocal failed
                        if not failed:
                            failed = True
                            path.write_bytes(b"{")
                            try:
                                return original_fn(*args, **kwargs)
                            finally:
                                path.write_bytes(original_bytes)
                        return original_fn(*args, **kwargs)

                    return wrapped

                fault.enter_context(
                    patch.object(
                        store,
                        "accept_managed_turn",
                        fail_readback_once(original_accept_managed_turn),
                    )
                )
                fault.enter_context(
                    patch.object(
                        store,
                        "create_queued_turn",
                        fail_readback_once(original_create_queued_turn),
                    )
                )
                print(json.dumps({"armed": True}), flush=True)

            if sys.stdin.readline().strip() != "inspect":
                raise ValueError("fixture did not receive an inspect request")
        if not dispatch_started.wait(timeout=5):
            raise TimeoutError("accepted turn was not dispatched")
        turn = store.turn_for_client(session_id, "recoverable-request")
        if turn is None:
            raise AssertionError("accepted turn is missing")
        queued_events = [
            event
            for event in store.events_after(
                session_id,
                str(turn["turn_id"]),
                None,
            )
            if event.get("kind") == "turn.queued"
        ]
        user_messages = [
            message
            for message in store.messages(session_id)
            if message.get("role") == "user"
        ]
        mismatch_turns = _turn_count(store, mismatched_session_id)
        mismatch_messages = store.messages(mismatched_session_id)
        readback = {}
        if original is not None:
            path, original_record, original_messages = original
            readback["original_readback_unchanged"] = (
                path.read_bytes() == original_record
                and store.messages(session_id) == original_messages
            )
        print(
            json.dumps(
                {
                    "fault_injected": failed,
                    "turn_count": _turn_count(store, session_id),
                    "user_message_count": len(user_messages),
                    "queued_event_count": len(queued_events),
                    "dispatch_count": dispatch_count,
                    "acceptance_capsule_present": "_acceptance" in turn,
                    "mismatched_turn_count": mismatch_turns,
                    "mismatched_message_count": len(mismatch_messages),
                    "mismatched_session_status": (
                        store.load_session(mismatched_session_id) or {}
                    ).get("status"),
                    **readback,
                }
            ),
            flush=True,
        )
    finally:
        dispatch_release.set()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)
        runtime.close()
    return 0


def main() -> int:
    scenario = sys.argv[1] if len(sys.argv) > 1 else ""
    if scenario not in {"before_transcript", "after_queued", "readback"}:
        raise ValueError("unknown acceptance fault scenario")
    with tempfile.TemporaryDirectory(prefix="loopx-chat-acceptance-http-") as directory:
        return run(scenario, Path(directory))


if __name__ == "__main__":
    raise SystemExit(main())
