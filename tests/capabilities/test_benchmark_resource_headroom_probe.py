from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
import pytest

from loopx.capabilities.benchmark_toolkit import (
    admit_benchmark_case,
    build_benchmark_adaptive_concurrency_decision,
    build_benchmark_adaptive_concurrency_policy,
    build_benchmark_concurrency_config,
    configure_benchmark_concurrency_envelope,
    default_benchmark_concurrency_envelope_path,
    normalize_benchmark_resource_headroom_receipt,
    parse_darwin_swapusage,
    parse_darwin_vm_stat_reclaimable_bytes,
    probe_benchmark_resource_headroom,
    read_benchmark_concurrency_envelope,
)
from loopx.capabilities.benchmark_toolkit import resource_headroom as resource_headroom_module
from loopx.entrypoint import main as loopx_main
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
        persistent_path=persistent, temporary_path=temporary,
        provider_capacity_state="sufficient",
        min_persistent_free_bytes=1024, min_temporary_free_bytes=1024,
        observed_at=now, platform_name="darwin", run_command=saturated_swap_runner,
    )
    assert normalize_benchmark_resource_headroom_receipt(saturated) == saturated
    states = _check_map(saturated)
    assert states["memory"] == "insufficient"
    assert states["persistent_storage"] == "sufficient"
    assert states["temporary_storage"] == "sufficient"
    assert states["process_capacity"] == "sufficient"
    assert states["provider_capacity"] == "sufficient"

    # Concurrency envelope with --require-resource-headroom-receipt rejects saturated host memory.
    envelope_path = default_benchmark_concurrency_envelope_path(project=tmp_path, goal_id="fixture-goal")
    configure_benchmark_concurrency_envelope(
        envelope_path,
        build_benchmark_concurrency_config(max_active_cases=2, require_resource_headroom_receipt=True),
        execute=True,
    )
    denied = admit_benchmark_case(
        envelope_path, run_id="run-swap-saturated", case_id="ffmpeg_swscale_reimplementation",
        arm_role="baseline", resource_headroom_receipt=saturated,
        admitted_at=(now + timedelta(seconds=5)).isoformat(), execute=True,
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
        persistent_path=tmp_path, temporary_path=tmp_path,
        min_persistent_free_bytes=1024, min_temporary_free_bytes=1024,
        observed_at=now, platform_name="darwin", run_command=runner,
    )
    assert _check_map(healthy)["memory"] == "sufficient"

    pressure_pct["value"] = 12
    pressured = probe_benchmark_resource_headroom(
        persistent_path=tmp_path, temporary_path=tmp_path,
        min_persistent_free_bytes=1024, min_temporary_free_bytes=1024,
        observed_at=now, platform_name="darwin", run_command=runner,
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
        observed_at=now, platform_name="linux", linux_meminfo_path=meminfo,
    )
    states = _check_map(omitted)
    assert states["memory"] == "sufficient"
    assert states["persistent_storage"] == "unresolved"
    assert states["temporary_storage"] == "unresolved"
    assert str(tmp_path) not in json.dumps(omitted)

    meminfo.write_text("MemTotal:       32768000 kB\nMemAvailable:    1048576 kB\n", encoding="utf-8")
    low_mem = probe_benchmark_resource_headroom(
        persistent_path=tmp_path, temporary_path=tmp_path,
        min_persistent_free_bytes=1024, min_temporary_free_bytes=1024,
        observed_at=now, platform_name="linux", linux_meminfo_path=meminfo,
    )
    assert _check_map(low_mem)["memory"] == "insufficient"


def test_cli_resource_headroom_probe_roundtrip(tmp_path: Path) -> None:
    unresolved_proc = run_source_cli(
        ["benchmark", "resource-headroom-probe", "--require-sufficient", "--format", "json"],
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
            "benchmark", "resource-headroom-probe",
            "--persistent-path", str(tmp_path / "future-artifacts" / "run-1"),
            "--temporary-path", str(tmp_path),
            "--provider-capacity-state", "sufficient",
            "--min-available-memory-bytes", "0",
            "--max-swap-used-ratio", "1.0",
            "--min-macos-memory-free-percent", "0",
            "--min-persistent-free-bytes", "1",
            "--min-temporary-free-bytes", "1",
            "--min-file-descriptors", "1",
            "--min-process-headroom", "0",
            "--require-sufficient",
            "--output", str(out_file),
            "--format", "json",
        ]
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    written = json.loads(out_file.read_text(encoding="utf-8"))
    assert normalize_benchmark_resource_headroom_receipt(written) == written
    assert all(item["state"] == "sufficient" for item in written["checks"])


