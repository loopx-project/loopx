"""Observable update progress; stdout remains a single final JSON document."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
import unicodedata
from typing import Any, TextIO
from collections.abc import Callable
from uuid import uuid4

from .update_artifact import atomic_json

TTY_REFRESH_INTERVAL_SECONDS = 0.25
DOWNLOAD_STALL_SECONDS = 10.0
NON_TTY_DOWNLOAD_INTERVAL_SECONDS = 10.0
NON_TTY_DOWNLOAD_PERCENT_STEP = 20
NON_TTY_DOWNLOAD_UNKNOWN_STEP_BYTES = 5 * 1024 * 1024
NON_TTY_HEARTBEAT_INTERVAL_SECONDS = 30.0
JSON_DOWNLOAD_INTERVAL_SECONDS = 5.0
JSON_DOWNLOAD_PERCENT_STEP = 20
JSON_HEARTBEAT_INTERVAL_SECONDS = 15.0

_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "interrupted"})
_STAGE_LABELS: dict[str, tuple[str, str]] = {
    "resolve": ("Resolving", "update source"),
    "target": ("Target", ""),
    "download": ("Downloading", ""),
    "verify": ("Verifying", "archive checksum and manifest"),
    "frontend": ("Preparing", "workspace assets"),
    "copy": ("Installing", "release snapshot"),
    "validate": ("Validating", "installed release"),
    "migrate": ("Migrating", "local state"),
    "activate": ("Activating", "CLI entrypoint"),
    "skills": ("Updating", "workflow skills"),
}


def format_bytes(count: int) -> str:
    if count < 1024:
        return f"{count} B"
    if count < 1024 * 1024:
        kib = count / 1024
        return f"{kib:.0f} KiB" if kib >= 10 else f"{kib:.1f} KiB"
    if count < 1024 * 1024 * 1024:
        return f"{count / (1024 * 1024):.1f} MiB"
    return f"{count / (1024 * 1024 * 1024):.2f} GiB"


def format_rate(bytes_per_second: float | int | None) -> str:
    if not bytes_per_second or bytes_per_second <= 0:
        return ""
    if bytes_per_second < 1024:
        return f"{bytes_per_second:.0f} B/s"
    if bytes_per_second < 1024 * 1024:
        return f"{bytes_per_second / 1024:.0f} KiB/s"
    return f"{bytes_per_second / (1024 * 1024):.1f} MiB/s"


def format_duration(seconds: float | int | None) -> str:
    if seconds is None or seconds < 0:
        return ""
    if seconds < 10:
        return f"{seconds:.1f}s"
    whole = int(round(seconds))
    if whole < 60:
        return f"{whole}s"
    minutes, rem = divmod(whole, 60)
    return f"{minutes}m {rem:02d}s"


def format_target(target: dict[str, Any] | None) -> str:
    if not isinstance(target, dict) or not target:
        return ""
    version = target.get("version")
    channel = target.get("channel")
    revision = target.get("revision")
    short_rev = revision[:7] if isinstance(revision, str) and len(revision) >= 7 else revision
    if version or channel or short_rev:
        head = f"loopx {version}" if version else "loopx"
        qualifier = " @ ".join(part for part in (channel, short_rev) if part)
        return f"{head} ({qualifier})" if qualifier else head
    owner = target.get("owner")
    driver = target.get("driver")
    if owner and driver:
        return f"{owner} ({driver})"
    return str(owner or driver or "")


def _progress_bar(received: int, total: int, width: int = 20) -> str:
    ratio = min(1.0, max(0.0, received / total)) if total > 0 else 0.0
    filled = int(round(ratio * width))
    if filled >= width:
        return "[" + "=" * width + "]"
    if filled <= 0:
        return "[" + " " * width + "]"
    return "[" + "=" * (filled - 1) + ">" + " " * (width - filled) + "]"


def _format_stage_prefix(stage: str, target: dict[str, Any] | None = None) -> tuple[str, str]:
    mapped = _STAGE_LABELS.get(stage)
    if mapped is not None:
        verb, detail = mapped
        if stage == "target":
            detail = format_target(target) or "resolved"
        return verb, detail
    head, _, rest = stage.partition(" ")
    if head and len(head) <= 12 and head.isalpha():
        return head, rest
    return "Updating", stage


def _compact_json_event(state: dict[str, Any], *, include_target: bool, include_durations: bool) -> dict[str, Any]:
    event: dict[str, Any] = {
        "schema_version": state.get("schema_version") or "loopx_update_progress_v1",
        "operation_id": state.get("operation_id"),
        "stage": state.get("stage"),
        "status": state.get("status"),
    }
    if include_target and state.get("target"):
        event["target"] = state["target"]
    received = state.get("received")
    total = state.get("total")
    if received is not None or state.get("stage") == "download":
        event["received"] = received
        event["total"] = total
        if isinstance(received, int) and isinstance(total, int) and total > 0:
            event["percent"] = round(min(100.0, (received / total) * 100.0), 1)
        event["bytes_per_second"] = state.get("bytes_per_second", 0)
    for field in ("elapsed_seconds", "last_progress_at", "updated_at", "stalled"):
        if field in state:
            event[field] = state[field]
    if include_durations and state.get("stage_durations"):
        event["stage_durations"] = state["stage_durations"]
    return event


def _stderr_columns(stream: TextIO) -> int:
    try:
        return os.get_terminal_size(stream.fileno()).columns or 80
    except (AttributeError, OSError, ValueError):
        return 80


def _fit_terminal_line(text: str, width: int) -> str:
    """Reserve the terminal's final column so carriage return clears one row."""
    result: list[str] = []
    remaining = max(0, width - 1)
    for char in text:
        char = char if char.isprintable() else " "
        columns = 2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
        if columns > remaining:
            break
        result.append(char)
        remaining -= columns
    return "".join(result).rstrip()


