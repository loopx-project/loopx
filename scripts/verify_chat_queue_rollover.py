"""Exercise queue retirement across two trusted Chat installations, offline.

Run with the checkout's test Python. Only synthetic input goes to the isolated
stores. The replacement may come from a different trusted release directory.
This does not start HTTP, launchd, native accounts or background schedulers.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time


def _wait_for(path: Path) -> str:
    deadline = time.monotonic() + 30
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise TimeoutError(path.name)
        time.sleep(0.02)
    return path.read_text(encoding="utf-8")


def _signal(path: Path, value: str = "ready") -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(value, encoding="utf-8")
    tmp.replace(path)


def _worker(root: Path, code: Path, original: bool) -> None:
    sys.path.insert(0, str(code))
    import loopx
    # A trusted peer can support queue rollover before the Chat package move.
    if importlib.util.find_spec("loopx.chat.runtime") is None:
        from loopx.chat.runtime import ChatRuntimeController
        from loopx.chat.store import ChatSessionStore
    else:
        from loopx.chat.runtime import ChatRuntimeController
        from loopx.chat.store import ChatSessionStore

    assert Path(loopx.__file__).resolve().is_relative_to(code)
    store = ChatSessionStore(root / "runtime", startup_maintenance=False)
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute", queue_rollover=True)
    started = threading.Event()
    calls = []

    class LocalAdapter:
        upstream_thread_id = "fixture"

        def healthcheck(self):
            return True

        def start_turn(self, message, sink):
            calls.append(message)
            sink("turn.started", {"upstream_turn_id": "native-" + message})
            if original:
                started.set()
                _wait_for(root / "release")
            return {"message": "done-" + message}

        def close_session(self):
            pass

    def create():
        return store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
                                    upstream_thread_id="fixture", upstream_mode="managed")["session_id"]

    def enqueue(sid, text):
        runtime.adapters.setdefault(sid, LocalAdapter())
        turn, created = runtime.enqueue_turn(session_id=sid, client_turn_id=text, message=text,
                                             work_dir=root, objective="fixture")
        assert created
        return turn["turn_id"]

    def completed(sid, tid):
        assert runtime.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=20)["status"] == "completed"

    try:
        if original:
            a = create()
            first = enqueue(a, "first")
            assert started.wait(10)
            following = enqueue(a, "following")
            _wait_for(root / "prepared")
            hints = runtime.retire_session_queues()
            _signal(root / "routing", json.dumps([a, first, following]))
            assert hints.get(timeout=30) == a
            assert store.load_turn(a, first)["status"] == "completed"
            _signal(root / "transfer", a)
            _wait_for(root / "done")
            assert calls == ["first"]
        else:
            _signal(root / "prepared")
            a, first, following = json.loads(_wait_for(root / "routing"))
            b = create()
            peer = enqueue(b, "peer")
            completed(b, peer)
            runtime.recover_exited_turn(a, first)
            assert store.load_session(a)["active_turn_id"] == first
            assert not (root / "transfer").exists()
            # A client retry arrives at the new ingress before the old Turn
            # finishes. It cannot start a second copy or need a fresh send.
            runtime.adapters[a] = LocalAdapter()
            duplicate, created = runtime.enqueue_turn(session_id=a, client_turn_id="following",
                message="following", work_dir=root, objective="fixture")
            assert not created and duplicate["turn_id"] == following
            assert store.load_turn(a, following)["status"] == "queued"
            _signal(root / "release")
            assert _wait_for(root / "transfer") == a
            completed(a, following)
            assert calls == ["peer", "following"]
            assert [m["text"] for m in store.messages(a) if m["role"] == "agent"] == [
                "done-first", "done-following"]
            _signal(root / "done")
    finally:
        runtime.close()


def check(current: Path, successor: Path) -> None:
    # Only this parent creates the scratch store. Worker entry never inherits a
    # local profile, a Goal, a model credential or a configured Python path.
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp).resolve()
        env = {"PATH": os.environ["PATH"], "HOME": temp, "TMPDIR": temp, "LOOPX_USAGE_PING": "0"}
        script = Path(__file__).resolve()
        processes = []
        try:
            for code, original in ((current, True), (successor, False)):
                command = [sys.executable, "-I", "-B", "-c",
                           "import runpy,sys;from pathlib import Path;"
                           "runpy.run_path(sys.argv[1])['_worker'](Path.cwd(),Path(sys.argv[2]),sys.argv[3]=='old')",
                           str(script), str(code), "old" if original else "new"]
                processes.append(subprocess.Popen(command, cwd=root, env=env))
            deadline = time.monotonic() + 60
            while any(proc.poll() is None for proc in processes):
                if any(proc.returncode for proc in processes) or time.monotonic() > deadline:
                    raise RuntimeError("queue handoff did not finish")
                time.sleep(0.05)
            for proc in processes:
                if proc.returncode != 0:
                    raise RuntimeError("queue handoff failed")
            assert (root / "done").is_file()
        finally:
            for proc in processes:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--successor", type=Path, help="Trusted replacement installation or checkout root")
    args = parser.parse_args()
    current = Path(__file__).resolve().parents[1]
    check(current, (args.successor or current).resolve(strict=True))
    print("Queue rollover passed. Two processes, two Sessions, three inputs, no replay.")
