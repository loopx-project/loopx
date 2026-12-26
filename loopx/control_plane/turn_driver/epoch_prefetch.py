"""Bounded Stage-then-Swap EpochReset prefetch, File+SQLite persistence, and Quiet-Turn IO.

Semantic admission, anti-whitewashing receipt construction, net-gain gating, and
fail-closed KeepRaw decisions stay owned by TypeScript (`quota/stage_then_swap.ts`).
Low-level bounded subprocess execution and File + SQLite replay IO live in
`epoch_prefetch_io.py`; this module coordinates token gating, host prompt
measurement, and Turn/Hook integration while re-exporting those IO primitives.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from ...file_lock import exclusive_file_lock
from ..content_digest import BARE_SHA256_PATTERN
from ..quota.turn_envelope import (
    evaluate_epoch_prefetch_prompt_gate,
    evaluate_epoch_prefetch_swap,
    plan_stage_then_swap_prefetch,
)
from .decision_capture import open_regular_capture
from .epoch_prefetch_io import (
    EPOCH_PREFETCH_SCHEMA_VERSION as EPOCH_PREFETCH_SCHEMA_VERSION,
    BoundedPrefetchRunResult as BoundedPrefetchRunResult,
    EpochPrefetchLookupResult as EpochPrefetchLookupResult,
    _HARD_WIRE_DRAIN_MULTIPLIER as _HARD_WIRE_DRAIN_MULTIPLIER,
    _MIN_HARD_WIRE_DRAIN_BYTES as _MIN_HARD_WIRE_DRAIN_BYTES,
    _matching_inline_record as _matching_inline_record,
    _read_file_record as _read_file_record,
    _read_sqlite_record as _read_sqlite_record,
    _record_identity_key as _record_identity_key,
    _terminate_process_group as _terminate_process_group,
    _utf8_prefix as _utf8_prefix,
    _write_file_record as _write_file_record,
    _write_sqlite_record as _write_sqlite_record,
    lookup_or_heal_epoch_prefetch_record as lookup_or_heal_epoch_prefetch_record,
    persist_epoch_prefetch_record as persist_epoch_prefetch_record,
    run_bounded_prefetch_subprocess as run_bounded_prefetch_subprocess,
)
from .host_input import (
    HostInputRenderer,
    UNSET_HOST_INPUT_RENDERER,
    _safe_rendered_prompt,
    resolve_active_host_renderer as _resolve_active_host_renderer,
    resolve_host_input_renderer as resolve_host_input_renderer,
)
from .quiet_turn_store import (
    QUIET_TURN_SKIP_SCHEMA_VERSION as QUIET_TURN_SKIP_SCHEMA_VERSION,
    QUIET_TURN_STATE_SCHEMA_VERSION as QUIET_TURN_STATE_SCHEMA_VERSION,
    commit_quiet_turn_state as commit_quiet_turn_state,
    commit_turn_quiet_state_after_success as commit_turn_quiet_state_after_success,
    effective_turn_agent_id as _effective_agent_id,
    is_turn_option_enabled as _is_turn_option_enabled,
    maybe_skip_quiet_turn_before_admission as maybe_skip_quiet_turn_before_admission,
    quiet_turn_target_params as _quiet_turn_target_params,
    resolve_codex_context_quiet_turn_hook as resolve_codex_context_quiet_turn_hook,
    resolve_quiet_turn_metadata as resolve_quiet_turn_metadata,
    sha256_text as _sha256_text,
)
from .tiktoken_bundled_cache import (
    DEFAULT_TOKENIZER_ENCODING as DEFAULT_TOKENIZER_ENCODING,
    _BUNDLED_ENCODING_CACHE as _BUNDLED_ENCODING_CACHE,
    _TIKTOKEN_ENCODING_CACHE_SPECS as _TIKTOKEN_ENCODING_CACHE_SPECS,
    _load_bundled_tiktoken_encoding as _load_bundled_tiktoken_encoding,
    is_valid_tiktoken_cache_dir as is_valid_tiktoken_cache_dir,
    tiktoken_cache_filename as tiktoken_cache_filename,
)

_MAX_VERIFIED_SOURCE_BYTES = 10 * 1024 * 1024
# Prompt-gate telemetry injects numeric byte/token counters into the rendered payload; crossing
# decimal digit widths (e.g. 96->104 amortization tokens or 9999->10005 bytes) can require 4 passes
# to reach exact fixed-point equality while still failing closed quickly for non-converging renderers.
_PROMPT_GATE_STABILIZATION_MAX_ITERATIONS = 6


def _resolve_bundled_tiktoken_cache_dir(
    encoding_name: str = DEFAULT_TOKENIZER_ENCODING,
) -> Path | None:
    """Return a bundled tiktoken cache dir under `sys.prefix` with valid `encoding_name`."""
    for candidate in (
        Path(sys.prefix) / "tiktoken-cache",
        Path(sys.prefix) / "share" / "tiktoken-cache",
    ):
        try:
            resolved = candidate.resolve()
            if is_valid_tiktoken_cache_dir(resolved, encoding_name=encoding_name):
                return resolved
        except OSError:
            continue
    return None


def count_verifiable_tokens(
    text: str,
    *,
    encoding_name: str = DEFAULT_TOKENIZER_ENCODING,
    allow_fold_fallback: bool = False,
    token_counter: Callable[[str], int] | None = None,
) -> tuple[int, dict[str, Any]] | None:
    """Count tokens using an inspectable tokenizer (`tiktoken` or explicit callable)."""
    if token_counter is not None:
        try:
            count = token_counter(text)
        except Exception:  # noqa: BLE001 - fail closed if configured counter raises
            return None
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            return None
        return count, {"name": "configured_tokenizer", "encoding": encoding_name}
    try:
        from importlib.metadata import version
        import tiktoken

        encoding = None
        if "TIKTOKEN_CACHE_DIR" not in os.environ and "DATA_GYM_CACHE_DIR" not in os.environ:
            default_cache = Path(tempfile.gettempdir()) / "data-gym-cache"
            if not is_valid_tiktoken_cache_dir(default_cache, encoding_name=encoding_name):
                bundled_cache = _resolve_bundled_tiktoken_cache_dir(encoding_name)
                if bundled_cache is not None:
                    encoding = _load_bundled_tiktoken_encoding(encoding_name, bundled_cache)
        if encoding is None:
            encoding = tiktoken.get_encoding(encoding_name)
        count = len(encoding.encode_ordinary(text))
        try:
            pkg_version = version("tiktoken")
        except Exception:  # noqa: BLE001
            pkg_version = "unknown"
        return count, {"name": "tiktoken", "version": pkg_version, "encoding": encoding_name}
    except ModuleNotFoundError as exc:
        if not allow_fold_fallback or exc.name != "tiktoken" or encoding_name != "o200k_base":
            return None
        from ..effect_runtime import effect_runtime_result

        try:
            result = effect_runtime_result(
                "turn.measure_ordinary_tokens",
                {"encoding": encoding_name, "text": text},
                timeout=3,
                retry_safe=False,
            )
        except (OSError, RuntimeError, ValueError):
            return None
        count = result.get("count") if isinstance(result, dict) else None
        if type(count) is not int or count < 0:
            return None
        return count, {"name": "gpt-tokenizer", "version": "4.1.2", "encoding": encoding_name}
    except Exception:  # noqa: BLE001 - unavailable tokenizer fails closed
        return None


def read_verified_prefetch_source(source_ref: object) -> bytes | None:
    """Read the bounded original bytes behind a prefetch receipt."""
    if not isinstance(source_ref, Mapping):
        return None
    raw_path = source_ref.get("path")
    expected_sha = source_ref.get("sha256")
    if (
        not isinstance(raw_path, str)
        or not raw_path
        or not isinstance(expected_sha, str)
        or BARE_SHA256_PATTERN.fullmatch(expected_sha) is None
    ):
        return None
    try:
        with os.fdopen(open_regular_capture(Path(raw_path)), "rb") as handle:
            if os.fstat(handle.fileno()).st_size > _MAX_VERIFIED_SOURCE_BYTES:
                return None
            raw_bytes = handle.read(_MAX_VERIFIED_SOURCE_BYTES + 1)
    except (OSError, ValueError):
        return None
    if (
        len(raw_bytes) > _MAX_VERIFIED_SOURCE_BYTES
        or hashlib.sha256(raw_bytes).hexdigest() != expected_sha
    ):
        return None
    return raw_bytes


def _measure_source_tokens(
    raw_bytes: bytes | None,
    *,
    encoding_name: str,
    token_counter: Callable[[str], int] | None,
) -> tuple[int, int, dict[str, Any]] | None:
    if raw_bytes is None:
        return None
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None
    counted = count_verifiable_tokens(
        text, encoding_name=encoding_name, token_counter=token_counter,
    )
    if counted is None:
        return None
    tokens, tokenizer_meta = counted
    return len(raw_bytes), tokens, tokenizer_meta


def _conflict_keep_raw_receipt(
    *,
    epoch_prefetch: Mapping[str, Any],
    context_epoch: str,
    failure_facts: list[str] | tuple[str, ...],
    open_obligations: list[str] | tuple[str, ...],
    source_ref: Mapping[str, str] | None,
    baseline_bytes: int | None,
) -> dict[str, Any]:
    return evaluate_epoch_prefetch_swap(
        epoch_prefetch=epoch_prefetch,
        context_epoch=context_epoch,
        failure_facts=failure_facts,
        open_obligations=open_obligations,
        source_ref=source_ref,
        baseline_bytes=baseline_bytes,
        error_observation="Prefetch aborted atomically to KeepRaw (file_sqlite_state_conflict).",
    )


def _evaluate_swap_with_token_gate(
    *,
    epoch_prefetch: Mapping[str, Any],
    context_epoch: str,
    reclaimed_turns: int,
    dropped_failures: int,
    failure_facts: list[str] | tuple[str, ...],
    open_obligations: list[str] | tuple[str, ...],
    source_ref: Mapping[str, str] | None,
    exit_code: int | None,
    timed_out: bool,
    truncated: bool,
    raw_bytes_read: int,
    prefetched_output: str,
    baseline_bytes: int | None,
    latency_ms: int,
    error_observation: str | None,
    require_token_gate: bool,
    token_counter: Callable[[str], int] | None,
    continuation_text: str | None,
) -> dict[str, Any]:
    evaluate = partial(
        evaluate_epoch_prefetch_swap,
        epoch_prefetch=epoch_prefetch,
        context_epoch=context_epoch,
        reclaimed_turns=reclaimed_turns,
        dropped_failures=dropped_failures,
        failure_facts=failure_facts,
        open_obligations=open_obligations,
        source_ref=source_ref,
        exit_code=exit_code,
        timed_out=timed_out,
        truncated=truncated,
        raw_bytes_read=raw_bytes_read,
        prefetched_output=prefetched_output,
        baseline_bytes=baseline_bytes,
        latency_ms=latency_ms,
        error_observation=error_observation,
    )
    evaluated = evaluate()
    hydrated = evaluated.get("hydrated_text")
    if evaluated.get("fallback_reason") == "token_estimation_unavailable":
        # Long runs withhold the swap until this candidate is measured.
        hydrated = evaluated["header"] + ("\n" + prefetched_output if prefetched_output else "")
    elif evaluated.get("operator") != "EpochReset" or (source_ref is None and not require_token_gate):
        return evaluated
    encoding_name = str(epoch_prefetch.get("tokenizer_encoding") or DEFAULT_TOKENIZER_ENCODING)
    measured_source = _measure_source_tokens(
        read_verified_prefetch_source(source_ref), encoding_name=encoding_name, token_counter=token_counter,
    )
    delivered = str(hydrated or "")
    if continuation_text is not None:
        delivered = _epoch_hook_context(delivered, continuation_text, evaluated["trust_level"])
    measured_hydrated = count_verifiable_tokens(
        delivered,
        encoding_name=encoding_name,
        token_counter=token_counter,
    )
    tokenizer_meta = (
        measured_hydrated[1]
        if measured_hydrated is not None
        else (measured_source[2] if measured_source is not None else None)
    )
    gated = evaluate(
        baseline_bytes=measured_source[0] if measured_source is not None else baseline_bytes,
        baseline_tokens=measured_source[1] if measured_source is not None else None,
        hydrated_tokens=measured_hydrated[0] if measured_hydrated is not None else None,
        tokenizer=tokenizer_meta,
        require_token_gate=True,
    )
    if measured_source is not None and gated.get("operator") == "EpochReset":
        if gated.get("hydrated_text") != hydrated:
            return evaluated
        return {**gated, "baseline_tokens_verified": True}
    return gated


def resolve_or_execute_epoch_prefetch(
    *,
    epoch_prefetch: Mapping[str, Any] | None,
    scope_key: str,
    context_epoch: str,
    file_store_dir: Path,
    sqlite_path: Path,
    reclaimed_turns: int = 0,
    dropped_failures: int = 0,
    failure_facts: list[str] | tuple[str, ...] = (),
    open_obligations: list[str] | tuple[str, ...] = (),
    source_ref: Mapping[str, str] | None = None,
    baseline_bytes: int | None = None,
    cwd: str | Path | None = None,
    existing_inline_record: Mapping[str, Any] | None = None,
    runner: Callable[..., dict[str, Any]] | None = None,
    allow_execute: bool = True,
    require_token_gate: bool = False,
    token_counter: Callable[[str], int] | None = None,
    continuation_text: str | None = None,
) -> dict[str, Any] | None:
    """Resolve once-only Stage-then-Swap EpochReset prefetch or fail closed to KeepRaw.

    Persists completion/output across both File (`file_store_dir`) and SQLite
    (`sqlite_path`) keyed by `(scope_key, context_epoch, command_sha256, source_sha256)`
    so replay never re-executes `prefetch_command`.
    """
    plan = plan_stage_then_swap_prefetch(epoch_prefetch=epoch_prefetch)
    if not plan.get("enabled"):
        return None
    assert isinstance(epoch_prefetch, Mapping)

    raw_safety = plan.get("safety")
    safety: Mapping[str, Any] = raw_safety if isinstance(raw_safety, Mapping) else {}
    command_sha256 = str(
        safety.get("command_sha256")
        or _sha256_text(json.dumps(epoch_prefetch.get("prefetch_command"), sort_keys=True, default=str))
    )
    source_sha256 = str(source_ref.get("sha256") or "") if isinstance(source_ref, Mapping) else ""
    key_hash = _record_identity_key(
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    file_path = file_store_dir / f"{key_hash}.json"

    def evaluate(probe: Mapping[str, Any]) -> dict[str, Any]:
        return _evaluate_swap_with_token_gate(
            epoch_prefetch=epoch_prefetch,
            context_epoch=context_epoch,
            reclaimed_turns=probe.get("reclaimed_turns", reclaimed_turns),
            dropped_failures=max(dropped_failures, probe.get("dropped_failures", 0)),
            failure_facts=[*probe.get("preserved_failure_facts", ()), *failure_facts],
            open_obligations=[*probe.get("preserved_open_obligations", ()), *open_obligations],
            source_ref=source_ref,
            exit_code=probe.get("exit_code"),
            timed_out=bool(probe.get("timed_out")),
            truncated=bool(probe.get("truncated")),
            raw_bytes_read=int(probe.get("raw_bytes_read") or 0),
            prefetched_output=str(probe.get("prefetched_output") or ""),
            baseline_bytes=baseline_bytes,
            latency_ms=int(probe.get("latency_ms") or 0),
            error_observation=probe.get("error_observation"),
            require_token_gate=require_token_gate,
            token_counter=token_counter,
            continuation_text=continuation_text if plan.get("require_token_gate") else None,
        )

    with exclusive_file_lock(file_path, operation="epoch_prefetch_resolve"):
        lookup = lookup_or_heal_epoch_prefetch_record(
            file_path=file_path,
            sqlite_path=sqlite_path,
            scope_key=scope_key,
            context_epoch=context_epoch,
            command_sha256=command_sha256,
            source_sha256=source_sha256,
            existing_inline_record=existing_inline_record,
        )
        if lookup.conflict:
            conflict = _conflict_keep_raw_receipt(
                epoch_prefetch=epoch_prefetch,
                context_epoch=context_epoch,
                failure_facts=failure_facts,
                open_obligations=open_obligations,
                source_ref=source_ref,
                baseline_bytes=baseline_bytes,
            )
            return {
                **conflict,
                "fallback_reason": "state_conflict",
                "replayed": True,
                "executed": False,
                "persistence": {
                    "file_path": str(file_path),
                    "sqlite_path": str(sqlite_path),
                    "state_conflict": True,
                },
            }
        if lookup.record is not None:
            record = lookup.record
            # Reuse the observation, without executing it or changing the stored receipt.
            if allow_execute and plan.get("require_token_gate") and record.get("operator") == "EpochReset":
                record = evaluate(record)
            return {
                **record,
                "replayed": True,
                "executed": False,
                "persistence": {
                    "file_path": str(file_path),
                    "sqlite_path": str(sqlite_path),
                    "healed_file": lookup.healed_file,
                    "healed_sqlite": lookup.healed_sqlite,
                },
            }

        if not allow_execute:
            return None

        if not plan.get("eligible"):
            evaluated = evaluate({})
            executed = False
        else:
            argv = [str(part) for part in safety.get("argv", [])]
            exec_runner = runner or run_bounded_prefetch_subprocess
            probe = exec_runner(
                argv,
                timeout_ms=int(plan["timeout_ms"]),
                max_output_bytes=int(plan["max_output_bytes"]),
                cwd=cwd,
            )
            evaluated = evaluate(probe)
            executed = probe.get("executed") is not False

        # Persist in BOTH File and SQLite before returning so crash/replay is strictly once-only.
        persist_epoch_prefetch_record(
            file_path=file_path,
            sqlite_path=sqlite_path,
            scope_key=scope_key,
            context_epoch=context_epoch,
            command_sha256=command_sha256,
            source_sha256=source_sha256,
            record=evaluated,
        )
        return {
            **evaluated,
            "replayed": False,
            "executed": executed,
            "persistence": {
                "file_path": str(file_path),
                "sqlite_path": str(sqlite_path),
                "healed_file": False,
                "healed_sqlite": False,
            },
        }


def _turn_epoch_inputs(
    *,
    plan: Mapping[str, Any],
    request: Mapping[str, Any],
    epoch_prefetch: Mapping[str, Any],
    capture: Any = None,
) -> dict[str, Any]:
    raw_plan_wc = plan.get("work_contract")
    raw_req_wc = request.get("work_contract")
    work_contract: Mapping[str, Any] = (
        raw_plan_wc
        if isinstance(raw_plan_wc, Mapping)
        else raw_req_wc
        if isinstance(raw_req_wc, Mapping)
        else {}
    )
    raw_plan_env = plan.get("turn_envelope")
    raw_req_env = request.get("turn_envelope")
    envelope: Mapping[str, Any] = (
        raw_plan_env
        if isinstance(raw_plan_env, Mapping)
        else raw_req_env
        if isinstance(raw_req_env, Mapping)
        else {}
    )
    raw_session = plan.get("session")
    session: Mapping[str, Any] = raw_session if isinstance(raw_session, Mapping) else {}
    context_epoch = str(
        epoch_prefetch.get("context_epoch")
        or session.get("context_epoch")
        or f"turn:{request.get('turn_key') or 'default'}"
    )
    source_ref = epoch_prefetch.get("source_ref")
    if not isinstance(source_ref, Mapping) and capture is not None:
        capture_path = getattr(capture, "path", None)
        capture_sha256 = getattr(capture, "sha256", None)
        if isinstance(capture_path, (str, Path)) and isinstance(capture_sha256, str) and len(capture_sha256) == 64:
            source_ref = {"path": str(capture_path), "sha256": capture_sha256}
    open_obligations: list[str] = list(epoch_prefetch.get("open_obligations") or ())
    raw_route = plan.get("route")
    route: Mapping[str, Any] = raw_route if isinstance(raw_route, Mapping) else {}
    raw_selected_todo = route.get("selected_todo")
    selected_todo: Mapping[str, Any] = raw_selected_todo if isinstance(raw_selected_todo, Mapping) else {}
    if isinstance(selected_todo.get("todo_id"), str) and selected_todo["todo_id"]:
        label = f"todo:{selected_todo['todo_id']}"
        if isinstance(selected_todo.get("text"), str) and selected_todo["text"].strip():
            label = f"{selected_todo['todo_id']}: {selected_todo['text'].strip()[:160]}"
        if label not in open_obligations:
            open_obligations.append(label)
    replan_id = envelope.get("replan_obligation_id") or work_contract.get("replan_obligation_id")
    if isinstance(replan_id, str) and replan_id and replan_id not in open_obligations:
        open_obligations.append(f"replan_obligation:{replan_id}")
    failure_facts = list(epoch_prefetch.get("failure_facts") or ())
    baseline_bytes = epoch_prefetch.get("baseline_bytes")
    if baseline_bytes is None and isinstance(request.get("exploratory_context"), (str, Mapping, list)):
        raw_exploratory = (
            request["exploratory_context"]
            if isinstance(request["exploratory_context"], str)
            else json.dumps(request["exploratory_context"], ensure_ascii=False, sort_keys=True)
        )
        baseline_bytes = len(raw_exploratory.encode("utf-8"))
    return {
        "context_epoch": context_epoch,
        "reclaimed_turns": int(epoch_prefetch.get("reclaimed_turns") or 0),
        "dropped_failures": int(epoch_prefetch.get("dropped_failures") or len(failure_facts)),
        "failure_facts": failure_facts,
        "open_obligations": open_obligations,
        "source_ref": dict(source_ref) if isinstance(source_ref, Mapping) else None,
        "baseline_bytes": baseline_bytes,
    }


_PROMPT_GATE_AUDIT_FIELDS = (
    "net_savings_tokens",
    "cold_prefill_amortization_tokens",
    "amortized_net_savings_tokens",
    "min_net_savings_tokens",
    "rendered_prompt_baseline_bytes",
    "rendered_prompt_delivered_bytes",
    "rendered_prompt_delta_bytes",
    "rendered_prompt_baseline_tokens",
    "rendered_prompt_delivered_tokens",
    "rendered_prompt_delta_tokens",
    "tokenizer",
)

_DELIVERED_PROMPT_TELEMETRY_FIELDS = frozenset({
    "rendered_prompt_delivered_bytes",
    "rendered_prompt_delta_bytes",
    "rendered_prompt_delivered_tokens",
    "rendered_prompt_delta_tokens",
})

_HOST_WIRE_EXCLUDED_PREFETCH_FIELDS = frozenset({
    "potential_bytes_saved",
    "bytes_saved",
    "net_savings_bytes",
    "baseline_tokens",
    "hydrated_tokens",
    "baseline_tokens_verified",
    *_PROMPT_GATE_AUDIT_FIELDS,
})


def strip_internal_epoch_prefetch_audit_fields(
    epoch_prefetch: Mapping[str, Any],
) -> dict[str, Any]:
    """Strip internal prompt-gate audit telemetry before serializing host-wire payloads."""
    return {
        key: value
        for key, value in epoch_prefetch.items()
        if key not in _HOST_WIRE_EXCLUDED_PREFETCH_FIELDS
    }


def _apply_prompt_gate_audit_fields(
    target: dict[str, Any],
    adjudicated: Mapping[str, Any],
    *,
    include_delivered_metrics: bool = True,
) -> None:
    for field in _PROMPT_GATE_AUDIT_FIELDS:
        if not include_delivered_metrics and field in _DELIVERED_PROMPT_TELEMETRY_FIELDS:
            continue
        if field in adjudicated and adjudicated[field] is not None:
            target[field] = adjudicated[field]


def _clear_delivered_prompt_telemetry(payload: dict[str, Any]) -> None:
    for field in _DELIVERED_PROMPT_TELEMETRY_FIELDS:
        payload.pop(field, None)


def _keep_raw_prefetch_payload(
    request: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    fallback_reason: str,
    net_savings_bytes: int | None,
    rendered_baseline_bytes: int | None,
    rendered_delivered_bytes: int | None,
    error_observation: str | None = None,
    adjudicated: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    raw_header_fields = receipt.get("header_fields")
    header_fields: Mapping[str, Any] = raw_header_fields if isinstance(raw_header_fields, Mapping) else {}
    facts = list(receipt.get("preserved_failure_facts") or header_fields.get("failure_facts") or ())
    obligations = list(receipt.get("preserved_open_obligations") or header_fields.get("open_obligations") or ())
    payload: dict[str, Any] = {
        "schema_version": receipt["schema_version"],
        "operator": "KeepRaw",
        "status": "fallback_keep_raw",
        "fallback_reason": fallback_reason,
        "trust_level": receipt.get("trust_level", "tool"),
        "context_epoch": receipt.get("context_epoch"),
        "preserves_raw_state": True,
        "preserved_failure_facts": facts,
        "preserved_open_obligations": obligations,
        "bytes_saved": 0,
        "net_savings_bytes": net_savings_bytes if net_savings_bytes is not None else 0,
        "round_trips_saved": 0,
        "error_observation": error_observation or receipt.get("error_observation"),
    }
    if rendered_baseline_bytes is not None:
        payload["rendered_prompt_baseline_bytes"] = rendered_baseline_bytes
    if adjudicated is not None:
        # Preserve threshold-gate audit fields and baseline metrics from adjudication,
        # never rejected-candidate delivered measurements.
        _apply_prompt_gate_audit_fields(payload, adjudicated, include_delivered_metrics=False)
    if rendered_delivered_bytes is not None:
        payload["rendered_prompt_delivered_bytes"] = rendered_delivered_bytes
        if rendered_baseline_bytes is not None:
            payload["rendered_prompt_delta_bytes"] = rendered_delivered_bytes - rendered_baseline_bytes
    updated = dict(request)
    updated["epoch_prefetch"] = payload
    return updated


def _measure_and_finalize_keep_raw_payload(
    request: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    fallback_reason: str,
    net_savings_bytes: int | None,
    error_observation: str | None = None,
    adjudicated: Mapping[str, Any] | None = None,
    rendered_baseline_bytes: int | None = None,
    rendered_baseline_tokens: int | None = None,
    active_renderer: HostInputRenderer | None,
    encoding_name: str,
    token_counter: Callable[[str], int] | None,
) -> dict[str, Any]:
    """Construct the KeepRaw request first, then measure its actual delivered host input."""
    baseline_bytes = rendered_baseline_bytes
    baseline_tokens = rendered_baseline_tokens
    if baseline_bytes is None and adjudicated is not None:
        adj_bytes = adjudicated.get("rendered_prompt_baseline_bytes")
        if isinstance(adj_bytes, int) and not isinstance(adj_bytes, bool):
            baseline_bytes = adj_bytes
    if baseline_tokens is None and adjudicated is not None:
        adj_tokens = adjudicated.get("rendered_prompt_baseline_tokens")
        if isinstance(adj_tokens, int) and not isinstance(adj_tokens, bool):
            baseline_tokens = adj_tokens

    if active_renderer is not None and (baseline_bytes is None or baseline_tokens is None):
        raw_prompt = _safe_rendered_prompt(request, renderer=active_renderer)
        if raw_prompt is not None:
            if baseline_bytes is None:
                baseline_bytes = len(raw_prompt.encode("utf-8"))
            if baseline_tokens is None:
                raw_counted = count_verifiable_tokens(
                    raw_prompt,
                    encoding_name=encoding_name,
                    token_counter=token_counter,
                )
                if raw_counted is not None:
                    baseline_tokens = raw_counted[0]

    updated_keep = _keep_raw_prefetch_payload(
        request,
        receipt,
        fallback_reason=fallback_reason,
        net_savings_bytes=net_savings_bytes,
        rendered_baseline_bytes=baseline_bytes,
        rendered_delivered_bytes=None,
        error_observation=error_observation,
        adjudicated=adjudicated,
    )
    ep = updated_keep["epoch_prefetch"]
    _clear_delivered_prompt_telemetry(ep)
    if baseline_bytes is not None:
        ep["rendered_prompt_baseline_bytes"] = baseline_bytes
    if baseline_tokens is not None:
        ep["rendered_prompt_baseline_tokens"] = baseline_tokens

    keep_prompt = _safe_rendered_prompt(updated_keep, renderer=active_renderer)
    for _ in range(_PROMPT_GATE_STABILIZATION_MAX_ITERATIONS):
        if keep_prompt is None:
            _clear_delivered_prompt_telemetry(ep)
            return updated_keep
        keep_bytes = len(keep_prompt.encode("utf-8"))
        ep["rendered_prompt_delivered_bytes"] = keep_bytes
        if baseline_bytes is not None:
            ep["rendered_prompt_delta_bytes"] = keep_bytes - baseline_bytes
        else:
            ep.pop("rendered_prompt_delta_bytes", None)
        keep_counted = count_verifiable_tokens(
            keep_prompt,
            encoding_name=encoding_name,
            token_counter=token_counter,
        )
        if keep_counted is not None:
            keep_tokens, keep_tok_meta = keep_counted
            ep["rendered_prompt_delivered_tokens"] = keep_tokens
            if baseline_tokens is not None:
                ep["rendered_prompt_delta_tokens"] = keep_tokens - baseline_tokens
            else:
                ep.pop("rendered_prompt_delta_tokens", None)
            if "tokenizer" not in ep:
                ep["tokenizer"] = keep_tok_meta
        else:
            ep.pop("rendered_prompt_delivered_tokens", None)
            ep.pop("rendered_prompt_delta_tokens", None)

        stabilized_prompt = _safe_rendered_prompt(updated_keep, renderer=active_renderer)
        if stabilized_prompt == keep_prompt:
            return updated_keep
        keep_prompt = stabilized_prompt

    _clear_delivered_prompt_telemetry(ep)
    return updated_keep


def _external_verified_baseline(
    *,
    verified_source: bytes | None,
    encoding_name: str,
    token_counter: Callable[[str], int] | None,
) -> tuple[int | None, int | None]:
    measured = _measure_source_tokens(
        verified_source,
        encoding_name=encoding_name,
        token_counter=token_counter,
    )
    if measured is not None:
        return measured[0], measured[1]
    return None, None


def _keep_raw_after_source_change(
    request: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    active_renderer: HostInputRenderer | None,
    encoding_name: str,
    token_counter: Callable[[str], int] | None = None,
) -> dict[str, Any]:
    return _measure_and_finalize_keep_raw_payload(
        request,
        receipt,
        fallback_reason="source_digest_mismatch",
        net_savings_bytes=0,
        error_observation="EpochReset source is unavailable or no longer matches the verified digest.",
        active_renderer=active_renderer,
        encoding_name=encoding_name,
        token_counter=token_counter,
    )


def _prompt_gate_policy(
    epoch_prefetch: Mapping[str, Any] | None,
    receipt: Mapping[str, Any],
) -> dict[str, Any] | None:
    if isinstance(epoch_prefetch, Mapping):
        return dict(epoch_prefetch)
    policy: dict[str, Any] = {}
    for key in (
        "min_net_savings_bytes",
        "min_net_savings_tokens",
        "cold_prefill_amortization_tokens",
        "tokenizer_encoding",
    ):
        if key in receipt and receipt[key] is not None:
            policy[key] = receipt[key]
    return policy or None


def _adjudicate_candidate_prompt_gate(
    *,
    policy_cfg: Mapping[str, Any] | None,
    encoding_name: str,
    token_counter: Callable[[str], int] | None,
    allow_fold_fallback: bool = False,
    raw_prompt: str | None,
    epoch_prompt: str | None,
    has_inline_exploratory: bool,
    replace_exploratory_context: bool,
    ext_bytes: int | None,
    ext_tokens: int | None,
    potential_saved: int,
    host_input_measurable: bool,
) -> tuple[dict[str, Any], int | None, int | None]:
    before_bytes = len(raw_prompt.encode("utf-8")) if raw_prompt is not None else None
    after_bytes = len(epoch_prompt.encode("utf-8")) if epoch_prompt is not None else None
    before_counted = (
        count_verifiable_tokens(
            raw_prompt, encoding_name=encoding_name, token_counter=token_counter,
            allow_fold_fallback=allow_fold_fallback,
        )
        if host_input_measurable and raw_prompt is not None
        else None
    )
    after_counted = (
        count_verifiable_tokens(
            epoch_prompt, encoding_name=encoding_name, token_counter=token_counter,
            allow_fold_fallback=allow_fold_fallback,
        )
        if host_input_measurable and epoch_prompt is not None
        else None
    )
    tokenizer_meta = (
        before_counted[1]
        if before_counted is not None and after_counted is not None
        else None
    )
    adjudicated = evaluate_epoch_prefetch_prompt_gate(
        epoch_prefetch=policy_cfg,
        has_inline_exploratory=has_inline_exploratory,
        replace_exploratory_context=replace_exploratory_context,
        host_input_measurable=host_input_measurable,
        rendered_prompt_baseline_bytes=before_bytes,
        rendered_prompt_delivered_bytes=after_bytes,
        rendered_prompt_baseline_tokens=before_counted[0] if before_counted is not None else None,
        rendered_prompt_delivered_tokens=after_counted[0] if after_counted is not None else None,
        external_baseline_bytes=ext_bytes,
        external_baseline_tokens=ext_tokens,
        potential_bytes_saved=potential_saved,
        tokenizer=tokenizer_meta,
    )
    return adjudicated, before_bytes, after_bytes


def apply_turn_epoch_prefetch_to_request(
    request: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    replace_exploratory_context: bool = False,
    epoch_prefetch: Mapping[str, Any] | None = None,
    token_counter: Callable[[str], int] | None = None,
    host: str | None = None,
    host_input_renderer: HostInputRenderer | None | object = UNSET_HOST_INPUT_RENDERER,
) -> dict[str, Any]:
    """Attach Stage-then-Swap observation onto a host request with host-accurate prompt token gating."""
    policy_cfg = _prompt_gate_policy(epoch_prefetch, receipt)
    encoding_name = str((policy_cfg or {}).get("tokenizer_encoding") or DEFAULT_TOKENIZER_ENCODING)
    active_renderer = _resolve_active_host_renderer(
        host=host,
        host_input_renderer=host_input_renderer,
    )
    if receipt.get("operator") != "EpochReset":
        return _measure_and_finalize_keep_raw_payload(
            request,
            receipt,
            fallback_reason=str(receipt.get("fallback_reason") or "command_failed"),
            net_savings_bytes=0,
            active_renderer=active_renderer,
            encoding_name=encoding_name,
            token_counter=token_counter,
        )

    source_ref = receipt.get("source_ref")
    verified_source = read_verified_prefetch_source(source_ref)
    if source_ref is not None and verified_source is None:
        return _keep_raw_after_source_change(
            request,
            receipt,
            active_renderer=active_renderer,
            encoding_name=encoding_name,
            token_counter=token_counter,
        )

    potential_saved = int(receipt.get("bytes_saved") or 0)
    epoch_payload: dict[str, Any] = {
        "schema_version": receipt["schema_version"],
        "operator": "EpochReset",
        "trust_level": receipt["trust_level"],
        "context_epoch": receipt["context_epoch"],
        "source_ref": receipt.get("source_ref"),
        "header_fields": receipt.get("header_fields"),
        "hydrated_text": receipt.get("hydrated_text"),
        "potential_bytes_saved": potential_saved,
        "bytes_saved": potential_saved,
        "net_savings_bytes": receipt.get("net_savings_bytes"),
        "round_trips_saved": receipt.get("round_trips_saved", 1),
        "replayed": bool(receipt.get("replayed")),
    }
    candidate = dict(request)
    candidate["epoch_prefetch"] = epoch_payload
    has_inline_exploratory = "exploratory_context" in request
    session = request.get("session")
    native_resume_without_inline = (
        not has_inline_exploratory
        and host == "codex-cli"
        and isinstance(session, Mapping)
        and session.get("action") == "resume"
    )
    if replace_exploratory_context and has_inline_exploratory:
        candidate["exploratory_context"] = {
            "replaced_by_epoch_reset": True,
            "source_ref": receipt.get("source_ref"),
        }

    raw_prompt = _safe_rendered_prompt(request, renderer=active_renderer)
    epoch_prompt = _safe_rendered_prompt(candidate, renderer=active_renderer)
    ext_bytes, ext_tokens = (
        (None, None)
        if has_inline_exploratory or native_resume_without_inline
        else _external_verified_baseline(
            verified_source=verified_source, encoding_name=encoding_name, token_counter=token_counter,
        )
    )
    host_input_measurable = (
        not native_resume_without_inline
        and active_renderer is not None
        and raw_prompt is not None
        and epoch_prompt is not None
        and not (
            not has_inline_exploratory
            and bool(receipt.get("hydrated_text"))
            and epoch_prompt == raw_prompt
        )
    )

    adjudicated: dict[str, Any] | None = None
    before_bytes: int | None = None
    after_bytes: int | None = None
    for _ in range(_PROMPT_GATE_STABILIZATION_MAX_ITERATIONS):
        adjudicated, before_bytes, after_bytes = _adjudicate_candidate_prompt_gate(
            policy_cfg=policy_cfg,
            encoding_name=encoding_name,
            token_counter=token_counter,
            raw_prompt=raw_prompt,
            epoch_prompt=epoch_prompt,
            has_inline_exploratory=has_inline_exploratory,
            replace_exploratory_context=replace_exploratory_context,
            ext_bytes=ext_bytes,
            ext_tokens=ext_tokens,
            potential_saved=potential_saved,
            host_input_measurable=host_input_measurable,
        )
        if adjudicated.get("operator") != "EpochReset":
            return _measure_and_finalize_keep_raw_payload(
                request,
                receipt,
                fallback_reason=str(adjudicated.get("fallback_reason") or "negative_net_savings"),
                net_savings_bytes=int(adjudicated.get("net_savings_bytes") or 0),
                error_observation=str(adjudicated.get("error_observation") or ""),
                adjudicated=adjudicated,
                rendered_baseline_bytes=before_bytes,
                active_renderer=active_renderer,
                encoding_name=encoding_name,
                token_counter=token_counter,
            )
        epoch_payload["bytes_saved"] = adjudicated["bytes_saved"]
        epoch_payload["net_savings_bytes"] = adjudicated["net_savings_bytes"]
        _apply_prompt_gate_audit_fields(epoch_payload, adjudicated)
        final_prompt = _safe_rendered_prompt(candidate, renderer=active_renderer)
        if final_prompt is None:
            host_input_measurable = False
            epoch_prompt = None
            continue
        if final_prompt == epoch_prompt:
            return candidate
        epoch_prompt = final_prompt

    # Fail closed if rendered host output did not stabilize after updating bytes_saved.
    fallback_adj, before_bytes, _after_bytes = _adjudicate_candidate_prompt_gate(
        policy_cfg=policy_cfg,
        encoding_name=encoding_name,
        token_counter=token_counter,
        raw_prompt=raw_prompt,
        epoch_prompt=epoch_prompt,
        has_inline_exploratory=has_inline_exploratory,
        replace_exploratory_context=replace_exploratory_context,
        ext_bytes=ext_bytes,
        ext_tokens=ext_tokens,
        potential_saved=potential_saved,
        host_input_measurable=False,
    )
    return _measure_and_finalize_keep_raw_payload(
        request,
        receipt,
        fallback_reason=str(fallback_adj.get("fallback_reason") or "host_input_unmeasurable"),
        net_savings_bytes=int(fallback_adj.get("net_savings_bytes") or 0),
        error_observation=str(fallback_adj.get("error_observation") or ""),
        adjudicated=fallback_adj,
        rendered_baseline_bytes=before_bytes,
        active_renderer=active_renderer,
        encoding_name=encoding_name,
        token_counter=token_counter,
    )


def prepare_turn_epoch_context(
    *,
    plan: Mapping[str, Any],
    request: Mapping[str, Any],
    journal_path: Path,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    project: Path,
    epoch_prefetch: Mapping[str, Any] | None = None,
    quiet_turn: bool | Mapping[str, Any] = False,
    decision_capture_payload: Mapping[str, Any] | None = None,
    existing_journal: Mapping[str, Any] | None = None,
    capture: Any = None,
    allow_execute: bool = True,
    host: str | None = None,
    host_input_renderer: HostInputRenderer | None | object = UNSET_HOST_INPUT_RENDERER,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    """Evaluate default-off Quiet-Turn & Stage-then-Swap EpochReset state for a Turn."""
    goal_state_root = journal_path.parent.parent
    sqlite_path = goal_state_root / "turn_prefetch_state.sqlite"
    effective_host = (
        host
        if host is not None
        else (
            str(plan["host"].get("kind") or "")
            if isinstance(plan.get("host"), Mapping)
            else ""
        )
    )

    effective_epoch_prefetch = (
        dict(epoch_prefetch)
        if isinstance(epoch_prefetch, Mapping)
        else dict(decision_capture_payload["epoch_prefetch"])
        if isinstance(decision_capture_payload, Mapping)
        and isinstance(decision_capture_payload.get("epoch_prefetch"), Mapping)
        else None
    )
    effective_quiet = (
        quiet_turn
        if quiet_turn
        else decision_capture_payload.get("quiet_turn")
        if isinstance(decision_capture_payload, Mapping)
        else False
    )

    quiet_meta: dict[str, Any] | None = None
    if not allow_execute and isinstance(existing_journal, Mapping) and isinstance(existing_journal.get("quiet_turn"), Mapping):
        quiet_meta = dict(existing_journal["quiet_turn"])
    elif effective_quiet is True or (
        isinstance(effective_quiet, Mapping) and effective_quiet.get("enabled") is True
    ):
        target = _quiet_turn_target_params(
            plan=plan,
            goal_id=goal_id,
            agent_id=agent_id,
            goal_state_root=goal_state_root,
            effective_quiet=effective_quiet,
        )
        # Never commit digest before Turn settlement succeeds; inspect read-only under lock.
        with exclusive_file_lock(target.file_path):
            quiet_meta = resolve_quiet_turn_metadata(
                scope_key=target.scope_key,
                file_path=target.file_path,
                sqlite_path=target.sqlite_path,
                enabled=True,
                quiet_noop_allowed=target.quiet_noop_allowed,
                must_attempt=target.must_attempt,
                state_changed=target.state_changed,
                current_state_digest=target.state_digest,
                record_if_changed=False,
                work_contract=target.work_contract,
                turn_envelope=target.turn_envelope,
            )

    prefetch_receipt: dict[str, Any] | None = None
    updated_request = dict(request)
    existing_inline = (
        existing_journal.get("epoch_prefetch")
        if isinstance(existing_journal, Mapping)
        else None
    )
    if not allow_execute:
        if isinstance(existing_inline, Mapping):
            prefetch_receipt = {
                **dict(existing_inline),
                "replayed": True,
                "executed": False,
            }
        elif isinstance(effective_epoch_prefetch, Mapping) and effective_epoch_prefetch.get("enabled") is True:
            inputs = _turn_epoch_inputs(
                plan=plan,
                request=updated_request,
                epoch_prefetch=effective_epoch_prefetch,
                capture=capture,
            )
            prefetch_receipt = resolve_or_execute_epoch_prefetch(
                epoch_prefetch=effective_epoch_prefetch,
                scope_key=f"turn_driver:{goal_id}:{turn_key}",
                context_epoch=inputs["context_epoch"],
                file_store_dir=goal_state_root / "turn_prefetch",
                sqlite_path=sqlite_path,
                reclaimed_turns=inputs["reclaimed_turns"],
                dropped_failures=inputs["dropped_failures"],
                failure_facts=inputs["failure_facts"],
                open_obligations=inputs["open_obligations"],
                source_ref=inputs["source_ref"],
                baseline_bytes=inputs["baseline_bytes"],
                cwd=effective_epoch_prefetch.get("cwd") or project,
                existing_inline_record=None,
                allow_execute=False,
            )
        return prefetch_receipt, quiet_meta, updated_request

    if (
        isinstance(effective_epoch_prefetch, Mapping)
        and effective_epoch_prefetch.get("enabled") is True
        and not (quiet_meta and quiet_meta.get("skipped"))
    ):
        inputs = _turn_epoch_inputs(
            plan=plan,
            request=updated_request,
            epoch_prefetch=effective_epoch_prefetch,
            capture=capture,
        )
        prefetch_receipt = resolve_or_execute_epoch_prefetch(
            epoch_prefetch=effective_epoch_prefetch,
            scope_key=f"turn_driver:{goal_id}:{turn_key}",
            context_epoch=inputs["context_epoch"],
            file_store_dir=goal_state_root / "turn_prefetch",
            sqlite_path=sqlite_path,
            reclaimed_turns=inputs["reclaimed_turns"],
            dropped_failures=inputs["dropped_failures"],
            failure_facts=inputs["failure_facts"],
            open_obligations=inputs["open_obligations"],
            source_ref=inputs["source_ref"],
            baseline_bytes=inputs["baseline_bytes"],
            cwd=effective_epoch_prefetch.get("cwd") or project,
            existing_inline_record=existing_inline,
            allow_execute=True,
        )
        if prefetch_receipt is not None:
            updated_request = apply_turn_epoch_prefetch_to_request(
                updated_request,
                prefetch_receipt,
                replace_exploratory_context=bool(
                    effective_epoch_prefetch.get("replace_exploratory_context")
                ),
                epoch_prefetch=effective_epoch_prefetch,
                host=effective_host,
                host_input_renderer=host_input_renderer,
            )
            adjudicated = updated_request.get("epoch_prefetch")
            if isinstance(adjudicated, Mapping):
                prefetch_receipt = _prefetch_delivery_receipt(prefetch_receipt, adjudicated)
    return prefetch_receipt, quiet_meta, updated_request


def _prefetch_delivery_receipt(
    receipt: Mapping[str, Any], delivered: Mapping[str, Any],
) -> dict[str, Any]:
    updated = dict(receipt)
    for field in (
        "operator",
        "status",
        "fallback_reason",
        "preserves_raw_state",
        "preserved_failure_facts",
        "preserved_open_obligations",
        "bytes_saved",
        "net_savings_bytes",
        "potential_bytes_saved",
        "round_trips_saved",
        "error_observation",
        *_PROMPT_GATE_AUDIT_FIELDS,
    ):
        if field in delivered:
            updated[field] = delivered[field]
        elif field in _PROMPT_GATE_AUDIT_FIELDS:
            updated.pop(field, None)
    return updated


def finalize_turn_epoch_prefetch_request(
    request: Mapping[str, Any],
    original_request: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    options: Mapping[str, Any],
) -> tuple[Mapping[str, Any], dict[str, Any] | None]:
    """Verify the staged source at dispatch while the original request can still be restored."""
    source_ref = receipt.get("source_ref")
    if source_ref is None or read_verified_prefetch_source(source_ref) is not None:
        return request, None

    raw_request = dict(request)
    raw_request.pop("epoch_prefetch", None)
    inline = raw_request.get("exploratory_context")
    if (isinstance(inline, Mapping) and inline.get("replaced_by_epoch_reset") is True
            and "exploratory_context" in original_request):
        raw_request["exploratory_context"] = original_request["exploratory_context"]
    configured_policy = options.get("epoch_prefetch")
    capture_payload = options.get("decision_capture_payload")
    if not isinstance(configured_policy, Mapping) and isinstance(capture_payload, Mapping):
        configured_policy = capture_payload.get("epoch_prefetch")
    policy = _prompt_gate_policy(configured_policy, receipt)
    kept = _keep_raw_after_source_change(
        raw_request,
        receipt,
        active_renderer=_resolve_active_host_renderer(
            host=options.get("host"),
            host_input_renderer=options.get("host_input_renderer", UNSET_HOST_INPUT_RENDERER),
        ),
        encoding_name=str((policy or {}).get("tokenizer_encoding") or DEFAULT_TOKENIZER_ENCODING),
    )
    return kept, _prefetch_delivery_receipt(receipt, kept["epoch_prefetch"])


def project_epoch_prefetch_receipt(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Keep the Turn verdict's content boundary when reading a Stage receipt."""
    projected = dict(receipt)
    if projected.get("operator") == "KeepRaw":
        # Keep the Stage digest and failure facts for audit. Clear both copies
        # of the rejected body using the same empty values as a Stage fallback.
        projected["prefetched_output"] = ""
        projected["hydrated_text"] = None
    return projected


