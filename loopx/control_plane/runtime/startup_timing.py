"""Local diagnostics for slow Turn and Quota boundaries. No prompt or identity fields."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
import json
import logging
from threading import local
import time


# A synchronous Turn owns its calling thread. Never inherit its clocks in a
# background worker or pool task. Do not keep a trace on the session or receipt.
_local = local()


class _Timeline:
    def __init__(self, stage: str) -> None:
        self.start_ms = time.time_ns() // 1_000_000
        self.start = time.monotonic_ns()
        self.cpu = time.thread_time_ns()
        self.calls = 0
        self.exchange = 0.0
        self.stage = stage
        self.rows: list[tuple[str, int, int, int, int]] = []

    def switch(self, stage: str) -> str:
        previous, self.stage = self.stage, stage
        # The label names the interval just ended. Adjacent differences
        # partition wall time, even when a launch recheck runs inside a Host.
        if len(self.rows) < 96:
            self.rows.append((
                previous, (time.monotonic_ns() - self.start) // 1_000_000,
                (time.thread_time_ns() - self.cpu) // 1_000_000, self.calls, int(self.exchange * 1000),
            ))
        return previous


def observe_exchange(elapsed: float) -> None:
    """Transport wall time includes the service and scheduling, not just IO."""
    if trace := getattr(_local, "trace", None):
        trace.calls += 1
        trace.exchange += elapsed


@contextmanager
def turn_stage(stage: str) -> Iterator[None]:
    trace = getattr(_local, "trace", None)
    if trace is None:
        yield
        return
    parent = trace.switch(stage)
    try:
        yield
    finally:
        trace.switch(parent)


@contextmanager
def turn_timing(stage: str = "command") -> Iterator[None]:
    """One bounded local record. Times and exchange counts are cumulative.

    This measures the command, not the earlier queue or the later delivery.
    No user arguments, receipt keys, model content or error text are retained.
    """
    parent = getattr(_local, "trace", None)
    trace = _local.trace = _Timeline(stage)
    try:
        yield
    finally:
        _local.trace = parent
        trace.switch("end")
        elapsed = (time.monotonic_ns() - trace.start) // 1_000_000
        # A diagnostic sink must not turn a completed effect into a retry.
        if elapsed >= 5000:
            with suppress(Exception):
                logging.getLogger(__name__).warning(
                    "Slow LoopX Turn start_ms=%d elapsed_ms=%d capped=%s "
                    "stage_wall_ms_cpu_ms_calls_exchange_ms=%s",
                    trace.start_ms, elapsed, len(trace.rows) == 96,
                    json.dumps(trace.rows, separators=(",", ":")),
                )


@contextmanager
def slow_startup(stage: str) -> Iterator[None]:
    """Compare elapsed time with caller CPU. The difference includes other processes and waits."""
    start = time.monotonic_ns()
    cpu = time.thread_time_ns()
    completed = False
    try:
        with turn_stage(stage):
            yield
        completed = True
    finally:
        elapsed = time.monotonic_ns() - start
        if elapsed >= 5_000_000_000:
            logging.getLogger(__name__).warning(
                "Slow LoopX startup stage=%s end_ms=%d elapsed_ms=%d thread_cpu_ms=%d returned=%s",
                stage, time.time_ns() // 1_000_000, elapsed // 1_000_000,
                (time.thread_time_ns() - cpu) // 1_000_000, completed,
            )
