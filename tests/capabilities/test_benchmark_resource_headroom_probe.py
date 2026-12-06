from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from loopx.capabilities.benchmark_toolkit import (
    admit_benchmark_case,
    build_benchmark_concurrency_config,
    configure_benchmark_concurrency_envelope,
    default_benchmark_concurrency_envelope_path,
    normalize_benchmark_resource_headroom_receipt,
    parse_darwin_swapusage,
    parse_darwin_vm_stat_reclaimable_bytes,
    probe_benchmark_resource_headroom,
)
from tests.source_cli import run_source_cli

_HEALTHY_DARWIN_VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               500000.
Pages active:                             800000.
Pages inactive:                           400000.
Pages speculative:                         10000.
Pages throttled:                               0.
Pages wired down:                         390000.
Pages purgeable:                           20000.
"""


def _check_map(receipt: dict[str, object]) -> dict[str, str]:
    checks = receipt["checks"]
    assert isinstance(checks, list)
    return {str(item["kind"]): str(item["state"]) for item in checks if isinstance(item, dict)}


def test_darwin_swap_saturation_and_pressure_fail_closed(tmp_path: Path) -> None:
    now = datetime(2026, 12, 6, 4, 30, tzinfo=UTC)
    persistent = tmp_path / "persistent"
    temporary = tmp_path / "scratch"
    persistent.mkdir()
    temporary.mkdir()

    def saturated_swap_runner(argv: list[str]) -> str | None:
        if argv == ["vm_stat"]:
            return _HEALTHY_DARWIN_VM_STAT
        if argv == ["sysctl", "vm.swapusage"]:
            return "vm.swapusage: total = 65536.00M  used = 64790.50M  free = 745.50M  (encrypted)\n"
        if argv == ["memory_pressure"]:
            return "System-wide memory free percentage: 38%\n"
        if argv == ["sysctl", "-n", "kern.maxprocperuid"]:
            return "2666\n"
        if argv[:2] == ["ps", "-u"]:
            return "101\n102\n103\n"
        return None

    saturated = probe_benchmark_resource_headroom(
        persistent_path=persistent,
        temporary_path=temporary,
        provider_capacity_state="sufficient",
        min_persistent_free_bytes=1024,
        min_temporary_free_bytes=1024,
        observed_at=now,
        platform_name="darwin",
        run_command=saturated_swap_runner,
    )
    assert normalize_benchmark_resource_headroom_receipt(saturated) == saturated
    states = _check_map(saturated)
    assert states["memory"] == "insufficient"
    assert states["persistent_storage"] == "sufficient"
    assert states["temporary_storage"] == "sufficient"
    assert states["process_capacity"] == "sufficient"
    assert states["provider_capacity"] == "sufficient"

    # Concurrency envelope with --require-resource-headroom-receipt rejects saturated host memory.
    envelope_path = default_benchmark_concurrency_envelope_path(
        project=tmp_path, goal_id="fixture-goal"
    )
    configure_benchmark_concurrency_envelope(
        envelope_path,
        build_benchmark_concurrency_config(
            max_active_cases=2,
            require_resource_headroom_receipt=True,
        ),
        execute=True,
    )
    denied = admit_benchmark_case(
        envelope_path,
        run_id="run-swap-saturated",
        case_id="ffmpeg_swscale_reimplementation",
        arm_role="baseline",
        resource_headroom_receipt=saturated,
        admitted_at=(now + timedelta(seconds=5)).isoformat(),
        execute=True,
    )
    assert denied["admitted"] is False
    assert "memory_insufficient" in denied["reason_codes"]


def test_darwin_healthy_and_low_memory_pressure_transitions(tmp_path: Path) -> None:
    now = datetime(2026, 12, 6, 4, 35, tzinfo=UTC)
    assert parse_darwin_swapusage(
        "vm.swapusage: total = 35840.00M  used = 12000.00M  free = 23840.00M"
    ) == (35840 * (1 << 20), 12000 * (1 << 20), 23840 * (1 << 20))
    assert parse_darwin_vm_stat_reclaimable_bytes(_HEALTHY_DARWIN_VM_STAT) == (
        (500000 + 400000 + 10000 + 20000) * 16384
    )

    pressure_pct = {"value": 73}
    swap_line = {
        # Real macOS dynamic swapfile allocation keeps <=1 GiB free in allocated
        # segments (8704 / 9216 = 94.4% of dynamic segments, 13.3% of 64 GiB RAM).
        "value": "vm.swapusage: total = 9216.00M  used = 8704.00M  free = 512.00M  (encrypted)\n"
    }

    def runner(argv: list[str]) -> str | None:
        if argv == ["vm_stat"]:
            return _HEALTHY_DARWIN_VM_STAT
        if argv == ["sysctl", "vm.swapusage"]:
            return swap_line["value"]
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return "68719476736\n"
        if argv == ["memory_pressure"]:
            return f"System-wide memory free percentage: {pressure_pct['value']}%\n"
        if argv == ["sysctl", "-n", "kern.maxprocperuid"]:
            return "2666\n"
        if argv[:2] == ["ps", "-u"]:
            return "101\n102\n"
        return None

    healthy = probe_benchmark_resource_headroom(
        persistent_path=tmp_path,
        temporary_path=tmp_path,
        min_persistent_free_bytes=1024,
        min_temporary_free_bytes=1024,
        observed_at=now,
        platform_name="darwin",
        run_command=runner,
    )
    assert _check_map(healthy)["memory"] == "sufficient"

    pressure_pct["value"] = 12
    pressured = probe_benchmark_resource_headroom(
        persistent_path=tmp_path,
        temporary_path=tmp_path,
        min_persistent_free_bytes=1024,
        min_temporary_free_bytes=1024,
        observed_at=now,
        platform_name="darwin",
        run_command=runner,
    )
    assert _check_map(pressured)["memory"] == "insufficient"


def test_linux_meminfo_and_omitted_storage_paths_fail_closed(tmp_path: Path) -> None:
    now = datetime(2026, 12, 6, 4, 40, tzinfo=UTC)
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal:       32768000 kB\n"
        "MemAvailable:    8388608 kB\n"
        "SwapTotal:       4194304 kB\n"
        "SwapFree:        3145728 kB\n",
        encoding="utf-8",
    )

    # Omitted persistent/temporary paths must report unresolved rather than probing /tmp.
    omitted = probe_benchmark_resource_headroom(
        observed_at=now,
        platform_name="linux",
        linux_meminfo_path=meminfo,
    )
    states = _check_map(omitted)
    assert states["memory"] == "sufficient"
    assert states["persistent_storage"] == "unresolved"
    assert states["temporary_storage"] == "unresolved"
    serialized = json.dumps(omitted)
    assert str(tmp_path) not in serialized

    meminfo.write_text(
        "MemTotal:       32768000 kB\n"
        "MemAvailable:    1048576 kB\n",
        encoding="utf-8",
    )
    low_mem = probe_benchmark_resource_headroom(
        persistent_path=tmp_path,
        temporary_path=tmp_path,
        min_persistent_free_bytes=1024,
        min_temporary_free_bytes=1024,
        observed_at=now,
        platform_name="linux",
        linux_meminfo_path=meminfo,
    )
    assert _check_map(low_mem)["memory"] == "insufficient"


def test_cli_resource_headroom_probe_roundtrip(tmp_path: Path) -> None:
    unresolved_proc = run_source_cli(
        [
            "benchmark",
            "resource-headroom-probe",
            "--require-sufficient",
            "--format",
            "json",
        ],
        check=False,
    )
    assert unresolved_proc.returncode == 2
    unresolved_payload = json.loads(unresolved_proc.stdout)
    assert unresolved_payload["schema_version"] == "benchmark_resource_headroom_receipt_v0"
    assert _check_map(unresolved_payload)["persistent_storage"] == "unresolved"

    # Without --require-sufficient, observation succeeds with exit 0 while preserving unresolved checks.
    observe_only = run_source_cli(
        ["benchmark", "resource-headroom-probe", "--format", "json"]
    )
    assert observe_only.returncode == 0

    out_file = tmp_path / "headroom.json"
    ok_proc = run_source_cli(
        [
            "benchmark",
            "resource-headroom-probe",
            "--persistent-path",
            str(tmp_path),
            "--temporary-path",
            str(tmp_path),
            "--provider-capacity-state",
            "sufficient",
            "--min-available-memory-bytes",
            "0",
            "--max-swap-used-ratio",
            "1.0",
            "--min-macos-memory-free-percent",
            "0",
            "--min-persistent-free-bytes",
            "1",
            "--min-temporary-free-bytes",
            "1",
            "--min-file-descriptors",
            "1",
            "--min-process-headroom",
            "0",
            "--require-sufficient",
            "--output",
            str(out_file),
            "--format",
            "json",
        ]
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert normalize_benchmark_resource_headroom_receipt(written) == written
    assert all(item["state"] == "sufficient" for item in written["checks"])
