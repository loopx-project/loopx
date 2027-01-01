"""Pure change-window overlap facts for PR review shadow preflight evidence."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import NamedTuple, TypeVar

from ...control_plane.runtime.time import parse_timestamp
from ...presentation.markdown import as_list
from ...presentation.public_safety import redact_public_text

RECENT_CLOSED_PR_WINDOW_HOURS = 48.0
_RECENT_CLOSED_PEER_LIST_LIMIT = 30
_RECENT_CLOSED_PEER_LIST_MAX_LIMIT = 100
PENDING_BASE_PATH_PREFIXES = ("loopx/control_plane/runtime/",)
PENDING_BASE_PATHS = frozenset({"loopx/file_lock.py"})
_CHANGE_WINDOW_LIMIT = 10
_CHANGED_HELPER_LIMIT = 20
_CHANGED_HELPER_PATTERNS = (
    re.compile(r"^(?:async\s+)?def\s+([A-Za-z_]\w*)"),
    re.compile(r"^class\s+([A-Za-z_]\w*)"),
    re.compile(
        r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function|class)\s+([A-Za-z_$][\w$]*)"
    ),
    re.compile(
        r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
        r"(?:async\s*)?(?:<[^>]*>)?\s*(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::\s*[^=]+?)?\s*=>"
    ),
    re.compile(
        r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*"
        r"(?:async\s*)?function\b"
    ),
)
_GENERIC_HELPERS = frozenset({"main", "init", "run", "get", "set", "setup", "teardown"})
_HELPER_IDENTIFIER = re.compile(r"[A-Za-z_$][\w$]*\Z")
_Row = TypeVar("_Row", bound=Mapping[str, object])


class _OverlapEntry(NamedTuple):
    repository: str
    number: int
    title: str
    state: str
    is_open: bool
    modules: set[str]
    paths: set[str]
    primary_paths: set[str]
    helpers: set[str]
    pending_base: bool
    pending_paths: frozenset[str]
    pending_modules: frozenset[str]
    pending_wildcard: bool


def normalized_repo_path(value: object) -> str:
    raw = str(value or "").strip().replace("\\", "/")
    if not raw or raw.startswith("/") or re.match(r"^(?:[A-Za-z]:|~)", raw):
        return ""
    return raw.lstrip("/")


def extract_pr_module_roots(paths: Sequence[str]) -> list[str]:
    roots: set[str] = set()
    for raw in paths:
        norm = normalized_repo_path(raw)
        if not norm:
            continue
        parts = norm.split("/")
        if len(parts) >= 2 and parts[0] == "packages" and parts[1] != "README.md":
            roots.add(f"packages/{parts[1]}")
        elif (
            len(parts) >= 6
            and parts[:3] == ["apps", "workbench", "packages"]
            and parts[4] == "src"
        ):
            if "." not in parts[5]:
                roots.add(f"apps/workbench/packages/{parts[3]}/src/{parts[5]}")
        elif (
            len(parts) >= 3
            and parts[0] == "loopx"
            and parts[1] in {"control_plane", "capabilities", "extensions"}
        ):
            if "." not in parts[2]:
                roots.add(f"loopx/{parts[1]}/{parts[2]}")
            elif len(parts) == 3:
                roots.add(f"loopx/{parts[1]}")
    return sorted(roots)


def pr_paths(pr: Mapping[str, object]) -> tuple[set[str], set[str]]:
    entries = as_list(pr.get("files"))
    primary = {
        normalized
        for entry in entries
        for value in (
            (entry.get("path"), entry.get("filename"))
            if isinstance(entry, Mapping)
            else (entry,)
        )
        if (normalized := normalized_repo_path(value))
    }
    previous = {
        normalized
        for entry in entries
        if isinstance(entry, Mapping)
        for key in ("previous_path", "previous_filename", "old_path")
        if (normalized := normalized_repo_path(entry.get(key)))
    }
    return primary | previous, primary


def filtered_helper_names(names: set[str]) -> set[str]:
    return {
        name
        for name in names
        if _HELPER_IDENTIFIER.match(name)
        and 3 <= len(name) <= 120
        and name.lower() not in _GENERIC_HELPERS
        and not name.lower().startswith("test_")
        and not (name.startswith("__") and name.endswith("__"))
    }


def helpers_from_patch_text(patch: str) -> list[str]:
    names: set[str] = set()
    for line in patch.replace("\r", "\n").splitlines():
        if line.startswith(("+++", "---")) or not line.startswith(("+", "-")):
            continue
        body = line[1:].strip()
        for pattern in _CHANGED_HELPER_PATTERNS:
            match = pattern.match(body)
            if match:
                names.add(match.group(1))
                break
    return sorted(filtered_helper_names(names))[:_CHANGED_HELPER_LIMIT]


def changed_helpers(pr: Mapping[str, object]) -> set[str]:
    raw: list[object] = [pr.get("changed_helpers")]
    names: set[str] = set()
    for entry in as_list(pr.get("files")):
        if isinstance(entry, Mapping):
            raw.append(entry.get("changed_helpers"))
            for key in ("patch", "diff"):
                if isinstance(entry.get(key), str):
                    names.update(helpers_from_patch_text(entry[key]))
    for value in raw:
        if isinstance(value, str):
            names.update(
                line.strip()
                for line in value.replace("\r", "\n").splitlines()
                if line.strip()
            )
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            names.update(
                item.strip()
                for item in value
                if isinstance(item, str) and item.strip()
            )
    return filtered_helper_names(names)


def _declared_pending_paths(pr: Mapping[str, object]) -> set[str]:
    declared = pr.get("pending_base_paths")
    if isinstance(declared, str):
        normalized = normalized_repo_path(declared)
        return {normalized} if normalized else set()
    if isinstance(declared, Sequence) and not isinstance(declared, (str, bytes)):
        return {
            normalized
            for item in declared
            if isinstance(item, str) and (normalized := normalized_repo_path(item))
        }
    return set()


def _pending_base_scope(
    pr: Mapping[str, object], paths: Sequence[str]
) -> tuple[bool, frozenset[str], frozenset[str], bool]:
    declared_paths = _declared_pending_paths(pr)
    explicit = pr.get("pending_base") is True or pr.get("is_pending_base") is True
    own_pending_paths = {
        path
        for path in paths
        if path in PENDING_BASE_PATHS or path.startswith(PENDING_BASE_PATH_PREFIXES)
    }
    pending = explicit or bool(declared_paths) or bool(own_pending_paths)
    scope_paths = declared_paths | own_pending_paths
    scope_modules = set(extract_pr_module_roots(sorted(scope_paths)))
    return pending, frozenset(scope_paths), frozenset(scope_modules), explicit and not scope_paths


def is_pending_base_pr(pr: Mapping[str, object], paths: Sequence[str]) -> bool:
    return _pending_base_scope(pr, paths)[0]


def normalized_pr_state(pr: Mapping[str, object]) -> str:
    state = str(pr.get("state") or "").strip().upper()
    return state or ("MERGED" if pr.get("mergedAt") or pr.get("merged_at") else "OPEN")


def _window_timestamp(pr: Mapping[str, object]) -> datetime | None:
    return (
        parse_timestamp(pr.get("mergedAt") or pr.get("merged_at"))
        or parse_timestamp(pr.get("closedAt") or pr.get("closed_at"))
        or parse_timestamp(pr.get("updatedAt") or pr.get("updated_at"))
    )


def include_pr_in_window(pr: Mapping[str, object], *, since: object | None) -> bool:
    since_dt = parse_timestamp(since)
    if since_dt is None:
        return True
    activity_dt = _window_timestamp(pr)
    return bool(activity_dt and activity_dt >= since_dt)


def github_search_date(value: object) -> str | None:
    parsed = parse_timestamp(value)
    if parsed:
        return parsed.astimezone(timezone.utc).date().isoformat()
    text = str(value or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return text
    return None


def _overlap_entries(
    pull_requests: Sequence[Mapping[str, object]],
    *,
    default_repository: str | None,
    recent_closed_window_hours: float | None,
    now: datetime,
) -> list[_OverlapEntry]:
    entries: list[_OverlapEntry] = []
    for pr in pull_requests:
        state = normalized_pr_state(pr)
        if bool(pr.get("isDraft")):
            continue
        is_open = state == "OPEN"
        if not is_open:
            if (
                state not in {"CLOSED", "MERGED"}
                or recent_closed_window_hours is None
                or recent_closed_window_hours < 0
            ):
                continue
            closed_at = _window_timestamp(pr)
            if closed_at is None:
                continue
            age_hours = (now - closed_at).total_seconds() / 3600.0
            if age_hours < 0 or age_hours > recent_closed_window_hours:
                continue
        number = pr.get("number")
        if not isinstance(number, int):
            continue
        repository = str(pr.get("repository") or default_repository or "").strip().casefold()
        matchable, primary = pr_paths(pr)
        modules = set(extract_pr_module_roots(sorted(matchable)))
        helpers = changed_helpers(pr)
        if not (modules or matchable or helpers):
            continue
        pending, pending_paths, pending_modules, pending_wildcard = _pending_base_scope(
            pr, sorted(matchable)
        )
        entries.append(
            _OverlapEntry(
                repository=repository,
                number=number,
                title=redact_public_text(pr.get("title"), limit=120),
                state=state,
                is_open=is_open,
                modules=modules,
                paths=matchable,
                primary_paths=primary,
                helpers=helpers,
                pending_base=pending,
                pending_paths=pending_paths,
                pending_modules=pending_modules,
                pending_wildcard=pending_wildcard,
            )
        )
    return entries


def _scope_path_matches(prefix: str, candidate: str) -> bool:
    return candidate == prefix or candidate.startswith(f"{prefix}/")


def _shared_pending_scope(
    shared_files: Sequence[str],
    shared_modules: Sequence[str],
    peer: _OverlapEntry,
) -> bool:
    if not peer.pending_base or not (shared_files or shared_modules):
        return False
    if peer.pending_wildcard:
        return True
    if peer.pending_paths & set(shared_files) or peer.pending_modules & set(shared_modules):
        return True
    for raw_path in peer.pending_paths:
        prefix = raw_path.rstrip("/")
        if not prefix:
            continue
        if any(_scope_path_matches(prefix, path) for path in shared_files):
            return True
        if any(
            _scope_path_matches(prefix, module) or _scope_path_matches(module, prefix)
            for module in shared_modules
        ):
            return True
    return False


def compute_open_pr_module_overlaps(
    pull_requests: Sequence[Mapping[str, object]],
    *,
    default_repository: str | None,
    recent_closed_window_hours: float | None = RECENT_CLOSED_PR_WINDOW_HOURS,
    reference_time: datetime | None = None,
) -> dict[tuple[str, int], list[dict[str, object]]]:
    """Pairwise change-window overlap facts for OPEN target PRs (shadow evidence)."""
    now = reference_time or datetime.now(timezone.utc)
    entries = _overlap_entries(
        pull_requests,
        default_repository=default_repository,
        recent_closed_window_hours=recent_closed_window_hours,
        now=now,
    )
    overlaps: dict[tuple[str, int], list[dict[str, object]]] = {}
    for target in entries:
        if not target.is_open:
            continue
        peers: list[dict[str, object]] = []
        for peer in entries:
            if target.repository != peer.repository or target.number == peer.number:
                continue
            shared_modules = sorted(target.modules & peer.modules)
            shared_files = sorted(target.paths & peer.paths)
            shared_helpers = sorted(target.helpers & peer.helpers)
            # Symbols disambiguate module/file candidates; disjoint paths alone are not reported.
            if not (shared_modules or shared_files):
                continue
            # Recent closed/merged peers need exact file overlap, not module roots alone.
            if not peer.is_open and not shared_files:
                continue
            pending_overlap = peer.is_open and _shared_pending_scope(
                shared_files, shared_modules, peer
            )
            peers.append(
                {
                    "number": peer.number,
                    "title": peer.title,
                    "peer_state": peer.state,
                    "within_recent_window": True,
                    "overlapping_modules": [
                        redact_public_text(item, limit=180)
                        for item in shared_modules[:_CHANGE_WINDOW_LIMIT]
                    ],
                    "overlapping_files": [
                        redact_public_text(item, limit=180)
                        for item in shared_files[:_CHANGE_WINDOW_LIMIT]
                    ],
                    "overlapping_symbols": [
                        redact_public_text(item, limit=180)
                        for item in shared_helpers[:_CHANGE_WINDOW_LIMIT]
                    ],
                    "pending_base_pr": bool(peer.pending_base),
                    "pending_base_overlap": bool(pending_overlap),
                    "same_scope_duplicate": bool(
                        peer.is_open and target.primary_paths and target.primary_paths == peer.primary_paths
                    ),
                }
            )
        if peers:
            peers.sort(key=lambda row: int(str(row["number"])))
            overlaps[(target.repository, target.number)] = peers
    return overlaps


def helper_enrichment_candidate_keys(
    pull_requests: Sequence[Mapping[str, object]],
    *,
    default_repository: str | None,
    code_suffixes: Sequence[str],
    recent_closed_window_hours: float | None = RECENT_CLOSED_PR_WINDOW_HOURS,
    reference_time: datetime | None = None,
) -> set[tuple[str, int]]:
    """Rows needing helper enrichment because an eligible module/file peer overlaps."""
    suffixes = tuple(suffix.lower() for suffix in code_suffixes if suffix)
    entries = [
        entry
        for entry in _overlap_entries(
            pull_requests,
            default_repository=default_repository,
            recent_closed_window_hours=recent_closed_window_hours,
            now=reference_time or datetime.now(timezone.utc),
        )
        if any(path.lower().endswith(suffixes) for path in entry.paths)
    ]
    keys: set[tuple[str, int]] = set()
    for index, left in enumerate(entries):
        for right in entries[index + 1 :]:
            if left.repository != right.repository or left.number == right.number:
                continue
            if not (left.is_open or right.is_open):
                continue
            if left.is_open and right.is_open:
                candidate = bool(left.modules & right.modules or left.paths & right.paths)
            else:
                candidate = bool(left.paths & right.paths)
            if not candidate:
                continue
            keys.add((left.repository, left.number))
            keys.add((right.repository, right.number))
    return keys


def select_helper_enrichment_rows(
    rows: Sequence[_Row],
    *,
    candidate_keys: set[tuple[str, int]],
    default_repository: str | None,
) -> list[_Row]:
    """Pick candidate rows still missing changed-helper facts after the list scan."""
    selected: list[_Row] = []
    for row in rows:
        number = row.get("number")
        repository = str(row.get("repository") or default_repository or "").strip().casefold()
        if not isinstance(number, int) or (repository, number) not in candidate_keys:
            continue
        if row.get("_changed_helpers_complete") is True:
            continue
        files = as_list(row.get("files"))
        if not files or changed_helpers(row):
            continue
        if any(
            isinstance(item, Mapping)
            and isinstance(item.get("patch") or item.get("diff"), str)
            for item in files
        ):
            continue
        selected.append(row)
    return selected


def split_recent_closed_peers_by_complete_files(
    rows: Sequence[_Row],
) -> tuple[list[_Row], list[_Row]]:
    """Split recent peers into complete GraphQL file lists and REST fallback rows."""
    with_files: list[_Row] = []
    without_files: list[_Row] = []
    for row in rows:
        files = row.get("files")
        changed_files = row.get("changedFiles")
        complete = (
            isinstance(files, list)
            and bool(files)
            and (not isinstance(changed_files, int) or changed_files == len(files))
            and all(
                isinstance(item, Mapping)
                and isinstance(item.get("path") or item.get("filename"), str)
                for item in files
            )
        )
        (with_files if complete else without_files).append(row)
    return with_files, without_files


def select_recent_closed_peer_rows(
    rows: object,
    *,
    cutoff: datetime,
    exclude_numbers: set[str],
) -> list[dict[str, object]]:
    """Keep bounded recent closed/merged list rows not already scanned as targets."""
    selected: list[dict[str, object]] = []
    seen: set[str] = set()
    if not isinstance(rows, list):
        return selected
    for row in rows:
        if not isinstance(row, dict) or row.get("isDraft") is True:
            continue
        if str(row.get("state") or "").upper() not in {"CLOSED", "MERGED"}:
            continue
        closed_at = _window_timestamp(row)
        if closed_at is None or closed_at < cutoff:
            continue
        number = str(row.get("number") or row.get("url") or "")
        if number in exclude_numbers or (number and number in seen):
            continue
        if number:
            seen.add(number)
        selected.append(row)
    return selected