def attach_turn_replay_epoch_metadata(
    payload: dict[str, Any],
    *,
    plan: Mapping[str, Any],
    request: Mapping[str, Any],
    journal_path: Path,
    goal_id: str,
    agent_id: str,
    turn_key: str,
    project: Path,
    options: Mapping[str, Any],
    existing_journal: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach persisted Stage-then-Swap EpochReset and Quiet-Turn metadata on replay."""
    replay_prefetch, replay_quiet, _ = prepare_turn_epoch_context(
        plan=plan,
        request=request,
        journal_path=journal_path,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_key=turn_key,
        project=project,
        epoch_prefetch=options.get("epoch_prefetch"),
        quiet_turn=options.get("quiet_turn", False),
        decision_capture_payload=options.get("decision_capture_payload"),
        existing_journal=existing_journal,
        allow_execute=False,
        host=options.get("host"),
        host_input_renderer=options.get("host_input_renderer", UNSET_HOST_INPUT_RENDERER),
    )
    if replay_prefetch is not None:
        payload["epoch_prefetch"] = project_epoch_prefetch_receipt(replay_prefetch)
    if replay_quiet is not None:
        payload["quiet_turn"] = replay_quiet
    if isinstance(existing_journal.get("semantic_unit_fold"), Mapping):
        payload["semantic_unit_fold"] = dict(existing_journal["semantic_unit_fold"])
    return payload


def prepare_turn_execution_epoch_context(
    *,
    plan: Mapping[str, Any],
    request: Mapping[str, Any],
    journal_path: Path,
    goal_id: str,
    turn_key: str,
    project: Path,
    settlement_lineage: Mapping[str, Any] | None,
    options: Mapping[str, Any],
    existing_journal: Mapping[str, Any] | None,
    capture: Any,
    needs_host: bool = True,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Prepare opt-in Stage-then-Swap prefetch & Quiet-Turn state before Turn launch."""
    from .todo_unit_settlement import (
        extract_semantic_unit_fold_option,
        prepare_turn_semantic_unit_context,
    )

    epoch_prefetch = options.get("epoch_prefetch")
    quiet_turn = options.get("quiet_turn", False)
    decision_capture_payload = options.get("decision_capture_payload")
    epoch_opted_in = _is_turn_option_enabled(
        epoch_prefetch, decision_capture_payload, "epoch_prefetch",
    )
    quiet_opted_in = _is_turn_option_enabled(
        quiet_turn, decision_capture_payload, "quiet_turn", allow_bool_true=True,
    )
    semantic_unit_opted_in = (
        extract_semantic_unit_fold_option(options) is not None
    )
    if not (epoch_opted_in or quiet_opted_in or semantic_unit_opted_in):
        return {}, dict(request)

    allow_execute = bool(
        needs_host
        and not (
            isinstance(existing_journal, Mapping)
            and isinstance(existing_journal.get("epoch_prefetch"), Mapping)
        )
    )
    effective_agent_id = _effective_agent_id(plan, settlement_lineage)
    prefetch_receipt: dict[str, Any] | None = None
    quiet_meta: dict[str, Any] | None = None
    updated_request = dict(request)
    if epoch_opted_in or quiet_opted_in:
        prefetch_receipt, quiet_meta, updated_request = prepare_turn_epoch_context(
            plan=plan,
            request=updated_request,
            journal_path=journal_path,
            goal_id=goal_id,
            agent_id=effective_agent_id,
            turn_key=turn_key,
            project=project,
            epoch_prefetch=epoch_prefetch,
            quiet_turn=quiet_turn,
            decision_capture_payload=decision_capture_payload,
            existing_journal=existing_journal,
            capture=capture,
            allow_execute=allow_execute,
            host=options.get("host"),
            host_input_renderer=options.get("host_input_renderer", UNSET_HOST_INPUT_RENDERER),
        )
    semantic_meta: dict[str, Any] | None = None
    if semantic_unit_opted_in:
        semantic_meta, updated_request = prepare_turn_semantic_unit_context(
            plan=plan,
            request=updated_request,
            journal_path=journal_path,
            goal_id=goal_id,
            agent_id=effective_agent_id,
            turn_key=turn_key,
            settlement_lineage=settlement_lineage,
            options=options,
            existing_journal=existing_journal,
            needs_host=needs_host,
        )
    metadata: dict[str, Any] = {}
    if prefetch_receipt is not None or quiet_meta is not None:
        metadata["epoch_prefetch"] = prefetch_receipt
        metadata["quiet_turn"] = quiet_meta
    if isinstance(semantic_meta, Mapping):
        for key, value in semantic_meta.items():
            metadata[str(key)] = value
    return metadata, updated_request


def attach_epoch_metadata_to_journal(
    journal: dict[str, Any],
    epoch_metadata: Mapping[str, Any] | None,
) -> None:
    """Persist Stage-then-Swap prefetch & Quiet-Turn metadata into a Turn journal."""
    if not epoch_metadata:
        return
    prefetch_receipt = epoch_metadata.get("epoch_prefetch")
    quiet_meta = epoch_metadata.get("quiet_turn")
    if isinstance(prefetch_receipt, Mapping) and "epoch_prefetch" not in journal:
        journal["epoch_prefetch"] = project_epoch_prefetch_receipt(prefetch_receipt)
    if isinstance(quiet_meta, Mapping):
        journal["quiet_turn"] = dict(quiet_meta)
    for key in ("semantic_unit_anchor", "semantic_unit_fold"):
        value = epoch_metadata.get(key)
        if isinstance(value, Mapping) and key not in journal:
            journal[key] = dict(value)


def reset_failed_turn_journal_with_epoch_metadata(
    journal: dict[str, Any],
    *,
    validation_reinvokes_host: bool,
    completed_prefix: list[str],
    epoch_metadata: Mapping[str, Any],
) -> None:
    """Reset failed phase fields in-place when retrying an existing Turn journal."""
    raw_receipt = journal.get("receipt")
    receipt: dict[str, Any] = raw_receipt if isinstance(raw_receipt, dict) else {}
    if receipt.get("failed_phase") == "validation":
        if validation_reinvokes_host:
            journal.pop("host_result", None)
        journal.pop("result_kind", None)
        journal["completed_phases"] = (
            list(completed_prefix) if isinstance(journal.get("host_result"), dict) else []
        )
        journal.pop("task_validation", None)
        journal.pop("validation_stage", None)
    for key in ("reason", "receipt", "host_recovery", "host_failure"):
        journal.pop(key, None)
    journal["status"] = "in_progress"
    attach_epoch_metadata_to_journal(journal, epoch_metadata)


def _recovery_source_identity(
    recovery: Any,
) -> tuple[str | None, str | None, str | None]:
    if not isinstance(recovery, Mapping):
        return None, None, None
    path = recovery.get("path")
    sha256 = recovery.get("sha256")
    command = recovery.get("command")
    return (
        path if isinstance(path, str) and path else None,
        sha256 if isinstance(sha256, str) and sha256 else None,
        command if isinstance(command, str) and command else None,
    )


def resolve_codex_context_epoch_prefetch_hook(
    *,
    directory: str,
    hook_name: str,
    state: Mapping[str, Any],
    event: Mapping[str, Any],
    recovery: Mapping[str, Any],
    lock_ctx: Callable[[str], Any],
    read_state_fn: Callable[[Path], dict[str, Any]],
    save_state_fn: Callable[[Path, dict[str, Any]], None],
    continuation_text: str,
    raw_recovery_text: str,
    raw_recovery_text_builder: Callable[[Mapping[str, Any]], str] | None = None,
) -> dict[str, Any] | None:
    """Resolve Stage-then-Swap EpochReset or KeepRaw output for SessionStart hooks.

    Returns:
      - ``{"hookSpecificOutput": ...}`` when Stage-then-Swap resolved or regenerated
        recovery output from locked on-disk state;
      - ``{}`` when locked on-disk verification proved the session was replaced or the
        recovery source was concurrently retired with no valid replacement (caller must
        suppress stale raw recovery while keeping any still-valid independent output);
      - ``None`` when prefetch is disabled/skipped and raw recovery fallback remains valid.
    """
    cfg = (
        event.get("epoch_prefetch")
        if isinstance(event.get("epoch_prefetch"), Mapping)
        else state.get("epoch_prefetch_policy")
        if isinstance(state.get("epoch_prefetch_policy"), Mapping)
        else None
    )
    if not (isinstance(cfg, Mapping) and cfg.get("enabled") is True):
        return None
    expected_path, expected_sha256, expected_command = _recovery_source_identity(recovery)
    source_ref = (
        {"path": expected_path, "sha256": expected_sha256}
        if expected_path is not None and expected_sha256 is not None
        else None
    )
    baseline_bytes = cfg.get("baseline_bytes")
    if baseline_bytes is None and source_ref is not None:
        try:
            baseline_bytes = Path(source_ref["path"]).stat().st_size
        except OSError:
            baseline_bytes = None
    try:
        reclaimed_turns = int(event.get("reclaimed_turns") or cfg.get("reclaimed_turns") or 0)
        dropped_failures = int(event.get("dropped_failures") or cfg.get("dropped_failures") or 0)
        failure_facts = list(event.get("failure_facts") or cfg.get("failure_facts") or ())
        open_obligations = list(event.get("open_obligations") or cfg.get("open_obligations") or ())
    except (TypeError, ValueError, OverflowError):
        # Let the host deliver the original reader when optional observations are malformed.
        return None
    with lock_ctx(directory) as root:
        current_state = read_state_fn(root)
        event_session = event.get("session_id")
        event_cwd = event.get("cwd")
        if not isinstance(current_state, Mapping) or (
            (isinstance(event_session, str) and event_session
             and current_state.get("session_id") != event_session)
            or (isinstance(event_cwd, str) and event_cwd
                and current_state.get("cwd") != event_cwd)
        ):
            # A concurrent discard or session replacement invalidated this journal; fail closed
            # and suppress stale pre-lock raw recovery fallback.
            return {}
        current_recovery = current_state.get("recovery")
        current_path, current_sha256, current_command = _recovery_source_identity(current_recovery)
        source_mismatch = (
            current_path != expected_path
            or current_sha256 != expected_sha256
            or (expected_command is not None and current_command != expected_command)
        )
        if source_mismatch:
            # Same-session recovery source changed or retired between locks.
            # Never execute stale prefetch or attach a stale receipt to the newer epoch;
            # regenerate raw recovery instructions from the current valid recovery record,
            # or suppress raw fallback ({}) if recovery was retired.
            if (
                raw_recovery_text_builder is not None
                and isinstance(current_recovery, Mapping)
                and current_command is not None
                and (source_ref is None or (current_path is not None and current_sha256 is not None))
            ):
                return {
                    "hookSpecificOutput": {
                        "hookEventName": hook_name,
                        "additionalContext": raw_recovery_text_builder(current_recovery),
                    }
                }
            return {}
        goal_label = str(current_state.get("goal_id") or state.get("goal_id") or event.get("goal_id") or "default")
        agent_label = str(current_state.get("agent_id") or state.get("agent_id") or event.get("agent_id") or "default")
        context_epoch = str(current_state.get("context_epoch") or state.get("context_epoch") or "epoch-0")
        receipt = resolve_or_execute_epoch_prefetch(
            epoch_prefetch=cfg,
            scope_key=f"codex_context:{goal_label}:{agent_label}",
            context_epoch=context_epoch,
            file_store_dir=root / "epoch_prefetch",
            sqlite_path=root / "epoch_prefetch.sqlite",
            reclaimed_turns=reclaimed_turns,
            dropped_failures=dropped_failures,
            failure_facts=failure_facts,
            open_obligations=open_obligations,
            source_ref=source_ref,
            baseline_bytes=baseline_bytes,
            cwd=event.get("cwd"),
            existing_inline_record=current_state.get("epoch_prefetch"),
            continuation_text=continuation_text,
            require_token_gate=True,
        )
        if receipt is not None and not receipt.get("replayed"):
            current_state["epoch_prefetch"] = receipt
            save_state_fn(root, current_state)
    if receipt is None:
        return None
    return _format_epoch_prefetch_hook_output(
        hook_name,
        receipt,
        continuation_text=continuation_text,
        raw_recovery_text=raw_recovery_text,
    )


def _epoch_hook_context(hydrated: str, continuation: str, trust: str) -> str:
    return (
        f"LoopX model-context baseline swapped via Stage-then-Swap EpochReset (trust={trust}).\n"
        f"{hydrated}\nOriginal saved capture remains available at: {continuation}"
    )


def _format_epoch_prefetch_hook_output(
    hook_name: str,
    receipt: Mapping[str, Any],
    *,
    continuation_text: str,
    raw_recovery_text: str,
) -> dict[str, Any]:
    epoch_meta = {
        "schema_version": receipt["schema_version"],
        "operator": receipt["operator"],
        "status": receipt["status"],
        "fallback_reason": receipt.get("fallback_reason"),
        "trust_level": receipt["trust_level"],
        "context_epoch": receipt["context_epoch"],
        "replayed": receipt["replayed"],
        "executed": receipt["executed"],
        "round_trips_saved": receipt["round_trips_saved"],
        "bytes_saved": receipt["bytes_saved"],
        "receipt_sha256": receipt["receipt_sha256"],
    }
    if receipt["operator"] == "EpochReset" and isinstance(receipt.get("hydrated_text"), str):
        additional_context = _epoch_hook_context(receipt["hydrated_text"], continuation_text, receipt["trust_level"])
    else:
        facts = json.dumps(receipt.get("preserved_failure_facts", []), ensure_ascii=False, sort_keys=True)
        obligations = json.dumps(receipt.get("preserved_open_obligations", []), ensure_ascii=False, sort_keys=True)
        additional_context = (
            raw_recovery_text
            + f"\nPreserved failure facts: {facts}"
            + f"\nPreserved open obligations: {obligations}"
            + f"\nPrefetch fallback notice (KeepRaw): {receipt.get('error_observation')}"
        )
    return {
        "hookSpecificOutput": {
            "hookEventName": hook_name,
            "additionalContext": additional_context,
            "epochPrefetch": epoch_meta,
        }
    }
