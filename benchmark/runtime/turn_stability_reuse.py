"""Audit and safely reuse LoopX Turn stability improvements in benchmark outer controllers.

Separates three architectural layers explicitly:
1. ``agent_host``: Managed Workbench / OAR Steward hosting an autonomous agent.
2. ``benchmark_product_turn``: In-benchmark ``turn-resume`` invoking packaged
   ``loopx turn run-once --host codex-cli --scheduler-owner outer_controller``.
3. ``outer_controller``: External benchmark scheduler/worker retaining sole
   scheduling authority, original Turn settlement semantics, and fail-closed
   handling of unknown execution outcomes.

Provides three deterministic, read-only capabilities:
- ``audit_product_turn_stability``: inspects any pinned Git revision via
  ``git show`` to classify PRs #12196, #12183, #12192, and #12191 across layers.
- ``evaluate_turn_resume_recovery``: reuses ``loopx.control_plane.turn_driver.host_failure``
  to compute safe outer-controller resume/backoff decisions while rejecting
  duplicate spend, duplicate settlement, and blind replay of unknown outcomes.
- ``compare_product_version_pair``: enforces same-checkpoint, fixed-harness,
  control-arm-preserving product-version paired comparisons across the 7 core
  metrics while keeping every unmeasured live metric explicitly ``"unknown"``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from loopx.control_plane.turn_driver.host_failure import (
    explicit_host_failure_retry_available,
    extract_quota_reset_seconds,
    host_failure_retry_available,
    normalize_host_failure_record,
)

SCHEMA_VERSION = "benchmark_turn_stability_reuse_v0"
DEFAULT_MIN_QUOTA_COOLDOWN_SECONDS = 60
DEFAULT_MAX_QUOTA_COOLDOWN_SECONDS = 18000
DEFAULT_FALLBACK_QUOTA_COOLDOWN_SECONDS = 600
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

_PAIRED_METRICS = (
    ("control_plane_wall_seconds", False),
    ("time_to_first_valid_output_seconds", False),
    ("effective_solving_ratio", True),
    ("recovery_success_rate", True),
    ("valid_candidate_count", True),
    ("final_score", True),
)


def _as_map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return None if (math.isnan(fval) or math.isinf(fval)) else fval


def _is_finite_number(value: object) -> bool:
    return _as_finite_float(value) is not None


def _git_show_text(source_root: Path, revision: str, relpath: str) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(source_root), "show", f"{revision}:{relpath}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout


def _git_resolve_revision(source_root: Path, revision: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(source_root), "rev-parse", "--verify", f"{revision}^{{commit}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"Unable to resolve git revision: {revision}")
    return proc.stdout.strip()


def audit_product_turn_stability(source_root: Path, revision: str = "HEAD") -> dict[str, Any]:
    """Audit which ux-ts Turn stability optimizations exist at a pinned product revision."""
    resolved = _git_resolve_revision(source_root, revision)

    run_index_src = _git_show_text(source_root, resolved, "loopx/control_plane/runtime/run_index_source.py") or ""
    host_failure_src = _git_show_text(source_root, resolved, "loopx/control_plane/turn_driver/host_failure.py") or ""
    turn_rendering_src = _git_show_text(source_root, resolved, "loopx/cli_commands/turn_rendering.py") or ""
    loop_controller_src = _git_show_text(source_root, resolved, "loopx/control_plane/turn_driver/loop_controller.ts") or ""
    context_machine_src = _git_show_text(source_root, resolved, "loopx/cli_commands/context_machine.py") or ""
    steward_turn_src = _git_show_text(source_root, resolved, "loopx/capabilities/native_chat/steward_turn_execution.py") or ""
    worker_src = _git_show_text(source_root, resolved, "benchmark/runtime/worker.py") or ""
    scheduler_src = _git_show_text(source_root, resolved, "benchmark/runtime/scheduler.py") or ""

    has_pr12196 = "_INDEX_BUFFER_BYTES" in run_index_src and "buffering=_INDEX_BUFFER_BYTES" in run_index_src
    has_pr12183 = (
        "def turn_host_error_code(" in host_failure_src
        and "def quota_reset_fields(" in host_failure_src
        and "quota_reset_fields(" in turn_rendering_src
    )
    has_pr12192 = (
        'failure.kind === "executor_timeout" || failure.kind === "unknown"' in loop_controller_src
    )
    has_pr12191 = (
        "class OpeningRetention" in context_machine_src
        and "OpeningRetention()" in steward_turn_src
    )
    has_turn_resume_run_once = (
        '"run-once"' in worker_src
        and '"--scheduler-owner"' in worker_src
        and '"outer_controller"' in worker_src
    )
    scheduler_fixed_backoff = '"--error-backoff-seconds", "15"' in scheduler_src

    features = [
        {
            "feature_id": "pr12196_batched_run_index_io",
            "pr_ref": "#12196",
            "present_in_revision": has_pr12196,
            "reuse_category": "shared_product_auto_on_pin_bump",
            "applies_to_layers": ["agent_host", "benchmark_product_turn"],
            "call_path": "loopx/history.py -> loopx/control_plane/runtime/run_index_source.py::read_run_index_snapshot",
            "benchmark_action": (
                "Already active in this revision on every shared Quota/status read via loopx quota should-run and turn run-once."
                if has_pr12196
                else "Update pinned benchmark product revision to >= b29eac46 (or 3ab88b21) to inherit batched 1MB run-index I/O."
            ),
        },
        {
            "feature_id": "pr12183_shared_quota_cooldown_signal",
            "pr_ref": "#12183",
            "present_in_revision": has_pr12183,
            "reuse_category": "shared_partial_requires_outer_backoff_bridge",
            "applies_to_layers": ["agent_host", "benchmark_product_turn", "outer_controller"],
            "call_path": "loopx/control_plane/turn_driver/host_failure.py::{turn_host_error_code,quota_reset_fields} + cli_commands/turn_rendering.py",
            "benchmark_action": (
                "Shared error rendering & raw quota_reset_seconds transport present; bridge into outer controller via evaluate_turn_resume_recovery to replace fixed 15s error backoff during quota exhaustion."
                if has_pr12183
                else "Update pinned benchmark product revision to >= f5636b26 and bridge quota_reset_seconds into outer controller."
            ),
        },
        {
            "feature_id": "pr12192_unclassified_host_failure_supersede",
            "pr_ref": "#12192",
            "present_in_revision": has_pr12192,
            "reuse_category": "managed_only_not_for_blind_replay",
            "applies_to_layers": ["agent_host"],
            "call_path": "loopx/capabilities/native_chat/managed_retry.py -> loopx/control_plane/turn_driver/loop_controller.ts::directProgress (host.executable === 'built-in')",
            "benchmark_action": (
                "Managed Steward built-in host only; benchmark turn-resume (--host codex-cli) intentionally holds unknown host failures fail-closed rather than blindly replaying."
            ),
        },
        {
            "feature_id": "pr12191_opening_retention_off_startup",
            "pr_ref": "#12191",
            "present_in_revision": has_pr12191,
            "reuse_category": "managed_only_steward_startup",
            "applies_to_layers": ["agent_host"],
            "call_path": "loopx/capabilities/native_chat/steward_turn_execution.py -> loopx/cli_commands/context_machine.py::OpeningRetention",
            "benchmark_action": (
                "Managed Steward startup path only; turn-resume (--host codex-cli) does not enter steward_turn_execution.py."
            ),
        },
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "product_version_audit",
        "product_revision": resolved,
        "product_revision_short": resolved[:12],
        "benchmark_call_path": {
            "turn_resume_calls_product_run_once": has_turn_resume_run_once,
            "outer_scheduler_fixed_error_backoff_15s": scheduler_fixed_backoff,
            "outer_scheduler_owner": "outer_controller",
        },
        "summary_counts": {
            "total_audited": len(features),
            "present_in_revision": sum(1 for f in features if f["present_in_revision"]),
            "shared_auto_on_pin_bump": sum(
                1 for f in features if f["reuse_category"] == "shared_product_auto_on_pin_bump"
            ),
            "shared_partial_needs_bridge": sum(
                1 for f in features if f["reuse_category"] == "shared_partial_requires_outer_backoff_bridge"
            ),
            "managed_only": sum(
                1 for f in features if str(f["reuse_category"]).startswith("managed_only")
            ),
        },
        "features": features,
    }


def _clamp_cooldown(
    raw_seconds: int | None,
    *,
    min_seconds: int,
    max_seconds: int,
    fallback_seconds: int,
) -> tuple[int, str]:
    if raw_seconds is None or raw_seconds <= 0:
        return fallback_seconds, "default_quota_cooldown"
    clamped = max(min_seconds, min(max_seconds, int(raw_seconds)))
    source = "quota_reset_seconds_clamped" if clamped != raw_seconds else "quota_reset_seconds_exact"
    return clamped, source


def evaluate_turn_resume_recovery(
    turn_execution: Mapping[str, Any],
    *,
    pending_resume_turn_key: str | None = None,
    quota_cooldown_elapsed: bool = False,
    explicit_repair_authorized: bool = False,
    source_state_sha256: str | None = None,
    min_quota_cooldown_seconds: int = DEFAULT_MIN_QUOTA_COOLDOWN_SECONDS,
    max_quota_cooldown_seconds: int = DEFAULT_MAX_QUOTA_COOLDOWN_SECONDS,
    fallback_quota_cooldown_seconds: int = DEFAULT_FALLBACK_QUOTA_COOLDOWN_SECONDS,
) -> dict[str, Any]:
    """Compute a fail-closed outer-controller recovery decision for a turn-resume failure.

    Preserves sole outer scheduling authority, original Turn settlement
    semantics, and duplicate-spend/duplicate-replay prevention.
    """
    if min_quota_cooldown_seconds < 1 or max_quota_cooldown_seconds < min_quota_cooldown_seconds:
        raise ValueError("Invalid quota cooldown bounds")
    if fallback_quota_cooldown_seconds < 1:
        raise ValueError("fallback_quota_cooldown_seconds must be >= 1")

    result_kind = str(turn_execution.get("result_kind") or "")
    reason = str(turn_execution.get("reason") or "")
    error_code = str(turn_execution.get("error_code") or "")
    resume_turn_key = str(turn_execution.get("resume_turn_key") or "").strip() or None
    quota_spend_count = turn_execution.get("quota_slot_spend_count")
    spend_count = quota_spend_count if isinstance(quota_spend_count, int) and not isinstance(quota_spend_count, bool) else 0
    settlement_result = turn_execution.get("settlement_result")
    effects = _as_map(turn_execution.get("effects"))
    state_written = effects.get("state_written") is True
    quota_spent_effect = effects.get("quota_spent") is True

    # 1. Duplicate execution / duplicate spend guard (strictly fail-closed)
    if spend_count > 0 or quota_spent_effect or settlement_result is not None or state_written:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "reject_duplicate_replay",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": None,
            "guard_reasons": [
                tag
                for tag, cond in (
                    ("quota_slot_already_spent", spend_count > 0 or quota_spent_effect),
                    ("settlement_already_recorded", settlement_result is not None),
                    ("state_already_written", state_written),
                )
                if cond
            ],
            "outer_scheduler_authority_preserved": True,
        }

    # 2. Resume-key lineage guard: never disguise an uncommitted failed Turn as a fresh Turn.
    if not resume_turn_key:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "hold_unknown_outcome",
            "allow_resume": False,
            "resume_turn_key": None,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": "unknown",
            "guard_reasons": ["missing_resume_turn_key"],
            "outer_scheduler_authority_preserved": True,
        }
    if pending_resume_turn_key and pending_resume_turn_key != resume_turn_key:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "reject_duplicate_replay",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": None,
            "guard_reasons": ["resume_turn_key_mismatch"],
            "outer_scheduler_authority_preserved": True,
        }

    if reason == "codex_cli_stop_unconfirmed":
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "hold_unknown_outcome",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": "unknown",
            "guard_reasons": ["stop_unconfirmed_must_not_replay"],
            "outer_scheduler_authority_preserved": True,
        }

    # 3. Validate host_failure via the product's own typed owner (TS-backed normalize_host_failure_record).
    raw_failure = turn_execution.get("host_failure")
    if not isinstance(raw_failure, Mapping):
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "hold_unknown_outcome",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": "unknown",
            "guard_reasons": ["missing_host_failure_record"],
            "outer_scheduler_authority_preserved": True,
        }

    try:
        normalized = normalize_host_failure_record(raw_failure)
    except (TypeError, ValueError):
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "hold_unknown_outcome",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": "unknown",
            "guard_reasons": ["invalid_host_failure_record"],
            "outer_scheduler_authority_preserved": True,
        }

    failure_kind = str(normalized["kind"])

    # 4. Unknown host failures NEVER blindly replay in benchmark outer controllers.
    if failure_kind == "unknown":
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "hold_unknown_outcome",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": None,
            "backoff_source": None,
            "failure_kind": failure_kind,
            "guard_reasons": ["unknown_host_failure_requires_operator_verification"],
            "outer_scheduler_authority_preserved": True,
        }

    # 5. Quota exhaustion (#12183 reuse): TS owner marks quota_exhausted as non-auto-retryable
    # so the outer controller must hold for the bounded quota cooldown rather than tight-looping.
    if failure_kind == "quota_exhausted" or error_code == "quota_exhausted":
        raw_reset = turn_execution.get("quota_reset_seconds")
        hint_seconds: int | None = None
        if isinstance(raw_reset, int) and not isinstance(raw_reset, bool) and raw_reset > 0:
            hint_seconds = raw_reset
        else:
            raw_hint_text = turn_execution.get("quota_reset_hint_text")
            if isinstance(raw_hint_text, str):
                hint_seconds = extract_quota_reset_seconds(raw_hint_text)
        cooldown_s, cooldown_src = _clamp_cooldown(
            hint_seconds,
            min_seconds=min_quota_cooldown_seconds,
            max_seconds=max_quota_cooldown_seconds,
            fallback_seconds=fallback_quota_cooldown_seconds,
        )
        explicit_ok = explicit_host_failure_retry_available(normalized, retry_failed=True)
        if quota_cooldown_elapsed and explicit_ok:
            return {
                "schema_version": SCHEMA_VERSION,
                "kind": "turn_resume_recovery_decision",
                "decision": "resume_same_turn_after_cooldown",
                "allow_resume": True,
                "resume_turn_key": resume_turn_key,
                "backoff_seconds": 0,
                "backoff_source": cooldown_src,
                "failure_kind": failure_kind,
                "guard_reasons": ["quota_cooldown_elapsed_same_turn_resume"],
                "outer_scheduler_authority_preserved": True,
            }
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "hold_quota_cooldown",
            "allow_resume": False,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": cooldown_s,
            "backoff_source": cooldown_src,
            "failure_kind": failure_kind,
            "guard_reasons": ["quota_exhausted_hold_for_cooldown"],
            "outer_scheduler_authority_preserved": True,
        }

    # 6. Automatic retryable transient failures (transport_lost, rate_limited, etc.)
    if host_failure_retry_available(normalized):
        retry_map = _as_map(normalized.get("retry"))
        backoff_s = int(retry_map.get("backoff_seconds", 15))
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "resume_same_turn_after_backoff",
            "allow_resume": True,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": backoff_s,
            "backoff_source": "product_host_failure_retry_policy",
            "failure_kind": failure_kind,
            "guard_reasons": [f"automatic_retry_allowed:{result_kind or 'host_failure'}"],
            "outer_scheduler_authority_preserved": True,
        }

    # 7. Legacy / explicit-repairable failures (executor_timeout, session_missing, etc.)
    explicit_ok = explicit_host_failure_retry_available(normalized, retry_failed=True)
    if explicit_ok:
        return _explicit_repair_decision(
            resume_turn_key=resume_turn_key,
            failure_kind=failure_kind,
            explicit_ok=True,
            explicit_repair_authorized=explicit_repair_authorized,
            source_state_sha256=source_state_sha256,
            backoff_seconds=0,
            backoff_source="explicit_operator_repair",
        )

    # 8. Strictly non-retryable failures (auth_failed, contract_rejected, etc.)
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "turn_resume_recovery_decision",
        "decision": "hold_non_retryable",
        "allow_resume": False,
        "resume_turn_key": resume_turn_key,
        "backoff_seconds": None,
        "backoff_source": None,
        "failure_kind": failure_kind,
        "guard_reasons": [f"non_retryable_host_failure:{failure_kind}"],
        "outer_scheduler_authority_preserved": True,
    }


def _explicit_repair_decision(
    *,
    resume_turn_key: str,
    failure_kind: str,
    explicit_ok: bool,
    explicit_repair_authorized: bool,
    source_state_sha256: str | None,
    backoff_seconds: int,
    backoff_source: str,
) -> dict[str, Any]:
    digest_ok = isinstance(source_state_sha256, str) and bool(_HEX64_RE.fullmatch(source_state_sha256.strip().lower()))
    if explicit_ok and explicit_repair_authorized and digest_ok:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "turn_resume_recovery_decision",
            "decision": "resume_same_turn_explicit_repair",
            "allow_resume": True,
            "resume_turn_key": resume_turn_key,
            "backoff_seconds": backoff_seconds,
            "backoff_source": backoff_source,
            "failure_kind": failure_kind,
            "guard_reasons": ["explicit_repair_authorized_with_state_digest"],
            "outer_scheduler_authority_preserved": True,
        }
    reasons = ["explicit_operator_repair_required"]
    if explicit_repair_authorized and not digest_ok:
        reasons.append("missing_or_invalid_source_state_sha256")
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "turn_resume_recovery_decision",
        "decision": "hold_explicit_repair_only",
        "allow_resume": False,
        "resume_turn_key": resume_turn_key,
        "backoff_seconds": None,
        "backoff_source": None,
        "failure_kind": failure_kind,
        "guard_reasons": reasons,
        "outer_scheduler_authority_preserved": True,
    }


def compare_product_version_pair(
    baseline: Mapping[str, Any],
    candidate: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare two same-checkpoint runs differing ONLY in pinned LoopX product revision.

    Unmeasured live metrics remain explicitly ``"unknown"`` (never fabricated as
    0 or improved). Rejects comparability violations fail-closed.
    """
    violations: list[str] = []
    invariant_fields = (
        "checkpoint_sha256",
        "benchmark_id",
        "model",
        "reasoning_effort",
        "active_budget_seconds",
        "frozen_judge_digest",
    )
    for field in invariant_fields:
        b_val = baseline.get(field)
        c_val = candidate.get(field)
        if b_val in (None, "") or c_val in (None, ""):
            violations.append(f"missing_invariant:{field}")
        elif b_val != c_val:
            violations.append(f"mismatched_invariant:{field}")

    b_rev = str(baseline.get("product_revision") or "").strip()
    c_rev = str(candidate.get("product_revision") or "").strip()
    if not b_rev or not c_rev:
        violations.append("missing_product_revision")
    elif b_rev == c_rev:
        violations.append("product_revision_unchanged")

    for guard_flag in ("control_arm_preserved", "explicit_off_preserved", "c6_c7_dependency_preserved"):
        if baseline.get(guard_flag) is not True or candidate.get(guard_flag) is not True:
            violations.append(f"isolation_guard_failed:{guard_flag}")

    b_metrics = _as_map(baseline.get("metrics"))
    c_metrics = _as_map(candidate.get("metrics"))
    metric_rows: dict[str, dict[str, Any]] = {}
    measured_count = 0
    unknown_count = 0
    for name, higher_is_better in _PAIRED_METRICS:
        b_num = _as_finite_float(b_metrics.get(name))
        c_num = _as_finite_float(c_metrics.get(name))
        if b_num is not None and c_num is not None:
            delta = round(c_num - b_num, 6)
            direction = (
                "improved"
                if (delta > 0 and higher_is_better) or (delta < 0 and not higher_is_better)
                else ("regressed" if delta != 0 else "flat")
            )
            measured_count += 1
            metric_rows[name] = {
                "baseline": b_num,
                "candidate": c_num,
                "delta": delta,
                "higher_is_better": higher_is_better,
                "status": direction,
            }
        else:
            unknown_count += 1
            metric_rows[name] = {
                "baseline": b_num if b_num is not None else "unknown",
                "candidate": c_num if c_num is not None else "unknown",
                "delta": None,
                "higher_is_better": higher_is_better,
                "status": "unknown",
            }

    b_cost = _as_map(baseline.get("resource_cost"))
    c_cost = _as_map(candidate.get("resource_cost"))
    resource_cost = {
        "baseline_total_tokens": b_cost.get("total_tokens") if _is_finite_number(b_cost.get("total_tokens")) else "unknown",
        "candidate_total_tokens": c_cost.get("total_tokens") if _is_finite_number(c_cost.get("total_tokens")) else "unknown",
        "baseline_prompt_cache_hit_ratio": (
            b_cost.get("prompt_cache_hit_ratio")
            if _is_finite_number(b_cost.get("prompt_cache_hit_ratio"))
            else "unknown"
        ),
        "candidate_prompt_cache_hit_ratio": (
            c_cost.get("prompt_cache_hit_ratio")
            if _is_finite_number(c_cost.get("prompt_cache_hit_ratio"))
            else "unknown"
        ),
        "billing_usd": "unknown",
    }

    comparable = len(violations) == 0
    if not comparable:
        live_gain_verdict = "incomparable"
    elif measured_count == 0:
        live_gain_verdict = "unknown_unmeasured"
    elif unknown_count > 0:
        live_gain_verdict = "partial_measured_remaining_unknown"
    else:
        live_gain_verdict = "fully_measured"

    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "product_version_paired_comparison",
        "comparable": comparable,
        "comparability_violations": violations,
        "baseline_product_revision": b_rev or "unknown",
        "candidate_product_revision": c_rev or "unknown",
        "checkpoint_sha256": str(baseline.get("checkpoint_sha256") or "unknown"),
        "benchmark_id": str(baseline.get("benchmark_id") or "unknown"),
        "live_gain_verdict": live_gain_verdict,
        "measured_metric_count": measured_count,
        "unknown_metric_count": unknown_count,
        "metrics": metric_rows,
        "resource_cost": resource_cost,
    }


