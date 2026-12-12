"""Cross-runtime convergence fitness checks for host registries, writer fence, and resume grammar."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from loopx.control_plane.coordination.legacy_writer_fence import (
    LEGACY_WRITER_FENCED_REMEDIATION,
    legacy_coordination_lease_lock_path,
    legacy_coordination_todo_lock_path,
    legacy_coordination_write_remediation,
    legacy_coordination_writer_fence_path,
)
from loopx.control_plane.scheduler.execution_context import HostSurface
from loopx.control_plane.todos.resume_condition import (
    normalize_supported_todo_resume_when,
    normalize_todo_resume_when_via_runtime,
)
from loopx.hosts.capabilities import (
    BUILTIN_HOST_ADAPTER_MODULES,
    RUNTIME_HOST_ALIASES,
    get_host_capabilities,
    list_host_capabilities,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TS_HOSTS_PATH = REPO_ROOT / "loopx" / "control_plane" / "hosts" / "host_harness_capabilities.ts"
TS_FENCE_PATH = REPO_ROOT / "loopx" / "control_plane" / "coordination" / "legacy_writer_fence.ts"

# Abstract scheduler surfaces that intentionally do not map to one built-in host adapter.
NON_HARNESS_HOST_SURFACES: frozenset[HostSurface] = frozenset(
    {
        HostSurface.GENERIC_CLI,
        HostSurface.LOCAL_SCHEDULER,
    }
)

# Existing scheduler surfaces whose dedicated HostHarnessCapabilities descriptor is tracked
# for future registration. This set is strictly zero-slack: adding a new HostSurface requires
# a canonical HostHarnessCapabilities descriptor/alias, and registering a descriptor for any
# surface below requires removing it from this set.
PENDING_HOST_HARNESS_DESCRIPTOR_SURFACES: frozenset[HostSurface] = frozenset(
    {
        HostSurface.ARK_MANAGED_AGENT,
        HostSurface.CODEX_APP_SSH,
        HostSurface.KIRO_CLI,
        HostSurface.KUNLUNCODE,
    }
)


def _run_node_json(script: str) -> object:
    completed = subprocess.run(
        [
            "node",
            "--no-warnings",
            "--experimental-strip-types",
            "--input-type=module",
            "-e",
            script,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(completed.stdout)


def test_host_registries_and_scheduler_surfaces_stay_converged() -> None:
    surface_values = [surface.value for surface in HostSurface]
    ts_snapshot = _run_node_json(
        f"import * as hosts from {json.dumps(TS_HOSTS_PATH.as_uri())};\n"
        f"const surfaces = {json.dumps(surface_values)};\n"
        "console.log(JSON.stringify({\n"
        "  canonical_ids: hosts.listHostCapabilities().map((d) => d.host_id),\n"
        "  aliases: Object.fromEntries(hosts.RUNTIME_HOST_ALIASES),\n"
        "  resolved: Object.fromEntries(surfaces.map((s) => [s, hosts.getHostCapabilities(s)?.host_id ?? null])),\n"
        "}));\n"
    )
    assert isinstance(ts_snapshot, dict)
    py_canonical_ids = [entry.host_id for entry in list_host_capabilities()]
    assert ts_snapshot["canonical_ids"] == py_canonical_ids
    assert sorted(BUILTIN_HOST_ADAPTER_MODULES) == py_canonical_ids
    assert ts_snapshot["aliases"] == dict(RUNTIME_HOST_ALIASES)

    canonical_set = set(py_canonical_ids)
    for alias, target in RUNTIME_HOST_ALIASES.items():
        assert target in canonical_set, f"alias {alias!r} targets unknown host {target!r}"

    ts_resolved = ts_snapshot["resolved"]
    assert isinstance(ts_resolved, dict)
    for surface in HostSurface:
        py_desc = get_host_capabilities(surface.value)
        py_id = py_desc.host_id if py_desc is not None else None
        assert ts_resolved[surface.value] == py_id, (
            f"TS and Python host capability resolution diverged for HostSurface.{surface.name}"
        )
        if py_id is not None:
            assert surface not in NON_HARNESS_HOST_SURFACES
            assert surface not in PENDING_HOST_HARNESS_DESCRIPTOR_SURFACES, (
                f"{surface.value} now resolves to {py_id}; remove it from PENDING_HOST_HARNESS_DESCRIPTOR_SURFACES"
            )
        else:
            assert surface in (NON_HARNESS_HOST_SURFACES | PENDING_HOST_HARNESS_DESCRIPTOR_SURFACES), (
                f"unclassified HostSurface.{surface.name} ({surface.value!r}) has no HostHarnessCapabilities "
                "descriptor or alias; register it in host_harness_capabilities.{ts,py}"
            )


def test_legacy_writer_fence_paths_and_remediation_match_typescript(tmp_path: Path) -> None:
    goals = ["goal-alpha", "loopx-continuous-optimization", "goal/with:symbols-2026"]
    guards = [
        {"status": "blocked", "authority_mode": "sqlite_v0", "fence_id": "fence_01"},
        {"status": "blocked", "authority_mode": "", "fence_id": None},
        {"status": "error", "reason": "custom fence read error"},
        {"status": "error"},
    ]
    ts_result = _run_node_json(
        f"import * as fence from {json.dumps(TS_FENCE_PATH.as_uri())};\n"
        f"const root = {json.dumps(str(tmp_path))};\n"
        f"const goals = {json.dumps(goals)};\n"
        f"const guards = {json.dumps(guards)};\n"
        "console.log(JSON.stringify({\n"
        "  template: fence.LEGACY_WRITER_FENCED_REMEDIATION,\n"
        "  paths: goals.map((g) => ({\n"
        "    goal: g,\n"
        "    fence: fence.legacyCoordinationWriterFencePath(root, g),\n"
        "    todo: fence.legacyCoordinationTodoLockPath(root, g),\n"
        "    lease: fence.legacyCoordinationLeaseLockPath(root, g),\n"
        "  })),\n"
        "  remediations: guards.map((guard) => fence.legacyCoordinationWriteRemediation('goal-alpha', guard)),\n"
        "}));\n"
    )
    assert isinstance(ts_result, dict)
    assert ts_result["template"] == LEGACY_WRITER_FENCED_REMEDIATION
    for row in ts_result["paths"]:
        goal_id = row["goal"]
        assert str(legacy_coordination_writer_fence_path(runtime_root=tmp_path, goal_id=goal_id)) == row["fence"]
        assert str(legacy_coordination_todo_lock_path(runtime_root=tmp_path, goal_id=goal_id)) == row["todo"]
        assert str(legacy_coordination_lease_lock_path(runtime_root=tmp_path, goal_id=goal_id)) == row["lease"]
    assert [
        legacy_coordination_write_remediation("goal-alpha", guard) for guard in guards
    ] == ts_result["remediations"]


@pytest.mark.parametrize(
    "raw_value",
    [
        "todo_done:todo_abc123",
        "TODO_DONE:TODO_ABC123",
        "monitor_changed:todo_mon1",
        "monitor_changed:todo_mon1@pr/status:v1",
        "pr_merged:#42",
        "pr_merged:loopx-project/loopx#10783",
        "capacity_available:gpu:a100",
        "resume_at:2026-12-10T10:00:00Z",
        "resume_at:2026-12-10t10:00:00.500000z",
        "resume_at:2026-12-10T10:00:00.000100Z",
        "resume_at:2026-12-10T10:00:00.000001Z",
        "resume_at:2026-12-10T10:00:00+08:00",
        "resume_at:2026-12-10T10:00:00+14:00",
        "resume_at:2026-12-10T10:00:00-14:00",
        # Negative / malformed edge cases must reject identically in both runtimes.
        "",
        "   ",
        "unknown_kind:foo",
        "todo_done:bad",
        "pr_merged:#0",
        "pr_merged:loopx-project/loopx#0",
        "monitor_changed:todo_mon1@",
        "resume_at:2026-12-10T24:00:00Z",
        "resume_at:2026-12-10T10:00:00+14:01",
        "resume_at:2026-12-10T10:00:00",
        "resume_at:0999-12-31T23:59:59Z",
    ],
)
def test_resume_condition_normalization_matches_typescript_runtime(raw_value: str) -> None:
    py_normalized = normalize_supported_todo_resume_when(raw_value)
    try:
        ts_normalized = normalize_todo_resume_when_via_runtime(raw_value)
    except ValueError:
        ts_normalized = None
    assert py_normalized == ts_normalized, (
        f"resume_when normalization diverged for {raw_value!r}: py={py_normalized!r}, ts={ts_normalized!r}"
    )
