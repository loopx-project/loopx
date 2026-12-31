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
        # Index by the *next* timeline row so repeated host intervals remain
        # separate. These are subsets of the row, never extra elapsed time.
        self.costs: dict[tuple[int, str], list[int]] = {}
        self.omitted = 0
        self.events: dict[str, int] = {}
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


def observe_turn_event(code: object) -> None:
    """Only existing typed outcomes and fixed observations, including on short refusals."""
    with suppress(Exception):
        if trace := getattr(_local, "trace", None):
            key = code if type(code) is str and code in (
                "stale_goal_authority", "stale_goal_instance", "goal_launch_not_allowed",
                "goal_authority_unavailable", "goal_stopped", "goal_not_registered",
                "original_result_recovered", "return_existing", "recovery_checked",
            ) else "unknown"
            trace.events[key] = trace.events.get(key, 0) + 1


@contextmanager
def turn_cost(operation: str, *, snapshot: bool = False) -> Iterator[None]:
    """Time a leaf operation, including setup and cleanup, on the caller thread.

    Only static labels or packaged method names. No parameters, exception text,
    paths, lock names or correlation IDs. The exchange is nested in wall time.
    """
    trace = getattr(_local, "trace", None)
    if trace is None:
        yield
        return
    index = len(trace.rows)
    try:
        start = time.monotonic_ns()
    except Exception:
        yield
        return
    exchange = trace.exchange
    try:
        yield
    finally:
        with suppress(Exception):
            key = (index, operation)
            if index >= 96 or index != len(trace.rows) or (key not in trace.costs and len(trace.costs) >= 128):
                trace.omitted += 1
            else:
                elapsed = time.monotonic_ns() - start
                row = trace.costs.setdefault(key, [0, 0, 0, 0, 0])
                row[0] += 1
                row[1] += elapsed
                row[2] += round((trace.exchange - exchange) * 1_000_000_000)
                row[3] = max(row[3], elapsed)
                row[4] += int(snapshot)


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
        if elapsed >= 5000 or trace.events:
            with suppress(Exception):
                logging.getLogger(__name__).warning(
                    "%s LoopX Turn start_ms=%d elapsed_ms=%d capped=%s "
                    "stage_wall_ms_cpu_ms_calls_exchange_ms=%s",
                    "Slow" if elapsed >= 5000 else "Observed", trace.start_ms, elapsed, len(trace.rows) == 96,
                    json.dumps(trace.rows, separators=(",", ":")),
                )
                if trace.costs or trace.omitted or trace.events:
                    top = sorted(trace.costs.items(), key=lambda item: -item[1][1])
                    omitted = trace.omitted + sum(values[0] for _, values in top[24:])
                    detail = [
                        [index, name, count, wall // 1000, rpc // 1000, peak // 1000, snapshots]
                        for (index, name), (count, wall, rpc, peak, snapshots) in top[:24]
                    ]
                    logging.getLogger(__name__).warning(
                        "LoopX Turn detail start_ms=%d elapsed_ms=%d omitted_calls=%d events=%s "
                        "row_operation_calls_wall_us_exchange_us_peak_us_snapshot_requests=%s",
                        trace.start_ms, elapsed, omitted, json.dumps(trace.events, separators=(",", ":")),
                        json.dumps(detail, separators=(",", ":")),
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
            with suppress(Exception):
                logging.getLogger(__name__).warning(
                    "Slow LoopX startup stage=%s end_ms=%d elapsed_ms=%d thread_cpu_ms=%d returned=%s",
                    stage, time.time_ns() // 1_000_000, elapsed // 1_000_000,
                    (time.thread_time_ns() - cpu) // 1_000_000, completed,
                )