def render_turn_stability_audit_markdown(audit: Mapping[str, Any]) -> str:
    """Render a compact public-safe Markdown summary for a product version audit."""
    counts = _as_map(audit.get("summary_counts"))
    cp = _as_map(audit.get("benchmark_call_path"))
    lines = [
        f"# LoopX Turn Stability Reuse Audit (`{audit.get('product_revision_short')}`)",
        "",
        f"- **Schema**: `{audit.get('schema_version')}` | **Features Present**: `{counts.get('present_in_revision')}/{counts.get('total_audited')}`",
        f"- **turn-resume -> run-once**: `{cp.get('turn_resume_calls_product_run_once')}` | **Scheduler Owner**: `{cp.get('outer_scheduler_owner')}` | **Fixed 15s Scheduler Backoff**: `{cp.get('outer_scheduler_fixed_error_backoff_15s')}`",
        "",
        "| PR | Feature | Present | Category | Layers |",
        "|---|---|---:|---|---|",
    ]
    for feat in audit.get("features") or []:
        if not isinstance(feat, Mapping):
            continue
        layers = ", ".join(str(x) for x in (feat.get("applies_to_layers") or []))
        lines.append(
            f"| {feat.get('pr_ref')} | `{feat.get('feature_id')}` | `{feat.get('present_in_revision')}` | `{feat.get('reuse_category')}` | `{layers}` |"
        )
    lines.append("")
    return "\n".join(lines)


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Audit LoopX Turn stability reuse across pinned product revisions and compare paired runs."
    )
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_audit = sub.add_parser("audit", help="Audit PRs #12196/#12183/#12192/#12191 at a pinned git revision.")
    p_audit.add_argument("--source-root", type=Path, default=Path("."), help="Git repository root.")
    p_audit.add_argument("--revision", default="HEAD", help="Git revision to audit.")
    p_audit.add_argument("--format", choices=("json", "markdown"), default="json")

    p_cmp = sub.add_parser("compare", help="Compare two same-checkpoint product-version run JSON files.")
    p_cmp.add_argument("--baseline", required=True, type=Path)
    p_cmp.add_argument("--candidate", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    if args.subcommand == "audit":
        report = audit_product_turn_stability(args.source_root, args.revision)
        if args.format == "markdown":
            sys.stdout.write(render_turn_stability_audit_markdown(report))
        else:
            sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
        return 0

    baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
    report = compare_product_version_pair(baseline, candidate)
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    return 0 if report["comparable"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