class ProgressEmitter:
    """Rate-limited, TTY-aware stderr renderer for update progress snapshots."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        json_output: bool = False,
        stream: TextIO | None = None,
        is_tty: bool | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.enabled = enabled
        self.json_output = json_output
        self._stream = stream
        self._is_tty_override = is_tty
        self._monotonic = monotonic
        self._emitted_any = False
        self._header_written = False
        self._inline_active = False
        self._finished = False
        self._last_emit_at = 0.0
        self._last_stage: str | None = None
        self._last_status: str | None = None
        self._last_stalled: bool | None = None
        self._last_received: int | None = None
        self._last_percent_bucket: int = -1
        self._last_completed_download = False
        self._last_target: dict[str, Any] | None = None

    def _target_stream(self) -> TextIO:
        return self._stream if self._stream is not None else sys.stderr

    def _is_tty(self) -> bool:
        if self.json_output:
            return False
        if self._is_tty_override is not None:
            return self._is_tty_override
        if os.environ.get("TERM") == "dumb":
            return False
        stream = self._target_stream()
        isatty = getattr(stream, "isatty", None)
        return bool(isatty and isatty())

    def _should_emit(self, state: dict[str, Any], now: float, *, tty: bool) -> bool:
        stage = state.get("stage")
        status = state.get("status")
        stalled = bool(state.get("stalled", False))
        received = state.get("received")
        total = state.get("total")
        target = state.get("target")

        if not self._emitted_any:
            return True
        if status in _TERMINAL_STATUSES and status != self._last_status:
            return True
        if stage != self._last_stage:
            return True
        if isinstance(target, dict) and target and target != self._last_target:
            return True
        if stalled != self._last_stalled:
            return True

        since = now - self._last_emit_at
        if isinstance(received, int):
            completed = isinstance(total, int) and total > 0 and received >= total
            if completed and not self._last_completed_download:
                return True
            if tty:
                return since >= TTY_REFRESH_INTERVAL_SECONDS
            advanced = self._last_received is None or received > self._last_received
            if not advanced:
                return False
            if isinstance(total, int) and total > 0:
                step = JSON_DOWNLOAD_PERCENT_STEP if self.json_output else NON_TTY_DOWNLOAD_PERCENT_STEP
                bucket = int(min(100, (received * 100) // total)) // step
                if bucket > self._last_percent_bucket:
                    return True
            else:
                if self._last_received is not None and received - self._last_received >= NON_TTY_DOWNLOAD_UNKNOWN_STEP_BYTES:
                    return True
            interval = JSON_DOWNLOAD_INTERVAL_SECONDS if self.json_output else NON_TTY_DOWNLOAD_INTERVAL_SECONDS
            return since >= interval

        if tty:
            return since >= 1.0
        interval = JSON_HEARTBEAT_INTERVAL_SECONDS if self.json_output else NON_TTY_HEARTBEAT_INTERVAL_SECONDS
        return since >= interval

    def _format_human_line(
        self, state: dict[str, Any], *, tty: bool, width: int | None = None,
    ) -> str:
        status = state.get("status")
        stage = str(state.get("stage") or status or "running")
        elapsed = format_duration(state.get("elapsed_seconds"))
        if status in _TERMINAL_STATUSES:
            verb = "Done" if status == "succeeded" else "Failed"
            suffix = f" ({elapsed})" if elapsed else ""
            return f"{verb:>12} {status}{suffix}"

        verb, detail = _format_stage_prefix(stage, state.get("target"))
        received = state.get("received")
        total = state.get("total")
        rate = format_rate(state.get("bytes_per_second"))
        stalled = bool(state.get("stalled", False))

        if isinstance(received, int):
            parts: list[str] = []
            if isinstance(total, int) and total > 0:
                pct = int(min(100, round((received / total) * 100)))
                parts.append(f"{pct:3d}%")
                parts.append(f"{format_bytes(received)} / {format_bytes(total)}")
            else:
                parts.append(format_bytes(received))
            if rate and not (isinstance(total, int) and total > 0 and received >= total):
                if width is None or len(f"{verb:>12} {'  '.join([*parts, rate])}") < width:
                    parts.append(rate)
            if stalled:
                parts.append("stalled >=10s")
            elif elapsed and not tty:
                parts.append(f"({elapsed})")
            if tty and isinstance(total, int) and total > 0 and width is not None:
                available = width - 1 - len(f"{verb:>12} {'  '.join(parts)}") - 4
                if available >= 4:
                    parts.insert(0, _progress_bar(received, total, width=min(20, available)))
            return f"{verb:>12} {'  '.join(parts)}"

        body = f"{verb:>12} {detail}" if detail else f"{verb:>12}"
        notes: list[str] = []
        if stalled:
            notes.append("no new progress for >=10s")
        if elapsed and (stalled or tty or self._last_stage == stage):
            notes.append(f"{elapsed} elapsed")
        if notes:
            return f"{body} ({', '.join(notes)})"
        return body

    def emit(self, state: dict[str, Any]) -> bool:
        if not self.enabled:
            return True
        now = self._monotonic()
        tty = self._is_tty()
        if not self._should_emit(state, now, tty=tty):
            return True

        stream = self._target_stream()
        status = state.get("status")
        stage = state.get("stage")
        target = state.get("target")
        target_changed = isinstance(target, dict) and bool(target) and target != self._last_target
        terminal = status in _TERMINAL_STATUSES

        try:
            if self.json_output:
                compact = _compact_json_event(
                    state,
                    include_target=target_changed,
                    include_durations=terminal,
                )
                print(json.dumps(compact), file=stream, flush=True)
            else:
                width = _stderr_columns(stream) if tty else None
                op_id = state.get("operation_id")
                if not self._header_written and isinstance(op_id, str) and op_id:
                    header = f"loopx update [{op_id[:8]}]"
                    print(_fit_terminal_line(header, width) if width is not None else header,
                          file=stream, flush=True)
                    self._header_written = True
                line = self._format_human_line(state, tty=tty, width=width)
                if width is not None:
                    # Prefer the stage and progress over padding and transfer-rate detail.
                    line = _fit_terminal_line(line if len(line) < width else line.lstrip(), width)
                if tty and not terminal:
                    if self._inline_active and stage != self._last_stage:
                        stream.write("\n")
                    stream.write(f"\r\x1b[K{line}")
                    stream.flush()
                    self._inline_active = True
                else:
                    if self._inline_active:
                        stream.write("\n")
                        self._inline_active = False
                    print(line, file=stream, flush=True)
        except (BrokenPipeError, OSError):
            self.enabled = False
            return False

        self._emitted_any = True
        self._last_emit_at = now
        self._last_stage = stage
        self._last_status = status
        self._last_stalled = bool(state.get("stalled", False))
        received = state.get("received")
        total = state.get("total")
        if isinstance(received, int):
            self._last_received = received
            if isinstance(total, int) and total > 0:
                step = JSON_DOWNLOAD_PERCENT_STEP if self.json_output else NON_TTY_DOWNLOAD_PERCENT_STEP
                self._last_percent_bucket = int(min(100, (received * 100) // total)) // step
                self._last_completed_download = received >= total
        else:
            self._last_received = None
            self._last_percent_bucket = -1
            self._last_completed_download = False
        if target_changed:
            self._last_target = dict(target)
        if terminal:
            self._finished = True
        return True

    def finish(self, state: dict[str, Any] | None = None) -> None:
        if not self.enabled or self._finished:
            return
        if state is not None and state.get("status") in _TERMINAL_STATUSES:
            self.emit(state)
            return
        if self._inline_active:
            try:
                stream = self._target_stream()
                stream.write("\n")
                stream.flush()
            except (BrokenPipeError, OSError):
                self.enabled = False
            self._inline_active = False
        self._finished = True


class UpdateProgress:
    def __init__(self, enabled: bool = True, *, json_output: bool = False,
                 operation_id: str | None = None, status_path: Path | None = None,
                 pending: bool = False) -> None:
        self.enabled = enabled
        self.json_output = json_output
        self.operation_id = None if pending else (operation_id or os.environ.get("LOOPX_UPDATE_OPERATION_ID") or uuid4().hex)
        self.status_path = status_path or (Path(os.environ["LOOPX_UPDATE_STATUS_PATH"])
            if os.environ.get("LOOPX_UPDATE_STATUS_PATH") else None)
        self.started = time.monotonic()
        self.changed = self.started
        self.stage_started = self.started
        self.stage = "resolve"
        self.received: int | None = None
        self.total: int | None = None
        self.rate = 0.0
        self.last_sample = (self.started, 0)
        self.durations: dict[str, float] = {}
        self.target: dict | None = None
        self.stopped = threading.Event()
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self._emitter = ProgressEmitter(enabled=enabled, json_output=json_output)

    def report(self, event: str | dict) -> None:
        with self.lock:
            now = time.monotonic()
            details = event if isinstance(event, dict) else {"stage": event}
            if isinstance(details.get("target"), dict):
                self.target = details["target"]
            stage = str(details.get("stage", self.stage))
            if stage != self.stage:
                self.durations[self.stage] = self.durations.get(self.stage, 0) + now - self.stage_started
                self.stage, self.stage_started = stage, now
                self.received, self.total, self.rate = None, None, 0
                self.last_sample = (now, 0)
                self.changed = now
            received = details.get("received")
            if type(received) is int and received >= 0:
                if received != self.received:
                    self.changed = now
                previous_time, previous_bytes = self.last_sample
                self.rate = max(0, received - previous_bytes) / max(.001, now - previous_time)
                self.received = received
                self.last_sample = (now, received)
            total = details.get("total")
            if type(total) is int and total > 0:
                self.total = total
            self._write()
            if self.thread is None and not self.stopped.is_set():
                self.thread = threading.Thread(target=self._tick, daemon=True)
                self.thread.start()

    def snapshot(self) -> dict:
        now = time.monotonic()
        # Only active byte-stream transfers have a fine-grained progress signal
        # where 10s without new bytes indicates a stall. Coarse subprocess stages
        # (such as Workbench npm install or App restart verification) have no
        # byte counter and remain running with truthful elapsed/last_progress_at.
        transfer_active = (
            self.received is not None
            and not (isinstance(self.total, int) and self.total > 0 and self.received >= self.total)
        )
        return {
            "schema_version": "loopx_update_progress_v1", "operation_id": self.operation_id,
            "pid": os.getpid(), "stage": self.stage, "status": "running",
            "target": self.target,
            "received": self.received, "total": self.total,
            "bytes_per_second": round(self.rate, 1) if now - self.last_sample[0] < 5 else 0,
            "elapsed_seconds": round(now - self.started, 1),
            "stage_seconds": round(now - self.stage_started, 1),
            "last_progress_at": round(time.time() - (now - self.changed), 3),
            "updated_at": time.time(),
            "stalled": transfer_active and now - self.changed >= DOWNLOAD_STALL_SECONDS,
            "stage_durations": {key: round(value, 3) for key, value in {
                **self.durations, self.stage: self.durations.get(self.stage, 0) + now - self.stage_started}.items()},
        }

    def _write(self) -> None:
        event = self.snapshot()
        if self.status_path:
            atomic_json(self.status_path, event)
        if not self.enabled:
            return
        self._emitter.enabled = self.enabled
        if not self._emitter.emit(event):
            self.enabled = False

    def _tick(self) -> None:
        while not self.stopped.wait(5):
            with self.lock:
                self._write()

    def stop(self) -> None:
        self.stopped.set()
        if self.thread is not None:
            self.thread.join(timeout=1)
        with self.lock:
            self._emitter.finish()