@pytest.mark.skipif(os.name != "posix", reason="POSIX RLIMIT_NOFILE probe")
def test_finite_soft_limit_unreadable_open_fds_reports_unresolved_and_holds_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import resource

    now = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)

    def healthy_darwin_runner(argv: list[str]) -> str | None:
        if argv == ["vm_stat"]:
            return _HEALTHY_DARWIN_VM_STAT
        if argv == ["sysctl", "vm.swapusage"]:
            return "vm.swapusage: total = 9216.00M  used = 2048.00M  free = 7168.00M\n"
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return "68719476736\n"
        if argv == ["memory_pressure"]:
            return "System-wide memory free percentage: 75%\n"
        if argv == ["sysctl", "-n", "kern.maxprocperuid"]:
            return "2666\n"
        if argv[:2] == ["ps", "-u"]:
            return "101\n102\n"
        return None

    real_getrlimit = resource.getrlimit

    def fake_finite_getrlimit(kind: int) -> tuple[int, int]:
        return (300, 300) if kind == resource.RLIMIT_NOFILE else real_getrlimit(kind)

    def probe_once() -> dict[str, Any]:
        return probe_benchmark_resource_headroom(
            persistent_path=tmp_path, temporary_path=tmp_path, provider_capacity_state="sufficient",
            min_persistent_free_bytes=1, min_temporary_free_bytes=1, min_file_descriptors=256,
            observed_at=now, platform_name="darwin", run_command=healthy_darwin_runner,
        )

    monkeypatch.setattr(resource, "getrlimit", fake_finite_getrlimit)

    monkeypatch.setattr(resource_headroom_module, "_count_open_fds", lambda: 40)
    sufficient_receipt = probe_once()
    assert all(item["state"] == "sufficient" for item in sufficient_receipt["checks"])

    monkeypatch.setattr(resource_headroom_module, "_count_open_fds", lambda: 80)
    assert _check_map(probe_once())["file_descriptors"] == "insufficient"

    monkeypatch.undo()
    monkeypatch.setattr(resource, "getrlimit", fake_finite_getrlimit)

    def unreadable_scandir(_path: object) -> object:
        raise PermissionError("descriptor directory unreadable")

    monkeypatch.setattr(os, "scandir", unreadable_scandir)
    assert resource_headroom_module._count_open_fds() is None

    unresolved_receipt = probe_once()
    assert _check_map(unresolved_receipt) == {
        "file_descriptors": "unresolved",
        "memory": "sufficient",
        "persistent_storage": "sufficient",
        "process_capacity": "sufficient",
        "provider_capacity": "sufficient",
        "temporary_storage": "sufficient",
    }

    envelope_path = default_benchmark_concurrency_envelope_path(project=tmp_path, goal_id="fd-unresolved-goal")
    configure_benchmark_concurrency_envelope(
        envelope_path,
        build_benchmark_concurrency_config(
            max_active_cases=2, target_active_cases=1, require_resource_headroom_receipt=True,
        ),
        execute=True,
    )
    denied = admit_benchmark_case(
        envelope_path, run_id="run-fd-unresolved", case_id="case-fd-unresolved",
        arm_role="baseline", resource_headroom_receipt=unresolved_receipt,
        admitted_at=(now + timedelta(seconds=5)).isoformat(), execute=True,
    )
    assert denied["admitted"] is False
    assert denied["reason_codes"] == ["file_descriptors_unresolved"]

    envelope = read_benchmark_concurrency_envelope(envelope_path)
    assert envelope is not None
    decision = build_benchmark_adaptive_concurrency_decision(
        envelope,
        policy=build_benchmark_adaptive_concurrency_policy(),
        feedback={
            "schema_version": "benchmark_concurrency_feedback_v0",
            "observed_envelope_updated_at": envelope["updated_at"],
            "window_started_at": now.isoformat().replace("+00:00", "Z"),
            "observed_at": (now + timedelta(seconds=10)).isoformat().replace("+00:00", "Z"),
            "expires_at": (now + timedelta(seconds=120)).isoformat().replace("+00:00", "Z"),
            "saturated_healthy_window_streak": 3,
            "launch_attempts": 1,
            "launch_failures": 0,
            "provider_capacity_rejections": 0,
            "runner_invalid_transitions": 0,
        },
        resource_headroom_receipt=unresolved_receipt,
        decided_at=(now + timedelta(seconds=15)).isoformat().replace("+00:00", "Z"),
    )
    assert decision["action"] == "hold"
    assert decision["reason_codes"] == ["file_descriptors_unresolved"]

    rlim_inf = getattr(resource, "RLIM_INFINITY", -1)
    unlimited_value = rlim_inf if rlim_inf > 0 else -1
    monkeypatch.setattr(
        resource,
        "getrlimit",
        lambda kind: (unlimited_value, unlimited_value)
        if kind == resource.RLIMIT_NOFILE
        else real_getrlimit(kind),
    )
    assert _check_map(probe_once())["file_descriptors"] == "sufficient"


