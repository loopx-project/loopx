"""Queue handoff between isolated Chat workers using the real durable store."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from queue import Empty
import threading

import pytest

from loopx.chat.ingress import chat_runtime_activation_lock, chat_runtime_activation_state
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeResponseAmbiguous


class Adapter:
    upstream_thread_id = "fixture"

    def __init__(self, run):
        self.run = run

    def healthcheck(self):
        return True

    def start_turn(self, message, sink):
        sink("turn.started", {"upstream_turn_id": f"native-{message}"})
        self.run(message)
        return {"message": f"done-{message}"}

    def close_session(self):
        pass


def _worker(root):
    return ChatRuntimeController(store=ChatSessionStore(root, startup_maintenance=False),
                                 codex_bin="must-not-execute", queue_rollover=True)


def _session(store):
    return store.create_session(goal_id="fixture", agent_id="fixture", adapter_kind="fake",
                                upstream_thread_id="fixture", upstream_mode="managed")["session_id"]


def _queue(store, sid, text):
    turn, created = store.create_queued_turn(sid, client_turn_id=text, message=text)
    assert created
    return turn["turn_id"]


def _wake(controller, sid):
    controller.resume_session_queue(session_id=sid, work_dir=controller.store.root, objective="fixture")


def _complete(worker, sid, tid):
    turn = worker.wait_for_turn(session_id=sid, turn_id=tid, timeout_sec=10)
    assert turn["status"] == "completed"


def test_busy_session_changes_generation_at_next_claim_and_idle_peer_does_not_wait(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def execute_original(text):
        calls.append(("old", text))
        started.set()
        assert release.wait(10)

    with closing(_worker(tmp_path)) as old, closing(_worker(tmp_path)) as new:
        a, b = _session(old.store), _session(old.store)
        old.adapters[a] = Adapter(execute_original)
        for sid in (a, b):
            new.adapters[sid] = Adapter(lambda text: calls.append(("new", text)))
        first = _queue(old.store, a, "first")
        _wake(old, a)
        try:
            assert started.wait(10)
            second = _queue(old.store, a, "second")
            hints = old.retire_session_queues()
            assert old.retire_session_queues() is hints
            _wake(old, a)
            with pytest.raises(Empty):
                hints.get_nowait()

            # A wake that races with the old ingress retiring must reach
            # the prepared receiver. Its own store supplies the input.
            other = _queue(old.store, b, "other")
            _wake(old, b)
            assert hints.get(timeout=5) == b
            _wake(new, b)
            _complete(new, b, other)
            new.recover_exited_turn(a, first)
            assert new.store.load_session(a)["active_turn_id"] == first
            assert new.store.load_turn(a, second)["status"] == "queued"
            with chat_runtime_activation_lock(tmp_path):
                assert chat_runtime_activation_state(tmp_path)["nonterminal_turns"] == 2
            assert calls == [("old", "first"), ("new", "other")]
        finally:
            release.set()
        assert hints.get(timeout=5) == a
        _complete(old, a, first)
        assert new.store.load_turn(a, second)["status"] == "queued"
        replay, created = new.store.create_queued_turn(a, client_turn_id="second", message="second")
        assert not created and replay["turn_id"] == second
        _wake(new, a)
        _wake(new, a)
        _complete(new, a, second)
        assert calls == [("old", "first"), ("new", "other"), ("new", "second")]
        assert [m["text"] for m in old.store.messages(a) if m["role"] == "agent"] == [
            "done-first", "done-second"]
        with chat_runtime_activation_lock(tmp_path):
            assert chat_runtime_activation_state(tmp_path)["nonterminal_turns"] == 0


def test_queued_work_survives_lost_wakeup_and_receiver_replacement(tmp_path):
    with closing(_worker(tmp_path)) as old:
        sid = _session(old.store)
        old.retire_session_queues()
        tid = _queue(old.store, sid, "pending")
        _wake(old, sid)
        assert old.store.load_turn(sid, tid)["status"] == "queued"
        assert not old.session_queue_workers
    calls = []
    with closing(_worker(tmp_path)) as replacement:
        replacement.adapters[sid] = Adapter(calls.append)
        _wake(replacement, sid)
        _complete(replacement, sid, tid)
    assert calls == ["pending"]


@pytest.mark.parametrize("reserved", [False, True])
def test_successor_preserves_unstarted_input_until_old_native_writer_releases(tmp_path, monkeypatch, reserved):
    from uuid import uuid4
    from loopx.capabilities.native_chat import codex_context

    fcntl = pytest.importorskip("fcntl")
    calls, checked = [], threading.Event()
    thread = str(uuid4())
    home = tmp_path.resolve() / "host"
    locks = home / "thread-writer-locks"
    locks.mkdir(parents=True)
    original = codex_context._writer_locked

    def check(root, tid):
        busy = original(root, tid)
        if busy:
            checked.set()
        return busy

    monkeypatch.setattr(codex_context, "_writer_locked", check)
    with closing(_worker(tmp_path)) as new:
        sid = new.store.create_session(goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server",
            upstream_thread_id=thread, upstream_mode="chat", codex_home=str(home))["session_id"]
        later = _queue(new.store, sid, "later")
        if reserved:
            assert new.store.claim_next_queued_turn(sid)["turn_id"] == later
        monkeypatch.setattr(new, "_ensure_adapter", lambda *a, **k: Adapter(calls.append))
        with (locks / (thread + ".lock")).open("xb") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _wake(new, sid)
            assert checked.wait(5)
            assert new.store.load_turn(sid, later)["status"] == "queued"
            assert new.store.load_session(sid)["active_turn_id"] == (later if reserved else None)
            assert not calls
        _complete(new, sid, later)
        assert calls == ["later"]


@pytest.mark.parametrize("lost_reply", [False, True])
def test_successor_does_not_claim_input_arriving_after_an_empty_writer_check(tmp_path, monkeypatch, lost_reply):
    from loopx.capabilities.native_chat import codex_context

    empty, enqueued, waiting, released = (threading.Event() for _ in range(4))
    calls = []
    with closing(_worker(tmp_path)) as worker:
        sid = worker.store.create_session(goal_id="fixture", agent_id="codex", adapter_kind="fake",
            upstream_thread_id="thread", upstream_mode="chat")["session_id"]
        read = worker.store.queued_turns

        def observe(*args, **kwargs):
            snapshot = read(*args, **kwargs)
            if threading.current_thread() is worker.session_queue_threads.get(sid):
                if not snapshot and not empty.is_set():
                    empty.set()
                    assert enqueued.wait(5)
                    if lost_reply:
                        raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)
            return snapshot

        def check(*args):
            if enqueued.is_set():
                waiting.set()
            return not released.is_set()

        monkeypatch.setattr(codex_context, "cold_writer_busy", check)
        monkeypatch.setattr(worker, "_ensure_adapter", lambda *a, **k: Adapter(calls.append))
        monkeypatch.setattr(worker.store, "queued_turns", observe)
        _wake(worker, sid)
        try:
            assert empty.wait(5)
            turn, _ = worker.enqueue_turn(session_id=sid, client_turn_id="new", message="later",
                work_dir=tmp_path, objective="fixture", origin="web")
            enqueued.set()
            assert waiting.wait(5)
            assert worker.store.load_session(sid)["active_turn_id"] is None
            assert worker.store.load_turn(sid, turn["turn_id"])["status"] == "queued"
            assert not calls
        finally:
            enqueued.set()
            released.set()
        _complete(worker, sid, turn["turn_id"])
        assert len(calls) == 1 and calls[0].splitlines()[-1] == "later"


def test_retiring_idle_transport_keeps_only_its_session_fenced_until_close(tmp_path):
    closing_writer, release = threading.Event(), threading.Event()
    calls = []

    class Writer(Adapter):
        def close_session(self):
            calls.append("close")
            closing_writer.set()
            assert release.wait(10)

    with closing(_worker(tmp_path)) as old, closing(_worker(tmp_path)) as new:
        idle, peer = _session(old.store), _session(old.store)
        old.adapters[idle] = Writer(lambda _: pytest.fail("retired adapter ran new work"))
        for sid in (idle, peer):
            new.adapters[sid] = Adapter(calls.append)
        try:
            hints = old.retire_session_queues()
            assert closing_writer.wait(5)
            assert old.retire_session_queues() is hints
            assert old.queue_claims.draining
            with new.queue_claims.session(new.store.root, idle) as acquired:
                assert not acquired
            later = _queue(new.store, idle, "later")
            _wake(new, idle)
            other = _queue(new.store, peer, "peer")
            _wake(new, peer)
            _complete(new, peer, other)
            assert new.store.load_turn(idle, later)["status"] == "queued"
            assert calls == ["close", "peer"]
        finally:
            release.set()
        _complete(new, idle, later)
        assert calls == ["close", "peer", "later"]
        assert old.store.load_session(idle)["status"] == "ready"
        assert not old.queue_claims.draining


def test_claim_already_underway_is_drained_before_retirement_returns(tmp_path, monkeypatch):
    claiming, allow_claim, executing, finish = [threading.Event() for _ in range(4)]
    with closing(_worker(tmp_path)) as old, ThreadPoolExecutor(1) as pool:
        sid = _session(old.store)
        tid = _queue(old.store, sid, "claimed")
        following = _queue(old.store, sid, "next")
        original = old.store.claim_next_queued_turn

        def blocked_claim(session_id):
            claiming.set()
            assert allow_claim.wait(10)
            return original(session_id)

        def execute(text):
            assert text == "claimed"
            executing.set()
            assert finish.wait(10)

        monkeypatch.setattr(old.store, "claim_next_queued_turn", blocked_claim)
        old.adapters[sid] = Adapter(execute)
        _wake(old, sid)
        try:
            assert claiming.wait(5)
            retirement = pool.submit(old.retire_session_queues)
            # A retiring worker must deny later claims while this earlier
            # storage transaction is still in progress.
            for _ in range(500):
                if old.queue_claims.successor is not None:
                    break
                threading.Event().wait(0.01)
            assert old.queue_claims.successor is not None
            assert not retirement.done()
            allow_claim.set()
            hints = retirement.result(timeout=5)
            assert executing.wait(5)
            with pytest.raises(Empty):
                hints.get_nowait()
        finally:
            allow_claim.set()
            finish.set()
        assert hints.get(timeout=5) == sid
        _complete(old, sid, tid)
        assert old.store.load_turn(sid, following)["status"] == "queued"


@pytest.mark.parametrize("first_path", ["direct", "queue"])
def test_receiver_cold_wake_cannot_steal_live_or_preparing_turn(tmp_path, monkeypatch, first_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    def execute_original(text):
        calls.append(("old", text))
        if first_path == "direct":
            started.set()
            assert release.wait(10)

    with closing(_worker(tmp_path)) as old, closing(_worker(tmp_path)) as new:
        sid = _session(old.store)
        old.adapters[sid] = Adapter(execute_original)
        cold = threading.Event()

        def start(**kwargs):
            cold.set()
            return Adapter(lambda text: calls.append(("new", text)))

        monkeypatch.setattr(new, "_start_adapter", start)
        if first_path == "direct":
            turn, _ = old.submit_turn(session_id=sid, client_turn_id="one", message="one",
                                      work_dir=tmp_path, objective="fixture")
            first = turn["turn_id"]
        else:
            prepare = old._ensure_adapter

            def on_prepare(*args, **kwargs):
                started.set()
                assert release.wait(10)
                return prepare(*args, **kwargs)

            monkeypatch.setattr(old, "_ensure_adapter", on_prepare)
            first = _queue(old.store, sid, "one")
        _wake(old, sid)
        try:
            assert started.wait(5)
            second = _queue(old.store, sid, "two")
            hints = old.retire_session_queues()
            _wake(new, sid)
            assert not cold.wait(0.4)
            with pytest.raises(Empty):
                hints.get_nowait()
            assert new.store.load_session(sid)["active_turn_id"] == first
            assert new.store.load_turn(sid, second)["status"] == "queued"
        finally:
            release.set()
        assert hints.get(timeout=5) == sid
        _complete(old, sid, first)
        _complete(new, sid, second)
        assert [worker for worker, _ in calls] == ["old", "new"]
        assert calls[-1][1] == "two"
        assert old.store.load_turn(sid, first)["message"] == "one"


def test_thread_start_failure_does_not_consume_future_wakes(tmp_path, monkeypatch):
    with closing(_worker(tmp_path)) as old:
        sid = _session(old.store)
        tid = _queue(old.store, sid, "pending")

        def fail_start(_):
            raise RuntimeError("thread unavailable")

        with monkeypatch.context() as patch:
            patch.setattr(threading.Thread, "start", fail_start)
            with pytest.raises(RuntimeError, match="thread unavailable"):
                _wake(old, sid)
        assert not old.session_queue_workers and not old.session_queue_threads
        hints = old.retire_session_queues()
        _wake(old, sid)
        assert hints.get(timeout=5) == sid
        assert old.store.load_turn(sid, tid)["status"] == "queued"


def test_retirement_rejects_new_direct_and_managed_submissions_before_admission(tmp_path):
    from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
    from loopx.capabilities.native_chat.steward_turn import StewardTurnHost
    from loopx.chat.runtime import ChatTurnAcceptanceUnavailableError

    with closing(_worker(tmp_path)) as old:
        sid = _session(old.store)
        old.retire_session_queues()
        with pytest.raises(ChatTurnAcceptanceUnavailableError):
            old.submit_turn(session_id=sid, client_turn_id="never", message="pending",
                            work_dir=tmp_path, objective="fixture")
        with pytest.raises(ChatTurnAcceptanceUnavailableError):
            ManagedSessionTurn(old).submit(sid, agent_id="fixture", operation_id="never")
        with pytest.raises(ChatTurnAcceptanceUnavailableError):
            StewardTurnHost(old).submit("fixture", turn_instance_id="never")
        assert old.store.load_session(sid)["active_turn_id"] is None
        assert not old.store.messages(sid)


def test_default_worker_cannot_accidentally_retire(tmp_path):
    with closing(ChatRuntimeController(store=ChatSessionStore(tmp_path), codex_bin="unused")) as runtime:
        with pytest.raises(RuntimeError, match="not enabled"):
            runtime.retire_session_queues()

@pytest.mark.parametrize("preparing", [True, False])
def test_receiver_cannot_resume_dispatch_or_interrupt_an_owned_turn(tmp_path, monkeypatch, preparing):
    from loopx.chat.runtime import ChatTurnAcceptanceUnavailableError

    started, release = threading.Event(), threading.Event()
    calls = []
    with closing(_worker(tmp_path)) as old, closing(_worker(tmp_path)) as new:
        sid = _session(old.store)

        def pause():
            started.set()
            assert release.wait(10)

        def execute(text):
            calls.append(text)
            if not preparing:
                pause()

        if preparing:
            original = old._run_turn

            def before_dispatch(**kw):
                pause()
                original(**kw)
            monkeypatch.setattr(old, "_run_turn", before_dispatch)

        old.adapters[sid] = Adapter(execute)
        settings = dict(session_id=sid, work_dir=tmp_path, objective="fixture")
        turn, _ = old.submit_turn(**settings, client_turn_id="first", message="one")
        tid = turn["turn_id"]
        try:
            assert started.wait(5)
            old.retire_session_queues()
            with pytest.raises(ChatTurnAcceptanceUnavailableError):
                new.submit_turn(**settings, client_turn_id="first", message="one")
            with pytest.raises(ChatTurnAcceptanceUnavailableError):
                new.resume_session(**settings)
            monkeypatch.setattr(new, "capabilities", lambda: [
                dict(agent_id="fixture", available=True, adapter_kind="fake")])
            for runtime in (old, new):
                with pytest.raises(ChatTurnAcceptanceUnavailableError):
                    runtime.open_session(goal_id="fixture", agent_id="fixture", work_dir=tmp_path,
                                         objective="fixture", mode="resume_latest")
            with pytest.raises(ChatTurnAcceptanceUnavailableError):
                new.interrupt_turn(session_id=sid, turn_id=tid)
            assert new.store.load_turn(sid, tid)["status"] == ("queued" if preparing else "running")
            assert not new.adapters
        finally:
            release.set()
        _complete(old, sid, tid)
        assert len(calls) == 1 and calls[0].endswith("one")
        assert old.store.load_turn(sid, tid)["message"] == "one"


@pytest.mark.parametrize("retire", [False, True])
def test_lost_queue_observation_preserves_the_only_wake(tmp_path, monkeypatch, retire):
    calls, snapshots = [], []
    with closing(_worker(tmp_path)) as old, closing(_worker(tmp_path)) as new:
        sid = _session(old.store)
        old.adapters[sid] = Adapter(lambda text: calls.append(("old", text)))
        new.adapters[sid] = Adapter(lambda text: calls.append(("new", text)))
        tids = [_queue(old.store, sid, text) for text in ("first", "second")]
        observe = old.store.has_queued_claim_work
        repeated, release = threading.Event(), threading.Event()

        def lost(session_id):
            result = observe(session_id)
            if len(snapshots) < 2:
                snapshots.append(result)
                if len(snapshots) == 2:
                    repeated.set()
                    assert release.wait(10)
                raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)
            return result

        monkeypatch.setattr(old.store, "has_queued_claim_work", lost)
        _wake(old, sid)
        try:
            assert repeated.wait(5)
            assert snapshots == [True, True] and not calls
            if retire:
                hints = old.retire_session_queues()
        finally:
            release.set()
        if retire:
            assert hints.get(timeout=5) == sid
            _wake(new, sid)
        for tid in tids:
            _complete(new if retire else old, sid, tid)
        assert calls == [("new" if retire else "old", text) for text in ("first", "second")]


def test_ambiguous_claim_requires_original_reservation_readback(tmp_path, monkeypatch):
    calls = []
    with closing(_worker(tmp_path)) as worker:
        sid = _session(worker.store)
        worker.adapters[sid] = Adapter(calls.append)
        tid = _queue(worker.store, sid, "original")
        claim = worker.store.claim_next_queued_turn

        def lost(session_id):
            assert claim(session_id)["turn_id"] == tid
            raise EffectRuntimeResponseAmbiguous("chat.store.transact", timeout=10)

        monkeypatch.setattr(worker.store, "claim_next_queued_turn", lost)
        with pytest.raises(EffectRuntimeResponseAmbiguous):
            worker._drain_session_queue(session_id=sid, work_dir=tmp_path, objective="fixture")
        assert worker.store.load_session(sid)["active_turn_id"] == tid and not calls
        _wake(worker, sid)
        _complete(worker, sid, tid)
        assert calls == ["original"]


def test_temporary_start_write_failure_keeps_the_fifo_recoverable(tmp_path, monkeypatch):
    with closing(_worker(tmp_path)) as worker:
        sid = _session(worker.store)
        calls = []
        worker.adapters[sid] = Adapter(calls.append)
        first, second = [_queue(worker.store, sid, text) for text in ("first", "second")]
        update = worker.store.update_turn
        failed = []

        def transient(*args, **kwargs):
            if kwargs.get("status") == "starting" and not failed:
                failed.append(True)
                raise OSError("transient storage error")
            return update(*args, **kwargs)

        monkeypatch.setattr(worker.store, "update_turn", transient)
        _wake(worker, sid)
        _complete(worker, sid, first)
        _complete(worker, sid, second)
        assert failed and calls == ["first", "second"]


def test_stop_still_reaches_retiring_owner_then_successor_takes_next(tmp_path):
    started, release = threading.Event(), threading.Event()
    calls = []

    class Stoppable(Adapter):
        def interrupt_turn(self, turn_id=None):
            calls.append(turn_id)
            release.set()

    def wait_for_stop(text):
        started.set()
        assert release.wait(10)

    with closing(_worker(tmp_path)) as old, closing(_worker(tmp_path)) as new:
        sid = _session(old.store)
        old.adapters[sid] = Stoppable(wait_for_stop)
        new.adapters[sid] = Adapter(calls.append)
        first, second = [_queue(old.store, sid, text) for text in ("first", "second")]
        _wake(old, sid)
        try:
            assert started.wait(5)
            old.retire_session_queues()
            _wake(new, sid)
            stopped = old.interrupt_turn(session_id=sid, turn_id=first)
            assert stopped["status"] == "interrupted"
        finally:
            release.set()
        _complete(new, sid, second)
        assert calls == ["native-first", "second"]


def test_real_workers_share_only_the_store():
    from pathlib import Path
    from scripts.verify_chat_queue_rollover import check

    checkout = Path(__file__).resolve().parents[2]
    check(checkout, checkout)
