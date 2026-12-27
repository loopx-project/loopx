"""Observe collection and execution in the existing release pytest process."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest


class Partition:
    def __init__(self) -> None:
        self.collected: list[str] = []
        self.completed: list[str] = []
        self.collection_skips = 0
        self.item_skips = 0

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        # Skipped modules produce JUnit cases without running a test item.
        if report.skipped:
            self.collection_skips += 1

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped:
            self.item_skips += 1

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, items: list[pytest.Item]) -> None:
        # Both splitters run trylast. Sorting a copy preserves their input order.
        self.collected = sorted(item.nodeid for item in items)

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self.completed.append(nodeid)

    def write(self, path: Path) -> None:
        # Ordinals are comparable across workers only for the same collection.
        positions = {nodeid: index for index, nodeid in enumerate(self.collected)}
        if len(positions) != len(self.collected) or any(nodeid not in positions for nodeid in self.completed):
            raise ValueError("Ambiguous pytest release partition")
        path.write_text(json.dumps({
            "collection_sha256": hashlib.sha256(json.dumps(self.collected).encode()).hexdigest(),
            "size": len(self.collected),
            "collection_skips": self.collection_skips,
            "item_skips": self.item_skips,
            "completed": [positions[nodeid] for nodeid in self.completed],
        }), encoding="utf-8")


if __name__ == "__main__":
    destination = Path(sys.argv.pop(1))
    partition = Partition()
    result = pytest.main(plugins=[partition])
    if result == pytest.ExitCode.OK:
        partition.write(destination)
    sys.exit(result)
