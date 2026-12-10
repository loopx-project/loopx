"""Python transport adapter for Stage-1D frontier-model routing guard, AcceptanceTree
MetricNode step/token/duration efficiency receipts, and Stage-2 clean-slate readiness.

All policy classification, Global Meta-Invariant `M1` degradation, runtime Stage-1
primitive probing, and receipt digest computation live in the single TypeScript authority
(`loopx/control_plane/capabilities/benchmark_frontier_qualification.ts`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
import fnmatch
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

from ...control_plane.effect_runtime import (
    EffectRuntimeRejected,
    effect_runtime_result,
)
from .cost_attribution import (
    BenchmarkCostAttributionError,
    DEFAULT_BENCHMARK_PRICING_CATALOG,
    resolve_benchmark_pricing_model,
)

BENCHMARK_FRONTIER_QUALIFICATION_SCHEMA_VERSION = (
    "loopx_frontier_model_qualification_v0"
)
ACCEPTANCE_METRIC_EFFICIENCY_RECEIPT_SCHEMA_VERSION = (
    "loopx_acceptance_metric_efficiency_receipt_v0"
)
STAGE2_CLEAN_SLATE_READINESS_SCHEMA_VERSION = (
    "loopx_stage2_clean_slate_readiness_v0"
)
STAGE2_PRIMITIVE_FRICTION_TEMPLATE_SCHEMA_VERSION = (
    "loopx_stage2_primitive_friction_v0"
)

_IGNORED_SCAN_DIRS = frozenset(
    {".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)
_BESPOKE_VERIFY_SCRIPT_PATTERNS = (
    re.compile(r"(?:^|[-_])verify[-_]?tree(?:[-_.]|$)", re.IGNORECASE),
    re.compile(r"(?:^|[-_])acceptance[-_]?tree(?:[-_.]|$)", re.IGNORECASE),
    re.compile(r"(?:^|[-_])bespoke[-_]?(?:eval|judge|oracle|verify)(?:[-_.]|$)", re.IGNORECASE),
    re.compile(r"(?:^|[-_])longmemeval[-_]?(?:verify|oracle|pack)(?:[-_.]|$)", re.IGNORECASE),
    re.compile(r"(?:^|[-_])(?:triton|kernelbench)[-_]?(?:verify|oracle|pack)(?:[-_.]|$)", re.IGNORECASE),
)
_CLI_STEP_ITEM_TYPES = frozenset(
    {"command_execution", "local_shell_call", "function_call", "custom_tool_call"}
)


class FrontierModelQualificationError(ValueError):
    """Raised when a model route fails frontier evaluation qualification."""

    def __init__(self, message: str, *, rejection_code: str, receipt: dict[str, Any]) -> None:
        super().__init__(message)
        self.rejection_code = rejection_code
        self.receipt = receipt


def _parse_iso_epoch_ms(value: object) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        num = float(value)
        return num if num > 0 else None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.timestamp() * 1000.0


def _lookup_optional_underlying_model(model_id: str) -> str | None:
    try:
        entry = resolve_benchmark_pricing_model(
            model_id, catalog=DEFAULT_BENCHMARK_PRICING_CATALOG
        )
    except BenchmarkCostAttributionError:
        return None
    underlying = entry.get("underlying_model")
    return str(underlying) if isinstance(underlying, str) and underlying.strip() else None


def qualify_frontier_model_route(
    model_id: str,
    *,
    workload_class: str = "systems_reasoning",
    model_source: str = "explicit",
    effort: str | None = None,
    underlying_model: str | None = None,
    require_frontier: bool | None = None,
    require_high_effort: bool | None = None,
    explicit_frontier_allowlist: Sequence[str] = (),
) -> dict[str, Any]:
    """Qualify one evaluation/evolution model route through the TS control-plane owner."""
    resolved_underlying = (
        underlying_model
        if underlying_model is not None
        else _lookup_optional_underlying_model(model_id)
    )
    payload: dict[str, Any] = {
        "model_id": model_id,
        "underlying_model": resolved_underlying,
        "workload_class": workload_class,
        "model_source": model_source,
        "effort": effort,
        "explicit_frontier_allowlist": list(explicit_frontier_allowlist),
    }
    if require_frontier is not None:
        payload["require_frontier"] = bool(require_frontier)
    if require_high_effort is not None:
        payload["require_high_effort"] = bool(require_high_effort)
    try:
        result = effect_runtime_result(
            "benchmark.frontier_qualification",
            {"operation": "qualify_model_route", "payload": payload},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(result, dict):
        raise TypeError("frontier qualification returned a non-object payload")
    return result


def require_qualified_frontier_model_route(
    model_id: str,
    *,
    workload_class: str = "systems_reasoning",
    model_source: str = "explicit",
    effort: str | None = None,
    underlying_model: str | None = None,
    require_frontier: bool | None = None,
    require_high_effort: bool | None = None,
    explicit_frontier_allowlist: Sequence[str] = (),
) -> dict[str, Any]:
    """Assert that a model route passes frontier qualification or fail closed."""
    receipt = qualify_frontier_model_route(
        model_id,
        workload_class=workload_class,
        model_source=model_source,
        effort=effort,
        underlying_model=underlying_model,
        require_frontier=require_frontier,
        require_high_effort=require_high_effort,
        explicit_frontier_allowlist=explicit_frontier_allowlist,
    )
    if receipt.get("qualified") is not True:
        code = str(receipt.get("rejection_code") or "frontier_model_unqualified")
        reason = str(receipt.get("reason") or "Model route rejected by frontier policy.")
        raise FrontierModelQualificationError(
            f"{code}: {reason}",
            rejection_code=code,
            receipt=receipt,
        )
    return receipt


def extract_codex_rollout_efficiency_metrics(
    rollout_path: str | Path,
    *,
    fallback_duration_ms: float | None = None,
) -> dict[str, Any]:
    """Extract content-free CLI step count, token usage, and wall duration from a session rollout.

    Supports:
    - `codex exec --json` event streams (`item.completed` / `turn.completed`)
    - persistent Codex session rollouts (`response_item` / `event_msg` `token_count`)
    - Pi session & RPC JSONL transcripts (`message` / `message_end` with `assistant` `toolCall`
      blocks and `usage.{input, cacheRead, cacheWrite, output, reasoning, totalTokens}`,
      normalizing `input_tokens = input + cacheRead + cacheWrite` identically to Workbench `piUsage`)
    """
    path = Path(rollout_path)
    if not path.is_file():
        raise FileNotFoundError(f"Session rollout file not found: {path}")

    cli_steps = 0
    sum_exec_input = 0
    sum_exec_cached = 0
    sum_exec_cache_write = 0
    sum_exec_output = 0
    sum_exec_reasoning = 0
    saw_exec_turn_completed = False

    sum_pi_input = 0
    sum_pi_cached = 0
    sum_pi_cache_write = 0
    sum_pi_output = 0
    sum_pi_reasoning = 0
    sum_pi_total = 0
    sum_pi_duration_ms = 0.0
    saw_pi_usage = False
    seen_pi_reply_ids: set[str] = set()

    latest_cumulative: dict[str, int] | None = None
    first_ts_ms: float | None = None
    last_ts_ms: float | None = None

    def _observe_ts(candidate: object) -> None:
        nonlocal first_ts_ms, last_ts_ms
        ts_ms = _parse_iso_epoch_ms(candidate)
        if ts_ms is not None:
            if first_ts_ms is None or ts_ms < first_ts_ms:
                first_ts_ms = ts_ms
            if last_ts_ms is None or ts_ms > last_ts_ms:
                last_ts_ms = ts_ms

    with path.open("r", encoding="utf-8") as stream:
        for raw_line in stream:
            line = raw_line.strip()
            if not line:
                continue
            event = json.loads(line)
            if not isinstance(event, Mapping):
                continue

            _observe_ts(event.get("timestamp"))

            ev_type = event.get("type")
            if ev_type == "item.completed":
                item = event.get("item")
                if isinstance(item, Mapping) and item.get("type") in _CLI_STEP_ITEM_TYPES:
                    cli_steps += 1
            elif ev_type == "turn.completed":
                usage = event.get("usage")
                if isinstance(usage, Mapping):
                    saw_exec_turn_completed = True
                    sum_exec_input += int(usage.get("input_tokens") or 0)
                    sum_exec_cached += int(usage.get("cached_input_tokens") or 0)
                    sum_exec_cache_write += int(usage.get("cache_write_input_tokens") or 0)
                    sum_exec_output += int(usage.get("output_tokens") or 0)
                    sum_exec_reasoning += int(usage.get("reasoning_output_tokens") or 0)
            elif ev_type == "response_item":
                payload = event.get("payload")
                if isinstance(payload, Mapping) and payload.get("type") in _CLI_STEP_ITEM_TYPES:
                    cli_steps += 1
            elif ev_type == "event_msg":
                payload = event.get("payload")
                if isinstance(payload, Mapping) and payload.get("type") == "token_count":
                    info = payload.get("info")
                    total_usage = info.get("total_token_usage") if isinstance(info, Mapping) else None
                    if isinstance(total_usage, Mapping):
                        latest_cumulative = {
                            "input_tokens": int(total_usage.get("input_tokens") or 0),
                            "cached_input_tokens": int(total_usage.get("cached_input_tokens") or 0),
                            "cache_write_input_tokens": int(total_usage.get("cache_write_input_tokens") or 0),
                            "output_tokens": int(total_usage.get("output_tokens") or 0),
                            "reasoning_output_tokens": int(total_usage.get("reasoning_output_tokens") or 0),
                            "total_tokens": int(
                                total_usage.get("total_tokens")
                                or (
                                    int(total_usage.get("input_tokens") or 0)
                                    + int(total_usage.get("output_tokens") or 0)
                                )
                            ),
                        }
            elif ev_type in ("message", "message_end"):
                msg = event.get("message")
                if isinstance(msg, Mapping):
                    _observe_ts(msg.get("timestamp"))
                    if msg.get("role") == "assistant":
                        reply_key = str(msg.get("responseId") or event.get("id") or "")
                        if reply_key and reply_key in seen_pi_reply_ids:
                            continue
                        if reply_key:
                            seen_pi_reply_ids.add(reply_key)
                        content = msg.get("content")
                        if isinstance(content, Sequence) and not isinstance(content, (str, bytes)):
                            for block in content:
                                if isinstance(block, Mapping) and block.get("type") == "toolCall":
                                    cli_steps += 1
                        dur = msg.get("durationMs")
                        if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur > 0:
                            sum_pi_duration_ms += float(dur)
                        usage = msg.get("usage")
                        if isinstance(usage, Mapping):
                            saw_pi_usage = True
                            raw_in = int(usage.get("input") or 0)
                            cache_read = int(usage.get("cacheRead") or 0)
                            cache_write = int(usage.get("cacheWrite") or 0)
                            norm_in = raw_in + cache_read + cache_write
                            out_tok = int(usage.get("output") or 0)
                            reas_tok = int(usage.get("reasoning") or 0)
                            tot_tok = max(
                                norm_in + out_tok,
                                int(usage.get("totalTokens") or 0),
                            )
                            sum_pi_input += norm_in
                            sum_pi_cached += cache_read
                            sum_pi_cache_write += cache_write
                            sum_pi_output += out_tok
                            sum_pi_reasoning += reas_tok
                            sum_pi_total += tot_tok

    if latest_cumulative is not None:
        input_tokens = latest_cumulative["input_tokens"]
        cached_tokens = min(input_tokens, latest_cumulative["cached_input_tokens"])
        cache_write_tokens = latest_cumulative["cache_write_input_tokens"]
        output_tokens = latest_cumulative["output_tokens"]
        reasoning_tokens = latest_cumulative["reasoning_output_tokens"]
        total_tokens = max(input_tokens + output_tokens, latest_cumulative["total_tokens"])
    elif saw_exec_turn_completed:
        input_tokens = sum_exec_input
        cached_tokens = min(input_tokens, sum_exec_cached)
        cache_write_tokens = sum_exec_cache_write
        output_tokens = sum_exec_output
        reasoning_tokens = sum_exec_reasoning
        total_tokens = input_tokens + output_tokens
    elif saw_pi_usage:
        input_tokens = sum_pi_input
        cached_tokens = min(input_tokens, sum_pi_cached)
        cache_write_tokens = sum_pi_cache_write
        output_tokens = sum_pi_output
        reasoning_tokens = sum_pi_reasoning
        total_tokens = max(input_tokens + output_tokens, sum_pi_total)
    else:
        input_tokens = 0
        cached_tokens = 0
        cache_write_tokens = 0
        output_tokens = 0
        reasoning_tokens = 0
        total_tokens = 0

    if first_ts_ms is not None and last_ts_ms is not None and last_ts_ms > first_ts_ms:
        duration_ms = round(last_ts_ms - first_ts_ms, 3)
    elif sum_pi_duration_ms > 0:
        duration_ms = round(sum_pi_duration_ms, 3)
    elif first_ts_ms is not None and last_ts_ms is not None and last_ts_ms >= first_ts_ms:
        duration_ms = round(last_ts_ms - first_ts_ms, 3)
    elif fallback_duration_ms is not None:
        duration_ms = float(fallback_duration_ms)
    else:
        duration_ms = 0.0

    return {
        "cli_steps": cli_steps,
        "input_tokens": input_tokens,
        "cached_input_tokens": cached_tokens,
        "cache_write_input_tokens": cache_write_tokens,
        "output_tokens": output_tokens,
        "reasoning_output_tokens": reasoning_tokens,
        "total_tokens": total_tokens,
        "duration_ms": duration_ms,
    }


def _load_acceptance_tree_json(path: str | Path) -> dict[str, Any]:
    tree_path = Path(path).expanduser().resolve()
    if not tree_path.is_file():
        raise FileNotFoundError(f"AcceptanceTree JSON file not found: {tree_path}")
    parsed = json.loads(tree_path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("AcceptanceTree JSON must decode to a JSON object")
    return parsed


def build_acceptance_metric_efficiency_receipt(
    *,
    metric_node_id: str,
    metric: str,
    unit: str,
    higher_is_better: bool,
    turn_index: int,
    candidate_ref: str,
    value: float,
    acceptance_basis_ref: str | None = None,
    efficiency: Mapping[str, Any] | None = None,
    codex_rollout_path: str | Path | None = None,
    fallback_duration_ms: float | None = None,
    runner_strategy: str = "single_shot",
    relative_variance: float | None = None,
    prerequisite_gate_ids: Sequence[str] = (),
    no_prerequisite_gates: bool = False,
    acceptance_tree: Mapping[str, Any] | None = None,
    acceptance_tree_path: str | Path | None = None,
    failing_gate_ids: Sequence[str] = (),
    gate_evaluations: Sequence[Mapping[str, Any]] = (),
    baseline_value: float | None = None,
    previous_best_value: float | None = None,
    recorded_at: str | None = None,
) -> dict[str, Any]:
    """Build a content-addressed AcceptanceTree MetricNode efficiency receipt via TS owner."""
    if (efficiency is None) == (codex_rollout_path is None):
        raise ValueError("Provide exactly one of efficiency mapping or codex_rollout_path")
    if acceptance_tree is not None and acceptance_tree_path is not None:
        raise ValueError("Provide at most one of acceptance_tree or acceptance_tree_path")
    resolved_tree: dict[str, Any] | None = None
    if acceptance_tree is not None:
        resolved_tree = dict(acceptance_tree)
    elif acceptance_tree_path is not None:
        resolved_tree = _load_acceptance_tree_json(acceptance_tree_path)
    resolved_efficiency = (
        dict(efficiency)
        if efficiency is not None
        else extract_codex_rollout_efficiency_metrics(
            codex_rollout_path, fallback_duration_ms=fallback_duration_ms  # type: ignore[arg-type]
        )
    )
    ts_text = (
        recorded_at
        if recorded_at is not None
        else datetime.now(timezone.utc).isoformat()
    )
    payload: dict[str, Any] = {
        "metric_node_id": metric_node_id,
        "metric": metric,
        "unit": unit,
        "higher_is_better": bool(higher_is_better),
        "turn_index": turn_index,
        "candidate_ref": candidate_ref,
        "acceptance_basis_ref": acceptance_basis_ref,
        "value": float(value),
        "runner_strategy": runner_strategy,
        "relative_variance": relative_variance,
        "prerequisite_gate_ids": list(prerequisite_gate_ids),
        "no_prerequisite_gates": bool(no_prerequisite_gates),
        "failing_gate_ids": list(failing_gate_ids),
        "gate_evaluations": [dict(item) for item in gate_evaluations],
        "baseline_value": baseline_value,
        "previous_best_value": previous_best_value,
        "recorded_at": ts_text,
        "efficiency": resolved_efficiency,
    }
    if resolved_tree is not None:
        payload["acceptance_tree"] = resolved_tree
    try:
        result = effect_runtime_result(
            "benchmark.frontier_qualification",
            {"operation": "build_metric_efficiency_receipt", "payload": payload},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(result, dict):
        raise TypeError("MetricNode efficiency receipt builder returned a non-object payload")
    return result


def scan_workspace_for_prebaked_clean_slate_state(
    workspace: str | Path,
    *,
    max_files: int = 5000,
) -> dict[str, Any]:
    """Inspect a candidate Stage-2 target workspace for pre-baked bespoke scripts or trees."""
    if isinstance(max_files, bool) or not isinstance(max_files, int) or max_files <= 0:
        raise ValueError("max_files must be a positive integer")
    root = Path(workspace).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Workspace directory does not exist: {root}")

    prebaked_scripts: list[str] = []
    preseeded_tree = False
    walk_had_error = False
    scanned = 0
    truncated_by_budget = False

    def _on_walk_error(_err: OSError) -> None:
        nonlocal walk_had_error
        walk_had_error = True

    def _consume_scan_budget() -> bool:
        """Charge one inspected file against max_files; return False when truncated."""
        nonlocal scanned, truncated_by_budget
        if scanned >= max_files:
            truncated_by_budget = True
            return False
        scanned += 1
        return True

    def _inspect_goal_metadata_file(file_path: Path, fname: str) -> bool:
        """Inspect one Goal metadata file while charging max_files and propagating stat errors."""
        nonlocal preseeded_tree, walk_had_error
        try:
            os.lstat(file_path)
        except OSError:
            walk_had_error = True
            return True
        if not _consume_scan_budget():
            return False
        if fnmatch.fnmatch(fname.lower(), "acceptance_tree*.json"):
            preseeded_tree = True
            prebaked_scripts.append(file_path.relative_to(root).as_posix())
        return True

    def _scan_goals_metadata_dir(loopx_dir: Path) -> None:
        """Scan supported .loopx/goals/<goal_id>/ acceptance-tree metadata paths under max_files."""
        nonlocal walk_had_error
        try:
            st_loopx = os.lstat(loopx_dir)
        except FileNotFoundError:
            return
        except OSError:
            walk_had_error = True
            return

        if stat.S_ISLNK(st_loopx.st_mode):
            walk_had_error = True
            return
        if not stat.S_ISDIR(st_loopx.st_mode):
            return
        if not os.access(loopx_dir, os.R_OK | os.X_OK):
            walk_had_error = True
            return

        try:
            with os.scandir(loopx_dir) as it:
                loopx_names = {entry.name for entry in it}
        except OSError:
            walk_had_error = True
            return

        if "goals" not in loopx_names:
            return

        goals_dir = loopx_dir / "goals"
        try:
            st_goals = os.lstat(goals_dir)
        except FileNotFoundError:
            return
        except OSError:
            walk_had_error = True
            return

        if stat.S_ISLNK(st_goals.st_mode):
            walk_had_error = True
            return
        if not stat.S_ISDIR(st_goals.st_mode):
            return
        if not os.access(goals_dir, os.R_OK | os.X_OK):
            walk_had_error = True
            return

        try:
            with os.scandir(goals_dir) as goals_it:
                goal_entries = sorted(goals_it, key=lambda e: e.name)
        except OSError:
            walk_had_error = True
            return

        for goal_entry in goal_entries:
            goal_path = Path(goal_entry.path)
            try:
                st_entry = os.lstat(goal_path)
            except OSError:
                walk_had_error = True
                continue

            if stat.S_ISLNK(st_entry.st_mode):
                walk_had_error = True
                if not _inspect_goal_metadata_file(goal_path, goal_entry.name):
                    return
                continue

            if not stat.S_ISDIR(st_entry.st_mode):
                if not _inspect_goal_metadata_file(goal_path, goal_entry.name):
                    return
                continue

            if not os.access(goal_path, os.R_OK | os.X_OK):
                walk_had_error = True
                continue

            try:
                with os.scandir(goal_path) as sub_it:
                    sub_entries = sorted(sub_it, key=lambda e: e.name)
            except OSError:
                walk_had_error = True
                continue

            for sub_entry in sub_entries:
                sub_path = Path(sub_entry.path)
                try:
                    st_sub = os.lstat(sub_path)
                except OSError:
                    walk_had_error = True
                    continue

                if stat.S_ISLNK(st_sub.st_mode):
                    walk_had_error = True
                    if not _inspect_goal_metadata_file(sub_path, sub_entry.name):
                        return
                    continue

                if stat.S_ISDIR(st_sub.st_mode):
                    # Supported Goal acceptance-tree files live directly under
                    # .loopx/goals/ and .loopx/goals/<goal_id>/; skip nested run/turn
                    # subdirectories so historical receipts do not inflate scan budget.
                    continue

                if not _inspect_goal_metadata_file(sub_path, sub_entry.name):
                    return

    _scan_goals_metadata_dir(root / ".loopx")

    if not truncated_by_budget:
        for dirpath, dirnames, filenames in os.walk(root, onerror=_on_walk_error):
            dir_path = Path(dirpath)
            if not os.access(dir_path, os.R_OK | os.X_OK):
                walk_had_error = True
            dirnames[:] = sorted(
                d for d in dirnames if d not in _IGNORED_SCAN_DIRS and not d.startswith(".loopx")
            )
            for fname in sorted(filenames):
                if not _consume_scan_budget():
                    break
                if any(pat.search(fname) for pat in _BESPOKE_VERIFY_SCRIPT_PATTERNS):
                    rel = (dir_path / fname).relative_to(root).as_posix()
                    prebaked_scripts.append(rel)
            if truncated_by_budget:
                break

    scan_complete = (not truncated_by_budget) and (not walk_had_error)
    return {
        "prebaked_bespoke_scripts": prebaked_scripts,
        "preseeded_acceptance_tree_present": preseeded_tree,
        "scanned_file_count": scanned,
        "max_files": max_files,
        "scan_complete": scan_complete,
    }


def audit_stage2_clean_slate_workspace(
    *,
    workspace: str | Path,
    model_id: str,
    workload_class: str,
    goal_prompt: str,
    effort: str | None = None,
    model_source: str = "explicit",
    underlying_model: str | None = None,
    explicit_frontier_allowlist: Sequence[str] = (),
    stage1_primitives: Mapping[str, bool | str] | None = None,
    runtime_control_plane_root: str | Path | None = None,
    max_scan_files: int = 5000,
) -> dict[str, Any]:
    """Audit a Stage-2 clean-slate cold-start workspace, frontier route, and live Stage-1 runtime."""
    workspace_obs = scan_workspace_for_prebaked_clean_slate_state(
        workspace, max_files=max_scan_files
    )
    resolved_underlying = (
        underlying_model
        if underlying_model is not None
        else _lookup_optional_underlying_model(model_id)
    )
    payload: dict[str, Any] = {
        "workload_class": workload_class,
        "goal_prompt": goal_prompt,
        "model_id": model_id,
        "underlying_model": resolved_underlying,
        "model_source": model_source,
        "effort": effort,
        "explicit_frontier_allowlist": list(explicit_frontier_allowlist),
        "workspace_observation": {
            "prebaked_bespoke_scripts": workspace_obs["prebaked_bespoke_scripts"],
            "preseeded_acceptance_tree_present": workspace_obs["preseeded_acceptance_tree_present"],
            "scan_complete": workspace_obs["scan_complete"],
            "scanned_file_count": workspace_obs["scanned_file_count"],
            "max_files": workspace_obs["max_files"],
        },
    }
    if stage1_primitives is not None:
        payload["stage1_primitives"] = dict(stage1_primitives)
    if runtime_control_plane_root is not None:
        payload["runtime_control_plane_root"] = str(
            Path(runtime_control_plane_root).expanduser().resolve()
        )
    try:
        result = effect_runtime_result(
            "benchmark.frontier_qualification",
            {"operation": "audit_clean_slate_readiness", "payload": payload},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(result, dict):
        raise TypeError("Stage-2 clean-slate audit returned a non-object payload")
    return result


def render_frontier_model_qualification_markdown(payload: Mapping[str, Any]) -> str:
    lines = [
        "# Frontier Model Route Qualification",
        "",
        f"- qualified: `{payload.get('qualified')}`",
        f"- model_id: `{payload.get('model_id')}`",
        f"- workload_class: `{payload.get('workload_class')}`",
        f"- effort: `{payload.get('effort')}`",
        f"- frontier_family: `{payload.get('frontier_family')}`",
    ]
    if payload.get("rejection_code"):
        lines.append(f"- rejection_code: `{payload.get('rejection_code')}`")
    if payload.get("reason"):
        lines.append(f"- reason: {payload.get('reason')}")
    return "\n".join(lines) + "\n"


def render_acceptance_metric_efficiency_markdown(payload: Mapping[str, Any]) -> str:
    point = payload.get("metric_trajectory_point")
    point_map = point if isinstance(point, Mapping) else {}
    eff = point_map.get("efficiency")
    eff_map = eff if isinstance(eff, Mapping) else {}
    return (
        "# AcceptanceTree MetricNode Efficiency Receipt\n\n"
        f"- metric_node_id: `{payload.get('metric_node_id')}`\n"
        f"- acceptance_basis_ref: `{payload.get('acceptance_basis_ref')}`\n"
        f"- status: `{point_map.get('status')}`\n"
        f"- ratchet_eligible: `{payload.get('ratchet_eligible')}`\n"
        f"- value: `{point_map.get('value')} {payload.get('unit')}`\n"
        f"- cli_steps: `{eff_map.get('cli_steps')}`\n"
        f"- total_tokens: `{eff_map.get('total_tokens')}`\n"
        f"- duration_ms: `{eff_map.get('duration_ms')}`\n"
        f"- receipt_sha256: `{payload.get('receipt_sha256')}`\n"
    )


def render_stage2_clean_slate_markdown(payload: Mapping[str, Any]) -> str:
    reasons = payload.get("blocking_reasons") or []
    lines = [
        "# Stage-2 Clean-Slate Readiness Audit",
        "",
        f"- ready: `{payload.get('ready')}`",
        f"- workspace_clean: `{payload.get('workspace_clean')}`",
        f"- workspace_scan_complete: `{payload.get('workspace_scan_complete')}`",
        f"- stage1_primitives_ready: `{payload.get('stage1_primitives_ready')}`",
        f"- workload_class: `{payload.get('workload_class')}`",
        f"- blocking_reasons: `{reasons}`",
    ]
    return "\n".join(lines) + "\n"
