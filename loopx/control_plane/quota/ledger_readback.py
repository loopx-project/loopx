"""Existing rolling-slot read model, independent of commit adapters.

Status, history and usage must interpret the same ledger without importing
spend/void execution. The legacy slot_accounting module re-exports these
objects; transaction and admission authority stays with its typed owners.
"""

from __future__ import annotations

from typing import Any, cast

import json
import math
import os
import stat
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable, Mapping
from datetime import datetime
from pathlib import Path

from ..runtime.json_clone import clone_json_value
from ..runtime.time import parse_timestamp

QUOTA_SLOT_SPENT_CLASSIFICATION = "quota_slot_spent"
QUOTA_SLOT_VOIDED_CLASSIFICATION = "quota_slot_voided"

# Why an indexed quota event could not be read back. The ledger must not
# confuse "this event spends nothing" with "this event cannot be read", so
# every unreadable case carries a stable machine-readable reason.
QUOTA_EVENT_UNREADABLE_MISSING_SOURCE = "missing_source"
QUOTA_EVENT_UNREADABLE_ARTIFACT_MISSING = "artifact_missing"
QUOTA_EVENT_UNREADABLE_ARTIFACT_UNREADABLE = "artifact_unreadable"
QUOTA_EVENT_UNREADABLE_ARTIFACT_INVALID_JSON = "artifact_invalid_json"
QUOTA_EVENT_UNREADABLE_ARTIFACT_NOT_OBJECT = "artifact_not_object"
QUOTA_EVENT_UNREADABLE_EVENT_MISSING = "event_missing"
QUOTA_EVENT_UNREADABLE_EVENT_INVALID = "event_invalid"

# The closed vocabulary of unreadable reasons. The public quota projection
# only reports a reason from this set, so an unreadable event cannot smuggle
# free-form text into the status surface.
QUOTA_EVENT_UNREADABLE_REASONS = frozenset(
    {
        QUOTA_EVENT_UNREADABLE_MISSING_SOURCE,
        QUOTA_EVENT_UNREADABLE_ARTIFACT_MISSING,
        QUOTA_EVENT_UNREADABLE_ARTIFACT_UNREADABLE,
        QUOTA_EVENT_UNREADABLE_ARTIFACT_INVALID_JSON,
        QUOTA_EVENT_UNREADABLE_ARTIFACT_NOT_OBJECT,
        QUOTA_EVENT_UNREADABLE_EVENT_MISSING,
        QUOTA_EVENT_UNREADABLE_EVENT_INVALID,
    }
)


