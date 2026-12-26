from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from .runtime_regular_file_io import path_present, read_regular_text

_MAX_ACTIVE_STATE_BYTES = 16 * 1024 * 1024


PathResolver = Callable[[Any, dict[str, Any]], Optional[Path]]
FrontmatterParser = Callable[[str], dict[str, str]]
TimestampParser = Callable[[Any], Any]
_HEX_DIGITS = frozenset("0123456789abcdef")


@dataclass(frozen=True)
class _RunSnapshotComparison:
    state_updated_at: Any
    generated_at: str
    digest_matched: bool
    digest_mismatch: bool
    active_newer_than_run_state: bool
    active_newer_than_run: bool
    has_state_timestamp: bool
    has_generated_timestamp: bool


def _normalized_digest(value: object) -> tuple[str, bool]:
    """Return ``(normalized_16_hex_digest, malformed)``."""
    if value is None or value == "":
        return "", False
    if not isinstance(value, str):
        return "", True
    cleaned = value.strip().lower()
    if len(cleaned) != 16 or any(ch not in _HEX_DIGITS for ch in cleaned):
        return cleaned, True
    return cleaned, False


def _compare_run_snapshot(
    run: dict[str, Any],
    *,
    active_digest: str,
    active_dt: Any,
    parse_timestamp: TimestampParser,
) -> _RunSnapshotComparison:
    raw_run_state = run.get("state")
    run_state = raw_run_state if isinstance(raw_run_state, dict) else {}
    raw_frontmatter = run_state.get("frontmatter")
    run_frontmatter = raw_frontmatter if isinstance(raw_frontmatter, dict) else {}
    run_state_updated_at = run_frontmatter.get("updated_at")
    run_state_digest, digest_malformed = _normalized_digest(run_state.get("sha256_16"))
    generated_at = str(run.get("generated_at") or "")

    run_state_dt = parse_timestamp(run_state_updated_at)
    run_generated_dt = parse_timestamp(generated_at)
    digest_matched = bool(
        run_state_digest and not digest_malformed and active_digest == run_state_digest
    )
    digest_mismatch = digest_malformed or bool(
        run_state_digest and active_digest != run_state_digest
    )
    active_newer_than_run_state = bool(
        active_dt and run_state_dt and active_dt > run_state_dt
    )
    # Wall-clock generated_at can trail minute-rounded or slightly skewed
    # frontmatter updated_at values on the exact file snapshot just captured.
    # Only flag generated_at lag when the run does not already match the active
    # state digest and either lacks a captured frontmatter timestamp or saw an
    # older frontmatter timestamp.
    active_newer_than_run = bool(
        active_dt
        and run_generated_dt
        and active_dt > run_generated_dt
        and not digest_matched
        and (run_state_dt is None or active_newer_than_run_state)
    )
    return _RunSnapshotComparison(
        state_updated_at=run_state_updated_at,
        generated_at=generated_at,
        digest_matched=digest_matched,
        digest_mismatch=digest_mismatch,
        active_newer_than_run_state=active_newer_than_run_state,
        active_newer_than_run=active_newer_than_run,
        has_state_timestamp=run_state_dt is not None,
        has_generated_timestamp=run_generated_dt is not None,
    )


def stale_latest_run_projection_warning(
    goal: dict[str, Any],
    current_run: dict[str, Any] | None,
    *,
    agent_lane_progress_scope: str,
    resolve_goal_local_path: PathResolver,
    parse_state_frontmatter: FrontmatterParser,
    parse_timestamp: TimestampParser,
) -> dict[str, Any] | None:
    if not isinstance(goal, dict) or not goal.get("registry_member") or not isinstance(current_run, dict):
        return None
    state_path = resolve_goal_local_path(goal.get("state_file"), goal)
    if state_path is None or not path_present(state_path):
        return None
    try:
        state_text = read_regular_text(state_path, max_bytes=_MAX_ACTIVE_STATE_BYTES)
    except (OSError, UnicodeDecodeError):
        return None

    frontmatter = parse_state_frontmatter(state_text)
    active_updated_at = frontmatter.get("updated_at")
    active_digest = hashlib.sha256(state_text.encode("utf-8")).hexdigest()[:16]
    active_dt = parse_timestamp(active_updated_at)

    current = _compare_run_snapshot(
        current_run,
        active_digest=active_digest,
        active_dt=active_dt,
        parse_timestamp=parse_timestamp,
    )
    if not (
        current.active_newer_than_run_state
        or current.active_newer_than_run
        or current.digest_mismatch
    ):
        return None
    raw_latest_runs = goal.get("latest_runs")
    latest_runs = raw_latest_runs if isinstance(raw_latest_runs, list) else []
    for run in latest_runs:
        if not isinstance(run, dict):
            continue
        if str(run.get("progress_scope") or "") != agent_lane_progress_scope:
            continue
        lane = _compare_run_snapshot(
            run,
            active_digest=active_digest,
            active_dt=active_dt,
            parse_timestamp=parse_timestamp,
        )
        if lane.digest_mismatch or lane.active_newer_than_run_state:
            continue
        if lane.digest_matched:
            return None
        if active_dt and lane.has_state_timestamp:
            return None
        if (
            active_dt
            and not lane.has_state_timestamp
            and lane.has_generated_timestamp
            and not lane.active_newer_than_run
        ):
            return None

    reasons: list[str] = []
    if current.active_newer_than_run:
        reasons.append("active_state_updated_after_latest_run")
    if current.active_newer_than_run_state:
        reasons.append("active_state_updated_after_latest_run_snapshot")
    if current.digest_mismatch:
        reasons.append("active_state_digest_differs_from_latest_run_snapshot")

    return {
        "kind": "stale_latest_run_projection",
        "source": "active_state_vs_latest_run",
        "severity": "warning",
        "requires_refresh_state": True,
        "reason": ",".join(reasons),
        "active_state_updated_at": active_updated_at,
        "latest_run_generated_at": current.generated_at,
        "latest_run_state_updated_at": current.state_updated_at,
        "latest_run_classification": current_run.get("classification"),
        "recommended_action": "run refresh-state before trusting latest_run-derived routing",
    }
