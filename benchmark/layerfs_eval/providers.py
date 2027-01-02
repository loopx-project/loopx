"""Workspace provider protocol and offline-verifiable implementations for M1 conformance.

Implements two providers sharing the same boundary contract:
- ``InMemorySnapshotProvider``: deterministic content-addressed snapshot model mirroring
  LayerFS semantics (append-only history, explicit conflicts without LWW overwrite,
  symlinks/modes/ignored outputs, lost-reply UNKNOWN without auto-replay).
- ``LocalWorktreeProvider``: isolated temporary directory copies simulating warm Git
  worktrees while keeping controller metadata outside the agent-controlled tree.
"""

from __future__ import annotations

import hashlib
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .contracts import CommitRef, OperationStatus


@dataclass(frozen=True)
class FileEntry:
    content: bytes
    mode: int = 0o644
    symlink_target: str | None = None
    ignored: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "mode", stat.S_IMODE(self.mode))


@dataclass(frozen=True)
class OpResult:
    status: OperationStatus
    commit: CommitRef | None = None
    detail: str = ""
    conflicts: tuple[str, ...] = ()
    exit_code: int | None = None
    stdout: str = ""


class WorkspaceProvider(Protocol):
    name: str
    store_id: str

    def init_base(self, files: dict[str, FileEntry]) -> CommitRef: ...
    def fork(self, parent: CommitRef, workspace_id: str) -> OpResult: ...
    def write_file(self, workspace_id: str, rel_path: str, entry: FileEntry) -> OpResult: ...
    def read_file(self, workspace_id: str, rel_path: str) -> FileEntry | None: ...
    def list_entries(self, workspace_id: str) -> dict[str, FileEntry]: ...
    def commit(self, workspace_id: str, *, simulate_lost_reply: bool = False) -> OpResult: ...
    def merge(self, source_a: CommitRef, source_b: CommitRef, base: CommitRef, workspace_id: str) -> OpResult: ...
    def mark_interrupted(self, workspace_id: str) -> None: ...
    def discard(self, workspace_id: str) -> None: ...
    def export_patch(self, base: CommitRef, target: CommitRef) -> dict[str, FileEntry | None]: ...
    def physical_store_bytes(self) -> int: ...
    def logical_history_bytes(self) -> int: ...


def _tree_digest(tree: dict[str, FileEntry]) -> str:
    h = hashlib.sha256()
    for path in sorted(tree):
        e = tree[path]
        h.update(path.encode("utf-8"))
        h.update(b"\0")
        h.update(str(e.mode).encode("ascii"))
        h.update(b"\0")
        h.update((e.symlink_target or "").encode("utf-8"))
        h.update(b"\0")
        h.update(b"1" if e.ignored else b"0")
        h.update(b"\0")
        h.update(e.content)
        h.update(b"\n")
    return h.hexdigest()


def _safe_rel_path(rel_path: str) -> bool:
    p = Path(rel_path)
    return not p.is_absolute() and ".." not in p.parts and rel_path != ""


def _resolve_local_commit(
    commit_refs: dict[str, CommitRef],
    commit_trees: dict[str, dict[str, FileEntry]],
    ref: CommitRef,
) -> dict[str, FileEntry] | None:
    """Return the stored tree only when ``ref`` matches the local CommitRef exactly."""
    stored = commit_refs.get(ref.commit_id)
    if stored is None or stored != ref:
        return None
    return commit_trees.get(ref.commit_id)


@dataclass
class _WorkspaceState:
    base_commit: CommitRef
    working: dict[str, FileEntry]
    dirty: bool = False
    unknown_pending: bool = False
    interrupted: bool = False


