"""Session-subdirectory retention, protected-admission witness cache, and storage diagnostics."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import stat
import threading

from ..control_plane.content_digest import BARE_SHA256_PATTERN
from .context_delivery_retention_scan import (
    _CONTINUITY_FILENAMES,
    _DECISION_OWNERSHIP_KEYS,
    _MAX_CAPTURE_JSON_BYTES,
    _AdmissionIdentity,
    _CandidateDirectory,
    _JsonObjectReader,
    _MeasuredEntry,
    _candidate_has_unsettled_admission,
    _candidate_is_directly_protected,
    _expand_protected_closure,
    _expand_user_safe,
    _extract_admission_identity,
    _inspect_owned_capture_dir,
    _is_admission_settled,
    _is_reader_filename,
    _measure_candidate_dir,
    _read_regular_json_object,
    _reader_reference_is_valid,
    _resolved_variants,
)

RETENTION_PROTECTED_CACHE_NAME = ".retention-protected.json"
PROTECTED_CACHE_VERSION = 1
MAX_PROTECTED_CACHE_ENTRIES = 512

SESSION_EPHEMERAL_PREFIXES: tuple[str, ...] = (
    "context-",
    "prepared-",
    "readiness-",
)
AUXILIARY_TOP_LEVEL_PREFIXES: tuple[str, ...] = ("manager-context-",)
SESSION_CONTINUITY_MARKERS: tuple[str, ...] = (
    "session.json",
    "claim-source.json",
    "lock",
)
DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX = 16
DEFAULT_CHECKPOINT_SWEEP_INTERVAL_SECONDS = 30.0


def effective_sweep_interval(
    marker_path: Path,
    *,
    checkpoint_name: str,
    elapsed: float,
    min_sweep_interval_seconds: float,
    uid: int | None,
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


@dataclass(frozen=True, slots=True)
class _ProtectedWitnessEntry:
    witness: tuple[int, int, int, int]
    admissions: tuple[_AdmissionIdentity, ...]


def _parse_witness(raw: object) -> tuple[int, int, int, int] | None:
    if not isinstance(raw, list) or len(raw) != 4:
        return None
    if not all(type(item) is int and item >= 0 for item in raw):
        return None
    return (int(raw[0]), int(raw[1]), int(raw[2]), int(raw[3]))


def _parse_admissions(raw: object) -> tuple[_AdmissionIdentity, ...] | None:
    if not isinstance(raw, list) or not raw:
        return None
    out: list[_AdmissionIdentity] = []
    keys = frozenset(
        {
            "runtime_root",
            "goal_id",
            "turn_instance_id",
            "agent_id",
            "todo_id",
            "replan_obligation_id",
        }
    )
    for item in raw:
        if not isinstance(item, Mapping) or not (set(item) <= keys):
            return None
        parsed: dict[str, str | None] = {}
        for key in keys:
            val = item.get(key)
            if val is None:
                parsed[key] = None
            elif isinstance(val, str) and val.strip():
                parsed[key] = val
            else:
                return None
        out.append(
            _AdmissionIdentity(
                runtime_root=parsed["runtime_root"],
                goal_id=parsed["goal_id"],
                turn_instance_id=parsed["turn_instance_id"],
                agent_id=parsed["agent_id"],
                todo_id=parsed["todo_id"],
                replan_obligation_id=parsed["replan_obligation_id"],
            )
        )
    return tuple(out)


def load_protected_witness_cache(
    root: Path,
    *,
    uid: int | None,
    read_json: _JsonObjectReader = _read_regular_json_object,
) -> dict[str, _ProtectedWitnessEntry]:
    """Load optional ``.retention-protected.json`` optimization cache; return empty on any issue."""
    cache_path = root / RETENTION_PROTECTED_CACHE_NAME
    try:
        info = os.lstat(cache_path)
    except OSError:
        return {}
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or (uid is not None and info.st_uid != uid)
        or (info.st_mode & 0o077) != 0
    ):
        return {}
    loaded = read_json(cache_path, uid=uid)
    if loaded is None:
        return {}
    parsed, _ = loaded
    if parsed.get("version") != PROTECTED_CACHE_VERSION:
        return {}
    raw_entries = parsed.get("entries")
    if not isinstance(raw_entries, Mapping):
        return {}
    entries: dict[str, _ProtectedWitnessEntry] = {}
    for name, val in raw_entries.items():
        if not isinstance(name, str) or not name or not isinstance(val, Mapping):
            continue
        witness = _parse_witness(val.get("witness"))
        admissions = _parse_admissions(val.get("admissions"))
        if witness is not None and admissions is not None:
            entries[name] = _ProtectedWitnessEntry(witness=witness, admissions=admissions)
            if len(entries) >= MAX_PROTECTED_CACHE_ENTRIES:
                break
    return entries


def save_protected_witness_cache(
    root: Path,
    *,
    uid: int | None,
    entries: Mapping[str, _ProtectedWitnessEntry],
) -> None:
    """Persist non-empty protected witness cache atomically at 0600, or unlink when empty."""
    cache_path = root / RETENTION_PROTECTED_CACHE_NAME
    if not entries:
        try:
            info = os.lstat(cache_path)
            if (
                not stat.S_ISLNK(info.st_mode)
                and stat.S_ISREG(info.st_mode)
                and (uid is None or info.st_uid == uid)
            ):
                os.unlink(cache_path)
        except OSError:
            pass
        return
    try:
        info = os.lstat(cache_path)
        if (
            stat.S_ISLNK(info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or (uid is not None and info.st_uid != uid)
        ):
            return
    except FileNotFoundError:
        pass
    except OSError:
        return

    bounded_items = list(entries.items())[:MAX_PROTECTED_CACHE_ENTRIES]
    payload = {
        "version": PROTECTED_CACHE_VERSION,
        "entries": {
            name: {
                "witness": list(entry.witness),
                "admissions": [
                    {
                        "runtime_root": adm.runtime_root,
                        "goal_id": adm.goal_id,
                        "turn_instance_id": adm.turn_instance_id,
                        "agent_id": adm.agent_id,
                        "todo_id": adm.todo_id,
                        "replan_obligation_id": adm.replan_obligation_id,
                    }
                    for adm in entry.admissions
                ],
            }
            for name, entry in sorted(bounded_items)
        },
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if len(encoded) > _MAX_CAPTURE_JSON_BYTES:
        return
    tmp_path = root / f".retention-protected.{os.getpid()}.{threading.get_ident()}.tmp"
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | nofollow, 0o600)
        try:
            view = memoryview(encoded)
            written = 0
            while written < len(encoded):
                written += os.write(fd, view[written:])
        finally:
            os.close(fd)
        os.replace(tmp_path, cache_path)
    except OSError:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def cached_entry_still_unsettled(
    entry: _ProtectedWitnessEntry,
    *,
    runtime_root: Path | None,
    settlement_cache: dict[tuple[str, str, str, str], bool],
) -> bool:
    return any(
        not _is_admission_settled(
            adm, runtime_root=runtime_root, settlement_cache=settlement_cache
        )
        for adm in entry.admissions
    )


def _matching_session_child_prefix(name: str) -> str | None:
    for prefix in SESSION_EPHEMERAL_PREFIXES:
        if name.startswith(prefix):
            return prefix
    return None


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


def _extract_session_child_names_from_json(
    value: object,
    *,
    abs_session: Path,
    resolved_session: Path,
) -> tuple[set[str], set[str]]:
    """Extract child ephemeral subdir names and SHA-256 digests referenced in session JSON."""
    names: set[str] = set()
    digests: set[str] = set()
    stack: list[object] = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, Mapping):
            for child in current.values():
                stack.append(child)
        elif isinstance(current, (list, tuple)):
            for child in current:
                stack.append(child)
        elif isinstance(current, str):
            text = current.strip()
            if not text:
                continue
            if BARE_SHA256_PATTERN.fullmatch(text) is not None:
                digests.add(text)
                continue
            tokens = [text]
            if any(sep in text for sep in (" ", "\t", "\n")):
                try:
                    tokens = shlex.split(text)
                except ValueError:
                    tokens = text.split()
            for tok in tokens:
                if BARE_SHA256_PATTERN.fullmatch(tok) is not None:
                    digests.add(tok)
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
    leaf_dir: Path,
    *,
    container_path: Path,
    name: str,
    prefix: str,
    mtime: float,
    mtime_ns: int,
    uid: int | None,
    abs_session: Path,
    resolved_session: Path,
    max_inspect_bytes: int,
    read_json: _JsonObjectReader,
) -> tuple[_CandidateDirectory | None, int]:
    """Inspect a ``readiness-*`` or ``prepared-*/ready`` leaf directory."""
    entries_out: list[_MeasuredEntry] = []
    total_bytes = 0
    try:
        with os.scandir(leaf_dir) as entries:
            for entry in entries:
                ename = entry.name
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
                        name=ename,
                        path=Path(entry.path),
                        is_reader=is_reader,
                        size=est.st_size,
                        mtime_ns=est.st_mtime_ns,
                    )
                )
    except OSError:
        return None, 0

    # Empty aborted staging directory (`prepared-xxx/ready` or `readiness-xxx` with 0 files).
    if not entries_out:
        return (
            _CandidateDirectory(
                mtime=mtime,
                mtime_ns=mtime_ns,
                name=name,
                path=container_path,
                prefix=prefix,
                data_digests=frozenset(),
                reader_digests=frozenset(),
                admissions=(),
                referenced_names=frozenset(),
                referenced_digests=frozenset(),
                byte_size=0,
            ),
            0,
        )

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
        c_names, c_digests = _extract_session_child_names_from_json(
            parsed, abs_session=abs_session, resolved_session=resolved_session
        )
        ref_names.update(c_names)
        ref_digests.update(c_digests)
        if item.is_reader:
            sha = parsed.get("sha256")
            if isinstance(sha, str) and BARE_SHA256_PATTERN.fullmatch(sha) is not None:
                reader_digests.add(sha)
            reader_meta.append(
                (
                    parsed.get("schema_version") == "context_capture_read_reference_v1",
                    parsed.get("sha256"),
                    parsed.get("path"),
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
            stub,
            candidate_resolved=leaf_resolved,
            data_filenames=frozenset({"decision.json"}),
        ):
            return None, total_bytes

    return (
        _CandidateDirectory(
            mtime=mtime,
            mtime_ns=mtime_ns,
            name=name,
            path=container_path,
            prefix=prefix,
            data_digests=frozenset(data_digests),
            reader_digests=frozenset(reader_digests),
            admissions=tuple(admissions),
            referenced_names=frozenset(ref_names),
            referenced_digests=frozenset(ref_digests),
            byte_size=total_bytes,
        ),
        total_bytes,
    )


def _inspect_session_child_dir(
    child_path: Path,
    *,
    name: str,
    prefix: str,
    mtime: float,
    mtime_ns: int,
    uid: int | None,
    abs_session: Path,
    resolved_session: Path,
    max_inspect_bytes: int,
    read_json: _JsonObjectReader,
) -> tuple[_CandidateDirectory | None, int]:
    if prefix == "context-":
        measured = _measure_candidate_dir(child_path, uid=uid)
        if measured is None:
            return None, 0
        entries, dir_bytes, _ = measured
        if dir_bytes > max_inspect_bytes:
            return None, dir_bytes
        owned = _inspect_owned_capture_dir(
            child_path,
            name=name,
            prefix=prefix,
            mtime=mtime,
            mtime_ns=mtime_ns,
            uid=uid,
            abs_root=abs_session,
            resolved_root=resolved_session,
            measured=(entries, dir_bytes),
            read_json=read_json,
        )
        return owned, dir_bytes

    if prefix == "readiness-":
        return _inspect_decision_leaf_dir(
            child_path,
            container_path=child_path,
            name=name,
            prefix=prefix,
            mtime=mtime,
            mtime_ns=mtime_ns,
            uid=uid,
            abs_session=abs_session,
            resolved_session=resolved_session,
            max_inspect_bytes=max_inspect_bytes,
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
            return (
                _CandidateDirectory(
                    mtime=mtime,
                    mtime_ns=mtime_ns,
                    name=name,
                    path=child_path,
                    prefix=prefix,
                    data_digests=frozenset(),
                    reader_digests=frozenset(),
                    admissions=(),
                    referenced_names=frozenset(),
                    referenced_digests=frozenset(),
                    byte_size=0,
                ),
                0,
            )
        only = sub_entries[0]
        try:
            if only.name != "ready" or only.is_symlink():
                return None, 0
            r_stat = only.stat(follow_symlinks=False)
        except OSError:
            return None, 0
        if (
            stat.S_ISLNK(r_stat.st_mode)
            or not stat.S_ISDIR(r_stat.st_mode)
            or (uid is not None and r_stat.st_uid != uid)
        ):
            return None, 0
        return _inspect_decision_leaf_dir(
            Path(only.path),
            container_path=child_path,
            name=name,
            prefix=prefix,
            mtime=mtime,
            mtime_ns=mtime_ns,
            uid=uid,
            abs_session=abs_session,
            resolved_session=resolved_session,
            max_inspect_bytes=max_inspect_bytes,
            read_json=read_json,
        )

    return None, 0


def _prune_single_session_dir(
    session_dir: Path,
    *,
    runtime_root: Path | None,
    uid: int | None,
    current_now: float,
    min_age_seconds: float,
    keep_recent_per_prefix: int,
    max_delete_remaining: int,
    max_inspect_bytes_remaining: int,
    settlement_cache: dict[tuple[str, str, str, str], bool],
    read_json: _JsonObjectReader,
) -> tuple[int, int, int, int]:
    """Prune expired, unreferenced ``context-*`` / ``prepared-*`` / ``readiness-*`` in one session."""
    if max_delete_remaining <= 0 or max_inspect_bytes_remaining <= 0:
        return 0, 0, 0, 0
    abs_session, resolved_session = _resolved_variants(session_dir)
    protected_names: set[str] = set()
    active_digests: set[str] = set()
    for fn in _CONTINUITY_FILENAMES:
        cpath = session_dir / fn
        try:
            cst = os.lstat(cpath)
        except FileNotFoundError:
            continue
        except OSError:
            return 0, 0, 0, 0
        if (
            stat.S_ISLNK(cst.st_mode)
            or not stat.S_ISREG(cst.st_mode)
            or (uid is not None and cst.st_uid != uid)
        ):
            return 0, 0, 0, 0
        loaded = read_json(cpath, uid=uid)
        if loaded is None:
            return 0, 0, 0, 0
        parsed, _ = loaded
        f_names, f_digests = _extract_session_child_names_from_json(
            parsed, abs_session=abs_session, resolved_session=resolved_session
        )
        protected_names.update(f_names)
        active_digests.update(f_digests)

    by_prefix: dict[str, list[tuple[float, int, str, Path]]] = {
        p: [] for p in SESSION_EPHEMERAL_PREFIXES
    }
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
        return 0, 0, 0, 0

    keep_floor = min(keep_recent_per_prefix, DEFAULT_KEEP_RECENT_PER_SESSION_PREFIX)
    cutoff = current_now - min_age_seconds
    aged: list[tuple[float, int, str, Path, str]] = []
    kept_siblings: list[tuple[float, int, str, Path, str]] = []
    total_ephemeral = 0
    for pfx in SESSION_EPHEMERAL_PREFIXES:
        rows = by_prefix[pfx]
        total_ephemeral += len(rows)
        unprot = [r for r in rows if r[2] not in protected_names]
        for r in rows:
            if r[2] in protected_names:
                kept_siblings.append((*r, pfx))
        unprot.sort(key=lambda r: (r[0], r[2]))
        excess = len(unprot) - keep_floor
        if excess <= 0:
            kept_siblings.extend((*r, pfx) for r in unprot)
            continue
        for r in unprot[:excess]:
            if r[0] <= cutoff:
                aged.append((*r, pfx))
            else:
                kept_siblings.append((*r, pfx))
        kept_siblings.extend((*r, pfx) for r in unprot[excess:])

    if not aged:
        return total_ephemeral, 0, 0, 0
    aged.sort(key=lambda r: (r[0], r[2]))

    inspected_bytes = 0
    candidates: list[_CandidateDirectory] = []
    owned_by_name: dict[str, _CandidateDirectory] = {}
    for mtime, mtime_ns, cname, cpath, pfx in aged:
        if len(candidates) >= max_delete_remaining or inspected_bytes >= max_inspect_bytes_remaining:
            break
        owned, used_bytes = _inspect_session_child_dir(
            cpath,
            name=cname,
            prefix=pfx,
            mtime=mtime,
            mtime_ns=mtime_ns,
            uid=uid,
            abs_session=abs_session,
            resolved_session=resolved_session,
            max_inspect_bytes=max_inspect_bytes_remaining - inspected_bytes,
            read_json=read_json,
        )
        inspected_bytes += min(used_bytes, max_inspect_bytes_remaining - inspected_bytes)
        if owned is None:
            continue
        owned_by_name[cname] = owned
        if _candidate_is_directly_protected(
            owned,
            protected=protected_names,
            active_digests=active_digests,
            runtime_root=runtime_root,
            settlement_cache=settlement_cache,
        ):
            protected_names.add(cname)
            continue
        candidates.append(owned)

    if not candidates:
        return total_ephemeral, 0, 0, inspected_bytes

    # Check kept siblings inside the same session directory for intra-session references.
    target_names = {c.name for c in candidates}
    pfx_groups: list[tuple[bytes, tuple[int, ...], frozenset[bytes]]] = []
    for spfx_str in SESSION_EPHEMERAL_PREFIXES:
        spfx_b = spfx_str.encode("utf-8")
        sub = frozenset(
            name.encode("utf-8") for name in target_names if name.startswith(spfx_str)
        )
        if sub:
            pfx_groups.append((spfx_b, tuple(sorted({len(x) for x in sub})), sub))
    for smtime, smtime_ns, sname, spath, spfx in kept_siblings:
        try:
            has_hit = False
            for root_dir, _, files in os.walk(spath, followlinks=False):
                for fname in files:
                    fpath = Path(root_dir) / fname
                    raw = fpath.read_bytes()
                    for pfx_b, lens, sub in pfx_groups:
                        pos = raw.find(pfx_b)
                        while pos != -1:
                            if any(raw[pos : pos + length] in sub for length in lens):
                                has_hit = True
                                break
                            pos = raw.find(pfx_b, pos + len(pfx_b))
                        if has_hit:
                            break
                    if has_hit:
                        break
                if has_hit:
                    break
            if has_hit:
                s_owned, _ = _inspect_session_child_dir(
                    spath,
                    name=sname,
                    prefix=spfx,
                    mtime=smtime,
                    mtime_ns=smtime_ns,
                    uid=uid,
                    abs_session=abs_session,
                    resolved_session=resolved_session,
                    max_inspect_bytes=_MAX_CAPTURE_JSON_BYTES,
                    read_json=read_json,
                )
                if s_owned is None:
                    # Unverified sibling contains target needle; fail closed for this session.
                    return total_ephemeral, 0, 0, inspected_bytes
                owned_by_name[sname] = s_owned
                protected_names.add(sname)
        except OSError:
            return total_ephemeral, 0, 0, inspected_bytes

    protected_names.update(_expand_protected_closure(protected_names, owned_by_name=owned_by_name))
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
    return total_ephemeral, deleted, failed, inspected_bytes


def prune_session_and_auxiliary_captures(
    non_ephemeral_dirs: list[Path],
    *,
    root: Path,
    runtime_root: Path | None,
    uid: int | None,
    current_now: float,
    min_age_seconds: float,
    keep_recent_per_prefix: int,
    max_delete_remaining: int,
    max_inspect_bytes_remaining: int,
    active_digests: set[str],
    settlement_cache: dict[tuple[str, str, str, str], bool],
    read_json: _JsonObjectReader = _read_regular_json_object,
) -> tuple[int, int, int]:
    """Prune nested session ephemeral dirs and ``manager-context-*`` captures within remaining budget."""
    if max_delete_remaining <= 0 or max_inspect_bytes_remaining <= 0:
        return 0, 0, 0
    del_rem = max_delete_remaining
    bytes_rem = max_inspect_bytes_remaining
    total_scanned = 0
    total_deleted = 0
    total_failed = 0

    abs_root, resolved_root = _resolved_variants(root)
    manager_dirs: list[tuple[float, int, str, Path]] = []

    for directory in non_ephemeral_dirs:
        dname = directory.name
        if any(dname.startswith(p) for p in AUXILIARY_TOP_LEVEL_PREFIXES):
            try:
                dst = os.lstat(directory)
            except OSError:
                continue
            if not stat.S_ISLNK(dst.st_mode) and stat.S_ISDIR(dst.st_mode):
                manager_dirs.append((dst.st_mtime, dst.st_mtime_ns, dname, directory))
            continue

        if del_rem <= 0 or bytes_rem <= 0:
            continue
        if not _is_verified_native_session_dir(directory, uid=uid):
            continue
        scanned, deleted, failed, used_bytes = _prune_single_session_dir(
            directory,
            runtime_root=runtime_root,
            uid=uid,
            current_now=current_now,
            min_age_seconds=min_age_seconds,
            keep_recent_per_prefix=keep_recent_per_prefix,
            max_delete_remaining=del_rem,
            max_inspect_bytes_remaining=bytes_rem,
            settlement_cache=settlement_cache,
            read_json=read_json,
        )
        total_scanned += scanned
        total_deleted += deleted
        total_failed += failed
        del_rem -= deleted
        bytes_rem -= used_bytes

    if manager_dirs and del_rem > 0 and bytes_rem > 0:
        manager_dirs.sort(key=lambda r: (r[0], r[2]))
        total_scanned += len(manager_dirs)
        excess = len(manager_dirs) - keep_recent_per_prefix
        cutoff = current_now - min_age_seconds
        if excess > 0:
            for mtime, mtime_ns, mname, mpath in manager_dirs[:excess]:
                if del_rem <= 0 or bytes_rem <= 0:
                    break
                if mtime > cutoff:
                    continue
                measured = _measure_candidate_dir(mpath, uid=uid)
                if measured is None:
                    continue
                entries, mbytes, _ = measured
                if mbytes > bytes_rem:
                    continue
                bytes_rem -= mbytes
                owned = _inspect_owned_capture_dir(
                    mpath,
                    name=mname,
                    prefix="context-",
                    mtime=mtime,
                    mtime_ns=mtime_ns,
                    uid=uid,
                    abs_root=abs_root,
                    resolved_root=resolved_root,
                    measured=(entries, mbytes),
                    read_json=read_json,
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
    non_ephemeral_dirs: list[Path],
    *,
    root: Path,
    runtime_root: Path | None,
    uid: int | None,
    current_now: float,
    min_age_seconds: float,
    keep_recent_per_prefix: int,
    deleted_so_far: int,
    effective_max_delete: int,
    effective_max_inspect_bytes: int,
    effective_max_ref_scan_bytes: int,
) -> tuple[int, int, int]:
    if (
        not non_ephemeral_dirs
        or deleted_so_far >= effective_max_delete
        or effective_max_inspect_bytes <= 0
        or effective_max_ref_scan_bytes <= 0
    ):
        return 0, 0, 0
    from .context_delivery_retention_checkpoint import _load_refscan_checkpoint
    from .context_delivery_retention_scan import _collect_active_continuity_references

    _, ckpt_fail_closed = _load_refscan_checkpoint(root, uid=uid)
    if ckpt_fail_closed:
        return 0, 0, 0
    abs_root, resolved_root = _resolved_variants(root)
    cont = _collect_active_continuity_references(
        non_ephemeral_dirs,
        uid=uid,
        abs_root=abs_root,
        resolved_root=resolved_root,
        max_scan_bytes=effective_max_ref_scan_bytes,
    )
    if cont is None:
        return 0, 0, 0
    _, aux_digests, _ = cont
    return prune_session_and_auxiliary_captures(
        non_ephemeral_dirs,
        root=root,
        runtime_root=runtime_root,
        uid=uid,
        current_now=current_now,
        min_age_seconds=min_age_seconds,
        keep_recent_per_prefix=keep_recent_per_prefix,
        max_delete_remaining=effective_max_delete - deleted_so_far,
        max_inspect_bytes_remaining=max(1024 * 1024, effective_max_inspect_bytes // 2),
        active_digests=aux_digests,
        settlement_cache={},
    )
