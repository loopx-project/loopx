from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
from typing import Any

from .run_index_source import RunIndexSourceRevision, run_index_source_revision
from .runtime_regular_file_io import open_regular_binary_read
from .time import chronology_key

PROMOTION_READINESS_CLASSIFICATION = "canary_promotion_readiness_smoke_group"
PROMOTION_READINESS_CLASSIFICATIONS = {PROMOTION_READINESS_CLASSIFICATION}
PROMOTION_READINESS_FRESHNESS_HOURS = 24
PROMOTION_READINESS_DELIVERY_BATCH_SCALE = "multi_surface"
PROMOTION_READINESS_DELIVERY_OUTCOME = "surface_only"
PROMOTION_READINESS_RUNTIME_DIR = Path("release") / "promotion-readiness" / "runs"
PROMOTION_READINESS_RUNTIME_INDEX = PROMOTION_READINESS_RUNTIME_DIR / "index.jsonl"
PROMOTION_READINESS_RECOMMENDED_ACTION = (
    "Canary promotion-readiness smoke passed; promotion may proceed after "
    "doctor/status reports fresh evidence."
)
PROMOTION_READINESS_RECOMMENDED_ACTION_DASHBOARD_SKIPPED = (
    "Canary promotion-readiness smoke passed for the installed release boundary; "
    "dashboard readiness was skipped because the legacy dashboard source tree is not "
    "shipped in the release snapshot."
)

PROMOTION_READINESS_PROXY_NOTE = (
    "canary readiness from runtime ledger or legacy goal history; exact evidence stays "
    "in append-only artifacts"
)
PROMOTION_READINESS_WRITEBACK_COMMAND = (
    "python3 examples/canary/canary-promotion-readiness-smoke.py"
)
PROMOTION_READINESS_WARNING_MESSAGE = PROMOTION_READINESS_WRITEBACK_COMMAND


def parse_event_time(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def add_promotion_readiness_freshness(
    event: dict[str, Any],
    *,
    now: datetime | None = None,
    freshness_hours: int = PROMOTION_READINESS_FRESHNESS_HOURS,
) -> dict[str, Any]:
    result = dict(event)
    result["freshness_window_hours"] = freshness_hours
    if not result.get("available"):
        result.update(
            {
                "freshness_status": "missing",
                "is_fresh": False,
                "requires_readiness_run": True,
                "age_seconds": None,
                "age_hours": None,
            }
        )
        return result

    reference = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    generated_at = parse_event_time(result.get("generated_at"))
    if generated_at is None:
        result.update(
            {
                "freshness_status": "unknown",
                "is_fresh": False,
                "requires_readiness_run": True,
                "age_seconds": None,
                "age_hours": None,
            }
        )
        return result

    age_seconds = max(0, int((reference - generated_at).total_seconds()))
    is_fresh = age_seconds <= freshness_hours * 3600
    result.update(
        {
            "freshness_status": "fresh" if is_fresh else "stale",
            "is_fresh": is_fresh,
            "requires_readiness_run": not is_fresh,
            "age_seconds": age_seconds,
            "age_hours": round(age_seconds / 3600, 2),
            "freshness_reference_time": reference.isoformat(),
        }
    )
    return result


def _promotion_goal_segment(goal_id: object) -> str | None:
    segment = str(goal_id or "").strip()
    if not segment or segment in {".", ".."} or "/" in segment or "\\" in segment:
        return None
    return segment


def _promotion_artifact_exists(
    raw_path: object,
    *,
    extension: str,
    runtime_root: Path,
    goal_id: str | None,
) -> bool:
    """Read an artifact file at its stored path or in the relocated goal runs."""

    text = str(raw_path or "")
    stored = text.strip()
    if not stored:
        return False
    try:
        if Path(text).is_file():
            return True
    except (OSError, RuntimeError):
        # Historical paths sometimes name an account unavailable on this machine.
        pass
    segment = _promotion_goal_segment(goal_id)
    if segment is None:
        return False
    from ..quota.ledger_readback import relocated_run_artifact_path

    runs_dir = runtime_root / "goals" / segment / "runs"
    return relocated_run_artifact_path(runs_dir, segment, stored, extension) is not None


_JSON_ESCAPABLE_CHARS = frozenset('"\\/\b\f\n\r\t')
_GLOB_METACHARS = frozenset("*?[")
_PREFILTER_CHUNK_BYTES = 1 << 20
_PREFILTER_LINE_BREAK = re.compile(rb"\r\n|\r|\n")


def _legacy_promotion_readiness_indexes(
    goals_dir: Path,
    goal_id: str | None,
) -> list[tuple[Path, str]]:
    if goal_id:
        if any(ch in _GLOB_METACHARS for ch in goal_id) or Path(goal_id).is_absolute():
            return [
                (path, path.parent.parent.name)
                for path in goals_dir.glob(f"{goal_id}/runs/index.jsonl")
            ]
        candidate = goals_dir / goal_id / "runs" / "index.jsonl"
        if os.path.exists(candidate):
            return [(candidate, candidate.parent.parent.name)]
        return []

    indexes: list[tuple[Path, str]] = []
    try:
        entries = os.scandir(goals_dir)
    except OSError:
        return indexes
    with entries:
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=True):
                    continue
            except OSError:
                continue
            candidate = Path(entry.path) / "runs" / "index.jsonl"
            if os.path.exists(candidate):
                indexes.append((candidate, entry.name))
    return indexes