@dataclass
class InMemorySnapshotProvider:
    """Content-addressed, append-only workspace provider modeling LayerFS contracts."""

    store_id: str = "layerfs-sim-store"
    name: str = "layerfs-sim"
    _commits: dict[str, dict[str, FileEntry]] = field(default_factory=dict)
    _commit_meta: dict[str, CommitRef] = field(default_factory=dict)
    _objects: dict[str, bytes] = field(default_factory=dict)
    _workspaces: dict[str, _WorkspaceState] = field(default_factory=dict)
    _seq: int = 0
    _logical_bytes: int = 0

    def _store_tree(self, tree: dict[str, FileEntry], parent_id: str | None) -> CommitRef:
        self._seq += 1
        cid = f"c{self._seq:04d}"
        digest = _tree_digest(tree)
        ref = CommitRef(commit_id=cid, root_digest=digest, parent_commit_id=parent_id, store_id=self.store_id)
        self._commits[cid] = dict(tree)
        self._commit_meta[cid] = ref
        for e in tree.values():
            obj_id = hashlib.sha256(e.content).hexdigest()
            self._objects.setdefault(obj_id, e.content)
            self._logical_bytes += len(e.content)
        return ref

    def init_base(self, files: dict[str, FileEntry]) -> CommitRef:
        return self._store_tree(dict(files), None)

    def fork(self, parent: CommitRef, workspace_id: str) -> OpResult:
        parent_tree = _resolve_local_commit(self._commit_meta, self._commits, parent)
        if parent_tree is None:
            return OpResult(OperationStatus.FAILED, detail=f"unknown or mismatched parent commit: {parent.commit_id}")
        existing = self._workspaces.get(workspace_id)
        if existing is not None and (existing.dirty or existing.unknown_pending or existing.interrupted):
            return OpResult(
                OperationStatus.REFUSED,
                detail=f"workspace has uncommitted or unreconciled state; discard before reuse: {workspace_id}",
            )
        self._workspaces[workspace_id] = _WorkspaceState(
            base_commit=parent,
            working=dict(parent_tree),
        )
        return OpResult(OperationStatus.OK, commit=parent, detail="forked")

    def write_file(self, workspace_id: str, rel_path: str, entry: FileEntry) -> OpResult:
        if not _safe_rel_path(rel_path):
            return OpResult(OperationStatus.REFUSED, detail=f"external path refused: {rel_path}")
        ws = self._workspaces.get(workspace_id)
        if ws is None:
            return OpResult(OperationStatus.FAILED, detail=f"missing workspace: {workspace_id}")
        if ws.unknown_pending or ws.interrupted:
            return OpResult(OperationStatus.UNKNOWN, detail="workspace halted pending reconciliation")
        prev = ws.working.get(rel_path)
        if prev != entry:
            ws.working[rel_path] = entry
            ws.dirty = ws.working != self._commits[ws.base_commit.commit_id]
        return OpResult(OperationStatus.OK, detail="written")

    def read_file(self, workspace_id: str, rel_path: str) -> FileEntry | None:
        ws = self._workspaces.get(workspace_id)
        if ws is None:
            return None
        return ws.working.get(rel_path)

    def list_entries(self, workspace_id: str) -> dict[str, FileEntry]:
        ws = self._workspaces.get(workspace_id)
        return dict(ws.working) if ws else {}

    def commit(self, workspace_id: str, *, simulate_lost_reply: bool = False) -> OpResult:
        ws = self._workspaces.get(workspace_id)
        if ws is None:
            return OpResult(OperationStatus.FAILED, detail=f"missing workspace: {workspace_id}")
        if ws.unknown_pending:
            return OpResult(OperationStatus.UNKNOWN, detail="prior reply lost; blind replay refused")
        if ws.interrupted:
            return OpResult(
                OperationStatus.REFUSED,
                detail="workspace interrupted; discard before commit",
            )
        base_tree = self._commits[ws.base_commit.commit_id]
        if ws.working == base_tree:
            ws.dirty = False
            # RFC A2: compare final tree entries (content, mode, symlink target, ignored) against
            # baseline so reverted edits never fabricate an empty commit.
            return OpResult(OperationStatus.OK, commit=ws.base_commit, detail="no-op unchanged")
        if simulate_lost_reply:
            ws.unknown_pending = True
            return OpResult(
                OperationStatus.UNKNOWN,
                commit=None,
                detail="lost commit reply; reconcile history before retry",
            )
        new_ref = self._store_tree(ws.working, ws.base_commit.commit_id)
        ws.base_commit = new_ref
        ws.dirty = False
        return OpResult(OperationStatus.OK, commit=new_ref, detail="committed")

    def merge(self, source_a: CommitRef, source_b: CommitRef, base: CommitRef, workspace_id: str) -> OpResult:
        t_base = _resolve_local_commit(self._commit_meta, self._commits, base)
        t_a = _resolve_local_commit(self._commit_meta, self._commits, source_a)
        t_b = _resolve_local_commit(self._commit_meta, self._commits, source_b)
        if t_base is None or t_a is None or t_b is None:
            return OpResult(OperationStatus.FAILED, detail="missing or mismatched commit for 3-way merge")
        existing = self._workspaces.get(workspace_id)
        if existing is not None and (existing.dirty or existing.unknown_pending or existing.interrupted):
            return OpResult(
                OperationStatus.REFUSED,
                detail=f"workspace has uncommitted or unreconciled state; discard before reuse: {workspace_id}",
            )
        merged = dict(t_base)
        conflicts: list[str] = []
        all_paths = sorted(set(t_base) | set(t_a) | set(t_b))
        for path in all_paths:
            eb, ea, eb2 = t_base.get(path), t_a.get(path), t_b.get(path)
            if ea == eb2:
                if ea is None:
                    merged.pop(path, None)
                else:
                    merged[path] = ea
            elif ea == eb:
                if eb2 is None:
                    merged.pop(path, None)
                else:
                    merged[path] = eb2
            elif eb2 == eb:
                if ea is None:
                    merged.pop(path, None)
                else:
                    merged[path] = ea
            else:
                # RFC Section 7: fixed empty .lww policy; never silently overwrite conflicts.
                conflicts.append(path)
        if conflicts:
            return OpResult(
                OperationStatus.CONFLICT,
                conflicts=tuple(conflicts),
                detail="conflicting edits require new working fork",
            )
        ref = self._store_tree(merged, source_a.commit_id)
        self._workspaces[workspace_id] = _WorkspaceState(base_commit=ref, working=dict(merged))
        return OpResult(OperationStatus.OK, commit=ref, detail="merged cleanly")

    def discard(self, workspace_id: str) -> None:
        # RFC Section 4/8: Workspace discard does NOT GC append-only committed history.
        self._workspaces.pop(workspace_id, None)

    def export_patch(self, base: CommitRef, target: CommitRef) -> dict[str, FileEntry | None]:
        t_base = _resolve_local_commit(self._commit_meta, self._commits, base)
        t_target = _resolve_local_commit(self._commit_meta, self._commits, target)
        if t_base is None or t_target is None:
            raise ValueError("unknown or mismatched commit ref for export_patch")
        patch: dict[str, FileEntry | None] = {}
        for path in sorted(set(t_base) | set(t_target)):
            if t_base.get(path) != t_target.get(path):
                patch[path] = t_target.get(path)
        return patch

    def physical_store_bytes(self) -> int:
        return sum(len(v) for v in self._objects.values())

    def logical_history_bytes(self) -> int:
        return self._logical_bytes

    def mark_interrupted(self, workspace_id: str) -> None:
        ws = self._workspaces.get(workspace_id)
        if ws is not None:
            ws.interrupted = True


