"""Matched Codex settings and trial-local environment for Harbor runners."""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


# New benchmark runs and the product both default to six settled work Turns.
DEFAULT_REPLAN_AFTER_TURNS = 6
LOOPX_BENCHMARK_CLAIM_TTL_ENV = "LOOPX_BENCHMARK_CLAIM_TTL_SECONDS"
LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV = "LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_JSON"
LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV = "LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE"
LOOPX_BENCHMARK_WORKLOAD_CLASS_ENV = "LOOPX_BENCHMARK_WORKLOAD_CLASS"
LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV = "LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS"
CONTEXT_STRATEGY_MODES = ("off", "auto")
_MAX_CLAIM_TTL_SECONDS = 86400


def resolve_benchmark_workload_class(
    workload_class: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve explicit or environment-configured benchmark workload class."""
    source_env = os.environ if env is None else env
    if isinstance(workload_class, str) and workload_class.strip():
        return workload_class.strip()
    env_workload = (source_env.get(LOOPX_BENCHMARK_WORKLOAD_CLASS_ENV) or "").strip()
    return env_workload or "routine_smoke"


def parse_frontier_allowlist_env(
    env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Parse optional LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS (JSON array or comma-separated slugs)."""
    source_env = os.environ if env is None else env
    raw = (source_env.get(LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV) or "").strip()
    if not raw:
        return ()
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV} must be valid JSON array or comma-separated slugs"
            ) from exc
        if not isinstance(parsed, list) or any(not isinstance(item, str) for item in parsed):
            raise ValueError(
                f"{LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS_ENV} JSON value must be a list of strings"
            )
        candidates = [item.strip() for item in parsed if item.strip()]
    else:
        candidates = [part.strip() for part in raw.split(",") if part.strip()]
    return tuple(dict.fromkeys(candidates))


