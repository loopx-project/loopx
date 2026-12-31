"""Observe collection and execution in the existing release pytest process."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest
from _pytest.junitxml import bin_xml_escape, mangle_test_address


class Partition:
    def __init__(self) -> None:
        self.collected: list[str] = []
        self.completed: list[str] = []
        self.collection_skips: list[str] = []
        self.item_skips: set[str] = set()
        self.prefix = ""

    def pytest_configure(self, config: pytest.Config) -> None:
        self.prefix = config.getoption("junitprefix") or ""

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        # Skipped modules produce JUnit cases without running a test item.
        if report.skipped:
            self.collection_skips.append(report.nodeid)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped:
            self.item_skips.add(report.nodeid)

    def pytest_itemcollected(self, item: pytest.Item) -> None:
        # A conftest with tryfirst can filter items before any other
        # collection_modifyitems hook with the same priority.
        self.collected.append(item.nodeid)

    def pytest_runtest_logfinish(self, nodeid: str) -> None:
        self.completed.append(nodeid)

    def _case(self, nodeid: str, skipped: bool) -> tuple[str, str, bool]:
        # Use the worker's own pytest codec. Parameter IDs can contain "::".
        *parents, name = mangle_test_address(nodeid)
        if self.prefix:
            parents.insert(0, self.prefix)
        return ".".join(parents), bin_xml_escape(name), skipped

    def write(self, path: Path) -> None:
        # Ordinals are comparable across workers only for the same collection.
        self.collected.sort()
        positions = {nodeid: index for index, nodeid in enumerate(self.collected)}
        if len(positions) != len(self.collected) or any(nodeid not in positions for nodeid in self.completed):
            raise ValueError("Ambiguous pytest release partition")
        cases = [self._case(nodeid, nodeid in self.item_skips) for nodeid in self.completed]
        cases.extend(self._case(nodeid, True) for nodeid in self.collection_skips)
        path.write_text(json.dumps({
            "collection_sha256": hashlib.sha256(json.dumps(self.collected).encode()).hexdigest(),
            "size": len(self.collected),
            "collection_skips": len(self.collection_skips),
            "item_skips": len(self.item_skips),
            "cases_sha256": hashlib.sha256(json.dumps(sorted(cases)).encode()).hexdigest(),
            "completed": [positions[nodeid] for nodeid in self.completed],
        }), encoding="utf-8")


if __name__ == "__main__":
    destination = Path(sys.argv.pop(1))
    partition = Partition()
    result = pytest.main(plugins=[partition])
    if result == pytest.ExitCode.OK:
        if "--collect-only" in sys.argv:
            destination.write_text(json.dumps(sorted(partition.collected)), encoding="utf-8")
        else:
            partition.write(destination)
    sys.exit(result)