class LocalWorktreeProvider:
    """Real filesystem-backed warm-worktree control provider (metadata kept outside tree)."""

    def __init__(self, root_dir: Path, store_id: str = "worktree-local") -> None:
        self.name = "worktree"
        self.store_id = store_id
        self._root = root_dir
        self._commits_dir = root_dir / "_commits"
        self._ws_dir = root_dir / "_workspaces"
        self._commits_dir.mkdir(parents=True, exist_ok=True)
        self._ws_dir.mkdir(parents=True, exist_ok=True)
        self._meta: dict[str, dict[str, FileEntry]] = {}
        self._commit_refs: dict[str, CommitRef] = {}
        self._ws_base: dict[str, CommitRef] = {}
        self._ws_dirty: dict[str, bool] = {}
        self._ws_unknown: dict[str, bool] = {}
        self._ws_interrupted: dict[str, bool] = {}
        self._seq = 0
        self._logical_bytes = 0

    def _materialize(self, target: Path, entries: dict[str, FileEntry]) -> None:
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        for rel_path, entry in entries.items():
            dest = target / rel_path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if entry.symlink_target is None:
                dest.write_bytes(entry.content)
                try:
                    dest.chmod(entry.mode & 0o777)
                except OSError:
                    pass
            else:
                # Preserve link metadata portably on Windows without requiring Developer Mode.
                dest.write_text(entry.symlink_target, encoding="utf-8")

    def _store_snapshot(self, entries: dict[str, FileEntry], parent_id: str | None) -> CommitRef:
        self._seq += 1
        cid = f"w{self._seq:04d}"
        snap_dir = self._commits_dir / cid
        self._materialize(snap_dir, entries)
        digest = _tree_digest(entries)
        ref = CommitRef(commit_id=cid, root_digest=digest, parent_commit_id=parent_id, store_id=self.store_id)
        self._meta[cid] = dict(entries)
        self._commit_refs[cid] = ref
        self._logical_bytes += sum(len(e.content) for e in entries.values())
        return ref

    def init_base(self, files: dict[str, FileEntry]) -> CommitRef:
        return self._store_snapshot(dict(files), None)

    def _has_unreconciled_state(self, workspace_id: str) -> bool:
        return bool(
            self._ws_dirty.get(workspace_id)
            or self._ws_unknown.get(workspace_id)
            or self._ws_interrupted.get(workspace_id)
        )

    def fork(self, parent: CommitRef, workspace_id: str) -> OpResult:
        parent_tree = _resolve_local_commit(self._commit_refs, self._meta, parent)
        if parent_tree is None:
            return OpResult(OperationStatus.FAILED, detail=f"unknown or mismatched parent commit: {parent.commit_id}")
        if workspace_id in self._ws_base and self._has_unreconciled_state(workspace_id):
            return OpResult(
                OperationStatus.REFUSED,
                detail=f"workspace has uncommitted or unreconciled state; discard before reuse: {workspace_id}",
            )
        entries = dict(parent_tree)
        self._materialize(self._ws_dir / workspace_id, entries)
        self._meta.pop(f"_ws:{workspace_id}", None)
        self._ws_base[workspace_id] = parent
        self._ws_dirty[workspace_id] = False
        self._ws_unknown[workspace_id] = False
        self._ws_interrupted[workspace_id] = False
        return OpResult(OperationStatus.OK, commit=parent, detail="forked")

    def write_file(self, workspace_id: str, rel_path: str, entry: FileEntry) -> OpResult:
        if not _safe_rel_path(rel_path):
            return OpResult(OperationStatus.REFUSED, detail=f"external path refused: {rel_path}")
        if workspace_id not in self._ws_base:
            return OpResult(OperationStatus.FAILED, detail=f"missing workspace: {workspace_id}")
        if self._ws_unknown.get(workspace_id) or self._ws_interrupted.get(workspace_id):
            return OpResult(OperationStatus.UNKNOWN, detail="workspace halted pending reconciliation")
        ws_path = self._ws_dir / workspace_id / rel_path
        ws_path.parent.mkdir(parents=True, exist_ok=True)
        if entry.symlink_target is None:
            ws_path.write_bytes(entry.content)
            try:
                ws_path.chmod(entry.mode & 0o777)
            except OSError:
                pass
        else:
            ws_path.write_text(entry.symlink_target, encoding="utf-8")
        # Keep tracked entry metadata alongside workspace state (outside tree) and compare against baseline.
        base_entries = self._meta[self._ws_base[workspace_id].commit_id]
        cur = self._ws_entries(workspace_id)
        prev = cur.get(rel_path)
        if prev != entry:
            updated = {**cur, rel_path: entry}
            if updated == base_entries:
                self._meta.pop(f"_ws:{workspace_id}", None)
                self._ws_dirty[workspace_id] = False
            else:
                self._meta[f"_ws:{workspace_id}"] = updated
                self._ws_dirty[workspace_id] = True
        return OpResult(OperationStatus.OK, detail="written")

    def _ws_entries(self, workspace_id: str) -> dict[str, FileEntry]:
        key = f"_ws:{workspace_id}"
        if key in self._meta:
            return dict(self._meta[key])
        return dict(self._meta[self._ws_base[workspace_id].commit_id])

    def read_file(self, workspace_id: str, rel_path: str) -> FileEntry | None:
        if workspace_id not in self._ws_base:
            return None
        return self._ws_entries(workspace_id).get(rel_path)

    def list_entries(self, workspace_id: str) -> dict[str, FileEntry]:
        if workspace_id not in self._ws_base:
            return {}
        return self._ws_entries(workspace_id)

    def commit(self, workspace_id: str, *, simulate_lost_reply: bool = False) -> OpResult:
        if workspace_id not in self._ws_base:
            return OpResult(OperationStatus.FAILED, detail=f"missing workspace: {workspace_id}")
        if self._ws_unknown.get(workspace_id):
            return OpResult(OperationStatus.UNKNOWN, detail="prior reply lost; blind replay refused")
        if self._ws_interrupted.get(workspace_id):
            return OpResult(
                OperationStatus.REFUSED,
                detail="workspace interrupted; discard before commit",
            )
        base_ref = self._ws_base[workspace_id]
        base_entries = self._meta[base_ref.commit_id]
        entries = self._ws_entries(workspace_id)
        if entries == base_entries:
            self._ws_dirty[workspace_id] = False
            self._meta.pop(f"_ws:{workspace_id}", None)
            return OpResult(OperationStatus.OK, commit=base_ref, detail="no-op unchanged")
        if simulate_lost_reply:
            self._ws_unknown[workspace_id] = True
            return OpResult(OperationStatus.UNKNOWN, detail="lost commit reply; reconcile before retry")
        ref = self._store_snapshot(entries, base_ref.commit_id)
        self._ws_base[workspace_id] = ref
        self._ws_dirty[workspace_id] = False
        self._meta.pop(f"_ws:{workspace_id}", None)
        return OpResult(OperationStatus.OK, commit=ref, detail="committed")

    def merge(self, source_a: CommitRef, source_b: CommitRef, base: CommitRef, workspace_id: str) -> OpResult:
        t_base = _resolve_local_commit(self._commit_refs, self._meta, base)
        t_a = _resolve_local_commit(self._commit_refs, self._meta, source_a)
        t_b = _resolve_local_commit(self._commit_refs, self._meta, source_b)
        if t_base is None or t_a is None or t_b is None:
            return OpResult(OperationStatus.FAILED, detail="missing or mismatched commit for 3-way merge")
        if workspace_id in self._ws_base and self._has_unreconciled_state(workspace_id):
            return OpResult(
                OperationStatus.REFUSED,
                detail=f"workspace has uncommitted or unreconciled state; discard before reuse: {workspace_id}",
            )
        merged = dict(t_base)
        conflicts: list[str] = []
        for path in sorted(set(t_base) | set(t_a) | set(t_b)):
            eb, ea, eb2 = t_base.get(path), t_a.get(path), t_b.get(path)
            if ea == eb2:
                if ea is None:
                    merged.pop(path, None)
                else:
                    merged[path] = ea
            elif ea == eb:
                if eb2 is None:
                    merged.pop(path, None)
                else:
                    merged[path] = eb2
            elif eb2 == eb:
                if ea is None:
                    merged.pop(path, None)
                else:
                    merged[path] = ea
            else:
                conflicts.append(path)
        if conflicts:
            return OpResult(OperationStatus.CONFLICT, conflicts=tuple(conflicts), detail="conflict detected")
        ref = self._store_snapshot(merged, source_a.commit_id)
        self._materialize(self._ws_dir / workspace_id, merged)
        self._ws_base[workspace_id] = ref
        self._ws_dirty[workspace_id] = False
        self._ws_unknown[workspace_id] = False
        self._ws_interrupted[workspace_id] = False
        self._meta.pop(f"_ws:{workspace_id}", None)
        return OpResult(OperationStatus.OK, commit=ref, detail="merged cleanly")

    def discard(self, workspace_id: str) -> None:
        ws_path = self._ws_dir / workspace_id
        if ws_path.exists():
            shutil.rmtree(ws_path)
        self._ws_base.pop(workspace_id, None)
        self._ws_dirty.pop(workspace_id, None)
        self._ws_unknown.pop(workspace_id, None)
        self._ws_interrupted.pop(workspace_id, None)
        self._meta.pop(f"_ws:{workspace_id}", None)

    def mark_interrupted(self, workspace_id: str) -> None:
        if workspace_id in self._ws_base:
            self._ws_interrupted[workspace_id] = True

    def export_patch(self, base: CommitRef, target: CommitRef) -> dict[str, FileEntry | None]:
        t_base = _resolve_local_commit(self._commit_refs, self._meta, base)
        t_target = _resolve_local_commit(self._commit_refs, self._meta, target)
        if t_base is None or t_target is None:
            raise ValueError("unknown or mismatched commit ref for export_patch")
        return {
            path: t_target.get(path)
            for path in sorted(set(t_base) | set(t_target))
            if t_base.get(path) != t_target.get(path)
        }

    def physical_store_bytes(self) -> int:
        total = 0
        for p in self._commits_dir.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def logical_history_bytes(self) -> int:
        return self._logical_bytes

    def file_mode_of(self, commit_id: str, rel_path: str) -> int | None:
        entry = self._meta.get(commit_id, {}).get(rel_path)
        if entry is None:
            return None
        return stat.S_IMODE(entry.mode)