def resolve_benchmark_frontier_allowlist(
    explicit_frontier_allowlist: Sequence[str] = (),
    *,
    env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Combine explicit frontier allowlist entries with LOOPX_BENCHMARK_ALLOW_FRONTIER_MODELS."""
    explicit_items: list[str] = []
    for item in explicit_frontier_allowlist:
        if not isinstance(item, str):
            raise ValueError("explicit_frontier_allowlist entries must be strings")
        cleaned = item.strip()
        if cleaned:
            explicit_items.append(cleaned)
    return tuple(
        dict.fromkeys([*explicit_items, *parse_frontier_allowlist_env(env)])
    )


def format_frontier_allowlist_env(models: Sequence[str]) -> str:
    """Serialize non-empty frontier allowlist entries for worker environment transport."""
    normalized = [
        item.strip()
        for item in models
        if isinstance(item, str) and item.strip()
    ]
    deduped = list(dict.fromkeys(normalized))
    return json.dumps(deduped) if deduped else ""


_NATIVE_MODEL_ROUTE = "native-model-route.json"


def write_native_model_route(directory: Path, env: Mapping[str, str]) -> Path:
    """Pin only the host-qualified route in the minimal native source bundle."""
    receipt = enforce_benchmark_model_routing_guard(
        env["MODEL_NAME"], effort=env["REASONING_EFFORT"], env=env,
    )
    target = directory / _NATIVE_MODEL_ROUTE
    target.write_text(json.dumps({
        "receipt": receipt,
        "allowlist": resolve_benchmark_frontier_allowlist(env=env),
    }), encoding="utf-8")
    return target


def enforce_benchmark_model_routing_guard(
    model: str,
    *,
    effort: str | None = None,
    workload_class: str | None = None,
    model_source: str = "explicit",
    explicit_frontier_allowlist: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Validate benchmark model routing through the TS frontier-qualification owner.

    Unconditionally blocks legacy 1017 / Seed-1.6 weak fallbacks across all runs;
    when ``workload_class`` (or ``LOOPX_BENCHMARK_WORKLOAD_CLASS``) selects a
    frontier workload (``systems_reasoning``, ``multi_hop_cli``, or
    ``autonomous_acceptance_evolution``), enforces full frontier model and effort
    qualification.
    """
    effective_workload = resolve_benchmark_workload_class(workload_class, env=env)
    effective_allowlist = resolve_benchmark_frontier_allowlist(
        explicit_frontier_allowlist,
        env=env,
    )
    try:
        from loopx.capabilities.benchmark_toolkit.frontier_qualification import (
            require_qualified_frontier_model_route,
        )
    except ModuleNotFoundError as exc:
        # Only a deliberately partial native archive can consume this file.
        # Never mask a broken import inside the policy or trust task env as proof.
        if exc.name != "loopx.capabilities.benchmark_toolkit.frontier_qualification":
            raise
        route = Path(__file__).with_name(_NATIVE_MODEL_ROUTE)
        if not route.is_file():
            raise ValueError("missing staged native model route") from exc
        record = json.loads(route.read_text(encoding="utf-8"))
        receipt = record.get("receipt") if isinstance(record, dict) else None
        if not (
            isinstance(receipt, dict)
            and receipt.get("schema_version") == "loopx_frontier_model_qualification_v0"
            and receipt.get("qualified") is True
            and receipt.get("model_id") == model.strip()
            and receipt.get("model_source") == model_source
            and receipt.get("effort") == (effort.strip().lower() if effort else None)
            and receipt.get("workload_class") == effective_workload
            and record.get("allowlist") == list(effective_allowlist)
        ):
            raise ValueError("unqualified or mismatched staged native model route") from exc
        return receipt
    return require_qualified_frontier_model_route(
        model,
        workload_class=effective_workload,
        model_source=model_source,
        effort=effort,
        explicit_frontier_allowlist=effective_allowlist,
    )


def normalize_semantic_unit_fold_json(value: str | None) -> str | None:
    """Validate optional opt-in semantic-unit fold JSON object string."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("semantic_unit_fold_json must be a JSON object string")
    text = value.strip()
    if not text:
        raise ValueError("semantic_unit_fold_json must be a JSON object string")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("semantic_unit_fold_json must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError("semantic_unit_fold_json must be a JSON object")
    if "enabled" in parsed and type(parsed["enabled"]) is not bool:
        raise ValueError("semantic_unit_fold_json 'enabled' must be a boolean")
    return text


def normalize_claim_ttl_seconds(value: int | None) -> int | None:
    """Validate optional benchmark Todo claim TTL in 1..86400 seconds."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= _MAX_CLAIM_TTL_SECONDS:
        raise ValueError("claim_ttl_seconds must be an integer between 1 and 86400")
    return value


def claim_ttl_seconds_from_env(env: Mapping[str, str] | None = None) -> int | None:
    """Parse optional LOOPX_BENCHMARK_CLAIM_TTL_SECONDS when explicitly opted in."""
    source = os.environ if env is None else env
    raw = source.get(LOOPX_BENCHMARK_CLAIM_TTL_ENV)
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    if not text.isdigit():
        raise ValueError(f"{LOOPX_BENCHMARK_CLAIM_TTL_ENV} must be an integer between 1 and 86400")
    return normalize_claim_ttl_seconds(int(text))


MODES = ("plain", "native-goal", "heartbeat", "turn", "loopx-goal")
CONTEXTS = ("fresh", "resume")
TASK_ENTRIES = ("seeded-todo", "loopx-planned")
SANDBOXES = ("read-only", "workspace-write", "danger-full-access")
OFFICIAL_STOP_HOOK_MODES = ("simple", "todo_checklist")


def _finite_nonneg(value: Any) -> float | None:
    if (
        isinstance(value, (int, float))
        and type(value) is not bool
        and math.isfinite(value)
        and value >= 0.0
    ):
        return float(value)
    return None


def summarize_control_telemetry(
    *,
    hook_prepare_seconds: float,
    control_overhead_seconds: float,
    work_wall_seconds: float,
) -> dict[str, float]:
    """Summarize monotonic hook, control-plane overhead, and work timings."""
    hook_s = max(0.0, float(hook_prepare_seconds))
    work_s = max(0.0, float(work_wall_seconds))
    control_s = max(hook_s, float(control_overhead_seconds))
    total_s = control_s + work_s
    tax_ratio = (control_s / total_s) if total_s > 0.0 else 0.0
    return {
        "hook_prepare_seconds": round(hook_s, 6),
        "control_overhead_seconds": round(control_s, 6),
        "work_wall_seconds": round(work_s, 6),
        "control_tax_ratio": round(tax_ratio, 6),
    }


def aggregate_control_telemetry(
    records: Iterable[Mapping[str, Any]],
    *,
    extra_control_seconds: float = 0.0,
    missing_receipts: int = 0,
) -> dict[str, float | bool | str | None]:
    """Aggregate worker telemetry; preserve unknown work/ratio when timing coverage is incomplete."""
    record_list = list(records)
    missing_count = (
        missing_receipts
        if isinstance(missing_receipts, int)
        and not isinstance(missing_receipts, bool)
        and missing_receipts > 0
        else 0
    )
    extra_s = _finite_nonneg(extra_control_seconds) or 0.0
    hook_s = 0.0
    control_s = extra_s
    work_s = 0.0
    for record in record_list:
        hook_val = _finite_nonneg(record.get("hook_prepare_seconds"))
        control_val = _finite_nonneg(record.get("control_overhead_seconds"))
        work_val = _finite_nonneg(record.get("work_wall_seconds"))
        if hook_val is not None:
            hook_s += hook_val
        if control_val is not None:
            control_s += control_val
        if work_val is not None:
            work_s += work_val
    all_wakes_timed = bool(record_list) and missing_count == 0 and all(
        _finite_nonneg(record.get("work_wall_seconds")) is not None
        and _finite_nonneg(record.get("control_overhead_seconds")) is not None
        for record in record_list
    )
    if not all_wakes_timed:
        normalized_control = max(hook_s, control_s)
        return {
            "hook_prepare_seconds": round(hook_s, 6),
            "control_overhead_seconds": round(normalized_control, 6),
            "work_wall_seconds": None,
            "control_tax_ratio": None,
            "control_telemetry_verified": False,
            "control_telemetry_status": (
                "missing_receipt"
                if (not record_list or missing_count > 0)
                else "untimed_receipt"
            ),
        }
    summary = summarize_control_telemetry(
        hook_prepare_seconds=hook_s,
        control_overhead_seconds=control_s,
        work_wall_seconds=work_s,
    )
    return {
        **summary,
        "control_telemetry_verified": True,
        "control_telemetry_status": "verified",
    }


def _nonneg_int(value: Any) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def native_goal_stop_handled(outcome: object) -> bool:
    """A handled worker stop permits grading, without certifying task acceptance."""
    return isinstance(outcome, str) and outcome in {"complete", "blocked", "paused", "budget_exhausted"}


def wake_directories(wakes_dir: Path) -> set[Path]:
    """Return resolved non-symlink wake subdirectories under a physical wakes root."""
    wakes_path = Path(wakes_dir)
    if wakes_path.is_symlink() or not wakes_path.is_dir():
        return set()
    try:
        entries = list(wakes_path.iterdir())
    except OSError:
        return set()
    return {
        entry.resolve()
        for entry in entries
        if not entry.is_symlink() and entry.is_dir()
    }


def read_wake_receipts(
    wakes_dir: Path,
    *,
    exclude: Iterable[Path] = (),
) -> tuple[list[dict[str, Any]], int]:
    """Collect wake receipt dicts alongside missing/corrupt wake count."""
    wake_dirs = sorted(wake_directories(wakes_dir))
    if not wake_dirs:
        return ([], 0)
    seen = {Path(path).resolve() for path in exclude}
    receipts: list[dict[str, Any]] = []
    missing_count = 0
    for wake_dir in wake_dirs:
        if wake_dir in seen:
            continue
        path = wake_dir / "receipt.json"
        if path.is_symlink() or not path.is_file():
            missing_count += 1
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            missing_count += 1
            continue
        if not isinstance(payload, dict):
            missing_count += 1
            continue
        receipts.append(payload)
    return receipts, missing_count


def _discover_rollout_files(session_roots: Iterable[Path]) -> list[Path]:
    discovered: set[Path] = set()
    for raw_root in session_roots:
        root = Path(raw_root)
        if root.is_symlink():
            continue
        if root.is_file():
            if root.suffix == ".jsonl":
                discovered.add(root.resolve())
            continue
        if not root.is_dir():
            continue
        sessions_child = root / "sessions"
        if sessions_child.is_symlink():
            continue
        if sessions_child.is_dir():
            scan_root = sessions_child
            skip_wakes = False
        else:
            scan_root = root
            skip_wakes = root.name != "sessions"
        for dirpath, dirnames, filenames in os.walk(scan_root, followlinks=False):
            base = Path(dirpath)
            dirnames[:] = sorted(
                name
                for name in dirnames
                if not (base / name).is_symlink()
                and not (skip_wakes and base == root and name == "wakes")
            )
            for filename in filenames:
                if not filename.endswith(".jsonl"):
                    continue
                candidate = base / filename
                if not candidate.is_symlink() and candidate.is_file():
                    discovered.add(candidate.resolve())
    return sorted(discovered)


def _parse_strict_iso_timestamp(value: Any) -> tuple[bool, datetime | None]:
    if value is None or value == "":
        return True, None
    if not isinstance(value, str):
        return False, None
    text = value.strip()
    if not text:
        return True, None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return True, datetime.fromisoformat(text)
    except ValueError:
        return False, None


def _is_offset_aware(dt: datetime) -> bool:
    return dt.tzinfo is not None and dt.tzinfo.utcoffset(dt) is not None


def _extract_explicit_cached_tokens(totals: Mapping[str, Any]) -> tuple[bool, bool, int | None]:
    """Return `(valid_field_types, explicitly_present, cached_tokens)`."""
    for details_key in ("input_tokens_details", "prompt_tokens_details"):
        if details_key in totals and totals[details_key] is not None:
            if not isinstance(totals[details_key], Mapping):
                return False, False, None
    for direct_key in ("cached_input_tokens", "cached_tokens"):
        if direct_key in totals and totals[direct_key] is not None:
            parsed = _nonneg_int(totals[direct_key])
            if parsed is None:
                return False, True, None
            return True, True, parsed
    for details_key in ("input_tokens_details", "prompt_tokens_details"):
        details = totals.get(details_key)
        if isinstance(details, Mapping) and "cached_tokens" in details and details["cached_tokens"] is not None:
            parsed = _nonneg_int(details["cached_tokens"])
            if parsed is None:
                return False, True, None
            return True, True, parsed
    return True, False, None


def _unverified_rollout_usage(session_count: int) -> dict[str, Any]:
    return {
        "session_count": session_count,
        "cli_round_trips": None,
        "prompt_tokens": None,
        "cached_tokens": None,
        "cached_prompt_tokens": None,
        "uncached_prompt_tokens": None,
        "completion_tokens": None,
        "reasoning_tokens": None,
        "total_tokens": None,
        "usage_verified": False,
        "usage_status": "unverified_rollout",
        "cache_breakdown_verified": False,
        "cache_accounting_status": "unverified_rollout",
    }


def _estimate_rollout_session_count(rollout_files: list[Path], _rollout_records: Any, error_cls: type[Exception]) -> int:
    seen_ids: set[str] = set()
    anonymous_count = 0
    for path in rollout_files:
        found_id = ""
        try:
            for item in _rollout_records(path):
                if str(item.get("type") or "") == "session_meta":
                    payload = item.get("payload")
                    if isinstance(payload, Mapping):
                        sid = str(payload.get("session_id") or payload.get("id") or "").strip()
                        if sid:
                            found_id = sid
                            break
        except (error_cls, OSError, TypeError, ValueError):
            found_id = ""
        if found_id:
            seen_ids.add(found_id)
        else:
            anonymous_count += 1
    return max(1, len(seen_ids) + anonymous_count)


def summarize_rollout_token_usage(session_roots: Iterable[Path]) -> dict[str, Any]:
    """Summarize verified Codex session rollout token and cache counters across roots."""
    from loopx.control_plane.quota.codex_session_usage import (
        CodexSessionUsageError,
        _rollout_records,
        read_codex_session_usage,
    )

    rollout_files = _discover_rollout_files(session_roots)
    if not rollout_files:
        return {
            "session_count": 0,
            "cli_round_trips": 0,
            "prompt_tokens": None,
            "cached_tokens": None,
            "cached_prompt_tokens": None,
            "uncached_prompt_tokens": None,
            "completion_tokens": None,
            "reasoning_tokens": None,
            "total_tokens": None,
            "usage_verified": False,
            "usage_status": "missing_rollout",
            "cache_breakdown_verified": False,
            "cache_accounting_status": "missing_rollout",
        }

    def _fail_closed() -> dict[str, Any]:
        return _unverified_rollout_usage(
            _estimate_rollout_session_count(rollout_files, _rollout_records, CodexSessionUsageError)
        )

    # Canonical per-session tuple:
    # (inp, cached_or_none, cache_verified, out, reasoning_or_none, has_reasoning, total, rounds_or_none, model)
    by_session: dict[
        str,
        tuple[int, int | None, bool, int, int | None, bool, int, int | None, str],
    ] = {}

    for rollout_path in rollout_files:
        seen_tz_awareness: set[bool] = set()
        session_started_dt: datetime | None = None
        prev_counters: tuple[int, int | None, int, int] | None = None
        last_totals: Mapping[str, Any] | None = None
        last_cached: int | None = None
        file_cache_verified = True
        round_trips_verified = True
        saw_token_event = False
        rollout_round_trips = 0

        try:
            for item in _rollout_records(rollout_path):
                ts_ok, item_dt = _parse_strict_iso_timestamp(item.get("timestamp"))
                if not ts_ok:
                    return _fail_closed()
                if item_dt is not None:
                    seen_tz_awareness.add(_is_offset_aware(item_dt))
                    if len(seen_tz_awareness) > 1:
                        return _fail_closed()

                kind = str(item.get("type") or "")
                payload = item.get("payload")
                if kind == "session_meta" and isinstance(payload, Mapping):
                    meta_ts_ok, meta_dt = _parse_strict_iso_timestamp(payload.get("timestamp"))
                    if not meta_ts_ok:
                        return _fail_closed()
                    if meta_dt is not None:
                        seen_tz_awareness.add(_is_offset_aware(meta_dt))
                        if len(seen_tz_awareness) > 1:
                            return _fail_closed()
                        if session_started_dt is None:
                            session_started_dt = meta_dt
                    elif session_started_dt is None and item_dt is not None:
                        session_started_dt = item_dt
                    continue

                if kind != "event_msg":
                    continue
                if not isinstance(payload, Mapping) or str(payload.get("type") or "") != "token_count":
                    continue
                info = payload.get("info")
                if info is None:
                    continue
                if not isinstance(info, Mapping):
                    return _fail_closed()
                totals = info.get("total_token_usage")
                if not isinstance(totals, Mapping):
                    return _fail_closed()

                if session_started_dt is not None and item_dt is not None and item_dt < session_started_dt:
                    return _fail_closed()

                raw_in = totals.get("input_tokens") if "input_tokens" in totals else totals.get("prompt_tokens")
                raw_out = (
                    totals.get("output_tokens")
                    if "output_tokens" in totals
                    else totals.get("completion_tokens")
                )
                t_in = _nonneg_int(raw_in)
                t_out = _nonneg_int(raw_out)
                cache_types_ok, has_explicit_cache, t_cached = _extract_explicit_cached_tokens(totals)
                if t_in is None or t_out is None or not cache_types_ok:
                    return _fail_closed()
                if has_explicit_cache:
                    assert t_cached is not None
                    if t_cached > t_in:
                        return _fail_closed()
                else:
                    file_cache_verified = False

                raw_step_tot = totals.get("total_tokens")
                if raw_step_tot is None:
                    step_tot = t_in + t_out
                else:
                    parsed_step_tot = _nonneg_int(raw_step_tot)
                    if parsed_step_tot is None or parsed_step_tot < t_in + t_out:
                        return _fail_closed()
                    step_tot = parsed_step_tot

                saw_token_event = True
                current = (t_in, t_cached, t_out, step_tot)
                if prev_counters is None:
                    if (t_in, t_cached or 0, t_out, step_tot) != (0, 0, 0, 0):
                        rollout_round_trips += 1
                    prev_counters = current
                else:
                    if (
                        current[0] < prev_counters[0]
                        or current[2] < prev_counters[2]
                        or current[3] < prev_counters[3]
                    ):
                        return _fail_closed()
                    if (
                        current[1] is not None
                        and prev_counters[1] is not None
                        and current[1] < prev_counters[1]
                    ):
                        return _fail_closed()
                    if (current[1] is None) != (prev_counters[1] is None):
                        file_cache_verified = False
                    io_changed = (current[0], current[2], current[3]) != (
                        prev_counters[0],
                        prev_counters[2],
                        prev_counters[3],
                    )
                    if io_changed:
                        rollout_round_trips += 1
                        prev_counters = current
                    elif current[1] != prev_counters[1]:
                        # Cache metadata changed/backfilled without any input/output/total change:
                        # do not count a spurious extra round-trip; mark round-trips unverified unless explicit.
                        round_trips_verified = False
                        prev_counters = current
                last_totals = totals
                last_cached = t_cached
        except (CodexSessionUsageError, TypeError, ValueError):
            return _fail_closed()

        try:
            observation = read_codex_session_usage(rollout_path)
        except (CodexSessionUsageError, TypeError, ValueError):
            return _fail_closed()

        if not saw_token_event:
            return _fail_closed()

        inp = _nonneg_int(observation.get("input_tokens"))
        out = _nonneg_int(observation.get("output_tokens"))
        if inp is None or out is None:
            return _fail_closed()

        raw_obs_cached = (
            observation.get("cache_tokens")
            if "cache_tokens" in observation
            else observation.get("cached_input_tokens")
        )
        if raw_obs_cached is not None:
            obs_cached = _nonneg_int(raw_obs_cached)
            if obs_cached is None or obs_cached > inp:
                return _fail_closed()
        else:
            obs_cached = None

        if file_cache_verified:
            if last_cached is None or last_cached > inp:
                return _fail_closed()
            if obs_cached is not None and obs_cached != last_cached:
                return _fail_closed()
            effective_cached: int | None = last_cached
        else:
            effective_cached = None

        if (
            prev_counters is not None
            and (prev_counters[0], prev_counters[1] or 0, prev_counters[2], prev_counters[3]) == (0, 0, 0, 0)
            and rollout_round_trips == 0
        ):
            rollout_round_trips = 1

        explicit_rounds = _nonneg_int(observation.get("request_count"))
        if explicit_rounds is None:
            explicit_rounds = _nonneg_int(observation.get("turn_count"))
        if explicit_rounds is not None and explicit_rounds > 0:
            effective_rounds: int | None = explicit_rounds
        elif not round_trips_verified:
            effective_rounds = None
        else:
            if rollout_round_trips <= 0:
                return _fail_closed()
            effective_rounds = rollout_round_trips

        raw_reasoning = (
            last_totals.get("reasoning_output_tokens")
            if last_totals is not None and "reasoning_output_tokens" in last_totals
            else observation.get("reasoning_output_tokens")
        )
        if raw_reasoning is None:
            has_reasoning = False
            r_tok: int | None = None
        else:
            r_tok = _nonneg_int(raw_reasoning)
            if r_tok is None or r_tok > out:
                return _fail_closed()
            has_reasoning = True

        raw_total = (
            last_totals.get("total_tokens")
            if last_totals is not None and "total_tokens" in last_totals
            else observation.get("total_tokens")
        )
        if raw_total is None:
            t_tot = inp + out
        else:
            t_tot = _nonneg_int(raw_total)
            if t_tot is None or t_tot < inp + out:
                return _fail_closed()

        session_id = str(observation.get("session_id") or "").strip()
        if not session_id:
            try:
                digest = hashlib.sha256(rollout_path.read_bytes()).hexdigest()
            except OSError:
                return _fail_closed()
            session_key = f"sha256:{digest}"
        else:
            session_key = f"session:{session_id}"

        canonical = (
            inp,
            effective_cached,
            file_cache_verified,
            out,
            r_tok,
            has_reasoning,
            t_tot,
            effective_rounds,
            str(observation.get("model") or ""),
        )
        existing = by_session.get(session_key)
        if existing is None:
            by_session[session_key] = canonical
        elif existing != canonical:
            return _fail_closed()

    prompt_sum = 0
    cached_sum = 0
    all_have_cache_breakdown = True
    completion_sum = 0
    reasoning_sum = 0
    all_have_reasoning = True
    total_sum = 0
    round_trips_sum = 0
    all_have_round_trips = True

    for (
        inp,
        effective_cached,
        file_cache_verified,
        out,
        r_tok,
        has_reasoning,
        t_tot,
        effective_rounds,
        _model_name,
    ) in by_session.values():
        prompt_sum += inp
        if file_cache_verified and effective_cached is not None:
            cached_sum += effective_cached
        else:
            all_have_cache_breakdown = False
        completion_sum += out
        if has_reasoning and r_tok is not None:
            reasoning_sum += r_tok
        else:
            all_have_reasoning = False
        total_sum += t_tot
        if effective_rounds is not None:
            round_trips_sum += effective_rounds
        else:
            all_have_round_trips = False

    cached_out: int | None = cached_sum if all_have_cache_breakdown else None
    uncached_out: int | None = (prompt_sum - cached_sum) if all_have_cache_breakdown else None
    cache_status = "verified" if all_have_cache_breakdown else "unverified_cache_breakdown"

    return {
        "session_count": len(by_session),
        "cli_round_trips": round_trips_sum if all_have_round_trips else None,
        "prompt_tokens": prompt_sum,
        "cached_tokens": cached_out,
        "cached_prompt_tokens": cached_out,
        "uncached_prompt_tokens": uncached_out,
        "completion_tokens": completion_sum,
        "reasoning_tokens": reasoning_sum if all_have_reasoning else None,
        "total_tokens": total_sum,
        "usage_verified": True,
        "usage_status": "verified",
        "cache_breakdown_verified": all_have_cache_breakdown,
        "cache_accounting_status": cache_status,
    }


def summarize_trial_telemetry(
    logs_dir: Path,
    *,
    extra_control_seconds: float = 0.0,
    exclude_wake_dirs: Iterable[Path] = (),
    session_roots: Iterable[Path] | None = None,
) -> dict[str, Any]:
    """Merge single-trial wake control telemetry and rollout token/cache usage."""
    logs_path = Path(logs_dir)
    receipts, missing_count = read_wake_receipts(
        logs_path / "wakes",
        exclude=exclude_wake_dirs,
    )
    control_summary = aggregate_control_telemetry(
        receipts,
        extra_control_seconds=extra_control_seconds,
        missing_receipts=missing_count,
    )
    roots = [logs_path] if session_roots is None else session_roots
    if any(receipt.get("session_log_unverified") is True for receipt in receipts):
        # A rejected wake could not establish ownership of an existing export.
        usage_summary = _unverified_rollout_usage(0)
    else:
        usage_summary = summarize_rollout_token_usage(roots)
    return {
        "wake_count": len(receipts) + missing_count,
        "missing_wake_receipts": missing_count,
        **control_summary,
        **usage_summary,
    }


@dataclass(frozen=True)
class Execution:
    mode: str = "heartbeat"
    context: str | None = None
    sandbox: str = "danger-full-access"
    timeout_seconds: float | None = None
    validation_command: tuple[str, ...] = ()
    task_entry: str | None = None
    turn_envelope: bool = False
    context_delivery: str | None = None
    native_child_limit: int | None = None
    complete_turn: bool = False
    official_stop_hook: bool = False
    official_stop_hook_mode: str | None = None
    semantic_unit_fold_json: str | None = None
    context_strategy_mode: str = "off"
    codex_controller_worker_preview: str | None = None

    def __post_init__(self) -> None:
        if type(self.context_strategy_mode) is not str or self.context_strategy_mode not in CONTEXT_STRATEGY_MODES:
            raise ValueError(f"context_strategy_mode supports only {CONTEXT_STRATEGY_MODES}")
        if self.context_strategy_mode != "off" and self.mode != "turn":
            raise ValueError("context_strategy_mode=auto requires mode=turn")
        if self.native_child_limit is not None and (
            type(self.native_child_limit) is not int or self.native_child_limit < 1
        ):
            raise ValueError("native_child_limit must be a positive integer or None")
        if self.context is None:
            object.__setattr__(self, "context", "resume" if self.mode in {"heartbeat", "turn"} else "fresh")
        if self.context_delivery is None:
            object.__setattr__(self, "context_delivery", "on" if self.mode == "heartbeat" else "off")
        if self.context_delivery not in ("off", "on") or (self.context_delivery != "off" and self.mode != "heartbeat"):
            raise ValueError("context_delivery supports only off or on with heartbeat execution")
        if self.turn_envelope is not False or self.complete_turn is not False:
            raise ValueError("Historical turn_envelope and complete_turn treatments require the recorded product and runner revisions")
        if type(self.official_stop_hook) is not bool or (self.official_stop_hook and self.mode != "plain"):
            raise ValueError("official_stop_hook requires plain execution and a boolean opt-in")
        if self.official_stop_hook_mode is not None:
            if (
                type(self.official_stop_hook_mode) is not str
                or self.official_stop_hook_mode not in OFFICIAL_STOP_HOOK_MODES
            ):
                raise ValueError(
                    f"official_stop_hook_mode supports only {OFFICIAL_STOP_HOOK_MODES}"
                )
            if not self.official_stop_hook or self.mode != "plain":
                raise ValueError(
                    "official_stop_hook_mode requires official_stop_hook=True and plain execution"
                )
        if self.mode not in MODES or self.context not in CONTEXTS:
            raise ValueError("unsupported execution mode or iteration context")
        if self.task_entry is None:
            object.__setattr__(self, "task_entry", "loopx-planned" if self.uses_loopx else "seeded-todo")
        if self.task_entry not in TASK_ENTRIES:
            raise ValueError("unsupported task entry")
        if self.task_entry == "loopx-planned" and not self.uses_loopx:
            raise ValueError("loopx-planned requires a LoopX execution mode")
        if self.context != "fresh" and self.mode not in {"turn", "heartbeat"}:
            raise ValueError("resume requires mode=turn or mode=heartbeat")
        if self.sandbox not in SANDBOXES:
            raise ValueError("unsupported Codex sandbox")
        if self.timeout_seconds is not None and (
            not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0
        ):
            raise ValueError("execution timeout must be finite and positive")
        if not isinstance(self.validation_command, (list, tuple)):
            raise ValueError("validation_command must be an argv list")
        if any(not isinstance(arg, str) or not arg for arg in self.validation_command):
            raise ValueError("validation_command must contain non-empty argv strings")
        object.__setattr__(self, "validation_command", tuple(self.validation_command))
        if self.mode == "turn" and not self.validation_command:
            raise ValueError("mode=turn requires an independent validation_command")
        if self.mode != "turn" and self.validation_command:
            raise ValueError("validation_command is only used by mode=turn")
        normalized_fold = normalize_semantic_unit_fold_json(self.semantic_unit_fold_json)
        object.__setattr__(self, "semantic_unit_fold_json", normalized_fold)
        if normalized_fold is not None and self.mode != "turn":
            raise ValueError("semantic_unit_fold_json requires mode=turn")
        if self.codex_controller_worker_preview is not None and (
            not self.codex_controller_worker_preview
            or self.mode != "turn" or self.context != "fresh" or self.sandbox != "workspace-write"
            or normalized_fold is not None or self.context_strategy_mode != "off"
        ):
            raise ValueError("Controller/Worker preview requires turn mode, fresh context and workspace-write, with context strategies disabled")

    def validation_receipt(self) -> dict[str, str]:
        if self.mode != "turn":
            return {}
        encoded = json.dumps(self.validation_command, separators=(",", ":")).encode()
        return {"validation_argv_sha256": hashlib.sha256(encoded).hexdigest()}

    def semantic_unit_fold_receipt(self) -> dict[str, str]:
        if self.semantic_unit_fold_json is None:
            return {}
        return {
            "semantic_unit_fold_sha256": hashlib.sha256(
                self.semantic_unit_fold_json.encode("utf-8")
            ).hexdigest(),
        }

    def context_strategy_receipt(self) -> dict[str, str]:
        if self.context_strategy_mode == "off":
            return {}
        return {"context_strategy_mode": self.context_strategy_mode}

    @property
    def uses_loopx(self) -> bool:
        return self.mode in {"heartbeat", "turn", "loopx-goal"}

    @property
    def native_goal(self) -> bool:
        return self.mode in {"native-goal", "loopx-goal"}


def reject_retired_turn_display(env: dict[str, str]) -> None:
    """Fail historical requests before a new benchmark can use the wrong treatment."""
    for variable in ("LOOPX_TURN_ENVELOPE", "LOOPX_COMPLETE_TURN"):
        if env.get(variable, "0") != "0":
            raise ValueError(f"{variable} requires the recorded historical product and runner revisions")


def native_child_instructions(limit: int | None) -> str:
    """One explicit task authorization shared by every opted-in study arm."""
    if limit is None:
        return ""
    Execution(mode="plain", native_child_limit=limit)
    return (
        "\n\n## Optional native collaboration\n\n"
        f"You are authorized to use up to {limit} open host-native child sessions "
        "for independent work on this task. Delegation is optional; do not create work "
        "merely to fill capacity. Continue useful parent work and verify child results. "
        "Completed children still occupy slots; close them when their work is no longer "
        "needed to free capacity. "
        "Children share the original task scope, permissions, total time allowance and "
        "evaluation opportunities. Only the parent submits candidates to the evaluator. "
        "This does not authorize registering persistent LoopX Agents, expanding access, "
        "starting another experiment, or extending a deadline. Preserve explicit Stop "
        "and close child work before the parent finishes.\n"
    )

def validate_model_catalog(model_catalog: Path, model: str) -> dict:
    """Admit only catalog entries that keep Codex's function-tool surface.

    Real catalog entries are not capability-only. ``tool_mode`` selects how
    tools are delivered: with a valid ``code_mode_only`` entry the real client
    sends ``tools: []`` on its first request, silently removing every task
    tool. ``model_messages`` injects prompt content. A file that merely exists
    therefore proves nothing; reject surfaces this before a trial instead of
    recording an empty-toolface run as model capability.
    """
    if not model_catalog.is_file():
        raise ValueError(f"model catalog missing: {model_catalog}")
    try:
        catalog = json.loads(model_catalog.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"model catalog is not valid JSON: {model_catalog}") from error
    models = catalog.get("models") if isinstance(catalog, dict) else None
    if not isinstance(models, list):
        raise ValueError('model catalog must be an object with a "models" list')
    entries = [e for e in models if isinstance(e, dict) and e.get("slug") == model]
    if not entries:
        raise ValueError(
            f"model catalog has no entry for {model!r}; staging it would leave "
            "the model on unknown-slug behavior while appearing configured"
        )
    entry = entries[0]
    tool_mode = entry.get("tool_mode")
    if tool_mode is not None:
        raise ValueError(
            f"unsupported catalog tool_mode {tool_mode!r} for {model!r}: only the "
            "default function-tool mode is qualified; a code-mode entry makes the "
            "client send an empty tool list"
        )
    return entry

def codex_settings(
    *, execution: Execution, workspace: Path, model: str, effort: str,
    base_url: str, wire_api: str, web_search: str = "disabled",
    model_catalog: Path | None = None, model_catalog_destination: Path | None = None,
    claim_ttl_seconds: int | None = None,
    workload_class: str | None = None,
    explicit_frontier_allowlist: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> str:
    """Render fixed settings for the worker and its fresh checkpoint receiver.

    Rendering does not create a home, change a session or handle credentials.
    """
    claim_ttl = normalize_claim_ttl_seconds(claim_ttl_seconds)
    if not model or not effort:
        raise ValueError("model and effort are required")
    enforce_benchmark_model_routing_guard(
        model,
        effort=effort,
        workload_class=workload_class,
        explicit_frontier_allowlist=explicit_frontier_allowlist,
        env=env,
    )
    if wire_api not in {"responses", "chat"}:
        raise ValueError("unsupported provider wire_api")
    if web_search not in {"disabled", "cached", "live"}:
        raise ValueError("unsupported web_search setting")
    if model_catalog is not None:
        validate_model_catalog(model_catalog, model)
    if model_catalog_destination is not None and (
        model_catalog is None or not model_catalog_destination.is_absolute()
    ):
        raise ValueError("catalog destination requires a validated catalog and an absolute guest path")
    # Bind treatments that otherwise render identical Codex options. A TOML
    # comment travels with the sealed config without changing the host surface.
    # Per-wake time remaining and provider credentials are deliberately absent.
    treatment = json.dumps([
        execution.mode, execution.context, execution.task_entry,
        execution.official_stop_hook_mode, execution.context_strategy_mode,
        execution.semantic_unit_fold_json, execution.validation_command,
        execution.codex_controller_worker_preview,
    ], separators=(",", ":")).encode()
    return "\n".join(
        [
            f"model = {json.dumps(model)}",
            f"model_reasoning_effort = {json.dumps(effort)}",
        ]
        + (
            # Codex resolves this path from its own working directory, not the
            # caller's; a relative path validates here yet silently fails there.
            [f"model_catalog_json = {json.dumps(str(model_catalog_destination or model_catalog.resolve()))}"]
            if model_catalog is not None
            else []
        )
        + [
            'approval_policy = "never"',
            f"sandbox_mode = {json.dumps(execution.sandbox)}",
            f"web_search = {json.dumps(web_search)}",
            f'model_provider = "{"harbor" if base_url else "openai"}"',
            # Codex filters its inherited shell environment. Set the trial
            # policy explicitly so model tools cannot silently lose it.
            "[shell_environment_policy.set]",
            'LOOPX_USAGE_PING = "0"',
            f"LOOPX_CONTEXT_DELIVERY = {json.dumps(execution.context_delivery)}",
            *(['LOOPX_EXECUTION_MODE = "heartbeat"'] if execution.context_delivery != "off" else []),
            *([f"{LOOPX_BENCHMARK_CLAIM_TTL_ENV} = {json.dumps(str(claim_ttl))}"] if claim_ttl is not None else []),
            "[features]",
            f"goals = {str(execution.native_goal).lower()}",
            "unified_exec = true",
            *(
                ["multi_agent = false", "multi_agent_v2 = false"]
                if base_url and execution.native_child_limit is None
                else []
            ),
            *(["hooks = true"] if execution.official_stop_hook else []),
            *(["[agents]", f"max_concurrent_threads_per_session = {execution.native_child_limit}"]
              if execution.native_child_limit is not None else []),
            "[memories]",
            "generate_memories = false",
            "use_memories = false",
            f"[projects.{json.dumps(str(workspace))}]",
            'trust_level = "trusted"',
        ]
        + (
            [
                "[model_providers.harbor]",
                'name = "harbor"',
                f"base_url = {json.dumps(base_url)}",
                f"wire_api = {json.dumps(wire_api)}",
                'env_key = "OPENAI_API_KEY"',
                "supports_websockets = false",
                "request_max_retries = 8",
                "stream_max_retries = 8",
                "stream_idle_timeout_ms = 300000",
            ]
            if base_url
            else []
        )
        + [f"# trial treatment sha256={hashlib.sha256(treatment).hexdigest()}", ""]
    )


def prepare_codex_home(
    home: Path,
    *,
    execution: Execution,
    workspace: Path,
    model: str,
    effort: str,
    base_url: str,
    api_key: str,
    wire_api: str,
    skills: Path | None,
    verify_only: bool = False,
    web_search: str = "disabled",
    model_catalog: Path | None = None,
    model_catalog_destination: Path | None = None,
    claim_ttl_seconds: int | None = None,
    workload_class: str | None = None,
    explicit_frontier_allowlist: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
) -> None:
    """Materialize fixed inputs once; never delete sessions between iterations.

    A different effective configuration requires a different trial. Secrets are
    kept out of the settings identity and may rotate without resetting history.

    ``model_catalog`` is required for slugs Codex does not ship built-in
    (e.g. gateway aliases such as ``gpt-5.6-sol``). Without a catalog entry
    Codex treats the model as unknown and offers a reduced tool surface, and
    the ``web_search`` setting has no effect. A catalog entry is not
    capability-only: it can select a tool mode and carry ``model_messages``
    that become prompt content. Entries whose tool mode would strip the
    function-tool surface (for example ``code_mode_only``, which makes the
    real client send ``tools: []``) are rejected before a trial; qualify a
    pinned binary/catalog pair at the first-request boundary with
    ``benchmark.runtime.toolface`` before relying on the rendered tools.
    Host-side installers may set ``model_catalog_destination`` to the absolute
    guest path where those validated catalog bytes are staged. It affects only
    rendering; the host source must still pass the same validation.
    """
    if not model or not effort:
        raise ValueError("model and effort are required")
    if not verify_only and base_url and not api_key:
        raise ValueError("custom provider requires OPENAI_API_KEY")
    if not verify_only and not base_url and not (home / "auth.json").is_file():
        raise ValueError("provide a gateway and API key, or stage CODEX_AUTH_JSON_PATH")
    settings = codex_settings(
        execution=execution, workspace=workspace, model=model, effort=effort,
        base_url=base_url, wire_api=wire_api, web_search=web_search,
        model_catalog=model_catalog, model_catalog_destination=model_catalog_destination,
        claim_ttl_seconds=claim_ttl_seconds,
        workload_class=workload_class,
        explicit_frontier_allowlist=explicit_frontier_allowlist,
        env=env,
    )
    config = home / "config.toml"
    if not verify_only and not config.exists():
        home.mkdir(parents=True, exist_ok=True)
        if any((home / name).exists() for name in ("sessions", "archived_sessions", "memories")):
            raise ValueError("Codex history without trial settings; use a new trial")
        # Publish complete bytes once. Concurrent first wakes must compare
        # against the winner before installing skills or starting the host.
        with tempfile.TemporaryDirectory(dir=home) as directory:
            staged = Path(directory) / config.name
            staged.write_text(settings, encoding="utf-8")
            staged.chmod(0o444)
            try:
                os.link(staged, config)
            except FileExistsError:
                pass
    if config.is_symlink() or not config.is_file() or config.read_bytes() != settings.encode("utf-8"):
        raise ValueError("Codex settings changed within a trial; use a new trial")
    if verify_only:
        return
    skills_link = home / "skills"
    if execution.uses_loopx:
        if skills is None or not skills.is_dir():
            raise ValueError("LoopX execution requires formally installed skills")
        if not skills_link.exists():
            skills_link.symlink_to(skills.resolve(), target_is_directory=True)
        if skills_link.resolve() != skills.resolve():
            raise ValueError("Codex skills changed within a trial")
    elif skills_link.exists():
        raise ValueError("baseline Codex home must not contain LoopX skills")
    # The provider reads OPENAI_API_KEY. No credential file is copied to logs.


def _prepend_existing_runtime_dirs(env: dict[str, str]) -> None:
    """Keep explicit benchmark Node/LoopX runtime directories on worker PATH."""
    candidates: list[str] = []
    extra = env.get("LOOPX_BENCHMARK_PATH_PREPEND", "")
    if extra:
        for item in extra.split(os.pathsep):
            if item and Path(item).is_dir():
                candidates.append(item)
    node_dir = env.get("LOOPX_NODE_DIR", "")
    if node_dir:
        node_bin = Path(node_dir) / "bin"
        if node_bin.is_dir():
            candidates.append(str(node_bin))
    cli = env.get("LOOPX_CLI", "")
    if cli:
        cli_path = Path(cli)
        if cli_path.is_absolute() and cli_path.parent.is_dir():
            candidates.append(str(cli_path.parent))
    if not candidates:
        return
    existing = [entry for entry in env.get("PATH", "").split(os.pathsep) if entry]
    merged: list[str] = []
    seen: set[str] = set()
    for entry in (*candidates, *existing):
        if entry not in seen:
            seen.add(entry)
            merged.append(entry)
    env["PATH"] = os.pathsep.join(merged)


def process_environment(
    home: Path,
    *,
    base: Mapping[str, str] | None = None,
    semantic_unit_fold_json: str | None = None,
    context_strategy_mode: str | None = None,
) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    env["CODEX_HOME"] = str(home)
    normalized_fold = normalize_semantic_unit_fold_json(semantic_unit_fold_json)
    if normalized_fold is not None:
        env[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] = normalized_fold
    else:
        env.pop(LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV, None)
    if context_strategy_mode is not None:
        if type(context_strategy_mode) is not str or context_strategy_mode not in CONTEXT_STRATEGY_MODES:
            raise ValueError(f"context_strategy_mode supports only {CONTEXT_STRATEGY_MODES}")
        env[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] = context_strategy_mode
    else:
        env.pop(LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV, None)
    _prepend_existing_runtime_dirs(env)
    return env