@pytest.mark.skipif(os.name != "posix", reason="POSIX RLIMIT_NOFILE CLI probe")
def test_cli_resource_headroom_probe_finite_fd_limit_strict_modes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import resource

    real_getrlimit = resource.getrlimit
    monkeypatch.setattr(
        resource,
        "getrlimit",
        lambda kind: (300, 300) if kind == resource.RLIMIT_NOFILE else real_getrlimit(kind),
    )

    def run_probe(out_path: Path, open_fds: int | None) -> tuple[int, dict[str, Any]]:
        monkeypatch.setattr(resource_headroom_module, "_count_open_fds", lambda: open_fds)
        capsys.readouterr()
        rc = loopx_main(
            [
                "benchmark", "resource-headroom-probe",
                "--persistent-path", str(tmp_path), "--temporary-path", str(tmp_path),
                "--provider-capacity-state", "sufficient", "--min-available-memory-bytes", "0",
                "--max-swap-used-ratio", "1.0", "--min-macos-memory-free-percent", "0",
                "--min-persistent-free-bytes", "1", "--min-temporary-free-bytes", "1",
                "--min-file-descriptors", "256", "--min-process-headroom", "0",
                "--require-sufficient", "--output", str(out_path), "--format", "json",
            ]
        )
        stdout_payload = json.loads(capsys.readouterr().out)
        file_payload = json.loads(out_path.read_text(encoding="utf-8"))
        assert stdout_payload == file_payload
        return rc, file_payload

    ok_rc, ok_file = run_probe(tmp_path / "fd-sufficient.json", 40)
    assert ok_rc == 0
    assert _check_map(ok_file)["file_descriptors"] == "sufficient"

    low_rc, low_file = run_probe(tmp_path / "fd-insufficient.json", 80)
    assert low_rc == 2
    assert _check_map(low_file)["file_descriptors"] == "insufficient"

    unresolved_out = tmp_path / "fd-unresolved.json"
    unresolved_rc, unresolved_file = run_probe(unresolved_out, None)
    assert unresolved_rc == 2
    assert _check_map(unresolved_file)["file_descriptors"] == "unresolved"
    assert all(
        state == "sufficient"
        for kind, state in _check_map(unresolved_file).items()
        if kind != "file_descriptors"
    )

    capsys.readouterr()
    assert (
        loopx_main(
            [
                "benchmark", "concurrency-configure",
                "--goal-id", "cli-fd-goal",
                "--project", str(tmp_path),
                "--max-active-cases", "2",
                "--require-resource-headroom-receipt",
                "--execute", "--format", "json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    admit_rc = loopx_main(
        [
            "benchmark", "concurrency-admit",
            "--goal-id", "cli-fd-goal",
            "--project", str(tmp_path),
            "--run-id", "run-cli-fd-unresolved",
            "--case-id", "case-cli-fd-unresolved",
            "--arm-role", "baseline",
            "--resource-headroom-json", str(unresolved_out),
            "--execute", "--format", "json",
        ]
    )
    admit_payload = json.loads(capsys.readouterr().out)
    assert admit_rc == 2
    assert admit_payload["admitted"] is False
    assert admit_payload["reason_codes"] == ["file_descriptors_unresolved"]


def test_cli_storage_probe_rejects_non_directory_and_unusable_anchors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    regular_file = tmp_path / "plain-file"
    regular_file.write_text("not a directory\n", encoding="utf-8")
    broken_link = tmp_path / "broken-mount"
    broken_link.symlink_to(tmp_path / "missing-target")
    file_link = tmp_path / "file-link"
    file_link.symlink_to(regular_file)

    unusable_candidates = [
        regular_file,
        regular_file / "artifacts",
        regular_file / ".." / "escaped",
        broken_link,
        broken_link / "artifacts",
        file_link / "artifacts",
    ]
    ro_dir = tmp_path / "readonly-dir"
    ro_dir.mkdir(mode=0o500)
    if not os.access(ro_dir, os.W_OK):
        unusable_candidates.extend([ro_dir, ro_dir / "artifacts"])
    try:
        for idx, bad_path in enumerate(unusable_candidates):
            out_path = tmp_path / f"bad-storage-{idx}.json"
            capsys.readouterr()
            rc = loopx_main(
                [
                    "benchmark", "resource-headroom-probe",
                    "--persistent-path", str(bad_path),
                    "--temporary-path", str(tmp_path),
                    "--provider-capacity-state", "sufficient",
                    "--min-available-memory-bytes", "0",
                    "--max-swap-used-ratio", "1.0",
                    "--min-macos-memory-free-percent", "0",
                    "--min-persistent-free-bytes", "1",
                    "--min-temporary-free-bytes", "1",
                    "--min-file-descriptors", "1",
                    "--min-process-headroom", "0",
                    "--require-sufficient",
                    "--output", str(out_path),
                    "--format", "json",
                ]
            )
            stdout_payload = json.loads(capsys.readouterr().out)
            disk_payload = json.loads(out_path.read_text(encoding="utf-8"))
            assert rc == 2, bad_path
            assert stdout_payload == disk_payload
            assert _check_map(disk_payload)["persistent_storage"] == "unresolved"
    finally:
        ro_dir.chmod(0o700)

    capsys.readouterr()
    assert (
        loopx_main(
            [
                "benchmark", "concurrency-configure",
                "--goal-id", "bad-storage-goal",
                "--project", str(tmp_path),
                "--max-active-cases", "2",
                "--require-resource-headroom-receipt",
                "--execute", "--format", "json",
            ]
        )
        == 0
    )
    capsys.readouterr()
    admit_rc = loopx_main(
        [
            "benchmark", "concurrency-admit",
            "--goal-id", "bad-storage-goal",
            "--project", str(tmp_path),
            "--run-id", "run-bad-storage",
            "--case-id", "case-bad-storage",
            "--arm-role", "baseline",
            "--resource-headroom-json", str(tmp_path / "bad-storage-1.json"),
            "--execute", "--format", "json",
        ]
    )
    admit_payload = json.loads(capsys.readouterr().out)
    assert admit_rc == 2
    assert admit_payload["admitted"] is False
    assert admit_payload["reason_codes"] == ["persistent_storage_unresolved"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX Darwin CLI probe fixture")
def test_cli_macos_memory_pressure_failures_below_threshold_and_disabled_semantics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pressure_mode = {"kind": "ok", "stdout": "System-wide memory free percentage: 55%\n"}
    real_subprocess_run = subprocess.run

    def fake_darwin_subprocess_run(
        argv: list[str], *args: Any, **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        if argv == ["vm_stat"]:
            return subprocess.CompletedProcess(argv, 0, _HEALTHY_DARWIN_VM_STAT, "")
        if argv == ["sysctl", "vm.swapusage"]:
            return subprocess.CompletedProcess(
                argv, 0, "vm.swapusage: total = 9216.00M  used = 2048.00M  free = 7168.00M\n", ""
            )
        if argv == ["sysctl", "-n", "hw.memsize"]:
            return subprocess.CompletedProcess(argv, 0, "68719476736\n", "")
        if argv == ["sysctl", "-n", "kern.maxprocperuid"]:
            return subprocess.CompletedProcess(argv, 0, "2666\n", "")
        if argv[:2] == ["ps", "-u"]:
            return subprocess.CompletedProcess(argv, 0, "101\n102\n", "")
        if argv == ["memory_pressure"]:
            mode = pressure_mode["kind"]
            if mode == "missing":
                raise FileNotFoundError("memory_pressure not found")
            if mode == "timeout":
                raise subprocess.TimeoutExpired(cmd=argv, timeout=5)
            if mode == "nonzero":
                return subprocess.CompletedProcess(argv, 1, "", "permission denied")
            return subprocess.CompletedProcess(argv, 0, pressure_mode["stdout"], "")
        return real_subprocess_run(argv, *args, **kwargs)

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", fake_darwin_subprocess_run)

    capsys.readouterr()
    assert (
        loopx_main(
            [
                "benchmark", "concurrency-configure",
                "--goal-id", "macos-pressure-goal",
                "--project", str(tmp_path),
                "--max-active-cases", "4",
                "--require-resource-headroom-receipt",
                "--execute", "--format", "json",
            ]
        )
        == 0
    )

    def run_cli_probe_and_admit(
        label: str, *, threshold: int
    ) -> tuple[int, dict[str, Any], int, dict[str, Any]]:
        receipt_path = tmp_path / f"pressure-{label}.json"
        capsys.readouterr()
        probe_rc = loopx_main(
            [
                "benchmark", "resource-headroom-probe",
                "--persistent-path", str(tmp_path),
                "--temporary-path", str(tmp_path),
                "--provider-capacity-state", "sufficient",
                "--min-available-memory-bytes", str(1 << 30),
                "--max-swap-used-ratio", "0.85",
                "--min-macos-memory-free-percent", str(threshold),
                "--min-persistent-free-bytes", "1",
                "--min-temporary-free-bytes", "1",
                "--min-file-descriptors", "0",
                "--min-process-headroom", "1",
                "--require-sufficient",
                "--output", str(receipt_path),
                "--format", "json",
            ]
        )
        stdout_receipt = json.loads(capsys.readouterr().out)
        disk_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        assert stdout_receipt == disk_receipt
        assert normalize_benchmark_resource_headroom_receipt(disk_receipt) == disk_receipt

        capsys.readouterr()
        admit_rc = loopx_main(
            [
                "benchmark", "concurrency-admit",
                "--goal-id", "macos-pressure-goal",
                "--project", str(tmp_path),
                "--run-id", f"run-{label}",
                "--case-id", f"case-{label}",
                "--arm-role", "baseline",
                "--resource-headroom-json", str(receipt_path),
                "--execute", "--format", "json",
            ]
        )
        admit_payload = json.loads(capsys.readouterr().out)
        return probe_rc, disk_receipt, admit_rc, admit_payload

    for label, mode, text in (
        ("missing", "missing", ""),
        ("timeout", "timeout", ""),
        ("nonzero", "nonzero", ""),
        ("unparseable", "ok", "System-wide memory status: normal (no percentage)\n"),
        ("out-of-range", "ok", "System-wide memory free percentage: 150%\n"),
    ):
        pressure_mode["kind"] = mode
        pressure_mode["stdout"] = text
        probe_rc, receipt, admit_rc, admit_out = run_cli_probe_and_admit(label, threshold=20)
        assert probe_rc == 2, label
        assert _check_map(receipt)["memory"] == "unresolved", label
        assert admit_rc == 2, label
        assert admit_out["admitted"] is False, label
        assert admit_out["reason_codes"] == ["memory_unresolved"], label

    pressure_mode["kind"] = "ok"
    pressure_mode["stdout"] = "System-wide memory free percentage: 5%\n"
    low_rc, low_receipt, low_admit_rc, low_admit = run_cli_probe_and_admit("below", threshold=20)
    assert low_rc == 2
    assert _check_map(low_receipt)["memory"] == "insufficient"
    assert low_admit_rc == 2
    assert low_admit["admitted"] is False
    assert low_admit["reason_codes"] == ["memory_insufficient"]

    pressure_mode["kind"] = "ok"
    pressure_mode["stdout"] = "System-wide memory free percentage: 55%\n"
    ok_rc, ok_receipt, ok_admit_rc, ok_admit = run_cli_probe_and_admit("sufficient", threshold=20)
    assert ok_rc == 0
    assert _check_map(ok_receipt)["memory"] == "sufficient"
    assert ok_admit_rc == 0
    assert ok_admit["admitted"] is True

    # Threshold 0 explicitly disables the macOS memory-pressure check even if unavailable.
    pressure_mode["kind"] = "missing"
    off_rc, off_receipt, off_admit_rc, off_admit = run_cli_probe_and_admit("disabled", threshold=0)
    assert off_rc == 0
    assert _check_map(off_receipt)["memory"] == "sufficient"
    assert off_admit_rc == 0
    assert off_admit["admitted"] is True
