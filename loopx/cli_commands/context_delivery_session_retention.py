"""Session-subdirectory retention, protected-admission witness cache, and storage diagnostics."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import hashlib
from itertools import chain
import logging
import os
from pathlib import Path
import re
import shlex
import shutil
import stat

from .context_delivery_retention_checkpoint import (
    RETENTION_PROTECTED_CACHE_NAME as RETENTION_PROTECTED_CACHE_NAME,
    _ProtectedWitnessEntry as _ProtectedWitnessEntry,
    _run_unified_cross_dir_closure,
    _scan_surviving_sibling_tree_for_needles,
    cached_entry_still_unsettled as cached_entry_still_unsettled,
    load_protected_witness_cache as load_protected_witness_cache,
    save_protected_witness_cache as save_protected_witness_cache,
)
from .context_delivery_retention_scan import (
    _DECISION_OWNERSHIP_KEYS,
    _MAX_CAPTURE_JSON_BYTES,
    _AdmissionIdentity,
    _CandidateDirectory,
    _JsonObjectReader,
    _MeasuredEntry,
    _candidate_is_directly_protected,
    _collect_active_continuity_references,
    _dir_witness,
    _expand_protected_closure,
    _expand_user_safe,
    _extract_admission_identity,
    _extract_capture_names_and_digests,
    _extract_dir_name_from_path_token,
    _inspect_owned_capture_dir,
    _is_bare_sha256,
    _is_reader_filename,
    _matching_ephemeral_prefix,
    _measure_candidate_dir,
    _read_regular_json_object,
    _reader_reference_is_valid,
    _resolved_variants,
)

SESSION_EPHEMERAL_PREFIXES: tuple[str, ...] = ("context-", "prepared-", "readiness-")
AUXILIARY_TOP_LEVEL_PREFIXES: tuple[str, ...] = ("manager-context-",)
SESSION_CONTINUITY_MARKERS: tuple[str, ...] = ("session.json", "claim-source.json", "lock")
DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX = 16
DEFAULT_CHECKPOINT_SWEEP_INTERVAL_SECONDS = 30.0
_LOG = logging.getLogger(__name__)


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


def protected_context_delivery_names(root: Path, *sources: object) -> frozenset[str]:
    """Derive top-level and session-relative capture entry names under ``root`` from verified inputs."""
    abs_root, resolved_root = _resolved_variants(root)
    names: set[str] = set()
    token_cache: dict[str, str | None] = {}
    for source in sources:
        if source is None:
            continue
        if isinstance(source, (Path, str)):
            text = str(source).strip()
            if not text:
                continue
            found = _extract_dir_name_from_path_token(
                text, abs_root=abs_root, resolved_root=resolved_root, token_cache=token_cache,
            )
            if found is not None:
                names.add(found)
                continue
            expanded = _expand_user_safe(text)
            if expanded is None:
                continue
            variants = [expanded]
            try:
                variants.append(expanded.resolve(strict=False))
            except (OSError, RuntimeError, ValueError):
                pass
            for target in variants:
                for base_root in (resolved_root, abs_root):
                    try:
                        rel = target.relative_to(base_root)
                    except ValueError:
                        continue
                    if rel.parts:
                        names.add(rel.parts[0])
                        if len(rel.parts) >= 2 and _is_bare_sha256(rel.parts[0]):
                            names.add(f"{rel.parts[0]}/{rel.parts[1]}")
        elif isinstance(source, Mapping):
            extracted, _ = _extract_capture_names_and_digests(
                source, abs_root=abs_root, resolved_root=resolved_root, token_cache=token_cache,
            )
            names.update(extracted)
    return frozenset(names)


def maybe_prune_for_capture_location(
    location: Path,
    *,
    runtime_root: Path | None = None,
    protected_names: frozenset[str] | Callable[[], frozenset[str]] = frozenset(),
) -> None:
    """Best-effort pre-allocation sweep resolving session hash subdirs back to ``context-delivery``."""
    from .context_delivery_retention import maybe_prune_context_delivery_root

    try:
        resolved = location.expanduser().absolute()
        if (
            _is_bare_sha256(resolved.name)
            and resolved.parent.name == "context-delivery"
        ):
            prune_root = resolved.parent
        else:
            prune_root = resolved
        inferred_runtime = runtime_root
        if inferred_runtime is None and prune_root.name == "context-delivery":
            inferred_runtime = prune_root.parent
        maybe_prune_context_delivery_root(
            prune_root, runtime_root=inferred_runtime, protected_names=protected_names
        )
    except Exception as exc:  # noqa: BLE001 - best-effort pre-allocation pruning never blocks IO.
        _LOG.debug(
            "Best-effort capture-location context-delivery pruning failed: %s",
            type(exc).__name__,
            exc_info=True,
        )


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
    if not _is_bare_sha256(session_dir.name):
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
        top_refs, c_digests, by_sess = _extract_continuity_cross_refs(
            extract_src, abs_root=abs_session.parent, resolved_root=resolved_session.parent,
            own_session=abs_session,
        )
        ref_names.update(top_refs)
        for s_children in by_sess.values():
            ref_names.update(s_children)
        ref_digests.update(c_digests)
        if item.is_reader:
            reader_digests.add(hashlib.sha256(raw).hexdigest())
            sha = parsed.get("sha256")
            if isinstance(sha, str) and _is_bare_sha256(sha.lower()):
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


def _extract_continuity_cross_refs(
    value: object,
    *,
    abs_root: Path,
    resolved_root: Path,
    own_session: Path | None,
) -> tuple[set[str], set[str], dict[str, set[str]]]:
    """Extract top-level/manager names, global digests, and cross-session child names from continuity JSON."""
    top_names: set[str] = set()
    digests: set[str] = set()
    by_session: dict[str, set[str]] = {}
    own_bases = _resolved_variants(own_session) if own_session is not None else ()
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
                    if own_session is not None:
                        for base in own_bases:
                            try:
                                rel_own = cand.relative_to(base)
                            except ValueError:
                                continue
                            if rel_own.parts and _matching_session_child_prefix(rel_own.parts[0]) is not None:
                                by_session.setdefault(own_session.name, set()).add(rel_own.parts[0])
                    for root_base in (resolved_root, abs_root):
                        try:
                            rel_root = cand.relative_to(root_base)
                        except ValueError:
                            continue
                        if not rel_root.parts:
                            continue
                        head = rel_root.parts[0]
                        if _matching_ephemeral_prefix(head) is not None or any(
                            head.startswith(p) for p in AUXILIARY_TOP_LEVEL_PREFIXES
                        ):
                            top_names.add(head)
                        elif (
                            len(rel_root.parts) >= 2
                            and _is_bare_sha256(head)
                            and _matching_session_child_prefix(rel_root.parts[1]) is not None
                        ):
                            by_session.setdefault(head, set()).add(rel_root.parts[1])
    return top_names, digests, by_session


def collect_sweep_continuity_state(
    non_ephemeral_dirs: list[Path], *, uid: int | None, abs_root: Path, resolved_root: Path,
    max_scan_bytes: int, read_json: _JsonObjectReader = _read_regular_json_object,
) -> tuple[_PrecollectedContinuity, int] | None:
    """Read active continuity JSONs once under byte budget for both top-level and session sweeps."""
    per_session_mut: dict[Path, tuple[set[str], set[str]]] = {}
    extra_top_refs: set[str] = set()
    extra_digests: set[str] = set()
    dir_by_name = {d.name: d for d in non_ephemeral_dirs}

    def _on_dir_json(subdir: Path, parsed: dict[str, object]) -> None:
        own_sess = subdir if _is_bare_sha256(subdir.name) else None
        t_names, c_digests, by_sess = _extract_continuity_cross_refs(
            parsed, abs_root=abs_root, resolved_root=resolved_root, own_session=own_sess,
        )
        extra_top_refs.update(t_names)
        extra_digests.update(c_digests)
        if own_sess is not None:
            prev = per_session_mut.setdefault(own_sess, (set(), set()))
            prev[1].update(c_digests)
        for s_name, child_names in by_sess.items():
            target_dir = dir_by_name.get(s_name, subdir.parent / s_name)
            prev_t = per_session_mut.setdefault(target_dir, (set(), set()))
            prev_t[0].update(child_names)

    cont = _collect_active_continuity_references(
        non_ephemeral_dirs, uid=uid, abs_root=abs_root, resolved_root=resolved_root,
        max_scan_bytes=max_scan_bytes, read_json=read_json, on_dir_json=_on_dir_json,
    )
    if cont is None:
        return None
    active_refs, active_digests, bytes_used = cont
    all_refs = frozenset(active_refs | extra_top_refs)
    all_digests = frozenset(active_digests | extra_digests)
    frozen = {k: (frozenset(v[0]), frozenset(v[1])) for k, v in per_session_mut.items()}
    return _PrecollectedContinuity(all_refs, all_digests, frozen), bytes_used


def collect_auxiliary_capture_roots(
    non_ephemeral_dirs: Sequence[Path], *, uid: int | None,
) -> list[Path]:
    """Collect owned ``manager-context-*`` and verified native-session child capture roots."""
    roots: list[Path] = []
    for directory in non_ephemeral_dirs:
        dname = directory.name
        if any(dname.startswith(p) for p in AUXILIARY_TOP_LEVEL_PREFIXES):
            try:
                dst = os.lstat(directory)
            except OSError:
                continue
            if not stat.S_ISLNK(dst.st_mode) and stat.S_ISDIR(dst.st_mode) and (uid is None or dst.st_uid == uid):
                roots.append(directory)
            continue
        if not _is_verified_native_session_dir(directory, uid=uid):
            continue
        try:
            with os.scandir(directory) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            if _matching_session_child_prefix(entry.name) is None:
                continue
            try:
                if entry.is_symlink():
                    continue
                est = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISLNK(est.st_mode) and stat.S_ISDIR(est.st_mode) and (uid is None or est.st_uid == uid):
                roots.append(Path(entry.path))
    return roots


def filter_top_targets_against_auxiliary_trees(
    final_targets: list[_CandidateDirectory],
    *,
    inspected_by_name: Mapping[str, _CandidateDirectory],
    protected: set[str],
    non_ephemeral_dirs: Sequence[Path],
    uid: int | None,
    ref_scan_remaining: int,
    read_json: _JsonObjectReader,
) -> tuple[list[_CandidateDirectory], int] | None:
    """Protect top-level capture targets referenced by native-session or manager capture trees."""
    if not final_targets or not non_ephemeral_dirs:
        return final_targets, ref_scan_remaining
    aux_roots = collect_auxiliary_capture_roots(non_ephemeral_dirs, uid=uid)
    if not aux_roots:
        return final_targets, ref_scan_remaining
    unprot_cands = [cand for name, cand in inspected_by_name.items() if name not in protected]
    if not unprot_cands:
        return [], ref_scan_remaining
    name_bytes_map = {cand.name.encode("utf-8"): cand.name for cand in unprot_cands}
    digest_to_names: dict[str, set[str]] = {}
    for cand in unprot_cands:
        for dig in cand.data_digests | cand.reader_digests:
            digest_to_names.setdefault(dig.lower(), set()).add(cand.name)
    dig_bytes_map = {d.encode("ascii"): d for d in digest_to_names}
    needles = tuple(sorted(set(name_bytes_map) | set(dig_bytes_map)))
    scan_ok, matched_raw, used_bytes = _scan_surviving_sibling_tree_for_needles(
        aux_roots, pending_needles=needles, uid=uid,
        budget_remaining=ref_scan_remaining, read_json=read_json,
    )
    rem_after = ref_scan_remaining - used_bytes
    if not scan_ok or rem_after < 0:
        return None
    for hit_b in matched_raw:
        if (m_name := name_bytes_map.get(hit_b)) is not None:
            protected.add(m_name)
        if (m_dig := dig_bytes_map.get(hit_b)) is not None:
            protected.update(digest_to_names.get(m_dig, ()))
    protected.update(_expand_protected_closure(protected, owned_by_name=inspected_by_name))
    return [item for item in final_targets if item.name not in protected], rem_after


def _collect_session_child_rows(
    session_dir: Path, *, uid: int | None,
) -> dict[str, list[tuple[float, int, str, Path]]] | None:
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
        return None
    return by_prefix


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
    """Prune nested session ephemeral dirs and ``manager-context-*`` captures via one unified closure."""
    if max_delete_remaining <= 0 or max_inspect_bytes_remaining <= 0 or max_ref_scan_bytes_remaining <= 0:
        return 0, 0, 0
    del_rem, bytes_rem, ref_scan_rem = max_delete_remaining, max_inspect_bytes_remaining, max_ref_scan_bytes_remaining
    total_scanned = total_deleted = total_failed = 0
    abs_root, resolved_root = _resolved_variants(root)

    manager_dirs: list[tuple[float, int, str, Path]] = []
    session_rows: list[tuple[Path, dict[str, list[tuple[float, int, str, Path]]]]] = []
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
            rows_map = _collect_session_child_rows(directory, uid=uid)
            if rows_map is not None:
                total_scanned += sum(len(rows) for rows in rows_map.values())
                session_rows.append((directory, rows_map))
    if manager_dirs:
        total_scanned += len(manager_dirs)

    cutoff = current_now - min_age_seconds
    keep_floor = min(keep_recent_per_prefix, DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX)
    unprot_mgr_prelim = sorted(
        (r for r in manager_dirs if r[2] not in caller_protected_names), key=lambda r: (r[0], r[2])
    )
    mgr_excess_prelim = len(unprot_mgr_prelim) - keep_recent_per_prefix
    has_aged_manager = mgr_excess_prelim > 0 and any(
        r[0] <= cutoff for r in unprot_mgr_prelim[:mgr_excess_prelim]
    )
    has_aged_session = any(
        len(rows) > keep_floor and any(r[0] <= cutoff for r in rows)
        for _, rows_map in session_rows
        for rows in rows_map.values()
    )
    protected_cache = load_protected_witness_cache(root, uid=uid, read_json=read_json)
    if not has_aged_manager and not has_aged_session:
        if protected_cache:
            active_prefixes = tuple(f"{sdir.name}/" for sdir, _ in session_rows)
            stale = [
                k for k in protected_cache
                if k.startswith(active_prefixes) or any(k.startswith(p) for p in AUXILIARY_TOP_LEVEL_PREFIXES)
            ]
            if stale:
                for k in stale:
                    protected_cache.pop(k, None)
                save_protected_witness_cache(root, uid=uid, entries=protected_cache)
        return total_scanned, 0, 0

    continuity_state = precollected_continuity
    if continuity_state is None:
        collected_cont = collect_sweep_continuity_state(
            non_ephemeral_dirs, uid=uid, abs_root=abs_root, resolved_root=resolved_root,
            max_scan_bytes=ref_scan_rem, read_json=read_json,
        )
        if collected_cont is None:
            return total_scanned, 0, 0
        continuity_state, cont_bytes = collected_cont
        ref_scan_rem -= cont_bytes
        if ref_scan_rem < 0:
            return total_scanned, 0, 0

    global_active_refs = set(caller_protected_names) | set(continuity_state.active_refs)
    global_active_digests = {d.lower() for d in continuity_state.active_digests}
    surviving_roots: list[Path] = []
    cand_by_key: dict[str, _CandidateDirectory] = {}

    for sdir, by_prefix in session_rows:
        sess_prefix = f"{sdir.name}/"
        if not any(len(rows) > keep_floor and any(r[0] <= cutoff for r in rows) for rows in by_prefix.values()):
            for k in [k for k in protected_cache if k.startswith(sess_prefix)]:
                protected_cache.pop(k, None)
            surviving_roots.extend(r[3] for rows in by_prefix.values() for r in rows)
            continue
        s_names, s_digs = continuity_state.per_session_refs.get(sdir, (frozenset(), frozenset()))
        sess_prot = set(s_names) | {
            k[len(sess_prefix) :] for k in caller_protected_names if k.startswith(sess_prefix)
        }
        sess_digests = global_active_digests | {d.lower() for d in s_digs}
        aged_sess: list[tuple[float, int, str, Path, str]] = []
        for pfx in SESSION_EPHEMERAL_PREFIXES:
            rows = by_prefix[pfx]
            surviving_roots.extend(r[3] for r in rows if r[2] in sess_prot)
            unprot = sorted((r for r in rows if r[2] not in sess_prot), key=lambda r: (r[0], r[2]))
            excess = len(unprot) - keep_floor
            if excess <= 0:
                surviving_roots.extend(r[3] for r in unprot)
                continue
            for r in unprot[:excess]:
                if r[0] <= cutoff:
                    aged_sess.append((*r, pfx))
                else:
                    surviving_roots.append(r[3])
            surviving_roots.extend(r[3] for r in unprot[excess:])
        aged_names = {r[2] for r in aged_sess}
        for k in [k for k in protected_cache if k.startswith(sess_prefix)]:
            if k[len(sess_prefix) :] not in aged_names:
                protected_cache.pop(k, None)
        aged_sess.sort(key=lambda r: (r[0], r[2]))
        abs_session, resolved_session = _resolved_variants(sdir)
        skipped_for_budget = 0
        if runtime_root is not None and protected_cache:
            from ..control_plane.quota.settlement import prefetch_admission_settlement_cache
            prefetch_admission_settlement_cache((adm for r in aged_sess if (c := protected_cache.get(f"{sess_prefix}{r[2]}")) is not None for adm in c.admissions), runtime_root=runtime_root, settlement_cache=settlement_cache)
        for idx, (mtime, mtime_ns, cname, cpath, pfx) in enumerate(aged_sess):
            if len(cand_by_key) >= del_rem or bytes_rem <= 0 or ref_scan_rem <= 0:
                surviving_roots.extend(r[3] for r in aged_sess[idx:])
                break
            cache_key = f"{sess_prefix}{cname}"
            witness = _session_child_witness(cpath, prefix=pfx, mtime_ns=mtime_ns, uid=uid)
            if witness is not None and (cached := protected_cache.get(cache_key)) is not None and cached.witness == witness:
                if cached_entry_still_unsettled(cached, runtime_root=runtime_root, settlement_cache=settlement_cache):
                    surviving_roots.append(cpath)
                    continue
                protected_cache.pop(cache_key, None)
            rem_budget = min(bytes_rem, ref_scan_rem)
            owned, used_bytes = _inspect_session_child_dir(
                cpath, name=cname, prefix=pfx, mtime=mtime, mtime_ns=mtime_ns, uid=uid,
                abs_session=abs_session, resolved_session=resolved_session,
                max_inspect_bytes=rem_budget, read_json=read_json,
            )
            if owned is None:
                if used_bytes > rem_budget:
                    if skipped_for_budget < 64:
                        skipped_for_budget += 1
                        surviving_roots.append(cpath)
                        continue
                    surviving_roots.extend(r[3] for r in aged_sess[idx:])
                    break
                protected_cache.pop(cache_key, None)
                surviving_roots.append(cpath)
                continue
            charged = min(used_bytes, rem_budget)
            bytes_rem -= charged
            ref_scan_rem -= charged
            if _candidate_is_directly_protected(
                owned, protected=sess_prot, active_digests=sess_digests,
                runtime_root=runtime_root, settlement_cache=settlement_cache,
            ):
                surviving_roots.append(cpath)
                if witness is not None and owned.admissions and cached_entry_still_unsettled(
                    _ProtectedWitnessEntry(witness=witness, admissions=owned.admissions),
                    runtime_root=runtime_root, settlement_cache=settlement_cache,
                ):
                    protected_cache[cache_key] = _ProtectedWitnessEntry(witness=witness, admissions=owned.admissions)
                continue
            protected_cache.pop(cache_key, None)
            cand_by_key[cache_key] = owned

    surviving_roots.extend(r[3] for r in manager_dirs if r[2] in global_active_refs)
    unprot_mgr = sorted((r for r in manager_dirs if r[2] not in global_active_refs), key=lambda r: (r[0], r[2]))
    mgr_excess = len(unprot_mgr) - keep_recent_per_prefix
    aged_mgr: list[tuple[float, int, str, Path]] = []
    if mgr_excess <= 0:
        surviving_roots.extend(r[3] for r in unprot_mgr)
    else:
        for r in unprot_mgr[:mgr_excess]:
            if r[0] <= cutoff:
                aged_mgr.append(r)
            else:
                surviving_roots.append(r[3])
        surviving_roots.extend(r[3] for r in unprot_mgr[mgr_excess:])
    aged_mgr_names = {r[2] for r in aged_mgr}
    for k in [k for k in protected_cache if any(k.startswith(p) for p in AUXILIARY_TOP_LEVEL_PREFIXES)]:
        if k not in aged_mgr_names:
            protected_cache.pop(k, None)
    mgr_skipped = 0
    if runtime_root is not None and protected_cache:
        from ..control_plane.quota.settlement import prefetch_admission_settlement_cache
        prefetch_admission_settlement_cache((adm for r in aged_mgr if (c := protected_cache.get(r[2])) is not None for adm in c.admissions), runtime_root=runtime_root, settlement_cache=settlement_cache)
    for idx, (mtime, mtime_ns, mname, mpath) in enumerate(aged_mgr):
        if len(cand_by_key) >= del_rem or bytes_rem <= 0 or ref_scan_rem <= 0:
            surviving_roots.extend(r[3] for r in aged_mgr[idx:])
            break
        measured = _measure_candidate_dir(mpath, uid=uid)
        if measured is None:
            protected_cache.pop(mname, None)
            surviving_roots.append(mpath)
            continue
        entries, mbytes, max_file_mtime_ns = measured
        witness = _dir_witness(mtime_ns, entries, mbytes, max_file_mtime_ns)
        if (cached_m := protected_cache.get(mname)) is not None and cached_m.witness == witness:
            if cached_entry_still_unsettled(cached_m, runtime_root=runtime_root, settlement_cache=settlement_cache):
                surviving_roots.append(mpath)
                continue
            protected_cache.pop(mname, None)
        rem_budget = min(bytes_rem, ref_scan_rem)
        if mbytes > rem_budget:
            if mgr_skipped < 64:
                mgr_skipped += 1
                surviving_roots.append(mpath)
                continue
            surviving_roots.extend(r[3] for r in aged_mgr[idx:])
            break
        bytes_rem -= mbytes
        ref_scan_rem -= mbytes
        owned_m = _inspect_owned_capture_dir(
            mpath, name=mname, prefix="context-", mtime=mtime, mtime_ns=mtime_ns,
            uid=uid, abs_root=abs_root, resolved_root=resolved_root,
            measured=(entries, mbytes), read_json=read_json,
        )
        if owned_m is None:
            protected_cache.pop(mname, None)
            surviving_roots.append(mpath)
            continue
        if _candidate_is_directly_protected(
            owned_m, protected=global_active_refs, active_digests=global_active_digests,
            runtime_root=runtime_root, settlement_cache=settlement_cache,
        ):
            surviving_roots.append(mpath)
            if owned_m.admissions and cached_entry_still_unsettled(
                _ProtectedWitnessEntry(witness=witness, admissions=owned_m.admissions),
                runtime_root=runtime_root, settlement_cache=settlement_cache,
            ):
                protected_cache[mname] = _ProtectedWitnessEntry(witness=witness, admissions=owned_m.admissions)
            continue
        protected_cache.pop(mname, None)
        cand_by_key[mname] = owned_m

    save_protected_witness_cache(root, uid=uid, entries=protected_cache)
    if not cand_by_key:
        return total_scanned, 0, 0

    # Keep top-level captures first, but stop opening directories when the
    # reference scan runs out of budget. An incomplete scan still deletes nothing.
    top = (p for p in surviving_top_dirs if _measure_candidate_dir(p, uid=uid) is not None)
    closure_ok, protected_keys, _ = _run_unified_cross_dir_closure(
        cand_by_key, surviving_roots=chain(top, surviving_roots), active_digests=global_active_digests,
        uid=uid, ref_scan_remaining=ref_scan_rem, read_json=read_json,
    )
    if not closure_ok:
        return total_scanned, 0, 0

    for ckey, cand in cand_by_key.items():
        if ckey in protected_keys:
            continue
        if total_deleted >= max_delete_remaining:
            break
        try:
            st = os.lstat(cand.path)
            if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
                continue
            if uid is not None and st.st_uid != uid:
                continue
            shutil.rmtree(cand.path)
            total_deleted += 1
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