def _promotion_readiness_rows(
    index_path: Path, classifications: set[str]
) -> Iterator[dict[str, Any]]:
    # An ASCII token without short JSON escapes either appears literally
    # or encodes at least one ASCII character as \\u00XX. Escaped text in
    # other scripts alone need not trigger decoding the entire event.
    prefilter_tokens_str: tuple[str, ...] | None = None
    prefilter_tokens_bytes: tuple[bytes, ...] | None = None
    if classifications and all(
        token and token.isascii() and not any(char in _JSON_ESCAPABLE_CHARS for char in token)
        for token in classifications
    ):
        prefilter_tokens_str = tuple(classifications)
        prefilter_tokens_bytes = tuple(token.encode("ascii") for token in prefilter_tokens_str)

    single_token_str = (
        prefilter_tokens_str[0]
        if prefilter_tokens_str is not None and len(prefilter_tokens_str) == 1
        else None
    )
    single_token_bytes = (
        prefilter_tokens_bytes[0]
        if prefilter_tokens_bytes is not None and len(prefilter_tokens_bytes) == 1
        else None
    )
    with open_regular_binary_read(index_path) as handle:
        if (
            isinstance(handle, io.BufferedIOBase)
            and prefilter_tokens_bytes is not None
        ):
            while True:
                chunk = handle.read(_PREFILTER_CHUNK_BYTES)
                if not chunk:
                    break
                if not chunk.endswith(b"\n"):
                    remainder = handle.readline()
                    if remainder:
                        chunk += remainder
                # Preserve the text reader's strict UTF-8 contract: invalid
                # bytes anywhere in the ledger abort the read instead of
                # silently dropping the damaged line. The byte prefilter then
                # only avoids splitting and JSON-decoding unrelated rows.
                chunk.decode("utf-8")
                if single_token_bytes is not None:
                    if single_token_bytes not in chunk and b"\\u00" not in chunk:
                        continue
                else:
                    if b"\\u00" not in chunk and not any(
                        token in chunk for token in prefilter_tokens_bytes
                    ):
                        continue
                for line in _PREFILTER_LINE_BREAK.split(chunk):
                    if single_token_bytes is not None:
                        if single_token_bytes not in line and b"\\u00" not in line:
                            continue
                    else:
                        if b"\\u00" not in line and not any(
                            token in line for token in prefilter_tokens_bytes
                        ):
                            continue
                    if not line.strip():
                        continue
                    try:
                        item = json.loads(line.decode("utf-8"))
                    except json.JSONDecodeError:
                        continue
                    if (
                        isinstance(item, dict)
                        and str(item.get("classification") or "") in classifications
                    ):
                        yield item
            return
        text_handle = (
            io.TextIOWrapper(handle, encoding="utf-8")
            if isinstance(handle, io.BufferedIOBase)
            else handle
        )
        for raw_line in text_handle:
            line = (
                raw_line.decode("utf-8")
                if isinstance(raw_line, bytes)
                else raw_line
            )
            if single_token_str is not None:
                if single_token_str not in line and "\\u00" not in line:
                    continue
            elif prefilter_tokens_str is not None:
                if "\\u00" not in line and not any(
                    token in line for token in prefilter_tokens_str
                ):
                    continue
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and str(item.get("classification") or "") in classifications:
                yield item


