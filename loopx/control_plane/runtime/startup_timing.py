"""Local diagnostics for slow host startup boundaries. No prompt or identity fields."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import logging
import time


@contextmanager
def slow_startup(stage: str) -> Iterator[None]:
    """Compare elapsed time with caller CPU. The difference includes other processes and waits."""
    start = time.monotonic_ns()
    cpu = time.thread_time_ns()
    completed = False
    try:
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
