"""Host-level probe for public-safe benchmark_resource_headroom_receipt_v0 receipts.

Observes runner-resolved storage roots, host memory/swap saturation (including
macOS swap/compressor pressure behind Virtualization.framework/QEMU guests),
file-descriptor soft limits, and user process headroom, emitting only canonical
sufficient/insufficient/unresolved check states without persisting raw metrics
or local paths.
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any

from .concurrency_envelope import (
    BENCHMARK_RESOURCE_HEADROOM_RECEIPT_SCHEMA_VERSION,
    normalize_benchmark_resource_headroom_receipt,
)

DEFAULT_HEADROOM_TTL_SECONDS = 300
DEFAULT_MIN_AVAILABLE_MEMORY_BYTES = 4 * (1 << 30)
DEFAULT_MAX_SWAP_USED_RATIO = 0.85
DEFAULT_MIN_MACOS_MEMORY_FREE_PERCENT = 20
DEFAULT_MIN_PERSISTENT_FREE_BYTES = 10 * (1 << 30)
DEFAULT_MIN_TEMPORARY_FREE_BYTES = 5 * (1 << 30)
DEFAULT_MIN_FILE_DESCRIPTORS = 256
DEFAULT_MIN_PROCESS_HEADROOM = 64

_SWAP_TOKEN_RE = re.compile(
    r"(total|used|free)\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*([BKMGT]?)",
    re.IGNORECASE,
)
_VM_STAT_PAGE_SIZE_RE = re.compile(r"page size of\s+([0-9]+)\s+bytes", re.IGNORECASE)
_VM_STAT_ROW_RE = re.compile(r"^Pages\s+([^:]+):\s+([0-9]+)\.")
_MEMORY_PRESSURE_FREE_RE = re.compile(
    r"System-wide memory free percentage:\s*([0-9]+)%",
    re.IGNORECASE,
)
_MEMINFO_ROW_RE = re.compile(r"^([A-Za-z0-9_()]+):\s*([0-9]+)\s*(kB)?$", re.MULTILINE)

CommandRunner = Callable[[list[str]], str | None]


def _default_run_command(argv: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            argv,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def _unit_multiplier(unit: str) -> int:
    normalized = unit.upper()
    if normalized in ("", "B"):
        return 1
    if normalized == "K":
        return 1 << 10
    if normalized == "M":
        return 1 << 20
    if normalized == "G":
        return 1 << 30
    if normalized == "T":
        return 1 << 40
    return 1


def parse_darwin_swapusage(text: str) -> tuple[int, int, int] | None:
    """Parse ``sysctl vm.swapusage`` output into ``(total, used, free)`` bytes."""
    values: dict[str, int] = {}
    for match in _SWAP_TOKEN_RE.finditer(text):
        key = match.group(1).lower()
        amount = float(match.group(2))
        values[key] = int(amount * _unit_multiplier(match.group(3)))
    if not {"total", "used", "free"}.issubset(values):
        return None
    return values["total"], values["used"], values["free"]


def parse_darwin_vm_stat_reclaimable_bytes(text: str) -> int | None:
    """Return free + inactive + speculative + purgeable bytes from ``vm_stat``."""
    header = _VM_STAT_PAGE_SIZE_RE.search(text)
    page_size = int(header.group(1)) if header else 4096
    counts: dict[str, int] = {}
    for line in text.splitlines():
        match = _VM_STAT_ROW_RE.match(line.strip())
        if match:
            counts[match.group(1).strip().lower()] = int(match.group(2))
    if "free" not in counts:
        return None
    reclaimable_pages = (
        counts.get("free", 0)
        + counts.get("inactive", 0)
        + counts.get("speculative", 0)
        + counts.get("purgeable", 0)
    )
    return reclaimable_pages * page_size


def parse_darwin_memory_pressure_free_percent(text: str) -> int | None:
    match = _MEMORY_PRESSURE_FREE_RE.search(text)
    if match is None:
        return None
    percent = int(match.group(1))
    return percent if 0 <= percent <= 100 else None


def parse_linux_meminfo(text: str) -> dict[str, int]:
    """Parse ``/proc/meminfo`` rows into bytes."""
    rows: dict[str, int] = {}
    for match in _MEMINFO_ROW_RE.finditer(text):
        key = match.group(1)
        raw = int(match.group(2))
        rows[key] = raw * 1024 if match.group(3) == "kB" else raw
    return rows


def _probe_memory_state(
    *,
    platform_name: str,
    min_available_memory_bytes: int,
    max_swap_used_ratio: float,
    min_macos_memory_free_percent: int,
    run_command: CommandRunner,
    linux_meminfo_path: Path,
) -> str:
    if platform_name == "darwin":
        vm_stat_out = run_command(["vm_stat"])
        swap_out = run_command(["sysctl", "vm.swapusage"])
        if vm_stat_out is None or swap_out is None:
            return "unresolved"
        reclaimable = parse_darwin_vm_stat_reclaimable_bytes(vm_stat_out)
        swap = parse_darwin_swapusage(swap_out)
        if reclaimable is None or swap is None:
            return "unresolved"
        swap_total, swap_used, _ = swap
        if reclaimable < min_available_memory_bytes:
            return "insufficient"
        # macOS dynamically allocates/unlinks 1 GiB swapfile segments so
        # vm.swapusage.total tracks current demand rather than host swap ceiling.
        # Compare swap_used against physical RAM (hw.memsize) when available.
        hw_memsize = 0
        memsize_out = run_command(["sysctl", "-n", "hw.memsize"])
        if memsize_out is not None:
            try:
                hw_memsize = int(memsize_out.strip())
            except ValueError:
                hw_memsize = 0
        swap_ceiling = hw_memsize if hw_memsize > 0 else swap_total
        if swap_ceiling > 0 and (swap_used / swap_ceiling) > max_swap_used_ratio:
            return "insufficient"
        if min_macos_memory_free_percent > 0:
            pressure_out = run_command(["memory_pressure"])
            if pressure_out is None:
                return "unresolved"
            free_pct = parse_darwin_memory_pressure_free_percent(pressure_out)
            if free_pct is None:
                return "unresolved"
            if free_pct < min_macos_memory_free_percent:
                return "insufficient"
        return "sufficient"

    if platform_name.startswith("linux"):
        try:
            meminfo_text = linux_meminfo_path.read_text(encoding="utf-8")
        except OSError:
            return "unresolved"
        rows = parse_linux_meminfo(meminfo_text)
        available = rows.get("MemAvailable")
        if available is None:
            return "unresolved"
        if available < min_available_memory_bytes:
            return "insufficient"
        swap_total = rows.get("SwapTotal", 0)
        swap_free = rows.get("SwapFree", 0)
        if swap_total > 0:
            swap_used = max(0, swap_total - swap_free)
            if (swap_used / swap_total) > max_swap_used_ratio:
                return "insufficient"
        return "sufficient"

    return "unresolved"


def _resolve_existing_storage_anchor(raw_path: Path | str | None) -> Path | None:
    if raw_path is None:
        return None
    text = str(raw_path).strip()
    if not text or "\x00" in text:
        return None
    try:
        expanded = Path(text).expanduser()
        if not expanded.is_absolute():
            expanded = Path.cwd() / expanded
    except (OSError, RuntimeError, ValueError):
        return None
    parts = expanded.parts
    if not parts:
        return None
    try:
        current = Path(parts[0]).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if not current.is_dir():
        return None
    anchor_dir = current
    creating_missing = False
    for part in parts[1:]:
        if part in ("", "."):
            continue
        if creating_missing:
            if part == "..":
                return None
            continue
        next_path = current / part
        try:
            os.lstat(next_path)
        except FileNotFoundError:
            if part == "..":
                return None
            creating_missing = True
            continue
        except (OSError, ValueError):
            return None
        try:
            resolved_next = next_path.resolve(strict=True)
        except (OSError, RuntimeError, ValueError):
            return None
        if not resolved_next.is_dir():
            return None
        current = resolved_next
        anchor_dir = resolved_next
    if not os.access(anchor_dir, os.W_OK | os.X_OK):
        return None
    return anchor_dir


def _probe_storage_state(
    raw_path: Path | str | None,
    *,
    min_free_bytes: int,
) -> str:
    anchor = _resolve_existing_storage_anchor(raw_path)
    if anchor is None:
        return "unresolved"
    try:
        usage = shutil.disk_usage(anchor)
    except OSError:
        return "unresolved"
    return "sufficient" if usage.free >= min_free_bytes else "insufficient"


def _count_open_fds() -> int | None:
    for fd_dir in (Path("/proc/self/fd"), Path("/dev/fd")):
        try:
            if not fd_dir.is_dir():
                continue
            with os.scandir(fd_dir) as entries:
                return sum(1 for _ in entries)
        except OSError:
            continue
    return None


def _probe_file_descriptor_state(*, min_file_descriptors: int) -> str:
    if os.name != "posix":
        return "unresolved"
    try:
        import resource

        soft_limit, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (ImportError, OSError, ValueError):
        return "unresolved"
    if soft_limit < 0:
        return "sufficient"
    try:
        rlim_inf = getattr(resource, "RLIM_INFINITY", -1)
        if rlim_inf > 0 and soft_limit >= rlim_inf:
            return "sufficient"
    except Exception:  # noqa: BLE001
        pass
    open_count = _count_open_fds()
    if open_count is None or open_count < 0:
        return "unresolved"
    remaining = soft_limit - open_count
    return "sufficient" if remaining >= min_file_descriptors else "insufficient"


def _probe_process_capacity_state(
    *,
    platform_name: str,
    min_process_headroom: int,
    run_command: CommandRunner,
) -> str:
    if os.name != "posix" or not hasattr(os, "getuid"):
        return "unresolved"
    limits: list[int] = []
    try:
        import resource

        if hasattr(resource, "RLIMIT_NPROC"):
            soft_limit, _ = resource.getrlimit(resource.RLIMIT_NPROC)
            rlim_inf = getattr(resource, "RLIM_INFINITY", -1)
            if soft_limit > 0 and (rlim_inf <= 0 or soft_limit < rlim_inf):
                limits.append(int(soft_limit))
    except (ImportError, OSError, ValueError):
        pass
    if platform_name == "darwin":
        maxproc_out = run_command(["sysctl", "-n", "kern.maxprocperuid"])
        if maxproc_out is not None:
            try:
                parsed = int(maxproc_out.strip())
                if parsed > 0:
                    limits.append(parsed)
            except ValueError:
                pass
    if not limits:
        return "unresolved"
    effective_ceiling = min(limits)
    ps_out = run_command(["ps", "-u", str(os.getuid()), "-o", "pid="])
    if ps_out is None:
        return "unresolved"
    active_count = sum(1 for line in ps_out.splitlines() if line.strip())
    return (
        "sufficient"
        if (effective_ceiling - active_count) >= min_process_headroom
        else "insufficient"
    )


def probe_benchmark_resource_headroom(
    *,
    persistent_path: Path | str | None = None,
    temporary_path: Path | str | None = None,
    provider_capacity_state: str | None = None,
    ttl_seconds: int = DEFAULT_HEADROOM_TTL_SECONDS,
    min_available_memory_bytes: int = DEFAULT_MIN_AVAILABLE_MEMORY_BYTES,
    max_swap_used_ratio: float = DEFAULT_MAX_SWAP_USED_RATIO,
    min_macos_memory_free_percent: int = DEFAULT_MIN_MACOS_MEMORY_FREE_PERCENT,
    min_persistent_free_bytes: int = DEFAULT_MIN_PERSISTENT_FREE_BYTES,
    min_temporary_free_bytes: int = DEFAULT_MIN_TEMPORARY_FREE_BYTES,
    min_file_descriptors: int = DEFAULT_MIN_FILE_DESCRIPTORS,
    min_process_headroom: int = DEFAULT_MIN_PROCESS_HEADROOM,
    observed_at: datetime | None = None,
    platform_name: str | None = None,
    run_command: CommandRunner | None = None,
    linux_meminfo_path: Path = Path("/proc/meminfo"),
) -> dict[str, Any]:
    """Probe host and runner-resolved storage headroom into a public-safe receipt."""
    if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, int) or not (1 <= ttl_seconds <= 900):
        raise ValueError("ttl_seconds must be an integer between 1 and 900")
    if isinstance(min_available_memory_bytes, bool) or min_available_memory_bytes < 0:
        raise ValueError("min_available_memory_bytes must be non-negative")
    if (
        isinstance(max_swap_used_ratio, bool)
        or not math.isfinite(max_swap_used_ratio)
        or not (0.0 <= max_swap_used_ratio <= 1.0)
    ):
        raise ValueError("max_swap_used_ratio must be between 0.0 and 1.0")
    if isinstance(min_macos_memory_free_percent, bool) or not (0 <= min_macos_memory_free_percent <= 100):
        raise ValueError("min_macos_memory_free_percent must be between 0 and 100")
    if isinstance(min_persistent_free_bytes, bool) or min_persistent_free_bytes < 0:
        raise ValueError("min_persistent_free_bytes must be non-negative")
    if isinstance(min_temporary_free_bytes, bool) or min_temporary_free_bytes < 0:
        raise ValueError("min_temporary_free_bytes must be non-negative")
    if isinstance(min_file_descriptors, bool) or min_file_descriptors < 0:
        raise ValueError("min_file_descriptors must be non-negative")
    if isinstance(min_process_headroom, bool) or min_process_headroom < 0:
        raise ValueError("min_process_headroom must be non-negative")

    active_platform = platform_name if platform_name is not None else sys.platform
    active_runner = run_command if run_command is not None else _default_run_command
    now = observed_at if observed_at is not None else datetime.now(UTC)
    if now.tzinfo is None:
        raise ValueError("observed_at must include a timezone")

    checks: list[dict[str, str]] = [
        {
            "kind": "memory",
            "state": _probe_memory_state(
                platform_name=active_platform,
                min_available_memory_bytes=min_available_memory_bytes,
                max_swap_used_ratio=max_swap_used_ratio,
                min_macos_memory_free_percent=min_macos_memory_free_percent,
                run_command=active_runner,
                linux_meminfo_path=linux_meminfo_path,
            ),
        },
        {
            "kind": "persistent_storage",
            "state": _probe_storage_state(
                persistent_path,
                min_free_bytes=min_persistent_free_bytes,
            ),
        },
        {
            "kind": "temporary_storage",
            "state": _probe_storage_state(
                temporary_path,
                min_free_bytes=min_temporary_free_bytes,
            ),
        },
        {
            "kind": "file_descriptors",
            "state": _probe_file_descriptor_state(
                min_file_descriptors=min_file_descriptors,
            ),
        },
        {
            "kind": "process_capacity",
            "state": _probe_process_capacity_state(
                platform_name=active_platform,
                min_process_headroom=min_process_headroom,
                run_command=active_runner,
            ),
        },
    ]
    if provider_capacity_state is not None:
        checks.append(
            {
                "kind": "provider_capacity",
                "state": str(provider_capacity_state).strip(),
            }
        )

    receipt = {
        "schema_version": BENCHMARK_RESOURCE_HEADROOM_RECEIPT_SCHEMA_VERSION,
        "observed_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        "checks": checks,
    }
    return normalize_benchmark_resource_headroom_receipt(receipt)


def render_benchmark_resource_headroom_markdown(payload: dict[str, object]) -> str:
    checks = payload.get("checks")
    rows = checks if isinstance(checks, list) else []
    lines = [
        "# Benchmark Resource Headroom Receipt",
        "",
        f"- Schema: `{payload.get('schema_version')}`",
        f"- Observed at: `{payload.get('observed_at')}`",
        f"- Expires at: `{payload.get('expires_at')}`",
        "",
        "## Checks",
        "",
    ]
    for item in rows:
        if isinstance(item, dict):
            lines.append(f"- `{item.get('kind')}`: `{item.get('state')}`")
    lines.append("")
    return "\n".join(lines)
