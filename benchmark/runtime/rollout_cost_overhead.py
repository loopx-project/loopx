"""Streaming Codex rollout cost, prompt-cache, active-clock, and 3D control-plane overhead analyzer.

Reads native Codex rollout JSONL logs line-by-line (safe for 50MB+ long-horizon
sessions) and produces a public-safe ``benchmark_rollout_cost_overhead_v0``
report covering:

1. Token & prompt-cache accounting (input, cached input, cache write, uncached
   input, output, reasoning output, cache hit ratio, peak request input tokens,
   model context window, and context compaction count) with ``billing_usd``
   preserved as ``"unknown"`` for fixed-subscription runs.
2. Active-compute vs. excluded non-active wall-clock accounting that splits out
   inter-turn waits and intra-turn idle/retry-backoff gaps above a configurable
   threshold so quota wait, pause, and backoff never inflate active compute.
3. Three-dimensional LoopX control-plane overhead attribution across tool calls,
   tool I/O context footprint, and tool wall-clock share against active compute,
   evaluated against the ``< 5%`` overhead ceiling while preserving ``None``
   for any unmeasured dimension.

No raw prompts, tool outputs, account IDs, or local host paths are persisted in
emitted reports.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import shlex
import sys
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "benchmark_rollout_cost_overhead_v0"
DEFAULT_ACTIVE_GAP_THRESHOLD_SECONDS = 300.0
DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO = 0.05
DEFAULT_MIN_ACTIVE_COMPUTE_SECONDS = 28800.0  # 8 pure active hours per ABBA slot

_SHELL_TOOL_NAMES = frozenset(
    {
        "exec",
        "exec_command",
        "shell",
        "shell_command",
        "bash",
        "run_command",
        "terminal",
    }
)
# Matches explicit LoopX CLI / context-reader command invocations at command
# boundaries (start of line or after &&, ||, ;, |, $(, backtick) without
# misclassifying ordinary solver commands that happen to mention a repo folder.
_CONTROL_PLANE_CMD_RE = re.compile(
    r"(?:^|[;&|(\n`]\s*)"
    r"(?:(?:env|timeout|time|nice|nohup)\s+(?:[^\s;&|]+\s+)*)?"
    r"(?:(?:[A-Za-z_][A-Za-z0-9_]*=[^\s;&|]*\s+)*)?"
    r"(?:"
    r"(?:[^\s;&|\"']*/)?loopx(?:-context)?(?:\s|$|[;&|)])"
    r"|(?:uv\s+run\s+(?:--[^\s]+\s+(?:[^\s]+\s+)?)*loopx(?:\s|$|[;&|)]))"
    r"|(?:python3?\s+-m\s+loopx(?:\.|\s|$|[;&|)]))"
    r")",
    re.MULTILINE,
)
_WALL_TIME_TEXT_RE = re.compile(r"Wall time\s+([0-9]+(?:\.[0-9]+)?)\s+seconds", re.IGNORECASE)


def _as_map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_non_neg_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, float) and value >= 0 and value.is_integer():
        return int(value)
    return None


def _as_non_neg_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(value) and value >= 0:
        return float(value)
    return None


def _parse_iso_timestamp_seconds(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return None


def _safe_ratio(numerator: float, denominator: float) -> float | None:
    if (
        not math.isfinite(numerator)
        or not math.isfinite(denominator)
        or denominator <= 0
    ):
        return None
    return round(numerator / denominator, 6)


def _sanitize_label(label: str | None, fallback_name: str) -> str:
    candidate = (label or "").strip() or fallback_name
    # Strip any accidental directory components so host paths never leak.
    candidate = candidate.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return candidate or "rollout.jsonl"


def _extract_command_text(tool_name: str, payload: Mapping[str, Any]) -> tuple[str, int]:
    """Return inspectable command text (never stored) and input char length."""
    raw_input = payload.get("input")
    if isinstance(raw_input, str):
        return raw_input, len(raw_input)
    raw_args = payload.get("arguments")
    if isinstance(raw_args, str):
        if tool_name in _SHELL_TOOL_NAMES:
            try:
                parsed = json.loads(raw_args)
            except json.JSONDecodeError:
                return raw_args, len(raw_args)
            if isinstance(parsed, Mapping):
                cmd = parsed.get("cmd") or parsed.get("command") or parsed.get("script")
                if isinstance(cmd, str):
                    return cmd, len(raw_args)
        return raw_args, len(raw_args)
    if isinstance(raw_input, Mapping):
        encoded = json.dumps(raw_input, sort_keys=True, ensure_ascii=False)
        cmd = raw_input.get("cmd") or raw_input.get("command") or raw_input.get("script")
        return (cmd if isinstance(cmd, str) else encoded), len(encoded)
    return "", 0


def _parse_wall_time_seconds(text: str) -> float | None:
    match = _WALL_TIME_TEXT_RE.search(text[:512])
    if not match:
        return None
    parsed = float(match.group(1))
    if not math.isfinite(parsed) or parsed < 0.0:
        return None
    return parsed


def _extract_output_stats(output: object) -> tuple[int, float | None]:
    """Return total output character length and optional embedded wall-time seconds."""
    if isinstance(output, str):
        return len(output), _parse_wall_time_seconds(output)
    if isinstance(output, list):
        total_chars = 0
        list_wall: float | None = None
        for idx, item in enumerate(output):
            if isinstance(item, Mapping):
                text = item.get("text")
                if isinstance(text, str):
                    total_chars += len(text)
                    if idx == 0 and list_wall is None:
                        list_wall = _parse_wall_time_seconds(text)
            elif isinstance(item, str):
                total_chars += len(item)
                if idx == 0 and list_wall is None:
                    list_wall = _parse_wall_time_seconds(item)
        return total_chars, list_wall
    if isinstance(output, Mapping):
        encoded = json.dumps(output, sort_keys=True, ensure_ascii=False)
        return len(encoded), None
    return 0, None


_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*")
_PYTHON_BIN_RE = re.compile(r"^python(?:3(?:\.[0-9]+)?)?$")
_SHELL_BOUNDARY_TOKENS = frozenset({";", "&&", "||", "|", "&", "(", ")", "\n"})
_UV_RUN_VALUE_FLAGS = frozenset(
    {
        "--extra",
        "--with",
        "--with-editable",
        "--with-requirements",
        "--directory",
        "--project",
        "--python",
        "--group",
        "--only-group",
        "--no-group",
        "--env-file",
        "--package",
        "--module",
        "-p",
        "-C",
        "-m",
    }
)
_PYTHON_VALUE_FLAGS = frozenset({"-W", "-X", "-Q"})


class _CommentNewlineRetainingReader:
    """Minimal stream adapter so shlex comments stop before trailing newlines."""

    def __init__(self, text: str) -> None:
        self._text = text
        self._pos = 0

    def read(self, size: int = -1) -> str:
        if size < 0:
            out = self._text[self._pos :]
            self._pos = len(self._text)
            return out
        end = self._pos + size
        out = self._text[self._pos : end]
        self._pos = min(end, len(self._text))
        return out

    def readline(self) -> str:
        nl = self._text.find("\n", self._pos)
        if nl == -1:
            out = self._text[self._pos :]
            self._pos = len(self._text)
            return out
        out = self._text[self._pos : nl]
        self._pos = nl
        return out


def _split_shell_command_segments(command_text: str) -> list[list[str]] | None:
    """Tokenize shell text with POSIX quoting while preserving command boundaries."""
    lexer = shlex.shlex(
        _CommentNewlineRetainingReader(command_text),
        posix=True,
        punctuation_chars=";&|()\n",
    )
    lexer.whitespace = " \t\r"
    lexer.commenters = "#"
    try:
        tokens = list(lexer)
    except ValueError:
        return None
    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok in _SHELL_BOUNDARY_TOKENS or (
            tok and all(ch in ";&|()\n" for ch in tok)
        ):
            if current:
                segments.append(current)
                current = []
            continue
        current.append(tok)
    if current:
        segments.append(current)
    return segments


def _basename_lower(token: str) -> str:
    return token.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _is_loopx_executable(token: str) -> bool:
    return _basename_lower(token) in {"loopx", "loopx-context"}


def _segment_invokes_control_plane(tokens: list[str]) -> bool:
    """Return True if a single shell command segment invokes LoopX at command position."""
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if _ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        exe = _basename_lower(tok)

        # Unwrap supported command wrappers without treating ordinary arguments as commands.
        if exe == "env":
            idx += 1
            while idx < n:
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in {"-u", "-C", "-S"}:
                    idx += 2
                    continue
                if arg.startswith("-") or _ENV_ASSIGN_RE.match(arg):
                    idx += 1
                    continue
                break
            continue
        if exe == "timeout":
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg in {"-k", "-s", "--signal", "--kill-after"}:
                    idx += 2
                    continue
                idx += 1
            # Skip required duration positional argument.
            if idx < n:
                idx += 1
            continue
        if exe == "nice":
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if arg == "-n":
                    idx += 2
                    continue
                idx += 1
            continue
        if exe in {"time", "nohup", "command", "exec"}:
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                arg = tokens[idx]
                if arg == "--":
                    idx += 1
                    break
                if exe == "exec" and arg == "-a":
                    idx += 2
                    continue
                idx += 1
            continue

        if _is_loopx_executable(tok):
            return True

        # Handle `uv run [flags...] loopx` or `uv run [flags...] python -m loopx`.
        if exe == "uv" and idx + 1 < n and tokens[idx + 1] == "run":
            j = idx + 2
            while j < n:
                arg = tokens[j]
                if arg == "--":
                    j += 1
                    break
                if arg in _UV_RUN_VALUE_FLAGS:
                    j += 2
                    continue
                if arg.startswith("-"):
                    j += 1
                    continue
                break
            if j < n:
                return _segment_invokes_control_plane(tokens[j:])
            return False

        # Handle `python[3] [flags...] -m loopx[.*]`.
        if _PYTHON_BIN_RE.match(exe):
            j = idx + 1
            while j < n:
                arg = tokens[j]
                if arg == "-m":
                    if j + 1 < n:
                        mod = tokens[j + 1]
                        return mod == "loopx" or mod.startswith("loopx.")
                    return False
                if arg in _PYTHON_VALUE_FLAGS:
                    j += 2
                    continue
                if arg.startswith("-") and arg != "-":
                    j += 1
                    continue
                break
            return False

        return False
    return False


def is_control_plane_tool_call(tool_name: str, command_text: str) -> bool:
    """Classify whether a tool call belongs to LoopX control-plane overhead."""
    normalized = tool_name.strip().lower()
    if normalized.startswith(("loopx", "mcp__loopx", "loopx_")):
        return True
    if normalized in _SHELL_TOOL_NAMES and command_text:
        segments = _split_shell_command_segments(command_text)
        if segments is None:
            return bool(_CONTROL_PLANE_CMD_RE.search(command_text))
        return any(_segment_invokes_control_plane(seg) for seg in segments)
    return False


@dataclass(frozen=True)
class _PendingToolCall:
    call_id: str
    tool_name: str
    is_control_plane: bool
    started_ts: float | None
    input_chars: int


@dataclass
class _UsageAccumulator:
    request_count: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_input_tokens: int = 0
    output_tokens: int = 0
    reasoning_output_tokens: int = 0
    total_tokens: int = 0
    peak_request_input_tokens: int = 0
    # Cumulative snapshot fallbacks (used when thread/total cumulative dicts exist)
    cumulative_input_tokens: int = 0
    cumulative_cached_input_tokens: int = 0
    cumulative_cache_write_input_tokens: int = 0
    cumulative_output_tokens: int = 0
    cumulative_reasoning_output_tokens: int = 0
    cumulative_total_tokens: int = 0

    def add_request_usage(self, usage: Mapping[str, Any]) -> None:
        inp = _as_non_neg_int(usage.get("input_tokens"))
        out = _as_non_neg_int(usage.get("output_tokens"))
        if inp is None and out is None:
            return
        self.request_count += 1
        inp_val = inp or 0
        cached_val = _as_non_neg_int(usage.get("cached_input_tokens")) or 0
        cache_write_val = _as_non_neg_int(usage.get("cache_write_input_tokens")) or 0
        out_val = out or 0
        reasoning_val = _as_non_neg_int(usage.get("reasoning_output_tokens")) or 0
        total_val = _as_non_neg_int(usage.get("total_tokens"))
        if total_val is None:
            total_val = inp_val + out_val

        self.input_tokens += inp_val
        self.cached_input_tokens += cached_val
        self.cache_write_input_tokens += cache_write_val
        self.output_tokens += out_val
        self.reasoning_output_tokens += reasoning_val
        self.total_tokens += total_val
        if inp_val > self.peak_request_input_tokens:
            self.peak_request_input_tokens = inp_val

    def update_cumulative(self, usage: Mapping[str, Any]) -> None:
        inp = _as_non_neg_int(usage.get("input_tokens"))
        if inp is None:
            return
        if inp >= self.cumulative_input_tokens:
            self.cumulative_input_tokens = inp
            self.cumulative_cached_input_tokens = max(
                self.cumulative_cached_input_tokens,
                _as_non_neg_int(usage.get("cached_input_tokens")) or 0,
            )
            self.cumulative_cache_write_input_tokens = max(
                self.cumulative_cache_write_input_tokens,
                _as_non_neg_int(usage.get("cache_write_input_tokens")) or 0,
            )
            self.cumulative_output_tokens = max(
                self.cumulative_output_tokens,
                _as_non_neg_int(usage.get("output_tokens")) or 0,
            )
            self.cumulative_reasoning_output_tokens = max(
                self.cumulative_reasoning_output_tokens,
                _as_non_neg_int(usage.get("reasoning_output_tokens")) or 0,
            )
            total_val = _as_non_neg_int(usage.get("total_tokens"))
            if total_val is not None:
                self.cumulative_total_tokens = max(self.cumulative_total_tokens, total_val)


def analyze_rollout_lines(
    lines: Iterable[str],
    *,
    rollout_label: str = "rollout.jsonl",
    rollout_sha256: str | None = None,
    active_gap_threshold_seconds: float = DEFAULT_ACTIVE_GAP_THRESHOLD_SECONDS,
    max_control_plane_overhead_ratio: float = DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO,
    min_active_compute_seconds: float = DEFAULT_MIN_ACTIVE_COMPUTE_SECONDS,
) -> dict[str, Any]:
    """Stream-parse Codex rollout JSONL lines into a public-safe cost & overhead report."""
    if (
        isinstance(active_gap_threshold_seconds, bool)
        or not isinstance(active_gap_threshold_seconds, (int, float))
        or not math.isfinite(active_gap_threshold_seconds)
        or active_gap_threshold_seconds <= 0
    ):
        raise ValueError("active_gap_threshold_seconds must be finite and > 0")
    if (
        isinstance(max_control_plane_overhead_ratio, bool)
        or not isinstance(max_control_plane_overhead_ratio, (int, float))
        or not math.isfinite(max_control_plane_overhead_ratio)
        or not (0.0 < max_control_plane_overhead_ratio <= 1.0)
    ):
        raise ValueError("max_control_plane_overhead_ratio must be finite and in (0, 1]")
    if (
        isinstance(min_active_compute_seconds, bool)
        or not isinstance(min_active_compute_seconds, (int, float))
        or not math.isfinite(min_active_compute_seconds)
        or min_active_compute_seconds <= 0
    ):
        raise ValueError("min_active_compute_seconds must be finite and > 0")

    safe_label = _sanitize_label(rollout_label, "rollout.jsonl")
    hasher = hashlib.sha256() if rollout_sha256 is None else None

    line_count = 0
    parsed_record_count = 0
    malformed_line_count = 0
    record_type_counts: Counter[str] = Counter()

    # Metadata (strictly public-safe fields only; zero paths/user/account IDs)
    model_provider: str | None = None
    cli_version: str | None = None
    history_mode: str | None = None
    memory_mode: str | None = None
    models_seen: list[str] = []
    efforts_seen: list[str] = []
    model_context_window: int | None = None
    plan_type: str | None = None
    rate_limit_used_percent_start: float | None = None
    rate_limit_used_percent_end: float | None = None

    # Token usage accumulators: prefer token_usage_record when present; keep
    # event_msg:token_count as fallback without double-counting.
    tur_usage = _UsageAccumulator()
    tc_usage = _UsageAccumulator()
    seen_tc_cumulative_totals: set[tuple[int, int, int]] = set()
    compaction_event_count = 0
    pre_compaction_peak_input_tokens: int = 0

    # Active-clock & turn accounting
    first_ts: float | None = None
    last_ts: float | None = None
    prev_ts: float | None = None
    in_active_turn = False
    saw_turn_lifecycle = False
    task_started_count = 0
    task_complete_count = 0
    turn_aborted_count = 0
    turn_reported_duration_seconds = 0.0
    ttft_ms_values: list[int] = []

    active_compute_seconds = 0.0
    excluded_inter_turn_gap_seconds = 0.0
    excluded_idle_gap_seconds = 0.0
    excluded_gap_count = 0
    max_excluded_gap_seconds = 0.0
    non_monotonic_timestamp_count = 0

    # Tool-call & 3D control-plane overhead accounting
    pending_calls: dict[str, _PendingToolCall] = {}
    tool_name_counts: Counter[str] = Counter()
    control_plane_tool_name_counts: Counter[str] = Counter()
    total_tool_calls = 0
    control_plane_tool_calls = 0
    total_tool_input_chars = 0
    control_plane_tool_input_chars = 0
    total_tool_output_chars = 0
    control_plane_tool_output_chars = 0
    total_tool_wall_seconds = 0.0
    control_plane_tool_wall_seconds = 0.0
    measured_tool_wall_count = 0
    measured_control_plane_tool_wall_count = 0

    for raw_line in lines:
        if hasher is not None:
            hasher.update(raw_line.encode("utf-8"))
        stripped = raw_line.strip()
        if not stripped:
            continue
        line_count += 1
        try:
            record = json.loads(stripped)
        except json.JSONDecodeError:
            malformed_line_count += 1
            continue
        if not isinstance(record, Mapping):
            malformed_line_count += 1
            continue

        parsed_record_count += 1
        rec_type = str(record.get("type") or "unknown")
        payload = _as_map(record.get("payload"))
        payload_type = payload.get("type") if isinstance(payload.get("type"), str) else None
        key = f"{rec_type}:{payload_type}" if payload_type else rec_type
        record_type_counts[key] += 1

        # 1. Timestamp & active-vs-excluded clock accounting
        ts = _parse_iso_timestamp_seconds(record.get("timestamp"))
        if ts is not None:
            if first_ts is None:
                first_ts = ts
            if prev_ts is not None:
                delta = ts - prev_ts
                if delta < 0:
                    non_monotonic_timestamp_count += 1
                else:
                    if saw_turn_lifecycle and not in_active_turn:
                        excluded_inter_turn_gap_seconds += delta
                        if delta > active_gap_threshold_seconds:
                            excluded_gap_count += 1
                            if delta > max_excluded_gap_seconds:
                                max_excluded_gap_seconds = delta
                    elif delta > active_gap_threshold_seconds:
                        excluded_idle_gap_seconds += delta
                        excluded_gap_count += 1
                        if delta > max_excluded_gap_seconds:
                            max_excluded_gap_seconds = delta
                    else:
                        active_compute_seconds += delta
            if last_ts is None or ts >= last_ts:
                last_ts = ts
            if prev_ts is None or ts >= prev_ts:
                prev_ts = ts

        # 2. Record-type-specific extraction
        if rec_type == "session_meta":
            if isinstance(payload.get("model_provider"), str):
                model_provider = payload["model_provider"]
            if isinstance(payload.get("cli_version"), str):
                cli_version = payload["cli_version"]
            if isinstance(payload.get("history_mode"), str):
                history_mode = payload["history_mode"]
            if isinstance(payload.get("memory_mode"), str):
                memory_mode = payload["memory_mode"]
            continue

        if rec_type == "turn_context":
            model_val = payload.get("model")
            if isinstance(model_val, str) and model_val and model_val not in models_seen:
                models_seen.append(model_val)
            effort_val = payload.get("effort")
            if isinstance(effort_val, str) and effort_val and effort_val not in efforts_seen:
                efforts_seen.append(effort_val)
            continue

        if rec_type == "token_usage_record":
            tur_usage.add_request_usage(_as_map(payload.get("usage")))
            tur_usage.update_cumulative(_as_map(payload.get("thread_token_usage")))
            continue

        if rec_type == "compacted":
            compaction_event_count += 1
            latest_rec = _as_map(payload.get("latest_token_usage_record"))
            latest_usage = _as_map(latest_rec.get("usage"))
            pre_inp = _as_non_neg_int(latest_usage.get("input_tokens")) or 0
            if pre_inp > pre_compaction_peak_input_tokens:
                pre_compaction_peak_input_tokens = pre_inp
            continue

        if rec_type == "event_msg":
            if payload_type == "task_started":
                saw_turn_lifecycle = True
                in_active_turn = True
                task_started_count += 1
                ctx_win = _as_non_neg_int(payload.get("model_context_window"))
                if ctx_win is not None:
                    model_context_window = ctx_win
            elif payload_type == "task_complete":
                saw_turn_lifecycle = True
                in_active_turn = False
                task_complete_count += 1
                dur_ms = _as_non_neg_float(payload.get("duration_ms"))
                if dur_ms is not None:
                    turn_reported_duration_seconds += dur_ms / 1000.0
                ttft = _as_non_neg_int(payload.get("time_to_first_token_ms"))
                if ttft is not None:
                    ttft_ms_values.append(ttft)
            elif payload_type == "turn_aborted":
                saw_turn_lifecycle = True
                in_active_turn = False
                turn_aborted_count += 1
            elif payload_type == "token_count":
                info = _as_map(payload.get("info"))
                ctx_win = _as_non_neg_int(info.get("model_context_window"))
                if ctx_win is not None:
                    model_context_window = ctx_win
                total_u = _as_map(info.get("total_token_usage"))
                last_u = _as_map(info.get("last_token_usage"))
                tot_inp = _as_non_neg_int(total_u.get("input_tokens"))
                tot_out = _as_non_neg_int(total_u.get("output_tokens"))
                tot_all = _as_non_neg_int(total_u.get("total_tokens"))
                if tot_inp is not None and tot_out is not None:
                    sig = (tot_inp, tot_out, tot_all or (tot_inp + tot_out))
                    if sig not in seen_tc_cumulative_totals:
                        seen_tc_cumulative_totals.add(sig)
                        tc_usage.add_request_usage(last_u)
                        tc_usage.update_cumulative(total_u)
                rate_limits = _as_map(payload.get("rate_limits"))
                if isinstance(rate_limits.get("plan_type"), str):
                    plan_type = rate_limits["plan_type"]
                primary_rl = _as_map(rate_limits.get("primary"))
                used_pct = _as_non_neg_float(primary_rl.get("used_percent"))
                if used_pct is not None:
                    if rate_limit_used_percent_start is None:
                        rate_limit_used_percent_start = used_pct
                    rate_limit_used_percent_end = used_pct
            continue

        if rec_type == "response_item":
            if payload_type in ("custom_tool_call", "function_call"):
                tool_name = str(payload.get("name") or "unknown")
                call_id = str(payload.get("call_id") or "")
                cmd_text, input_chars = _extract_command_text(tool_name, payload)
                cp_flag = is_control_plane_tool_call(tool_name, cmd_text)

                total_tool_calls += 1
                tool_name_counts[tool_name] += 1
                total_tool_input_chars += input_chars
                if cp_flag:
                    control_plane_tool_calls += 1
                    control_plane_tool_name_counts[tool_name] += 1
                    control_plane_tool_input_chars += input_chars
                if call_id:
                    pending_calls[call_id] = _PendingToolCall(
                        call_id=call_id,
                        tool_name=tool_name,
                        is_control_plane=cp_flag,
                        started_ts=ts,
                        input_chars=input_chars,
                    )
            elif payload_type in ("custom_tool_call_output", "function_call_output"):
                call_id = str(payload.get("call_id") or "")
                out_chars, parsed_wall = _extract_output_stats(payload.get("output"))
                total_tool_output_chars += out_chars
                matched = pending_calls.pop(call_id, None) if call_id else None
                if matched is not None and matched.is_control_plane:
                    control_plane_tool_output_chars += out_chars

                wall_s: float | None = None
                if parsed_wall is not None:
                    wall_s = parsed_wall
                elif matched is not None and matched.started_ts is not None and ts is not None:
                    delta_wall = ts - matched.started_ts
                    if 0.0 <= delta_wall <= active_gap_threshold_seconds:
                        wall_s = delta_wall
                if wall_s is not None:
                    measured_tool_wall_count += 1
                    total_tool_wall_seconds += wall_s
                    if matched is not None and matched.is_control_plane:
                        measured_control_plane_tool_wall_count += 1
                        control_plane_tool_wall_seconds += wall_s

    # Reconcile token source (prefer token_usage_record; fall back to token_count).
    if tur_usage.request_count > 0:
        usage_source = "token_usage_record"
        usage_acc = tur_usage
    elif tc_usage.request_count > 0:
        usage_source = "event_msg:token_count"
        usage_acc = tc_usage
    else:
        usage_source = "none"
        usage_acc = tur_usage

    use_cumulative = usage_acc.cumulative_input_tokens > usage_acc.input_tokens
    input_tokens = (
        usage_acc.cumulative_input_tokens if use_cumulative else usage_acc.input_tokens
    )
    cached_input_tokens = (
        usage_acc.cumulative_cached_input_tokens
        if use_cumulative
        else usage_acc.cached_input_tokens
    )
    cache_write_input_tokens = (
        usage_acc.cumulative_cache_write_input_tokens
        if use_cumulative
        else usage_acc.cache_write_input_tokens
    )
    output_tokens = (
        usage_acc.cumulative_output_tokens if use_cumulative else usage_acc.output_tokens
    )
    reasoning_output_tokens = (
        usage_acc.cumulative_reasoning_output_tokens
        if use_cumulative
        else usage_acc.reasoning_output_tokens
    )
    total_tokens = (
        usage_acc.cumulative_total_tokens if use_cumulative else usage_acc.total_tokens
    )
    uncached_input_tokens = max(0, input_tokens - cached_input_tokens)
    prompt_cache_hit_ratio = _safe_ratio(float(cached_input_tokens), float(input_tokens))
    peak_context_tokens = max(usage_acc.peak_request_input_tokens, pre_compaction_peak_input_tokens)
    peak_context_utilization_ratio = (
        _safe_ratio(float(peak_context_tokens), float(model_context_window))
        if model_context_window
        else None
    )

    # Reconcile active clock accounting
    raw_wall_span_seconds = (
        round(max(0.0, last_ts - first_ts), 3)
        if first_ts is not None and last_ts is not None
        else 0.0
    )
    active_compute_seconds_rounded = round(active_compute_seconds, 3)
    excluded_inter_turn_rounded = round(excluded_inter_turn_gap_seconds, 3)
    excluded_idle_rounded = round(excluded_idle_gap_seconds, 3)
    excluded_non_active_seconds = round(
        excluded_inter_turn_gap_seconds + excluded_idle_gap_seconds, 3
    )
    active_compute_ms = int(round(active_compute_seconds * 1000.0))
    excluded_non_active_ms = int(round(excluded_non_active_seconds * 1000.0))
    meets_eight_hour_slot_floor = active_compute_seconds >= min_active_compute_seconds

    # 3D control-plane overhead evaluation
    total_tool_payload_chars = total_tool_input_chars + total_tool_output_chars
    control_plane_tool_payload_chars = (
        control_plane_tool_input_chars + control_plane_tool_output_chars
    )

    cp_tool_ratio = _safe_ratio(float(control_plane_tool_calls), float(total_tool_calls))
    cp_context_ratio = _safe_ratio(
        float(control_plane_tool_payload_chars), float(total_tool_payload_chars)
    )
    all_cp_calls_timed = (
        control_plane_tool_calls == 0
        or measured_control_plane_tool_wall_count >= control_plane_tool_calls
    )
    cp_wall_ratio = (
        _safe_ratio(control_plane_tool_wall_seconds, active_compute_seconds)
        if measured_tool_wall_count > 0 and active_compute_seconds > 0 and all_cp_calls_timed
        else None
    )

    measured_dims: dict[str, float] = {}
    if cp_tool_ratio is not None:
        measured_dims["tool"] = cp_tool_ratio
    if cp_context_ratio is not None:
        measured_dims["context"] = cp_context_ratio
    if cp_wall_ratio is not None:
        measured_dims["wall"] = cp_wall_ratio

    missing_dimensions = [
        name for name in ("tool", "context", "wall") if name not in measured_dims
    ]
    exceeded_dimensions = [
        name for name, ratio in measured_dims.items() if ratio >= max_control_plane_overhead_ratio
    ]
    if exceeded_dimensions:
        overhead_under_limit: bool | None = False
    elif missing_dimensions:
        overhead_under_limit = None
    else:
        overhead_under_limit = True

    avg_ttft_ms = (
        round(sum(ttft_ms_values) / len(ttft_ms_values), 1) if ttft_ms_values else None
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "rollout_label": safe_label,
        "rollout_sha256": (
            rollout_sha256 if rollout_sha256 is not None else hasher.hexdigest()  # type: ignore[union-attr]
        ),
        "integrity": {
            "line_count": line_count,
            "parsed_record_count": parsed_record_count,
            "malformed_line_count": malformed_line_count,
            "non_monotonic_timestamp_count": non_monotonic_timestamp_count,
            "unmatched_tool_call_count": len(pending_calls),
            "parse_clean": malformed_line_count == 0 and parsed_record_count > 0,
        },
        "session_metadata": {
            "model_provider": model_provider,
            "cli_version": cli_version,
            "history_mode": history_mode,
            "memory_mode": memory_mode,
            "models": models_seen,
            "reasoning_efforts": efforts_seen,
            "model_context_window": model_context_window,
            "plan_type": plan_type,
            "rate_limit_used_percent_start": rate_limit_used_percent_start,
            "rate_limit_used_percent_end": rate_limit_used_percent_end,
            "billing_usd": "unknown",
        },
        "token_and_cache": {
            "usage_source": usage_source,
            "request_count": usage_acc.request_count,
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "uncached_input_tokens": uncached_input_tokens,
            "cache_write_input_tokens": cache_write_input_tokens,
            "output_tokens": output_tokens,
            "reasoning_output_tokens": reasoning_output_tokens,
            "total_tokens": total_tokens,
            "prompt_cache_hit_ratio": prompt_cache_hit_ratio,
            "peak_context_tokens": peak_context_tokens,
            "peak_context_utilization_ratio": peak_context_utilization_ratio,
            "compaction_event_count": compaction_event_count,
            "billing_usd": "unknown",
        },
        "active_clock": {
            "gap_threshold_seconds": active_gap_threshold_seconds,
            "min_active_compute_seconds": min_active_compute_seconds,
            "raw_wall_span_seconds": raw_wall_span_seconds,
            "active_compute_seconds": active_compute_seconds_rounded,
            "active_compute_ms": active_compute_ms,
            "excluded_non_active_seconds": excluded_non_active_seconds,
            "excluded_non_active_ms": excluded_non_active_ms,
            "excluded_inter_turn_gap_seconds": excluded_inter_turn_rounded,
            "excluded_idle_gap_seconds": excluded_idle_rounded,
            "excluded_gap_count": excluded_gap_count,
            "max_excluded_gap_seconds": round(max_excluded_gap_seconds, 3),
            "turn_started_count": task_started_count,
            "turn_complete_count": task_complete_count,
            "turn_aborted_count": turn_aborted_count,
            "turn_reported_duration_seconds": round(turn_reported_duration_seconds, 3),
            "avg_time_to_first_token_ms": avg_ttft_ms,
            "meets_eight_hour_slot_floor": meets_eight_hour_slot_floor,
        },
        "control_plane_overhead": {
            "max_ratio_limit": max_control_plane_overhead_ratio,
            "total_tool_calls": total_tool_calls,
            "control_plane_tool_calls": control_plane_tool_calls,
            "solver_tool_calls": total_tool_calls - control_plane_tool_calls,
            "total_tool_payload_chars": total_tool_payload_chars,
            "control_plane_tool_payload_chars": control_plane_tool_payload_chars,
            "measured_tool_wall_count": measured_tool_wall_count,
            "total_tool_wall_seconds": round(total_tool_wall_seconds, 3),
            "control_plane_tool_wall_seconds": round(control_plane_tool_wall_seconds, 3),
            "control_plane_tool_overhead_ratio": cp_tool_ratio,
            "control_plane_context_overhead_ratio": cp_context_ratio,
            "control_plane_wall_overhead_ratio": cp_wall_ratio,
            "under_limit": overhead_under_limit,
            "exceeded_dimensions": exceeded_dimensions,
            "missing_dimensions": missing_dimensions,
            "top_tool_names": dict(tool_name_counts.most_common(10)),
            "control_plane_tool_names": dict(control_plane_tool_name_counts.most_common(10)),
        },
        "record_type_counts": dict(record_type_counts.most_common(20)),
    }


def analyze_rollout_file(
    rollout_path: Path,
    *,
    rollout_label: str | None = None,
    active_gap_threshold_seconds: float = DEFAULT_ACTIVE_GAP_THRESHOLD_SECONDS,
    max_control_plane_overhead_ratio: float = DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO,
    min_active_compute_seconds: float = DEFAULT_MIN_ACTIVE_COMPUTE_SECONDS,
) -> dict[str, Any]:
    """Stream-analyze a Codex rollout JSONL file from disk without loading it into memory."""
    if not rollout_path.is_file():
        raise FileNotFoundError(f"Rollout file not found: {rollout_path.name}")
    label = _sanitize_label(rollout_label, rollout_path.name)
    with rollout_path.open("r", encoding="utf-8") as fh:
        return analyze_rollout_lines(
            fh,
            rollout_label=label,
            active_gap_threshold_seconds=active_gap_threshold_seconds,
            max_control_plane_overhead_ratio=max_control_plane_overhead_ratio,
            min_active_compute_seconds=min_active_compute_seconds,
        )


def to_experiment_board_effort(report: Mapping[str, Any]) -> dict[str, Any]:
    """Export an experiment_board-compatible effort payload without fabricating unknown billing."""
    clk = _as_map(report.get("active_clock"))
    ovh = _as_map(report.get("control_plane_overhead"))
    tok = _as_map(report.get("token_and_cache"))

    active_ms = _as_non_neg_int(clk.get("active_compute_ms")) or 0
    excluded_ms = _as_non_neg_int(clk.get("excluded_non_active_ms")) or 0
    raw_wall_sec = _as_non_neg_float(clk.get("raw_wall_span_seconds")) or 0.0
    raw_wall_ms = int(round(raw_wall_sec * 1000.0))
    # Guarantee active_compute_ms + excluded_non_active_ms <= duration_ms against +/-1ms rounding drift.
    duration_ms = max(raw_wall_ms, active_ms + excluded_ms)

    effort: dict[str, Any] = {
        "duration_ms": duration_ms,
        "active_compute_ms": active_ms,
        "excluded_non_active_ms": excluded_ms,
    }
    total_tokens = _as_non_neg_int(tok.get("total_tokens"))
    if total_tokens is not None and total_tokens > 0:
        effort["token_count"] = total_tokens
    for field in (
        "control_plane_wall_overhead_ratio",
        "control_plane_context_overhead_ratio",
        "control_plane_tool_overhead_ratio",
    ):
        ratio = _as_non_neg_float(ovh.get(field))
        if ratio is not None:
            effort[field] = ratio
    return effort


def _fmt_pct(ratio: float | None) -> str:
    if ratio is None:
        return "unmeasured"
    return f"{ratio * 100.0:.2f}%"


def render_rollout_cost_markdown(report: Mapping[str, Any]) -> str:
    """Render a compact public-safe Markdown summary of a rollout cost/overhead report."""
    meta = _as_map(report.get("session_metadata"))
    tok = _as_map(report.get("token_and_cache"))
    clk = _as_map(report.get("active_clock"))
    ovh = _as_map(report.get("control_plane_overhead"))
    integ = _as_map(report.get("integrity"))

    models = ", ".join(str(m) for m in (meta.get("models") or [])) or "unknown"
    under_limit = ovh.get("under_limit")
    missing_dims = [str(d) for d in (ovh.get("missing_dimensions") or [])]
    if under_limit is True:
        verdict = "PASS (<5%)"
    elif under_limit is False:
        verdict = "FAIL (>=5%)"
    elif missing_dims and len(missing_dims) < 3:
        verdict = f"INCOMPLETE (missing: {', '.join(missing_dims)})"
    else:
        verdict = "UNMEASURED"

    lines = [
        f"# Rollout Cost & 3D Control-Plane Overhead: `{report.get('rollout_label', 'rollout.jsonl')}`",
        "",
        f"- **Schema**: `{report.get('schema_version')}` | **SHA-256**: `{str(report.get('rollout_sha256', ''))[:16]}`",
        f"- **Models**: `{models}` | **Billing USD**: `{meta.get('billing_usd', 'unknown')}` | **Parse Clean**: `{integ.get('parse_clean')}`",
        f"- **Control-Plane Overhead Verdict**: `{verdict}` (limit `{_fmt_pct(_as_non_neg_float(ovh.get('max_ratio_limit')))}`)",
        "",
        "## Token & Prompt-Cache Accounting",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Usage source | `{tok.get('usage_source')}` |",
        f"| Requests | {tok.get('request_count')} |",
        f"| Input tokens | {tok.get('input_tokens'):,} |",
        f"| Cached input tokens | {tok.get('cached_input_tokens'):,} |",
        f"| Uncached input tokens | {tok.get('uncached_input_tokens'):,} |",
        f"| Prompt cache hit ratio | {_fmt_pct(_as_non_neg_float(tok.get('prompt_cache_hit_ratio')))} |",
        f"| Output tokens (reasoning) | {tok.get('output_tokens'):,} ({tok.get('reasoning_output_tokens'):,}) |",
        f"| Peak context tokens | {tok.get('peak_context_tokens'):,} ({_fmt_pct(_as_non_neg_float(tok.get('peak_context_utilization_ratio')))}) |",
        f"| Compaction events | {tok.get('compaction_event_count')} |",
        "",
        "## Active-Clock Accounting",
        "",
        "| Metric | Value |",
        "|---|---:|",
        f"| Raw wall span (s) | {clk.get('raw_wall_span_seconds')} |",
        f"| Pure active compute (s) | {clk.get('active_compute_seconds')} |",
        f"| Excluded non-active (s) | {clk.get('excluded_non_active_seconds')} (inter-turn={clk.get('excluded_inter_turn_gap_seconds')}, idle={clk.get('excluded_idle_gap_seconds')}) |",
        f"| Turns (started / complete) | {clk.get('turn_started_count')} / {clk.get('turn_complete_count')} |",
        f"| Meets 8h slot floor | `{clk.get('meets_eight_hour_slot_floor')}` |",
        "",
        "## 3D Control-Plane Overhead",
        "",
        "| Dimension | Control-Plane | Total | Overhead Ratio |",
        "|---|---:|---:|---:|",
        f"| Tool calls | {ovh.get('control_plane_tool_calls')} | {ovh.get('total_tool_calls')} | {_fmt_pct(_as_non_neg_float(ovh.get('control_plane_tool_overhead_ratio')))} |",
        f"| Tool payload chars (context proxy) | {ovh.get('control_plane_tool_payload_chars'):,} | {ovh.get('total_tool_payload_chars'):,} | {_fmt_pct(_as_non_neg_float(ovh.get('control_plane_context_overhead_ratio')))} |",
        f"| Tool wall seconds vs active | {ovh.get('control_plane_tool_wall_seconds')} | {clk.get('active_compute_seconds')} | {_fmt_pct(_as_non_neg_float(ovh.get('control_plane_wall_overhead_ratio')))} |",
        "",
    ]
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Stream-analyze a native Codex rollout JSONL file for prompt-cache cost, "
            "pure active-clock time, and 3D LoopX control-plane overhead."
        )
    )
    parser.add_argument("--rollout", required=True, type=Path, help="Path to rollout .jsonl file.")
    parser.add_argument(
        "--label",
        default=None,
        help="Optional public-safe label (defaults to sanitized filename).",
    )
    parser.add_argument(
        "--format",
        choices=("json", "markdown"),
        default="json",
        help="Output format (default: json).",
    )
    parser.add_argument(
        "--gap-threshold-seconds",
        type=float,
        default=DEFAULT_ACTIVE_GAP_THRESHOLD_SECONDS,
        help="Inter-event gap threshold above which time is excluded as non-active (default: 300s).",
    )
    parser.add_argument(
        "--max-overhead-ratio",
        type=float,
        default=DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO,
        help="Control-plane overhead ceiling ratio (default: 0.05).",
    )
    parser.add_argument(
        "--min-active-seconds",
        type=float,
        default=DEFAULT_MIN_ACTIVE_COMPUTE_SECONDS,
        help="Minimum pure active compute seconds for an 8h ABBA slot (default: 28800s).",
    )
    parser.add_argument(
        "--fail-on-overhead-exceeded",
        action="store_true",
        help="Exit with code 2 when any measured control-plane overhead dimension reaches or exceeds the limit.",
    )
    parser.add_argument(
        "--fail-on-malformed",
        action="store_true",
        help="Exit with code 2 when malformed JSONL lines are detected or zero valid records exist.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    report = analyze_rollout_file(
        args.rollout,
        rollout_label=args.label,
        active_gap_threshold_seconds=args.gap_threshold_seconds,
        max_control_plane_overhead_ratio=args.max_overhead_ratio,
        min_active_compute_seconds=args.min_active_seconds,
    )
    if args.format == "markdown":
        sys.stdout.write(render_rollout_cost_markdown(report))
    else:
        sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")

    if args.fail_on_malformed and not report["integrity"]["parse_clean"]:
        return 2
    if args.fail_on_overhead_exceeded and report["control_plane_overhead"]["under_limit"] is False:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