ReadinessObservation = tuple[RunIndexSourceRevision, dict[str, Any] | None]


def _latest_readiness(rows: Iterable[dict[str, Any]]) -> dict[str, Any] | None:
    # Keep the first raw row among equal keys, including legacy timestamp ties.
    return max(rows, key=lambda row: chronology_key(row.get("generated_at")), default=None)


def observe_legacy_readiness(
    revision: RunIndexSourceRevision, records: list[dict[str, object]],
) -> ReadinessObservation:
    """Retain at most one candidate from a complete, unmerged Goal index."""
    winner = _latest_readiness(
        row for row in records
        if isinstance(value := row.get("classification"), str) and value in PROMOTION_READINESS_CLASSIFICATIONS
    )
    return revision, winner.copy() if winner is not None else None


def _latest_promotion_readiness_row(
    index_path: Path, classifications: set[str]
) -> dict[str, Any] | None:
    try:
        return _latest_readiness(_promotion_readiness_rows(index_path, classifications))
    except OSError:
        # Do not use partial results from a ledger that failed mid-read.
        return None


def latest_promotion_readiness_event(
    runtime_root: Path, goal_id: str | None = None, *,
    legacy_observations: Mapping[Path, ReadinessObservation] | None = None,
) -> dict[str, Any]:
    goals_dir = runtime_root / "goals"
    runtime_index = runtime_root / PROMOTION_READINESS_RUNTIME_INDEX
    goals_exists = os.path.exists(goals_dir)
    runtime_index_is_file = os.path.isfile(runtime_index)
    if not goals_exists and not runtime_index_is_file:
        return {
            "available": False,
            "runtime_root": str(runtime_root),
            "reason": "promotion readiness ledger does not exist",
        }

    classifications = set(PROMOTION_READINESS_CLASSIFICATIONS)
    latest = (
        _latest_promotion_readiness_row(runtime_index, classifications)
        if runtime_index_is_file
        else None
    )
    source = "runtime_release_ledger"
    legacy_goal_id = None
    if latest is None and goals_exists:
        # Discover new Goals and re-read changed or ambiguous indexes. Runtime
        # evidence above and the final artifact checks remain live on every call.
        def legacy_candidate(path: Path) -> dict[str, Any] | None:
            observed = legacy_observations.get(path) if legacy_observations else None
            if observed is not None and observed[0] == run_index_source_revision(path):
                return observed[1]
            return _latest_promotion_readiness_row(path, classifications)

        candidates = (
            (row, index_goal_id)
            for index_path, index_goal_id in _legacy_promotion_readiness_indexes(goals_dir, goal_id)
            if (row := legacy_candidate(index_path)) is not None
        )
        legacy_winner = max(
            candidates,
            key=lambda candidate: chronology_key(candidate[0].get("generated_at")),
            default=None,
        )
        if legacy_winner is not None:
            latest, legacy_goal_id = legacy_winner
            source = "goal_run_history_legacy"

    if latest is None:
        return {
            "available": False,
            "runtime_root": str(runtime_root),
            "goal_id": goal_id,
            "reason": (
                f"no canary promotion readiness run found for `{goal_id}`"
                if goal_id
                else "no canary promotion readiness run found"
            ),
        }

    # Artifact presence is readback about the winner, independent of its rank.
    remap_goal_id = legacy_goal_id or _promotion_goal_segment(latest.get("goal_id"))
    return {
        "available": True,
        "source": source,
        "goal_id": str(latest.get("goal_id") or legacy_goal_id or "") or None,
        "generated_at": latest.get("generated_at"),
        "classification": str(latest.get("classification") or ""),
        "evidence_scope": latest.get("evidence_scope") or (
            "goal_run_history" if legacy_goal_id else "runtime_release"
        ),
        "dashboard_readiness": latest.get("dashboard_readiness"),
        "delivery_batch_scale": latest.get("delivery_batch_scale"),
        "delivery_outcome": latest.get("delivery_outcome"),
        "recommended_action": latest.get("recommended_action"),
        "json_exists": _promotion_artifact_exists(
            latest.get("json_path"),
            extension=".json",
            runtime_root=runtime_root,
            goal_id=remap_goal_id,
        ),
        "markdown_exists": _promotion_artifact_exists(
            latest.get("markdown_path"),
            extension=".md",
            runtime_root=runtime_root,
            goal_id=remap_goal_id,
        ),
        "runtime_root": str(runtime_root),
    }