def _int_number(value: Any, *, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        try:
            return int(value)
        except (ValueError, OverflowError):
            return default
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (ValueError, OverflowError):
            return default
    return default


def _slot_count(value: Any) -> int | None:
    """Read one quota event's slot count, or ``None`` when it is unknown.

    A missing or unparseable count means the remaining budget is unknown, which
    the ledger must not fold into "this event spends nothing". Integers, finite
    floats and numeric strings are the supported representations; booleans and
    unmapped shapes are not counts. A readable negative count clamps to zero,
    preserving the existing contribution semantics.
    """

    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return max(0, int(value))
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return max(0, int(float(text)))
        except (ValueError, OverflowError):
            return None
    return None


def _expanded_stored_path(stored_path: str) -> Path | None:
    """Expand ``~`` when that account can be resolved.

    An unknown ``~user`` raises ``RuntimeError``. The path is then not a
    copied run file, and callers keep the stored-path observation.
    """

    try:
        return Path(stored_path).expanduser()
    except (OSError, RuntimeError):
        return None


def _lexical_absolute(path: Path) -> Path:
    """Collapse ``.`` and ``..`` without resolving symlinks.

    The TypeScript reader uses lexical ``path.resolve`` for the goal-id check,
    so a symlink target must not decide which goal the stored path names.
    """

    return Path(os.path.abspath(path))


def _copied_goal_run_file_name(stored_path: str, goal_id: str, extension: str) -> str | None:
    """File name when ``stored_path`` is ``<any>/goals/<goalId>/runs/<file>``.

    ``extension`` is ``.json`` or ``.md``. A runtime copy leaves the old
    absolute path in the index row. Only that same-goal runs file may be
    opened from the current runs directory.
    """

    if not goal_id:
        return None
    raw = _expanded_stored_path(stored_path)
    if raw is None or not raw.is_absolute():
        return None
    normalized = _lexical_absolute(raw)
    file_name = normalized.name
    runs_parent = normalized.parent
    goal_dir = runs_parent.parent
    goals_dir = goal_dir.parent
    if (
        not file_name
        or file_name in {".", ".."}
        or normalized.suffix != extension
        or runs_parent.name != "runs"
        or goal_dir.name != goal_id
        or goals_dir.name != "goals"
    ):
        return None
    return file_name


def _relative_to_runs_dir(path: Path, runs_real: Path) -> str | None:
    """Path relative to ``runs_real``, or None when the volumes differ.

    Windows ``os.path.relpath`` raises ``ValueError`` across drives. A
    different volume is not inside the runs directory.
    """

    try:
        return os.path.relpath(path, runs_real)
    except ValueError:
        return None


def _resolve_runs_dir(runs_dir: Path) -> Path | None:
    try:
        return Path(runs_dir).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        return None


def _stays_inside_runs_dir(
    runs_dir: Path,
    stored_path: str,
    *,
    runs_real: Path | None = None,
    expanded: Path | None = None,
) -> bool:
    """True when the stored path is already lexically inside ``runs_dir``."""

    resolved_runs = runs_real if runs_real is not None else _resolve_runs_dir(runs_dir)
    if resolved_runs is None:
        return False
    target = expanded if expanded is not None else _expanded_stored_path(stored_path)
    if target is None:
        return False
    resolved = _lexical_absolute(target)
    relative = _relative_to_runs_dir(resolved, resolved_runs)
    return bool(
        relative
        and relative != "."
        and relative != ".."
        and not relative.startswith(".." + os.sep)
        and not os.path.isabs(relative)
    )


def _exclusive_regular_file(path: Path) -> bool:
    """True when ``path`` is one regular file with no other directory entry.

    ``lstat`` does not follow a symlink. A hard link is still a regular file,
    and ``resolve`` stays on the in-directory name, so ``st_nlink == 1`` is
    the exclusive artifact the quota reader can open.
    """

    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _direct_child_inside_runs_dir(runs_real: Path, expanded: Path) -> Path | None:
    """Fast path for a direct child of an already-resolved ``runs_real``.

    When ``expanded`` is lexically ``<runs_real>/<single-name>``, an ``lstat``
    proving it is an exclusive regular file (not a symlink) guarantees its real
    path equals ``runs_real / child_name`` without re-resolving parent segments.
    """

    runs_real_text = str(runs_real)
    prefix = runs_real_text if runs_real_text.endswith(os.sep) else runs_real_text + os.sep
    expanded_text = str(expanded)
    if not expanded_text.startswith(prefix):
        return None
    child_name = expanded_text[len(prefix) :]
    if (
        not child_name
        or child_name in {".", ".."}
        or os.sep in child_name
        or (os.altsep is not None and os.altsep in child_name)
    ):
        return None
    return runs_real / child_name


def _relocated_run_artifact_path(
    runs_dir: Path,
    goal_id: str,
    stored_path: str,
    extension: str,
    *,
    runs_real: Path | None = None,
    already_checked_outside: bool = False,
) -> Path | None:
    """Same-named exclusive regular file in the current runs directory, or None.

    Symlinks, hard links, directories, and files whose real path leaves the
    runs directory are not substitutes for the stored artifact.
    """

    file_name = _copied_goal_run_file_name(stored_path, goal_id, extension)
    if file_name is None:
        return None
    resolved_runs = runs_real if runs_real is not None else _resolve_runs_dir(runs_dir)
    if resolved_runs is None:
        return None
    if not already_checked_outside and _stays_inside_runs_dir(
        runs_dir, stored_path, runs_real=resolved_runs
    ):
        return None
    if not resolved_runs.is_dir():
        return None
    candidate = resolved_runs / file_name
    try:
        if not _exclusive_regular_file(candidate):
            return None
        target = candidate.resolve(strict=True)
    except OSError:
        return None
    relative = _relative_to_runs_dir(target, resolved_runs)
    if relative != file_name:
        return None
    return target


def relocated_run_artifact_path(
    runs_dir: Path,
    goal_id: str,
    stored_path: str,
    extension: str,
) -> Path | None:
    """Same-named exclusive regular ``.json`` or ``.md`` file inside ``runs_dir``.

    Symlinks, hard links, directories, and files whose real path leaves the
    runs directory are not substitutes. A stored path that is already inside
    ``runs_dir``, or that does not name this goal's runs file, returns None so
    the caller keeps the stored path.
    """

    return _relocated_run_artifact_path(runs_dir, goal_id, stored_path, extension)


def _regular_artifact_inside_runs_dir(
    runs_dir: Path,
    stored_path: str,
    *,
    runs_real: Path | None = None,
    expanded: Path | None = None,
) -> str | None:
    """Real path of an exclusive regular file that stays inside ``runs_dir``.

    Lexical containment is not enough. ``Path.read_bytes`` follows a symlink,
    and a hard link is a regular file whose real path stays inside the runs
    directory. Symlinks, hard links, directories, and files whose real path
    leaves the runs directory are not the stored artifact.
    """

    resolved_runs = runs_real if runs_real is not None else _resolve_runs_dir(runs_dir)
    if resolved_runs is None:
        return None
    target_path = expanded if expanded is not None else _expanded_stored_path(stored_path)
    if target_path is None:
        return None
    try:
        if not _exclusive_regular_file(target_path):
            return None
        target = target_path.resolve(strict=True)
    except OSError:
        return None
    relative = _relative_to_runs_dir(target, resolved_runs)
    if not (
        relative
        and relative != "."
        and relative != ".."
        and not relative.startswith(".." + os.sep)
        and not os.path.isabs(relative)
    ):
        return None
    return str(target)



_RUNS_REAL_UNSET: Any = object()
_QUOTA_ARTIFACT_CACHE_MAX_ENTRIES = 1_024
_QUOTA_ARTIFACT_SETTLE_NS = 50_000_000
_QUOTA_ARTIFACT_CACHE: OrderedDict[
    tuple[str, int, int, int, int, int], dict[str, Any]
] = OrderedDict()
_QUOTA_ARTIFACT_CACHE_LOCK = threading.Lock()


def _quota_event_artifact_path(
    raw_json_path: str,
    *,
    runs_dir: Path | None,
    goal_id: str,
    runs_real: Any = _RUNS_REAL_UNSET,
) -> str | None:
    """Path to open, or None when a known runs directory must not leave itself.

    Callers that do not know the current runs directory keep the stored path.
    Callers that do open an exclusive regular file already inside that
    directory, or the same-named exclusive regular file copied into it, only
    when its real path stays there. Every other absolute location stays unread.
    """

    if runs_dir is None:
        return raw_json_path
    resolved_runs = _resolve_runs_dir(runs_dir) if runs_real is _RUNS_REAL_UNSET else runs_real
    if resolved_runs is None:
        return None
    expanded = _expanded_stored_path(raw_json_path)
    if expanded is not None:
        direct_child = _direct_child_inside_runs_dir(resolved_runs, expanded)
        if direct_child is not None:
            try:
                if not _exclusive_regular_file(direct_child):
                    return None
            except OSError:
                return None
            return str(direct_child)
        if _stays_inside_runs_dir(
            runs_dir, raw_json_path, runs_real=resolved_runs, expanded=expanded
        ):
            return _regular_artifact_inside_runs_dir(
                runs_dir, raw_json_path, runs_real=resolved_runs, expanded=expanded
            )
    relocated = _relocated_run_artifact_path(
        runs_dir,
        goal_id,
        raw_json_path,
        ".json",
        runs_real=resolved_runs,
        already_checked_outside=True,
    )
    if relocated is None:
        return None
    return str(relocated)


# Commit metadata the TypeScript writer repeats on the index row and the
# JSON artifact. A historical row that omits the field has no binding to check.
_COMMIT_METADATA_FIELDS = {
    QUOTA_SLOT_SPENT_CLASSIFICATION: "quota_spend_commit",
    QUOTA_SLOT_VOIDED_CLASSIFICATION: "quota_void_commit",
}
# Bindings the spend writers kept before commit metadata existed. A missing
# side is unknown; both sides stating different values is a conflict.
_BOUND_IDENTITY_FIELDS = (
    "agent_id",
    "effect_ref",
    "turn_instance_id",
    "todo_id",
    "replan_obligation_id",
    "settlement_identity",
    "goal_ref",
)


def _canonical_json(value: Any) -> str:
    """Stable object text for the same comparison the TypeScript reader uses."""

    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_values_equal(left: Any, right: Any) -> bool:
    """Exact canonical JSON equality without encoding common scalar/dict trees."""

    left_type = type(left)
    right_type = type(right)
    if left_type is right_type:
        if left_type is str or left_type is int or left_type is bool or left is None:
            return bool(left == right)
        if left_type is dict:
            if len(left) != len(right):
                return False
            for key, left_value in left.items():
                if type(key) is not str:
                    return _canonical_json(left) == _canonical_json(right)
                if key not in right or not _json_values_equal(left_value, right[key]):
                    return False
            return all(type(key) is str for key in right)
        if left_type is list:
            if len(left) != len(right):
                return False
            return all(_json_values_equal(a, b) for a, b in zip(left, right))
    return _canonical_json(left) == _canonical_json(right)


def _stated(value: Any) -> bool:
    return value is not None and value != ""


def _explicit_identity_conflict(index_row: dict[str, Any], retained: dict[str, Any]) -> bool:
    for field in _BOUND_IDENTITY_FIELDS:
        expected = index_row.get(field)
        actual = retained.get(field)
        if not _stated(expected) or not _stated(actual):
            continue
        if not _json_values_equal(expected, actual):
            return True
    return False


def _commit_identity_conflict(index_row: dict[str, Any], artifact: dict[str, Any]) -> bool:
    field = _COMMIT_METADATA_FIELDS.get(str(index_row.get("classification") or ""))
    if field is None or field not in index_row:
        return False
    index_commit = index_row.get(field)
    artifact_commit = artifact.get(field)
    if not isinstance(index_commit, dict) or not isinstance(artifact_commit, dict):
        return True
    return not _json_values_equal(index_commit, artifact_commit)


def _generated_at_conflict(index_generated_at: Any, artifact_generated_at: Any) -> bool:
    """True when both sides state timestamps that cannot name the same instant."""

    if not (
        isinstance(index_generated_at, str)
        and index_generated_at
        and isinstance(artifact_generated_at, str)
        and artifact_generated_at
    ):
        return False
    if index_generated_at == artifact_generated_at:
        return False
    index_instant = parse_timestamp(index_generated_at)
    artifact_instant = parse_timestamp(artifact_generated_at)
    if index_instant is None or artifact_instant is None:
        return True
    return index_instant != artifact_instant


def _artifact_identity_conflict(
    index_row: dict[str, Any],
    artifact: dict[str, Any],
    goal_id: str,
) -> bool:
    """True when the artifact cannot be the debit named by the index row.

    A file in the current runs directory can still describe another commit for
    the same Goal. Omitted historical fields stay unknown. A commit reference
    recorded on the index must match the artifact, and any identity both sides
    state must agree.
    """

    classification = str(index_row.get("classification") or "")
    artifact_classification = artifact.get("classification")
    if artifact_classification is not None and artifact_classification != classification:
        return True
    artifact_goal_id = artifact.get("goal_id")
    if goal_id and artifact_goal_id is not None and artifact_goal_id != goal_id:
        return True
    index_generated_at = index_row.get("generated_at")
    artifact_generated_at = artifact.get("generated_at")
    if _generated_at_conflict(index_generated_at, artifact_generated_at):
        return True
    if _commit_identity_conflict(index_row, artifact):
        return True
    if _explicit_identity_conflict(index_row, artifact):
        return True
    event = artifact.get("quota_event")
    return isinstance(event, dict) and _explicit_identity_conflict(index_row, event)


def _read_quota_event_artifact(
    raw_json_path: str,
    *,
    index_row: dict[str, Any] | None = None,
    goal_id: str = "",
    isolate_event: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Read the quota event out of one durable artifact.

    Returns ``(event, unreadable_reason)``. A readable artifact without a
    usable quota event is still an integrity problem: the index row claims a
    spend or void happened, so the missing event must be reported instead of
    being treated as "no spend".
    """

    json_path = Path(raw_json_path).expanduser()
    try:
        st = os.stat(json_path)
    except FileNotFoundError:
        return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_MISSING
    except OSError:
        return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_UNREADABLE
    cache_key: tuple[str, int, int, int, int, int] | None = None
    if stat.S_ISREG(st.st_mode) and (
        time.time_ns() - max(st.st_mtime_ns, st.st_ctime_ns) > _QUOTA_ARTIFACT_SETTLE_NS
    ):
        cache_key = (
            os.fspath(json_path),
            st.st_dev,
            st.st_ino,
            st.st_mtime_ns,
            st.st_ctime_ns,
            st.st_size,
        )
    record: dict[str, Any] | None = None
    if cache_key is not None:
        with _QUOTA_ARTIFACT_CACHE_LOCK:
            cached = _QUOTA_ARTIFACT_CACHE.get(cache_key)
            if cached is not None:
                _QUOTA_ARTIFACT_CACHE.move_to_end(cache_key)
                record = cached
    if record is None:
        try:
            raw = json_path.read_bytes()
        except FileNotFoundError:
            return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_MISSING
        except OSError:
            return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_UNREADABLE
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_UNREADABLE
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_INVALID_JSON
        if not isinstance(parsed, dict):
            return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_NOT_OBJECT
        record = parsed
        if cache_key is not None:
            with _QUOTA_ARTIFACT_CACHE_LOCK:
                _QUOTA_ARTIFACT_CACHE[cache_key] = record
                _QUOTA_ARTIFACT_CACHE.move_to_end(cache_key)
                while len(_QUOTA_ARTIFACT_CACHE) > _QUOTA_ARTIFACT_CACHE_MAX_ENTRIES:
                    _QUOTA_ARTIFACT_CACHE.popitem(last=False)
    if index_row is not None and _artifact_identity_conflict(index_row, record, goal_id):
        return None, QUOTA_EVENT_UNREADABLE_EVENT_INVALID
    event = cast(dict[str, Any], record.get("quota_event")) if isinstance(record.get("quota_event"), dict) else None
    if not event:
        return None, QUOTA_EVENT_UNREADABLE_EVENT_MISSING
    if isolate_event and cache_key is not None:
        return clone_json_value(event), None
    return event, None


def _artifact_goal_id(run: dict[str, Any], goal_id: str | None) -> str:
    if goal_id:
        return str(goal_id)
    return str(run.get("goal_id") or "")


def load_quota_event_from_run(
    run: dict[str, Any],
    *,
    runs_dir: Path | None = None,
    goal_id: str | None = None,
) -> dict[str, Any] | None:
    if str(run.get("classification") or "") not in {
        QUOTA_SLOT_SPENT_CLASSIFICATION,
        QUOTA_SLOT_VOIDED_CLASSIFICATION,
    }:
        return None
    event = cast(dict[str, Any], run.get("quota_event")) if isinstance(run.get("quota_event"), dict) else None
    if event:
        return event

    raw_json_path = str(run.get("json_path") or "")
    if not raw_json_path:
        return None
    artifact_path = _quota_event_artifact_path(
        raw_json_path,
        runs_dir=runs_dir,
        goal_id=_artifact_goal_id(run, goal_id),
    )
    if artifact_path is None:
        return None
    event, _reason = _read_quota_event_artifact(
        artifact_path,
        index_row=run,
        goal_id=_artifact_goal_id(run, goal_id),
    )
    return event


def resolve_quota_event_from_run(
    run: dict[str, Any],
    *,
    runs_dir: Path | None = None,
    goal_id: str | None = None,
    runs_real: Any = _RUNS_REAL_UNSET,
    isolate_event: bool = True,
) -> tuple[dict[str, Any] | None, str | None]:
    """Resolve one run's quota event and report why it could not be read.

    ``(event, None)`` means the event was read, ``(None, reason)`` means the
    index row claims a quota event but the event cannot be read back, and
    ``(None, None)`` means the row is not a quota event row at all.
    """

    classification = str(run.get("classification") or "")
    if classification not in {
        QUOTA_SLOT_SPENT_CLASSIFICATION,
        QUOTA_SLOT_VOIDED_CLASSIFICATION,
    }:
        return None, None
    event = cast(dict[str, Any], run.get("quota_event")) if isinstance(run.get("quota_event"), dict) else None
    if event:
        return event, None
    raw_json_path = str(run.get("json_path") or "")
    if not raw_json_path:
        return None, QUOTA_EVENT_UNREADABLE_MISSING_SOURCE
    artifact_path = _quota_event_artifact_path(
        raw_json_path,
        runs_dir=runs_dir,
        goal_id=_artifact_goal_id(run, goal_id),
        runs_real=runs_real,
    )
    # A known runs directory that cannot accept this path has no safe artifact.
    # Leaving the stored absolute path unread stops a copy from opening an
    # unrelated file that happens to still exist at the old location.
    if artifact_path is None:
        return None, QUOTA_EVENT_UNREADABLE_ARTIFACT_MISSING
    return _read_quota_event_artifact(
        artifact_path,
        index_row=run,
        goal_id=_artifact_goal_id(run, goal_id),
        isolate_event=isolate_event,
    )


def quota_slot_contribution(
    run: dict[str, Any],
    *,
    runs_dir: Path | None = None,
    goal_id: str | None = None,
) -> tuple[str, str, int] | None:
    """Classify one run's contribution to the rolling-window slot ledger.

    ``goal_quota_with_spend_ledger`` enforces quota from this rule and the
    usage summary reports from it, so both read an event the same way: the
    quota event's ``event_type`` decides, a spend is keyed by the run it was
    recorded against, and a void by the run it targets. A run with no usable
    event contributes no slot rather than a default one, which is what the
    ledger already assumed.
    """

    contribution, _reason = quota_slot_observation(
        run,
        runs_dir=runs_dir,
        goal_id=goal_id,
    )
    return contribution


def quota_slot_observation(
    run: dict[str, Any],
    *,
    runs_dir: Path | None = None,
    goal_id: str | None = None,
    runs_real: Any = _RUNS_REAL_UNSET,
) -> tuple[tuple[str, str, int] | None, str | None]:
    """Observe one run's slot contribution and its readability.

    ``(contribution, None)`` means the run's quota event was read, whether or
    not it spends a slot. ``(None, reason)`` means the index row claims a quota
    event that cannot be read back, which is an integrity failure the ledger
    must report instead of silently dropping.
    """

    event, reason = resolve_quota_event_from_run(
        run,
        runs_dir=runs_dir,
        goal_id=goal_id,
        runs_real=runs_real,
        isolate_event=False,
    )
    if reason:
        return None, reason
    if not event:
        return None, None
    event_type = str(event.get("event_type") or "")
    if event_type == QUOTA_SLOT_SPENT_CLASSIFICATION:
        run_key = str(event.get("run_generated_at") or run.get("generated_at") or "")
        if not run_key:
            return None, QUOTA_EVENT_UNREADABLE_EVENT_INVALID
        slots = _slot_count(event.get("slots"))
        if slots is None:
            # The event names a spend but not how much it spent. That is an
            # unknown quantity, not a zero spend: guessing zero would hand the
            # Goal back the quota it already used.
            return None, QUOTA_EVENT_UNREADABLE_EVENT_INVALID
        if slots == 0:
            # An explicit, readable zero is a legal zero contribution.
            return None, None
        return ("spent", run_key, slots), None
    if event_type == QUOTA_SLOT_VOIDED_CLASSIFICATION:
        voided_run_generated_at = str(event.get("voided_run_generated_at") or "")
        if not voided_run_generated_at:
            return None, QUOTA_EVENT_UNREADABLE_EVENT_INVALID
        slots = _slot_count(event.get("slots"))
        if slots is None:
            # Same rule as a spend: an unknown cancelled quantity cannot be
            # read as "this void cancels nothing".
            return None, QUOTA_EVENT_UNREADABLE_EVENT_INVALID
        if slots == 0:
            # An explicit, readable zero is a legal zero contribution.
            return None, None
        return ("voided", voided_run_generated_at, slots), None
    # The index row claims a quota event, but the event does not name a type
    # this ledger understands. Reading it as "this event spends nothing" would
    # hand the Goal back the quota it already used, so the malformed event is
    # reported as unreadable instead.
    return None, QUOTA_EVENT_UNREADABLE_EVENT_INVALID


def quota_artifact_debit_key(
    run: Mapping[str, Any],
    *,
    generated_at: datetime,
    kind: str,
    runs_dir: Path | None,
    goal_id: str,
    runs_real: Any = _RUNS_REAL_UNSET,
) -> tuple[str, datetime, str] | None:
    """Identify one external quota artifact at one instant.

    Inline events without a json_path stay distinct even when they share a
    timestamp. Two index rows that resolve to the same artifact and instant
    name one debit.
    """

    raw_json_path = str(run.get("json_path") or "").strip()
    if not raw_json_path:
        return None
    artifact_path = _quota_event_artifact_path(
        raw_json_path,
        runs_dir=runs_dir,
        goal_id=goal_id,
        runs_real=runs_real,
    )
    if not artifact_path:
        return None
    return (artifact_path, generated_at, kind)


def remember_quota_artifact_debit(
    seen: dict[tuple[str, datetime, str], int],
    key: tuple[str, datetime, str] | None,
    slots: int,
) -> str:
    """Return whether this artifact debit is new, a duplicate, or a conflict."""

    if key is None:
        return "new"
    previous = seen.get(key)
    if previous is None:
        seen[key] = slots
        return "new"
    if previous == slots:
        return "duplicate"
    return "conflict"


def bind_quota_run_key_alias(
    aliases: dict[str, str | None],
    alias_key: str,
    canonical_key: str,
) -> None:
    """Record another index spelling that still names the same debit."""

    if not alias_key or alias_key == canonical_key:
        return
    if alias_key not in aliases:
        aliases[alias_key] = canonical_key
        return
    if aliases[alias_key] != canonical_key:
        aliases[alias_key] = None


def canonical_quota_void_key(
    aliases: dict[str, str | None],
    void_key: str,
    spend_keys: set[str],
) -> str:
    """Map a void onto the kept spend key when that alias is unique."""

    if void_key in spend_keys:
        return void_key
    mapped = aliases.get(void_key, void_key)
    return void_key if mapped is None else mapped


def remember_quota_spend_instant(
    instants: dict[str, datetime | None],
    bucket: str,
    instant: datetime | None,
) -> None:
    """Record the instant named by one spend bucket."""

    if not bucket or instant is None:
        return
    if bucket not in instants:
        instants[bucket] = instant
        return
    if instants[bucket] != instant:
        instants[bucket] = None


def resolve_quota_void_bucket(
    aliases: dict[str, str | None],
    void_key: str,
    spend_keys: set[str],
    spend_records: dict[str, int],
    spend_instants: dict[str, datetime | None],
) -> str:
    """Locate one spend bucket for a void without guessing among candidates."""

    mapped = canonical_quota_void_key(aliases, void_key, spend_keys)
    if mapped in spend_keys:
        return mapped
    instant = parse_timestamp(mapped)
    if instant is None:
        return mapped
    matches = [
        bucket
        for bucket in spend_keys
        if (spend_instants.get(bucket) or parse_timestamp(bucket)) == instant
    ]
    records = sum(spend_records.get(bucket, 0) for bucket in matches)
    if len(matches) == 1 and records == 1:
        return matches[0]
    return mapped


def collect_goal_quota_ledger_runs(
    runs: Iterable[Mapping[str, Any]],
    *,
    goal_id: str,
    goal_instance_id: str,
    window_start: datetime,
    runs_dir: Path | None,
) -> tuple[list[tuple[str, str, int]], int, int, int, set[str]]:
    """Collect readable quota contributions, counting one artifact debit once."""

    contributions: list[tuple[str, str, int]] = []
    seen_quota_debits: dict[tuple[str, datetime, str], int] = {}
    run_key_aliases: dict[str, str | None] = {}
    spend_instants: dict[str, datetime | None] = {}
    spend_event_count = void_event_count = unreadable_event_count = 0
    unreadable_reasons: set[str] = set()
    resolved_runs_dir = _resolve_runs_dir(runs_dir) if runs_dir is not None else None

    for run in runs:
        if not isinstance(run, dict) or str(run.get("goal_id") or goal_id) != goal_id:
            continue
        raw_goal_ref = run.get("goal_ref")
        run_goal_ref = raw_goal_ref if isinstance(raw_goal_ref, Mapping) else None
        if goal_instance_id:
            if (
                run_goal_ref is None
                or run_goal_ref.get("goal_id") != goal_id
                or run_goal_ref.get("goal_instance_id") != goal_instance_id
            ):
                continue
        elif run_goal_ref is not None:
            continue
        generated_at = parse_timestamp(run.get("generated_at"))
        unreadable_event_count += note_unparseable_quota_stamp(
            run, generated_at, unreadable_reasons, runs_dir=runs_dir, goal_id=goal_id
        )
        if generated_at is None or generated_at < window_start:
            continue
        contribution, unreadable_reason = quota_slot_observation(
            run,
            runs_dir=runs_dir,
            goal_id=goal_id,
            runs_real=resolved_runs_dir,
        )
        if unreadable_reason is not None:
            # The index row claims a spend or a void that cannot be read back.
            # Counting it as no spend would silently hand the Goal fresh quota,
            # so the event is reported as an integrity failure instead.
            unreadable_event_count += 1
            unreadable_reasons.add(unreadable_reason)
            continue
        if contribution is None:
            continue
        kind, run_key, slots = contribution
        debit_key = quota_artifact_debit_key(
            run,
            generated_at=generated_at,
            kind=kind,
            runs_dir=runs_dir,
            goal_id=goal_id,
            runs_real=resolved_runs_dir,
        )
        debit = remember_quota_artifact_debit(seen_quota_debits, debit_key, slots)
        if debit == "conflict":
            unreadable_event_count += 1
            unreadable_reasons.add(QUOTA_EVENT_UNREADABLE_EVENT_INVALID)
            continue
        bucket = run_key
        if debit_key is not None and kind == "spent":
            bucket = debit_key[0]
            bind_quota_run_key_alias(run_key_aliases, run_key, bucket)
        if kind == "spent":
            remember_quota_spend_instant(spend_instants, bucket, generated_at)
        if debit == "duplicate":
            continue
        contributions.append((bucket, kind, slots))
        if kind == "spent":
            spend_event_count += 1
        else:
            void_event_count += 1
    spend_keys = {run_key for run_key, kind, _slots in contributions if kind == "spent"}
    spend_records: dict[str, int] = {}
    for run_key, kind, _slots in contributions:
        if kind == "spent":
            spend_records[run_key] = spend_records.get(run_key, 0) + 1
    contributions = [
        (
            resolve_quota_void_bucket(
                run_key_aliases,
                run_key,
                spend_keys,
                spend_records,
                spend_instants,
            )
            if kind == "voided"
            else run_key,
            kind,
            slots,
        )
        for run_key, kind, slots in contributions
    ]
    return (
        contributions,
        spend_event_count,
        void_event_count,
        unreadable_event_count,
        unreadable_reasons,
    )


def net_quota_slot_spend(
    contributions: Iterable[tuple[Any, str, int]],
) -> dict[Any, int]:
    """Clamp each spend bucket against the voids that target it.

    A void only cancels the spend recorded against the key it names, so a
    window that no longer holds that spend is never pushed negative and a void
    never cancels an unrelated spend.
    """

    spent: dict[Any, int] = {}
    voided: dict[Any, int] = {}
    spend_records: dict[Any, int] = {}
    for bucket, kind, slots in contributions:
        if kind == "spent":
            spent[bucket] = spent.get(bucket, 0) + slots
            spend_records[bucket] = spend_records.get(bucket, 0) + 1
        else:
            voided[bucket] = voided.get(bucket, 0) + slots
    resolved_voided = _voids_against_spend_instants(spent, voided, spend_records)
    return {
        bucket: max(0, slots - resolved_voided.get(bucket, 0))
        for bucket, slots in spent.items()
    }


def note_unparseable_quota_stamp(
    run: Mapping[str, Any],
    generated_at: object,
    unreadable_reasons: set[str] | None = None,
    *,
    runs_dir: Path | None = None,
    goal_id: str | None = None,
) -> int:
    """Count a quota receipt whose window stamp cannot be parsed.

    The rolling ledger cannot place a non-zero debit inside or outside the
    window. Skipping it would hide a spend and hand the Goal back quota it
    already used. A readable receipt that spends zero slots stays a legal
    zero: window placement cannot change remaining quota.
    """

    if generated_at is not None:
        return 0
    if str(run.get("classification") or "") not in {
        QUOTA_SLOT_SPENT_CLASSIFICATION,
        QUOTA_SLOT_VOIDED_CLASSIFICATION,
    }:
        return 0
    observation_run = run if isinstance(run, dict) else dict(run)
    contribution, reason = quota_slot_observation(
        observation_run,
        runs_dir=runs_dir,
        goal_id=goal_id,
    )
    if reason is None and contribution is None:
        return 0
    if unreadable_reasons is not None:
        unreadable_reasons.add(reason or QUOTA_EVENT_UNREADABLE_EVENT_INVALID)
    return 1


def _spend_instant(value: Any) -> datetime | None:
    return parse_timestamp(value) if isinstance(value, str) else None


def _voids_against_spend_instants(
    spent: dict[Any, int],
    voided: dict[Any, int],
    spend_records: dict[Any, int],
) -> dict[Any, int]:
    """Match a void to its spend even when the stored ISO spellings differ.

    Exact keys still win. An unmatched void cancels a spend only when that
    instant identifies one remaining spend record; two spends at the same
    instant stay uncancelled rather than guessing, even when they share one
    stored timestamp string.
    """

    resolved: dict[Any, int] = {}
    spends_by_instant: dict[datetime, list[Any]] = {}
    records_by_instant: dict[datetime, int] = {}
    for bucket in spent:
        instant = _spend_instant(bucket)
        if instant is not None:
            spends_by_instant.setdefault(instant, []).append(bucket)
            records_by_instant[instant] = (
                records_by_instant.get(instant, 0) + spend_records.get(bucket, 0)
            )
    for bucket, slots in voided.items():
        key = bucket
        if key not in spent:
            instant = _spend_instant(bucket)
            matches = spends_by_instant.get(instant, []) if instant is not None else []
            records = records_by_instant.get(instant, 0) if instant is not None else 0
            if len(matches) != 1 or records != 1:
                continue
            key = matches[0]
        resolved[key] = resolved.get(key, 0) + slots
    return resolved
