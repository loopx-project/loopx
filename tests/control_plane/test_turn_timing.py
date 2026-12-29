"""Exclusive Turn timing must not affect decisions, retries, or other callers."""
from concurrent.futures import ThreadPoolExecutor
import json
from types import SimpleNamespace

import pytest

from loopx.control_plane.runtime import startup_timing as timing


def _clock(monkeypatch):
    clock = SimpleNamespace(now=0, cpu=0)
    monkeypatch.setattr(timing, "time", SimpleNamespace(
        time_ns=lambda: 123_000_000,
        monotonic_ns=lambda: clock.now * 1_000_000,
        thread_time_ns=lambda: clock.cpu * 1_000_000,
    ))
    return clock


def _rows(message):
    return json.loads(message.split("exchange_ms=", 1)[1])


def test_nested_intervals_partition_the_turn_even_on_error(monkeypatch, caplog):
    clock = _clock(monkeypatch)
    with pytest.raises(ValueError, match="private"):
        with timing.turn_timing():
            clock.now, clock.cpu = 100, 5
            with timing.turn_stage("selector"):
                timing.observe_exchange(0.125)
                clock.now, clock.cpu = 400, 11
                with timing.slow_startup("launch_recheck"):
                    clock.now, clock.cpu = 2000, 50
                    timing.observe_exchange(0.375)
                clock.now, clock.cpu = 5000, 60
                raise ValueError("private")
    timing.observe_exchange(999)
    with timing.turn_timing():
        clock.now += 4999
    message, = caplog.messages
    assert "private" not in message and "capped=False" in message
    assert _rows(message) == [
        ["command", 100, 5, 0, 0], ["selector", 400, 11, 1, 125],
        ["launch_recheck", 2000, 50, 2, 500], ["selector", 5000, 60, 2, 500],
        ["command", 5000, 60, 2, 500],
    ]


def test_background_and_nested_commands_do_not_borrow_exchange_counts(monkeypatch, caplog):
    clock = _clock(monkeypatch)
    with timing.turn_timing(), ThreadPoolExecutor(max_workers=1) as pool:
        timing.observe_exchange(0.25)
        pool.submit(timing.observe_exchange, 999).result()
        with timing.turn_timing("quota"):
            timing.observe_exchange(0.5)
            clock.now += 5000
        timing.observe_exchange(0.125)
    inner, outer = map(_rows, caplog.messages)
    assert inner[0][0] == "quota" and outer[0][0] == "command"
    assert inner[-1][-2:] == [1, 500]
    assert outer[-1][-2:] == [2, 375]


def test_large_trace_is_explicitly_incomplete_and_sink_failure_is_inert(monkeypatch, caplog):
    clock = _clock(monkeypatch)
    with timing.turn_timing():
        for _ in range(200):
            with timing.turn_stage("decision"):
                clock.now += 30
    message, = caplog.messages
    assert "capped=True" in message and len(_rows(message)) == 96
    logger = timing.logging.getLogger(timing.__name__)

    def failed_sink(*_):
        raise OSError("sink unavailable")

    monkeypatch.setattr(logger, "warning", failed_sink)
    with timing.turn_timing():
        clock.now += 5000


def _detail(message):
    return json.loads(message.split("snapshot_requests=", 1)[1])


def test_request_cost_includes_cleanup_and_preserves_ambiguous_failure(monkeypatch, caplog):
    from loopx.control_plane import effect_runtime as runtime

    clock = _clock(monkeypatch)
    sent = []
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: clock.now / 1000))

    def exchange(info, encoded, **options):
        sent.append(options["method"])
        clock.now += 125
        raise runtime.EffectRuntimeResponseAmbiguous(options["method"], timeout=1)

    cleanup = runtime.tempfile.TemporaryDirectory.cleanup

    def delayed_cleanup(directory):
        cleanup(directory)
        clock.now += 200

    monkeypatch.setattr(runtime.tempfile.TemporaryDirectory, "cleanup", delayed_cleanup)
    monkeypatch.setattr(runtime, "exchange_tcp_frame", exchange)
    with timing.turn_timing():
        for method in ("todo.read", "private-method"):
            with timing.turn_stage("host"), pytest.raises(runtime.EffectRuntimeResponseAmbiguous):
                runtime._request_with_info(
                    {"token": "private-token"}, params={"key": "private-argument"},
                    method=method, request_id="private-request", timeout=1,
                    large_local_snapshot=method == "todo.read",
                )
        clock.now = 5000
    assert sent == ["todo.read", "private-method"]
    assert "private" not in caplog.text
    timeline, detail = caplog.messages
    assert _rows(timeline)[-1][-2:] == [2, 250]
    assert _detail(detail) == [
        [1, "todo.read", 1, 325000, 125000, 325000, 1],
        [3, "other_rpc", 1, 125000, 125000, 125000, 0],
    ]


def test_details_bound_work_and_ignore_unknown_values(monkeypatch, caplog):
    clock = _clock(monkeypatch)
    with timing.turn_timing():
        timing.observe_turn_event("private-event")
        timing.observe_turn_event("stale_goal_authority")
        for _ in range(60):
            with timing.turn_stage("host"):
                for _ in range(3):
                    with timing.turn_cost("kernel_lock_poll"):
                        clock.now += 1
    timeline, detail = caplog.messages
    assert "Observed" in timeline and "capped=True" in timeline
    assert "private" not in detail and 'events={"unknown":1,"stale_goal_authority":1}' in detail
    assert "omitted_calls=108" in detail
    assert len(_detail(detail)) == 24
    assert _detail(detail)[0] == [1, "kernel_lock_poll", 3, 3000, 0, 1000, 0]


def test_timing_sink_cannot_turn_completed_startup_into_failure(monkeypatch):
    clock = _clock(monkeypatch)
    attempts = []

    def broken(*args):
        raise OSError("cannot log")

    monkeypatch.setattr(timing.logging.getLogger(timing.__name__), "warning", broken)
    with timing.turn_timing(), timing.slow_startup("host_dispatch"), timing.turn_cost("other_rpc"):
        attempts.append(1)
        clock.now = 6000
    assert attempts == [1]