ParseTimestamp = Callable[[Any], Any]
FreshnessBuilder = Callable[[dict[str, Any]], dict[str, Any]]
LatestReadinessEvent = Callable[[Path], dict[str, Any]]


def build_promotion_readiness_summary(
    history: dict[str, Any],
    *,
    parse_timestamp: ParseTimestamp,
    readiness_classifications: set[str],
    add_promotion_readiness_freshness: FreshnessBuilder,
    latest_promotion_readiness_event: LatestReadinessEvent,
    freshness_hours: int,
    runtime_root: Path | None = None,
    proxy_note: str = PROMOTION_READINESS_PROXY_NOTE,
) -> dict[str, Any]:
    latest: dict[str, Any] | None = None
    latest_at = None
    sample_count = 0
    source = "run_history"
    for run in history.get("runs") or []:
        if not isinstance(run, dict):
            continue
        classification = str(run.get("classification") or "")
        if classification not in readiness_classifications:
            continue
        sample_count += 1
        generated_at = parse_timestamp(run.get("generated_at"))
        if generated_at is None:
            continue
        if latest_at is None or generated_at > latest_at:
            latest_at = generated_at
            latest = run

    if runtime_root is not None:
        full_scan_latest = latest_promotion_readiness_event(runtime_root)
        full_scan_generated_at = parse_timestamp(full_scan_latest.get("generated_at"))
        runtime_release_authority = (
            full_scan_latest.get("source") == "runtime_release_ledger"
        )
        if full_scan_latest.get("available") and (
            runtime_release_authority
            or latest_at is None
            or (
                full_scan_generated_at is not None
                and full_scan_generated_at > latest_at
            )
        ):
            latest = full_scan_latest
            latest_at = full_scan_generated_at
            source = str(full_scan_latest.get("source") or "run_history_full_scan")

    if latest is None:
        readiness = add_promotion_readiness_freshness(
            {
                "available": False,
                "source": source,
                "reason": (
                    "no canary promotion readiness run found in full run history"
                    if runtime_root is not None
                    else "no canary promotion readiness run found in sampled history"
                ),
            }
        )
    else:
        readiness = add_promotion_readiness_freshness(
            {
                "available": True,
                "source": source,
                "goal_id": latest.get("goal_id"),
                "evidence_scope": latest.get("evidence_scope"),
                "dashboard_readiness": latest.get("dashboard_readiness"),
                "generated_at": latest.get("generated_at"),
                "classification": latest.get("classification"),
                "delivery_batch_scale": latest.get("delivery_batch_scale"),
                "delivery_outcome": latest.get("delivery_outcome"),
                "recommended_action": latest.get("recommended_action"),
                "json_exists": bool(latest.get("json_exists")),
                "markdown_exists": bool(latest.get("markdown_exists")),
            }
        )
    readiness.update(
        {
            "sample_run_count": sample_count,
            "proxy_note": proxy_note,
            "freshness_window_hours": freshness_hours,
        }
    )
    return readiness


def promotion_readiness_warning(status_payload: dict[str, Any]) -> dict[str, Any] | None:
    readiness = (
        status_payload.get("promotion_readiness_summary")
        if isinstance(status_payload.get("promotion_readiness_summary"), dict)
        else {}
    )
    if not readiness:
        return None
    freshness_status = str(readiness.get("freshness_status") or "unknown")
    requires_readiness_run = readiness.get("requires_readiness_run") is True
    available = readiness.get("available")
    if available is not False and not requires_readiness_run and freshness_status == "fresh":
        return None

    return {
        "source": readiness.get("source") or "run_history",
        "available": available,
        "freshness_status": freshness_status,
        "requires_readiness_run": requires_readiness_run,
        "freshness_window_hours": readiness.get("freshness_window_hours"),
        "age_hours": readiness.get("age_hours"),
        "sample_run_count": readiness.get("sample_run_count"),
        "goal_id": readiness.get("goal_id"),
        "generated_at": readiness.get("generated_at"),
        "classification": readiness.get("classification"),
        "dashboard_readiness": readiness.get("dashboard_readiness"),
        "json_exists": readiness.get("json_exists"),
        "markdown_exists": readiness.get("markdown_exists"),
        "reason": readiness.get("reason"),
        "message": PROMOTION_READINESS_WARNING_MESSAGE,
    }
