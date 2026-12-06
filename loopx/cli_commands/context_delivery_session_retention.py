"""Session-subdirectory retention, protected-admission witness cache, and storage diagnostics."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat

from ..control_plane.content_digest import BARE_SHA256_PATTERN
from .context_delivery_retention_checkpoint import (
    RETENTION_PROTECTED_CACHE_NAME as RETENTION_PROTECTED_CACHE_NAME,
    _ProtectedWitnessEntry as _ProtectedWitnessEntry,
    cached_entry_still_unsettled as cached_entry_still_unsettled,
    load_protected_witness_cache as load_protected_witness_cache,
    save_protected_witness_cache as save_protected_witness_cache,
)
from .context_delivery_retention_scan import (
    _CONTINUITY_FILENAMES,
    _DECISION_OWNERSHIP_KEYS,
    _MAX_CAPTURE_JSON_BYTES,
    _REF_SCAN_OVERLAP_MIN_BYTES,
    _AdmissionIdentity,
    _CandidateDirectory,
    _JsonObjectReader,
    _MeasuredEntry,
    _candidate_has_unsettled_admission,
    _candidate_is_directly_protected,
    _collect_active_continuity_references,
    _compile_needle_groups,
    _dir_witness,
    _expand_user_safe,
    _extract_admission_identity,
    _inspect_owned_capture_dir,
    _is_reader_filename,
    _measure_candidate_dir,
    _read_regular_json_object,
    _reader_reference_is_valid,
    _resolved_variants,
    _scan_file_for_needle_matches,
    _scan_window_needles,
)

SESSION_EPHEMERAL_PREFIXES: tuple[str, ...] = ("context-", "prepared-", "readiness-")
AUXILIARY_TOP_LEVEL_PREFIXES: tuple[str, ...] = ("manager-context-",)
SESSION_CONTINUITY_MARKERS: tuple[str, ...] = ("session.json", "claim-source.json", "lock")
DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX = 16
DEFAULT_CHECKPOINT_SWEEP_INTERVAL_SECONDS = 30.0


def effective_sweep_interval(
    marker_path: Path, *, checkpoint_name: str, elapsed: float,
    min_sweep_interval_seconds: float, uid: int | None,
) -> float:
    """Shorten sweep interval to 30s when an active 0600 refscan checkpoint is draining."""
    if (
        min_sweep_interval_seconds <= DEFAULT_CHECKPOINT_SWEEP_INTERVAL_SECONDS
        or elapsed < DEFAULT_CHECKPOINT_SWEEP_INTERVAL_SECONDS
    ):
        return min_sweep_interval_seconds
    try:
        ck_stat = os.lstat(marker_path.parent / checkpoint_name)
        if (
            not stat.S_ISLNK(ck_stat.st_mode)
            and stat.S_ISREG(ck_stat.st_mode)
            and (uid is None or ck_stat.st_uid == uid)
            and (ck_stat.st_mode & 0o077) == 0
        ):
            return DEFAULT_CHECKPOINT_SWEEP_INTERVAL_SECONDS
    except OSError:
        pass
    return min_sweep_interval_seconds


def maybe_prune_for_capture_location(
    location: Path,
    *,
    runtime_root: Path | None = None,
) -> None:
    """Best-effort pre-allocation sweep resolving session hash subdirs back to ``context-delivery``."""
    from .context_delivery_retention import maybe_prune_context_delivery_root

    try:
        resolved = location.expanduser().absolute()
        if (
            BARE_SHA256_PATTERN.fullmatch(resolved.name) is not None
            and resolved.parent.name == "context-delivery"
        ):
            prune_root = resolved.parent
        else:
            prune_root = resolved
        inferred_runtime = runtime_root
        if inferred_runtime is None and prune_root.name == "context-delivery":
            inferred_runtime = prune_root.parent
        maybe_prune_context_delivery_root(prune_root, runtime_root=inferred_runtime)
    except Exception:  # noqa: BLE001 - best-effort pre-allocation pruning never blocks IO.
        pass


def _empty_candidate_dir(
    *, mtime: float, mtime_ns: int, name: str, path: Path, prefix: str,
) -> _CandidateDirectory:
    return _CandidateDirectory(
        mtime=mtime, mtime_ns=mtime_ns, name=name, path=path, prefix=prefix,
        data_digests=frozenset(), reader_digests=frozenset(), admissions=(),
        referenced_names=frozenset(), referenced_digests=frozenset(), byte_size=0,
    )


def _matching_session_child_prefix(name: str) -> str | None:
    return next((p for p in SESSION_EPHEMERAL_PREFIXES if name.startswith(p)), None)


def _is_verified_native_session_dir(session_dir: Path, *, uid: int | None) -> bool:
    if BARE_SHA256_PATTERN.fullmatch(session_dir.name) is None:
        return False
    try:
        info = os.lstat(session_dir)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        return False
    if uid is not None and info.st_uid != uid:
        return False
    for marker in SESSION_CONTINUITY_MARKERS:
        marker_path = session_dir / marker
        try:
            m_stat = os.lstat(marker_path)
        except FileNotFoundError:
            continue
        except OSError:
            return False
        if (
            not stat.S_ISLNK(m_stat.st_mode)
            and stat.S_ISREG(m_stat.st_mode)
            and (uid is None or m_stat.st_uid == uid)
        ):
            return True
    return False


_SESSION_HEX64_TOKEN_RE = re.compile(r"(?:^|[:=])([0-9a-fA-F]{64})$")


def _extract_session_child_names_from_json(
    value: object, *, abs_session: Path, resolved_session: Path,
) -> tuple[set[str], set[str]]:
    """Extract child ephemeral subdir names and SHA-256 digests referenced in session JSON."""
    names: set[str] = set()
    digests: set[str] = set()
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            stack.extend(current.values())
        elif isinstance(current, (list, tuple)):
            stack.extend(current)
        elif isinstance(current, str):
            text = current.strip()
            if not text:
                continue
            if (m_direct := _SESSION_HEX64_TOKEN_RE.search(text)) is not None:
                digests.add(m_direct.group(1).lower())
                continue
            tokens = [text]
            if any(sep in text for sep in (" ", "\t", "\n")):
                try:
                    tokens = shlex.split(text)
                except ValueError:
                    tokens = text.split()
            for tok in tokens:
                if (m_tok := _SESSION_HEX64_TOKEN_RE.search(tok)) is not None:
                    digests.add(m_tok.group(1).lower())
                    continue
                expanded = _expand_user_safe(tok)
                if expanded is None:
                    continue
                candidates = [expanded]
                try:
                    candidates.append(expanded.resolve(strict=False))
                except (OSError, RuntimeError, ValueError):
                    pass
                for cand in candidates:
                    for base in (resolved_session, abs_session):
                        try:
                            rel = cand.relative_to(base)
                        except ValueError:
                            continue
                        if rel.parts and _matching_session_child_prefix(rel.parts[0]) is not None:
                            names.add(rel.parts[0])
    return names, digests


def _inspect_decision_leaf_dir(
    leaf_dir: Path, *, container_path: Path, name: str, prefix: str,
    mtime: float, mtime_ns: int, uid: int | None, abs_session: Path,
    resolved_session: Path, max_inspect_bytes: int, read_json: _JsonObjectReader,
) -> tuple[_CandidateDirectory | None, int]:
    """Inspect a ``readiness-*`` or ``prepared-*/ready`` leaf directory."""
    entries_out: list[_MeasuredEntry] = []
    total_bytes = 0
    try:
        with os.scandir(leaf_dir) as entries:
            for entry in entries:
                ename = entry.name
                if ename == "lock":
                    if entry.is_symlink():
                        return None, 0
                    lst = entry.stat(follow_symlinks=False)
                    if (
                        stat.S_ISLNK(lst.st_mode)
                        or not stat.S_ISREG(lst.st_mode)
                        or (uid is not None and lst.st_uid != uid)
                        or lst.st_size > 4096
                    ):
                        return None, 0
                    continue
                is_data = ename == "decision.json"
                is_reader = _is_reader_filename(ename)
                if not is_data and not is_reader:
                    return None, 0
                if entry.is_symlink():
                    return None, 0
                est = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(est.st_mode) or not stat.S_ISREG(est.st_mode):
                    return None, 0
                if uid is not None and est.st_uid != uid:
                    return None, 0
                if est.st_size <= 0 or est.st_size > _MAX_CAPTURE_JSON_BYTES:
                    return None, 0
                total_bytes += est.st_size
                entries_out.append(
                    _MeasuredEntry(
                        name=ename, path=Path(entry.path), is_reader=is_reader,
                        size=est.st_size, mtime_ns=est.st_mtime_ns,
                    )
                )
    except OSError:
        return None, 0

    # Empty aborted staging directory (`prepared-xxx/ready` or `readiness-xxx` with 0 files).
    if not entries_out:
        return _empty_candidate_dir(
            mtime=mtime, mtime_ns=mtime_ns, name=name, path=container_path, prefix=prefix,
        ), 0

    if total_bytes > max_inspect_bytes:
        return None, total_bytes
    try:
        leaf_resolved = leaf_dir.resolve(strict=True)
    except (OSError, RuntimeError):
        return None, total_bytes

    has_decision = False
    has_decision_keys = False
    reader_digests: set[str] = set()
    reader_meta: list[tuple[bool, object, object]] = []
    data_digests: set[str] = set()
    admissions: list[_AdmissionIdentity] = []
    ref_names: set[str] = set()
    ref_digests: set[str] = set()

    for item in entries_out:
        loaded = read_json(item.path, uid=uid)
        if loaded is None:
            return None, total_bytes
        parsed, raw = loaded
        extract_src = (
            {k: v for k, v in parsed.items() if k not in ("schema_version", "path", "sha256")}
            if item.is_reader else parsed
        )
        c_names, c_digests = _extract_session_child_names_from_json(
            extract_src, abs_session=abs_session, resolved_session=resolved_session
        )
        ref_names.update(c_names)
        ref_digests.update(c_digests)
        if item.is_reader:
            reader_digests.add(hashlib.sha256(raw).hexdigest())
            sha = parsed.get("sha256")
            if isinstance(sha, str) and BARE_SHA256_PATTERN.fullmatch(sha.lower()) is not None:
                reader_digests.add(sha.lower())
            reader_meta.append(
                (
                    parsed.get("schema_version") == "context_capture_read_reference_v1",
                    parsed.get("sha256"), parsed.get("path"),
                )
            )
        else:
            has_decision = True
            has_decision_keys = any(k in parsed for k in _DECISION_OWNERSHIP_KEYS)
            data_digests.add(hashlib.sha256(raw).hexdigest())
            adm = _extract_admission_identity(parsed)
            if adm is not None:
                admissions.append(adm)

    if not has_decision or not (has_decision_keys or bool(reader_meta)):
        return None, total_bytes
    for valid_schema, digest_val, raw_target in reader_meta:
        stub: dict[str, object] = {
            "schema_version": "context_capture_read_reference_v1" if valid_schema else "",
            "sha256": digest_val,
            "path": raw_target,
        }
        if not _reader_reference_is_valid(
            stub, candidate_resolved=leaf_resolved, data_filenames=frozenset({"decision.json"})
        ):
            return None, total_bytes

    return _CandidateDirectory(
        mtime=mtime, mtime_ns=mtime_ns, name=name, path=container_path, prefix=prefix,
        data_digests=frozenset(data_digests), reader_digests=frozenset(reader_digests),
        admissions=tuple(admissions), referenced_names=frozenset(ref_names),
        referenced_digests=frozenset(ref_digests), byte_size=total_bytes,
    ), total_bytes


def _inspect_session_child_dir(
    child_path: Path, *, name: str, prefix: str, mtime: float, mtime_ns: int,
    uid: int | None, abs_session: Path, resolved_session: Path,
    max_inspect_bytes: int, read_json: _JsonObjectReader,
) -> tuple[_CandidateDirectory | None, int]:
    if prefix == "context-":
        measured = _measure_candidate_dir(child_path, uid=uid)
        if measured is None:
            return None, 0
        entries, dir_bytes, _ = measured
        if dir_bytes > max_inspect_bytes:
            return None, dir_bytes
        owned = _inspect_owned_capture_dir(
            child_path, name=name, prefix=prefix, mtime=mtime, mtime_ns=mtime_ns,
            uid=uid, abs_root=abs_session, resolved_root=resolved_session,
            measured=(entries, dir_bytes), read_json=read_json,
        )
        return owned, dir_bytes

    if prefix == "readiness-":
        return _inspect_decision_leaf_dir(
            child_path, container_path=child_path, name=name, prefix=prefix,
            mtime=mtime, mtime_ns=mtime_ns, uid=uid, abs_session=abs_session,
            resolved_session=resolved_session, max_inspect_bytes=max_inspect_bytes,
            read_json=read_json,
        )

    if prefix == "prepared-":
        # Must be either empty `prepared-*` or contain exclusively non-symlink `ready` subdir.
        sub_entries: list[os.DirEntry[str]] = []
        try:
            with os.scandir(child_path) as it:
                for entry in it:
                    sub_entries.append(entry)
                    if len(sub_entries) > 1:
                        return None, 0
        except OSError:
            return None, 0
        if not sub_entries:
            return _empty_candidate_dir(
                mtime=mtime, mtime_ns=mtime_ns, name=name, path=child_path, prefix=prefix,
            ), 0
        only = sub_entries[0]
        try:
            if only.name != "ready" or only.is_symlink():
                return None, 0
            r_stat = only.stat(follow_symlinks=False)
        except OSError:
            return None, 0
        if stat.S_ISLNK(r_stat.st_mode) or not stat.S_ISDIR(r_stat.st_mode) or (uid is not None and r_stat.st_uid != uid):
            return None, 0
        return _inspect_decision_leaf_dir(
            Path(only.path), container_path=child_path, name=name, prefix=prefix,
            mtime=mtime, mtime_ns=mtime_ns, uid=uid, abs_session=abs_session,
            resolved_session=resolved_session, max_inspect_bytes=max_inspect_bytes,
            read_json=read_json,
        )

    return None, 0


def _session_child_witness(
    child_path: Path, *, prefix: str, mtime_ns: int, uid: int | None
) -> tuple[int, int, int, int] | None:
    target = child_path
    if prefix == "prepared-":
        try:
            subs = list(os.scandir(child_path))
        except OSError:
            return None
        if not subs:
            return (mtime_ns, 0, 0, mtime_ns)
        if len(subs) != 1 or subs[0].name != "ready" or subs[0].is_symlink():
            return None
        target = Path(subs[0].path)
    measured_entries: list[_MeasuredEntry] = []
    total_bytes = 0
    max_file_mtime_ns = 0
    try:
        with os.scandir(target) as it:
            for entry in it:
                if entry.is_symlink():
                    return None
                est = entry.stat(follow_symlinks=False)
                if stat.S_ISLNK(est.st_mode) or not stat.S_ISREG(est.st_mode):
                    return None
                if uid is not None and est.st_uid != uid:
                    return None
                total_bytes += est.st_size
                if est.st_mtime_ns > max_file_mtime_ns:
                    max_file_mtime_ns = est.st_mtime_ns
                measured_entries.append(
                    _MeasuredEntry(
                        name=entry.name, path=Path(entry.path),
                        is_reader=False, size=est.st_size, mtime_ns=est.st_mtime_ns,
                    )
                )
    except OSError:
        return None
    return _dir_witness(mtime_ns, measured_entries, total_bytes, max_file_mtime_ns)


@dataclass(frozen=True, slots=True)
class _PrecollectedContinuity:
    active_refs: frozenset[str]
    active_digests: frozenset[str]
    per_session_refs: Mapping[Path, tuple[frozenset[str], frozenset[str]]]


def collect_sweep_continuity_state(
    non_ephemeral_dirs: list[Path], *, uid: int | None, abs_root: Path, resolved_root: Path,
    max_scan_bytes: int, read_json: _JsonObjectReader = _read_regular_json_object,
) -> tuple[_PrecollectedContinuity, int] | None:
    """Read active continuity JSONs once under byte budget for both top-level and session sweeps."""
    per_session_mut: dict[Path, tuple[set[str], set[str]]] = {}

    def _on_dir_json(subdir: Path, parsed: dict[str, object]) -> None:
        if BARE_SHA256_PATTERN.fullmatch(subdir.name) is None:
            return
        abs_sess, res_sess = _resolved_variants(subdir)
        c_names, c_digests = _extract_session_child_names_from_json(
            parsed, abs_session=abs_sess, resolved_session=res_sess
        )
        prev = per_session_mut.get(subdir)
        if prev is None:
            per_session_mut[subdir] = (c_names, c_digests)
        else:
            prev[0].update(c_names)
            prev[1].update(c_digests)

    cont = _collect_active_continuity_references(
        non_ephemeral_dirs, uid=uid, abs_root=abs_root, resolved_root=resolved_root,
        max_scan_bytes=max_scan_bytes, read_json=read_json, on_dir_json=_on_dir_json,
    )
    if cont is None:
        return None
    active_refs, active_digests, bytes_used = cont
    frozen = {k: (frozenset(v[0]), frozenset(v[1])) for k, v in per_session_mut.items()}
    return _PrecollectedContinuity(frozenset(active_refs), frozenset(active_digests), frozen), bytes_used


def _scan_surviving_reader_file(
    fpath: Path, *, curr_dir: Path, sibling_names: frozenset[str],
    active_needles: tuple[bytes, ...], uid: int | None,
    expected_size: int, budget_remaining: int, matched_out: set[bytes],
    read_json: _JsonObjectReader,
) -> tuple[bool, int]:
    """Scan a surviving `.reader.json`, ignoring its self-target digest when pointing inside curr_dir."""
    if expected_size > budget_remaining or budget_remaining < 0:
        return False, 0
    loaded = read_json(fpath, uid=uid, max_bytes=min(_MAX_CAPTURE_JSON_BYTES, budget_remaining))
    if loaded is None:
        return False, 0
    parsed, raw = loaded
    used = len(raw)
    if used > budget_remaining:
        return False, used
    try:
        curr_resolved = curr_dir.resolve(strict=True)
    except (OSError, RuntimeError):
        return False, used
    if _reader_reference_is_valid(parsed, candidate_resolved=curr_resolved, data_filenames=sibling_names):
        extra = {k: v for k, v in parsed.items() if k not in ("schema_version", "path", "sha256")}
        if not extra:
            return True, used
        buf = json.dumps(extra, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    else:
        buf = raw
    groups, hex_set, hex_buckets, other = _compile_needle_groups(active_needles)
    _scan_window_needles(buf, groups, hex_set, hex_buckets, other, matched_out)
    return True, used


def _scan_surviving_sibling_tree_for_needles(
    surviving_paths: Sequence[Path], *, pending_needles: tuple[bytes, ...],
    uid: int | None, budget_remaining: int, read_json: _JsonObjectReader = _read_regular_json_object,
) -> tuple[bool, set[bytes], int]:
    """Stream regular files under surviving directories for candidate names and SHA-256 digests."""
    if not pending_needles or not surviving_paths:
        return True, set(), 0
    if budget_remaining < 0:
        return False, set(), 0

    matched_bytes: set[bytes] = set()
    bytes_used = 0

    for spath in surviving_paths:
        active_needles = tuple(n for n in pending_needles if n not in matched_bytes)
        if not active_needles:
            break
        dir_stack: list[tuple[Path, int]] = [(spath, 0)]
        while dir_stack:
            curr_dir, depth = dir_stack.pop()
            if depth > 8:
                return False, set(), bytes_used
            try:
                with os.scandir(curr_dir) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError:
                return False, set(), bytes_used
            subdirs: list[tuple[Path, int]] = []
            reg_names = frozenset(e.name for e in entries if not _is_reader_filename(e.name))
            for entry in entries:
                try:
                    if entry.is_symlink():
                        continue
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    return False, set(), bytes_used
                if stat.S_ISLNK(est.st_mode):
                    continue
                if uid is not None and est.st_uid != uid:
                    return False, set(), bytes_used
                if stat.S_ISDIR(est.st_mode):
                    subdirs.append((Path(entry.path), depth + 1))
                    continue
                if not stat.S_ISREG(est.st_mode):
                    return False, set(), bytes_used
                if est.st_size <= 0:
                    continue
                if est.st_size > _MAX_CAPTURE_JSON_BYTES:
                    return False, set(), bytes_used
                active_needles = tuple(n for n in active_needles if n not in matched_bytes)
                if not active_needles:
                    subdirs.clear()
                    dir_stack.clear()
                    break
                rem = budget_remaining - bytes_used
                fpath = Path(entry.path)
                if _is_reader_filename(entry.name):
                    ok_rdr, used = _scan_surviving_reader_file(
                        fpath, curr_dir=curr_dir, sibling_names=reg_names,
                        active_needles=active_needles, uid=uid, expected_size=est.st_size,
                        budget_remaining=rem, matched_out=matched_bytes, read_json=read_json,
                    )
                    bytes_used += used
                    if not ok_rdr or bytes_used > budget_remaining:
                        return False, set(), bytes_used
                    continue
                overlap = max(_REF_SCAN_OVERLAP_MIN_BYTES, max(len(n) for n in active_needles) - 1)
                status, used = _scan_file_for_needle_matches(
                    fpath, needles=active_needles, overlap=overlap, uid=uid,
                    expected_size=est.st_size, budget_remaining=rem, matched_out=matched_bytes,
                )
                bytes_used += used
                if status in ("budget_exceeded", "unreadable", "not_capture") or bytes_used > budget_remaining:
                    return False, set(), bytes_used
            for sub in reversed(subdirs):
                dir_stack.append(sub)

    return True, matched_bytes, bytes_used


def _prune_single_session_dir(
    session_dir: Path, *, runtime_root: Path | None, uid: int | None, current_now: float,
    min_age_seconds: float, keep_recent_per_prefix: int, max_delete_remaining: int,
    max_inspect_bytes_remaining: int, max_ref_scan_bytes_remaining: int,
    settlement_cache: dict[tuple[str, str, str, str], bool],
    protected_cache: dict[str, _ProtectedWitnessEntry], read_json: _JsonObjectReader,
    precollected_continuity: tuple[frozenset[str], frozenset[str]] | None = None,
    extra_surviving_roots: Sequence[Path] = (),
) -> tuple[int, int, int, int, int]:
    """Prune expired, unreferenced ``context-*`` / ``prepared-*`` / ``readiness-*`` in one session."""
    if max_delete_remaining <= 0 or max_inspect_bytes_remaining <= 0 or max_ref_scan_bytes_remaining < 0:
        return 0, 0, 0, 0, 0

    by_prefix: dict[str, list[tuple[float, int, str, Path]]] = {p: [] for p in SESSION_EPHEMERAL_PREFIXES}
    try:
        with os.scandir(session_dir) as it:
            for entry in it:
                pfx = _matching_session_child_prefix(entry.name)
                if pfx is None:
                    continue
                try:
                    if entry.is_symlink():
                        continue
                    est = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(est.st_mode) or not stat.S_ISDIR(est.st_mode):
                    continue
                if uid is not None and est.st_uid != uid:
                    continue
                by_prefix[pfx].append((est.st_mtime, est.st_mtime_ns, entry.name, Path(entry.path)))
    except OSError:
        return 0, 0, 0, 0, 0

    total_ephemeral = sum(len(rows) for rows in by_prefix.values())
    keep_floor = min(keep_recent_per_prefix, DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX)
    cutoff = current_now - min_age_seconds
    sess_prefix = f"{session_dir.name}/"
    if not any(len(rows) > keep_floor and any(r[0] <= cutoff for r in rows) for rows in by_prefix.values()):
        for k in [k for k in protected_cache if k.startswith(sess_prefix)]:
            protected_cache.pop(k, None)
        return total_ephemeral, 0, 0, 0, 0

    abs_session, resolved_session = _resolved_variants(session_dir)
    ref_scan_used = 0
    if precollected_continuity is not None:
        protected_names: set[str] = set(precollected_continuity[0])
        active_digests: set[str] = {d.lower() for d in precollected_continuity[1]}
    else:
        protected_names, active_digests = set(), set()
        for fn in _CONTINUITY_FILENAMES:
            cpath = session_dir / fn
            try:
                cst = os.lstat(cpath)
            except FileNotFoundError:
                continue
            except OSError:
                return 0, 0, 0, 0, ref_scan_used
            if (
                stat.S_ISLNK(cst.st_mode) or not stat.S_ISREG(cst.st_mode)
                or (uid is not None and cst.st_uid != uid)
                or cst.st_size <= 0 or cst.st_size > _MAX_CAPTURE_JSON_BYTES
            ):
                return 0, 0, 0, 0, ref_scan_used
            if ref_scan_used + cst.st_size > max_ref_scan_bytes_remaining:
                return total_ephemeral, 0, 0, 0, ref_scan_used
            loaded = read_json(
                cpath, uid=uid,
                max_bytes=min(_MAX_CAPTURE_JSON_BYTES, max_ref_scan_bytes_remaining - ref_scan_used),
            )
            if loaded is None:
                return 0, 0, 0, 0, ref_scan_used
            parsed, raw = loaded
            ref_scan_used += len(raw)
            f_names, f_digests = _extract_session_child_names_from_json(
                parsed, abs_session=abs_session, resolved_session=resolved_session,
            )
            protected_names.update(f_names)
            active_digests.update(f_digests)

    aged: list[tuple[float, int, str, Path, str]] = []
    surviving_paths: list[Path] = []
    for pfx in SESSION_EPHEMERAL_PREFIXES:
        rows = by_prefix[pfx]
        unprot = [r for r in rows if r[2] not in protected_names]
        surviving_paths.extend(r[3] for r in rows if r[2] in protected_names)
        unprot.sort(key=lambda r: (r[0], r[2]))
        excess = len(unprot) - keep_floor
        if excess <= 0:
            surviving_paths.extend(r[3] for r in unprot)
            continue
        for r in unprot[:excess]:
            if r[0] <= cutoff:
                aged.append((*r, pfx))
            else:
                surviving_paths.append(r[3])
        surviving_paths.extend(r[3] for r in unprot[excess:])

    aged_names = {r[2] for r in aged}
    for k in [k for k in protected_cache if k.startswith(sess_prefix)]:
        if k[len(sess_prefix) :] not in aged_names:
            protected_cache.pop(k, None)

    if not aged:
        return total_ephemeral, 0, 0, 0, ref_scan_used
    aged.sort(key=lambda r: (r[0], r[2]))

    inspected_bytes = 0
    skipped_for_budget = 0
    candidates: list[_CandidateDirectory] = []
    for idx, (mtime, mtime_ns, cname, cpath, pfx) in enumerate(aged):
        rem_ref = max_ref_scan_bytes_remaining - ref_scan_used
        if len(candidates) >= max_delete_remaining or inspected_bytes >= max_inspect_bytes_remaining or rem_ref <= 0:
            surviving_paths.extend(r[3] for r in aged[idx:])
            break
        cache_key = f"{sess_prefix}{cname}"
        witness = _session_child_witness(cpath, prefix=pfx, mtime_ns=mtime_ns, uid=uid)
        if witness is not None:
            cached = protected_cache.get(cache_key)
            if cached is not None and cached.witness == witness:
                if cached_entry_still_unsettled(
                    cached, runtime_root=runtime_root, settlement_cache=settlement_cache
                ):
                    protected_names.add(cname)
                    surviving_paths.append(cpath)
                    continue
                protected_cache.pop(cache_key, None)
        rem_budget = min(max_inspect_bytes_remaining - inspected_bytes, rem_ref)
        owned, used_bytes = _inspect_session_child_dir(
            cpath, name=cname, prefix=pfx, mtime=mtime, mtime_ns=mtime_ns, uid=uid,
            abs_session=abs_session, resolved_session=resolved_session,
            max_inspect_bytes=rem_budget, read_json=read_json,
        )
        if owned is None:
            if used_bytes > rem_budget:
                if skipped_for_budget < 64:
                    skipped_for_budget += 1
                    surviving_paths.append(cpath)
                    continue
                surviving_paths.extend(r[3] for r in aged[idx:])
                break
            protected_cache.pop(cache_key, None)
            surviving_paths.append(cpath)
            continue
        charged = min(used_bytes, rem_budget)
        inspected_bytes += charged
        ref_scan_used += charged
        if _candidate_is_directly_protected(
            owned, protected=protected_names, active_digests=active_digests,
            runtime_root=runtime_root, settlement_cache=settlement_cache,
        ):
            protected_names.add(cname)
            surviving_paths.append(cpath)
            if witness is not None and owned.admissions and cached_entry_still_unsettled(
                _ProtectedWitnessEntry(witness=witness, admissions=owned.admissions),
                runtime_root=runtime_root, settlement_cache=settlement_cache,
            ):
                protected_cache[cache_key] = _ProtectedWitnessEntry(
                    witness=witness, admissions=owned.admissions
                )
            continue
        protected_cache.pop(cache_key, None)
        candidates.append(owned)

    if not candidates:
        return total_ephemeral, 0, 0, inspected_bytes, ref_scan_used

    cand_by_name = {c.name: c for c in candidates}
    digest_to_cands: dict[str, set[str]] = {}
    for cand in candidates:
        for dig in cand.data_digests | cand.reader_digests:
            digest_to_cands.setdefault(dig.lower(), set()).add(cand.name)
    protected_digests = set(active_digests)

    def _propagate_closure() -> list[Path]:
        added: list[Path] = []
        changed = True
        while changed:
            changed = False
            for cand in candidates:
                c_refs = {d.lower() for d in cand.referenced_digests}
                if cand.name in protected_names:
                    if not (c_refs <= protected_digests):
                        protected_digests.update(c_refs)
                        changed = True
                    for rname in cand.referenced_names:
                        if rname in cand_by_name and rname not in protected_names:
                            protected_names.add(rname)
                            added.append(cand_by_name[rname].path)
                            changed = True
                elif {d.lower() for d in (cand.data_digests | cand.reader_digests)} & protected_digests:
                    protected_names.add(cand.name)
                    added.append(cand.path)
                    protected_digests.update(c_refs)
                    changed = True
        return added

    scanned_roots: set[Path] = set()
    pending_roots: list[Path] = [*surviving_paths, *extra_surviving_roots, *_propagate_closure()]
    while pending_roots:
        batch = [p for p in pending_roots if p not in scanned_roots]
        scanned_roots.update(batch)
        pending_roots = []
        unprot_cands = [c for c in candidates if c.name not in protected_names]
        if not unprot_cands or not batch:
            break
        name_bytes_map = {c.name.encode("utf-8"): c.name for c in unprot_cands}
        dig_bytes_map = {
            d.lower().encode("ascii"): d.lower()
            for c in unprot_cands
            for d in (c.data_digests | c.reader_digests)
        }
        needles = tuple(sorted(set(name_bytes_map) | set(dig_bytes_map)))
        scan_ok, matched_raw, scan_bytes = _scan_surviving_sibling_tree_for_needles(
            batch, pending_needles=needles, uid=uid,
            budget_remaining=max_ref_scan_bytes_remaining - ref_scan_used,
            read_json=read_json,
        )
        ref_scan_used += scan_bytes
        if not scan_ok:
            return total_ephemeral, 0, 0, inspected_bytes, ref_scan_used
        for hit_b in matched_raw:
            if (m_name := name_bytes_map.get(hit_b)) is not None and m_name not in protected_names:
                protected_names.add(m_name)
                pending_roots.append(cand_by_name[m_name].path)
            if (m_dig := dig_bytes_map.get(hit_b)) is not None:
                protected_digests.add(m_dig)
                for cname in digest_to_cands.get(m_dig, ()):
                    if cname not in protected_names:
                        protected_names.add(cname)
                        pending_roots.append(cand_by_name[cname].path)
        pending_roots.extend(_propagate_closure())

    deleted = 0
    failed = 0
    for cand in candidates:
        if cand.name in protected_names:
            continue
        try:
            st = os.lstat(cand.path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                continue
            if uid is not None and st.st_uid != uid:
                continue
            shutil.rmtree(cand.path)
            deleted += 1
        except FileNotFoundError:
            continue
        except OSError:
            failed += 1
    return total_ephemeral, deleted, failed, inspected_bytes, ref_scan_used


def prune_session_and_auxiliary_captures(
    non_ephemeral_dirs: list[Path], *, root: Path, runtime_root: Path | None, uid: int | None,
    current_now: float, min_age_seconds: float, keep_recent_per_prefix: int,
    max_delete_remaining: int, max_inspect_bytes_remaining: int, max_ref_scan_bytes_remaining: int,
    caller_protected_names: frozenset[str] = frozenset(),
    precollected_continuity: _PrecollectedContinuity | None = None,
    surviving_top_dirs: Sequence[Path] = (),
    settlement_cache: dict[tuple[str, str, str, str], bool],
    read_json: _JsonObjectReader = _read_regular_json_object,
) -> tuple[int, int, int]:
    """Prune nested session ephemeral dirs and ``manager-context-*`` captures within remaining budgets."""
    if max_delete_remaining <= 0 or max_inspect_bytes_remaining <= 0 or max_ref_scan_bytes_remaining <= 0:
        return 0, 0, 0
    del_rem, bytes_rem, ref_scan_rem = max_delete_remaining, max_inspect_bytes_remaining, max_ref_scan_bytes_remaining
    total_scanned = total_deleted = total_failed = 0
    protected_cache = load_protected_witness_cache(root, uid=uid, read_json=read_json)

    abs_root, resolved_root = _resolved_variants(root)
    manager_dirs: list[tuple[float, int, str, Path]] = []
    session_dirs: list[Path] = []

    for directory in non_ephemeral_dirs:
        dname = directory.name
        if any(dname.startswith(p) for p in AUXILIARY_TOP_LEVEL_PREFIXES):
            try:
                dst = os.lstat(directory)
            except OSError:
                continue
            if not stat.S_ISLNK(dst.st_mode) and stat.S_ISDIR(dst.st_mode) and (uid is None or dst.st_uid == uid):
                manager_dirs.append((dst.st_mtime, dst.st_mtime_ns, dname, directory))
            continue
        if _is_verified_native_session_dir(directory, uid=uid):
            session_dirs.append(directory)

    cutoff = current_now - min_age_seconds
    unprot_manager = [r for r in manager_dirs if r[2] not in caller_protected_names]
    unprot_manager.sort(key=lambda r: (r[0], r[2]))
    manager_excess = len(unprot_manager) - keep_recent_per_prefix
    has_aged_manager = manager_excess > 0 and any(r[0] <= cutoff for r in unprot_manager[:manager_excess])

    continuity_state = precollected_continuity
    if continuity_state is None and has_aged_manager:
        collected_cont = collect_sweep_continuity_state(
            non_ephemeral_dirs, uid=uid, abs_root=abs_root, resolved_root=resolved_root,
            max_scan_bytes=ref_scan_rem, read_json=read_json,
        )
        if collected_cont is None:
            return 0, 0, 0
        continuity_state, cont_bytes = collected_cont
        ref_scan_rem -= cont_bytes

    extra_surviving_roots = (
        [p for p in surviving_top_dirs if _measure_candidate_dir(p, uid=uid) is not None]
        if session_dirs and surviving_top_dirs else []
    )
    for directory in session_dirs:
        if del_rem <= 0 or bytes_rem <= 0 or ref_scan_rem <= 0:
            break
        if continuity_state is not None:
            s_names, s_digs = continuity_state.per_session_refs.get(directory, (frozenset(), frozenset()))
            sess_pre: tuple[frozenset[str], frozenset[str]] | None = (s_names, s_digs | continuity_state.active_digests)
        else:
            sess_pre = None
        scanned, deleted, failed, used_bytes, used_ref_bytes = _prune_single_session_dir(
            directory, runtime_root=runtime_root, uid=uid, current_now=current_now,
            min_age_seconds=min_age_seconds, keep_recent_per_prefix=keep_recent_per_prefix,
            max_delete_remaining=del_rem, max_inspect_bytes_remaining=bytes_rem,
            max_ref_scan_bytes_remaining=ref_scan_rem,
            settlement_cache=settlement_cache, protected_cache=protected_cache,
            read_json=read_json, precollected_continuity=sess_pre,
            extra_surviving_roots=extra_surviving_roots,
        )
        total_scanned += scanned
        total_deleted += deleted
        total_failed += failed
        del_rem -= deleted
        bytes_rem -= used_bytes
        ref_scan_rem -= used_ref_bytes

    save_protected_witness_cache(root, uid=uid, entries=protected_cache)

    if manager_dirs:
        total_scanned += len(manager_dirs)
    if has_aged_manager and del_rem > 0 and bytes_rem > 0 and continuity_state is not None:
        active_digests = set(continuity_state.active_digests)
        active_refs = continuity_state.active_refs
        for mtime, mtime_ns, mname, mpath in unprot_manager[:manager_excess]:
            if del_rem <= 0 or bytes_rem <= 0:
                break
            if mtime > cutoff or mname in active_refs:
                continue
            measured = _measure_candidate_dir(mpath, uid=uid)
            if measured is None:
                continue
            entries, mbytes, _ = measured
            if mbytes > bytes_rem:
                continue
            bytes_rem -= mbytes
            owned = _inspect_owned_capture_dir(
                mpath, name=mname, prefix="context-", mtime=mtime, mtime_ns=mtime_ns,
                uid=uid, abs_root=abs_root, resolved_root=resolved_root,
                measured=(entries, mbytes), read_json=read_json,
            )
            if owned is None:
                continue
            if (
                bool(owned.data_digests & active_digests)
                or bool(owned.reader_digests & active_digests)
                or _candidate_has_unsettled_admission(
                    owned, runtime_root=runtime_root, settlement_cache=settlement_cache
                )
            ):
                continue
            try:
                shutil.rmtree(mpath)
                total_deleted += 1
                del_rem -= 1
            except FileNotFoundError:
                continue
            except OSError:
                total_failed += 1

    return total_scanned, total_deleted, total_failed


def run_auxiliary_prune_after_top_sweep(
    non_ephemeral_dirs: list[Path], *, root: Path, runtime_root: Path | None, uid: int | None,
    current_now: float, min_age_seconds: float, keep_recent_per_prefix: int,
    deleted_so_far: int, effective_max_delete: int, effective_max_inspect_bytes: int,
    ref_scan_bytes_remaining: int, caller_protected_names: frozenset[str] = frozenset(),
    precollected_continuity: _PrecollectedContinuity | None = None,
    surviving_top_dirs: Sequence[Path] = (),
    read_json: _JsonObjectReader = _read_regular_json_object,
) -> tuple[int, int, int]:
    if (
        not non_ephemeral_dirs or deleted_so_far >= effective_max_delete
        or effective_max_inspect_bytes <= 0 or ref_scan_bytes_remaining <= 0
    ):
        return 0, 0, 0
    from .context_delivery_retention_checkpoint import _load_refscan_checkpoint

    if precollected_continuity is None:
        ckpt, ckpt_fail_closed = _load_refscan_checkpoint(root, uid=uid, read_json=read_json)
        if ckpt_fail_closed or ckpt is not None:
            return 0, 0, 0
    return prune_session_and_auxiliary_captures(
        non_ephemeral_dirs, root=root, runtime_root=runtime_root, uid=uid,
        current_now=current_now, min_age_seconds=min_age_seconds,
        keep_recent_per_prefix=keep_recent_per_prefix,
        max_delete_remaining=effective_max_delete - deleted_so_far,
        max_inspect_bytes_remaining=max(1024 * 1024, effective_max_inspect_bytes // 2),
        max_ref_scan_bytes_remaining=ref_scan_bytes_remaining,
        caller_protected_names=caller_protected_names,
        precollected_continuity=precollected_continuity,
        surviving_top_dirs=surviving_top_dirs,
        settlement_cache={}, read_json=read_json,
    )
