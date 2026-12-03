"""Compare the saved failure selection at two pinned source revisions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

ROOT = Path.cwd()
LAB = Path(__file__).resolve().parent
PHASES = ("base", "candidate")
MIGRATION_CASE = (
    "tests/control_plane/test_local_state_migration_native.py::"
    "test_migrated_native_goal_can_read_and_advance_without_losing_rollback_safety"
)


def pytest(args: list[str], *, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "pytest", *args],
        cwd=ROOT, check=False, capture_output=capture, text=capture, timeout=1200,
    )


def report_events(report: Path) -> dict[str, str]:
    if not report.is_file():
        return {}
    events = {}
    for entry in ET.parse(report).iter("testcase"):
        node = entry.attrib["classname"].replace(".", "/") + ".py::" + entry.attrib["name"]
        event = next((label for label in ("failure", "error", "skipped")
                      if entry.find(label) is not None), "passed")
        if node in events:
            raise RuntimeError(f"Multiple results for {node}")
        events[node] = event
    return events


def mapped_node(original: str, collected: set[str]) -> list[str]:
    if original in collected:
        return [original]
    if original == MIGRATION_CASE + "[sqlite]":
        substitutes = [MIGRATION_CASE + "[" + mode + "-sqlite]" for mode in ("read-only", "write")]
        if all(node in collected for node in substitutes):
            return substitutes
    return []


def phase_run(phase: str, source: str, group: int, originals: list[str]) -> dict:
    subprocess.run(["git", "switch", "--detach", source], check=True, cwd=ROOT, timeout=40)
    observed = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    if observed != source:
        raise RuntimeError(f"Working tree does not match {phase}")
    candidates = sorted({n.split("::", 1)[0] for n in originals})
    files = [name for name in candidates if (ROOT / name).is_file()]
    collection = pytest(["-q", "--collect-only", *files], capture=True)
    if collection.returncode != 0:
        sys.stdout.write(collection.stdout[-6000:])
        sys.stderr.write(collection.stderr[-4000:])
        raise RuntimeError(f"Test collection failed for {phase}/{group}")
    collected = {row.strip() for row in collection.stdout.splitlines()
                 if row.startswith("tests/") and "::" in row}
    mapping = {node: mapped_node(node, collected) for node in originals}
    selected = sorted(set().union(*mapping.values()))
    if not selected:
        raise RuntimeError(f"No test cases mapped for {phase}/{group}")
    report = LAB / f"{phase}-{group}.xml"
    result = pytest(["-q", "--tb=short", "--basetemp", str(LAB / f"t-{phase}-{group}"),
                     "--junitxml", str(report), "-n", "2", "--dist", "load", *selected])
    events = report_events(report)
    statuses = {}
    for original, mapped in mapping.items():
        if not mapped:
            statuses[original] = {"status": "unmapped", "nodes": {}}
            continue
        rows = {actual: events.get(actual, "not_run") for actual in mapped}
        status = next((value for value in ("failure", "error", "not_run", "skipped")
                       if value in rows.values()), "passed")
        statuses[original] = {"status": status, "nodes": rows}
    return {"source": source, "pytest_exit": result.returncode, "cases": statuses}


def main() -> int:
    group = int(sys.argv[1])
    manifest = json.loads((LAB / "case-manifest.json").read_text(encoding="utf-8"))
    originals = manifest["groups"][group]
    results = {"group": group, "reference_run": manifest["reference_run"], "phases": {}}
    results["python"] = sys.version.split()[0]
    results["node"] = subprocess.check_output(["node", "--version"], text=True).strip()
    results["runner_os"] = os.environ.get("RUNNER_OS")
    destination = LAB / f"group-{group}.json"
    for phase in PHASES:
        results["phases"][phase] = phase_run(phase, manifest[phase], group, originals)
        destination.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return 0 if all(row["pytest_exit"] in (0, 1) for row in results["phases"].values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
