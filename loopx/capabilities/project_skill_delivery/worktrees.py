"""Deliver managed skills with opt-in Git-repository-scoped sharing.

Git membership and filesystem effects stay in this Python provider. Goal
activation and quality policy retain their existing owners.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Callable, Iterable, Iterator

from loopx.file_lock import exclusive_file_lock
from loopx.capabilities.repository_change_window.repository import (
    git,
    RepositoryContext,
    repository_common_dir,
    repository_worktree_roots,
    resolve_repository_context,
)
from .core import (
    PROJECT_SKILL_SURFACE_ROOTS,
    _assert_project_boundary,
    _normalize_surfaces,
    _read_managed_marker,
    _stage_managed_copy,
    inspect_project_skill,
    project_skill_digest,
    project_skill_target,
    resolve_project_root,
)


_CHANGE_DIR_PREFIX = ".loopx-skill-change-"
_RECOVERY_DIR = ".loopx-skill-recovery"


def _store(common_dir: Path) -> Path:
    store = common_dir / "loopx" / "project-skills"
    _assert_project_boundary(common_dir, store / ".boundary-probe")
    return store


def is_shared_skill_link(project: Path, target: Path) -> bool:
    common = repository_common_dir(project)
    surface = next(
        (
            name
            for name, root in PROJECT_SKILL_SURFACE_ROOTS.items()
            if target.parent == project / root
        ),
        None,
    )
    if surface is None:
        return False
    store = _store(common)
    expected = project_skill_target(store, target.name, surface)
    _assert_project_boundary(store, expected)
    return (
        expected.is_dir()
        and target.resolve() == expected.resolve()
        and _read_managed_marker(expected, skill_id=target.name, surface=surface)
        is not None
    )


def _worktrees(context: RepositoryContext) -> tuple[Path, ...]:
    roots = tuple(root for root in repository_worktree_roots(context) if root.is_dir())
    for root in roots:
        if repository_common_dir(root) != context.common_dir:
            raise ValueError("worktree no longer belongs to the selected repository")
    return roots


def _projections(
    roots: tuple[Path, ...],
    store: Path,
    skill_id: str,
    surfaces: tuple[str, ...],
) -> list[dict[str, Any]]:
    projections = []
    for root in roots:
        for surface in surfaces:
            target = project_skill_target(root, skill_id, surface)
            shared = project_skill_target(store, skill_id, surface)
            projection = {
                "project": str(root),
                "surface": surface,
                "target": str(target),
                "shared_target": str(shared),
            }
            try:
                projection["status"] = _projection_status(
                    root, target, skill_id=skill_id, surface=surface
                )
            except (OSError, ValueError) as exc:
                projection.update(status="blocked", error=str(exc))
            projections.append(projection)
    return projections


def _projection_status(
    root: Path, target: Path, *, skill_id: str, surface: str
) -> str:
    _assert_project_boundary(root, target, allow_shared=True)
    relative = target.relative_to(root).as_posix()
    if git(root, "ls-files", "-z", "--", relative).stdout:
        raise ValueError(f"refusing to replace a Git-tracked skill: {target}")
    if target.is_symlink():
        return "current"
    if not target.exists():
        return "missing"
    _check_managed_copy(target, skill_id=skill_id, surface=surface)
    return "local_copy"


def _refuse_blocked_projections(projections: list[dict[str, Any]]) -> None:
    errors = [item["error"] for item in projections if item["status"] == "blocked"]
    if errors:
        raise ValueError("\n".join(errors))


def _check_managed_copy(
    path: Path, *, skill_id: str, surface: str, digest: str | None = None
) -> None:
    marker = None if path.is_symlink() else _read_managed_marker(
        path, skill_id=skill_id, surface=surface
    )
    recorded = marker.get("source_digest") if marker else None
    if not recorded or project_skill_digest(path) != recorded or (
        digest is not None and digest != recorded
    ):
        raise ValueError(f"refusing unmanaged or locally modified skill: {path}")


def _path_identity(path: Path) -> tuple[int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino


def _move_into_empty_path(source: Path, target: Path) -> None:
    if _path_identity(target) is not None:
        raise FileExistsError(f"skill path was created during the operation: {target}")
    source.rename(target)


def _recovery_path(target: Path) -> Path:
    return target.parent.parent / _RECOVERY_DIR / target.name


def _recovery_copies(items: list[dict[str, Any]]) -> list[dict[str, str]]:
    copies = []
    for item in items:
        target = Path(item["target"])
        previous = _recovery_path(target)
        if _path_identity(previous) is not None:
            copies.append({"target": str(target), "path": str(previous)})
    return copies


@dataclass
class _SkillChange:
    target: Path
    directory: Path
    previous: Path | None = None
    previous_check: Callable[[Path], None] | None = None
    installed_identity: tuple[int, int] | None = None
    installed_check: Callable[[Path], None] | None = None

    def detach(self, check: Callable[[Path], None], *, retain: bool = False) -> None:
        previous = self.directory / "previous"
        if retain:
            # An editor holding an open file can write here even after readback.
            # Keep the original inode outside the host's skill discovery root.
            previous = _recovery_path(self.target)
            if previous.parent.is_symlink():
                raise ValueError(f"skill recovery directory cannot be a symlink: {previous.parent}")
            previous.parent.mkdir(exist_ok=True)
            if _path_identity(previous) is not None:
                raise ValueError(f"move the retained skill copy before replacing this skill: {previous}")
        _move_into_empty_path(self.target, previous)
        self.previous = previous
        self.previous_check = check
        self.validate_previous()

    def validate_previous(self) -> None:
        if self.previous is not None and self.previous_check is not None:
            self.previous_check(self.previous)

    def publish(self, staged: Path, check: Callable[[Path], None] | None = None) -> None:
        identity = _path_identity(staged)
        if staged.is_symlink():
            # Publish without replacing a path created after preflight, and pin
            # this link's inode until rollback or commit is finished.
            os.link(staged, self.target, follow_symlinks=False)
        else:
            _move_into_empty_path(staged, self.target)
        self.installed_identity = identity
        self.installed_check = check

    def rollback(self) -> None:
        if self.installed_identity is not None and (
            _path_identity(self.target) == self.installed_identity
        ):
            installed = self.directory / "installed"
            self.target.rename(installed)
            try:
                # Validate what was actually moved. A save or replacement
                # between the identity check and rename must be preserved.
                if _path_identity(installed) != self.installed_identity:
                    raise ValueError(f"skill path changed during rollback: {self.target}")
                if self.installed_check is not None:
                    self.installed_check(installed)
            except (OSError, ValueError):
                _move_into_empty_path(installed, self.target)
        if self.previous is not None:
            _move_into_empty_path(self.previous, self.target)


def _begin_change(target: Path, changes: list[_SkillChange]) -> _SkillChange:
    target.parent.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=_CHANGE_DIR_PREFIX, dir=target.parent))
    change = _SkillChange(target, directory)
    changes.append(change)
    return change


@contextmanager
def _rollback_on_error() -> Iterator[list[_SkillChange]]:
    """Restore failed changes while retaining original skill copies on success."""
    changes: list[_SkillChange] = []
    try:
        yield changes
        for change in changes:
            change.validate_previous()
    except BaseException as exc:
        recovery = []
        for change in reversed(changes):
            try:
                change.rollback()
                shutil.rmtree(change.directory)
            except OSError as rollback_error:
                preserved = change.previous or change.directory
                recovery.append(f"{preserved}: {rollback_error}")
        if recovery:
            raise ValueError(
                f"{exc}; preserved skill recovery data at " + "; ".join(recovery)
            ) from exc
        raise
    else:
        for change in changes:
            shutil.rmtree(change.directory)


def _link(item: dict[str, Any], changes: list[_SkillChange]) -> None:
    target = Path(item["target"])
    shared = Path(item["shared_target"])
    root = Path(item["project"])
    surface = item["surface"]
    observed = _projection_status(root, target, skill_id=target.name, surface=surface)
    if observed != item["status"]:
        raise ValueError(f"worktree skill changed after preflight: {target}")
    if observed == "current":
        return
    change = _begin_change(target, changes)
    link = change.directory / "link"
    link.symlink_to(shared, target_is_directory=True)
    if observed == "local_copy":
        change.detach(
            partial(_check_managed_copy, skill_id=target.name, surface=surface),
            retain=True,
        )
    change.publish(link)


def _check_link(path: Path, *, target: Path, shared: Path) -> None:
    if path.is_symlink() and (target.parent / os.readlink(path)).resolve() == shared:
        return
    raise ValueError(f"worktree skill link changed after preflight: {target}")


def _remove_links(items: list[dict[str, Any]], changes: list[_SkillChange]) -> None:
    for item in items:
        if item["status"] != "current":
            continue
        target = Path(item["target"])
        shared = Path(item["shared_target"]).resolve()
        _assert_project_boundary(Path(item["project"]), target, allow_shared=True)
        change = _begin_change(target, changes)
        change.detach(partial(_check_link, target=target, shared=shared))


def _change_shared_copies(
    status: dict[str, Any], changes: list[_SkillChange], *, install: bool
) -> None:
    for item in status["surfaces"]:
        previous_status = item["status"]
        if previous_status == ("current" if install else "missing"):
            continue
        target = Path(item["target"])
        skill_id = status["skill_id"]
        surface = item["surface"]
        _assert_project_boundary(Path(status["project"]), target)
        change = _begin_change(target, changes)
        staged = change.directory / "copy"
        if install:
            _stage_managed_copy(
                Path(status["source"]), staged, skill_id=skill_id,
                surface=surface, source_digest=status["source_digest"],
            )
        check = partial(_check_managed_copy, skill_id=skill_id, surface=surface)
        if previous_status != "missing":
            change.detach(partial(check, digest=item["installed_digest"]), retain=True)
        if install:
            change.publish(staged, partial(check, digest=status["source_digest"]))


def _installed_skills(store: Path) -> list[tuple[str, str]]:
    skills = []
    for surface, relative in PROJECT_SKILL_SURFACE_ROOTS.items():
        root = store / relative
        if not root.exists():
            continue
        _assert_project_boundary(store, root / ".boundary-probe")
        for target in sorted(root.iterdir()):
            if target.name.startswith(_CHANGE_DIR_PREFIX):
                continue
            _assert_project_boundary(store, target)
            _check_managed_copy(target, skill_id=target.name, surface=surface)
            skills.append((target.name, surface))
    return skills


def manage_repository_skill(
    project: str | Path,
    skill_id: str,
    *,
    operation: str,
    surfaces: Iterable[str] | None = None,
    execute: bool = False,
    source_root: Path | None = None,
) -> dict[str, Any]:
    if operation not in {"status", "install", "uninstall"}:
        raise ValueError("unsupported repository skill operation")
    project_root = resolve_project_root(project, require_exists=True)
    context = resolve_repository_context(project_root)
    store = _store(context.common_dir)
    if execute:
        with exclusive_file_lock(store, operation="shared-project-skill"):
            return _manage(
                context,
                skill_id,
                operation=operation,
                surfaces=surfaces,
                execute=True,
                source_root=source_root,
            )
    return _manage(
        context,
        skill_id,
        operation=operation,
        surfaces=surfaces,
        execute=False,
        source_root=source_root,
    )


def _manage(
    context: RepositoryContext,
    skill_id: str,
    *,
    operation: str,
    surfaces: Iterable[str] | None,
    execute: bool,
    source_root: Path | None,
) -> dict[str, Any]:
    surfaces = _normalize_surfaces(surfaces)
    roots = _worktrees(context)
    store = _store(context.common_dir)
    status = inspect_project_skill(
        store, skill_id, surfaces=surfaces, source_root=source_root
    )
    connected = any((root / ".loopx" / "registry.json").is_file() for root in roots)
    if operation == "install" and not connected:
        raise ValueError("repository has no connected LoopX worktree")
    if operation != "status" and any(
        item["status"] in {"unmanaged", "locally_modified"}
        for item in status["surfaces"]
    ):
        raise ValueError("refusing unmanaged or locally modified shared skill storage")
    projections = _projections(roots, store, skill_id, surfaces)
    if operation != "status":
        _refuse_blocked_projections(projections)
    changed = (
        any(item["status"] != "current" for item in status["surfaces"])
        or any(item["status"] != "current" for item in projections)
    )
    if operation == "uninstall":
        if any(item["status"] == "local_copy" for item in projections):
            raise ValueError(
                "refusing to remove a worktree-local copy during shared uninstall"
            )
        changed = any(item["status"] != "missing" for item in status["surfaces"])
    packet = {
        **status,
        "delivery": "repository_shared_copy",
        "project": str(context.root),
        "project_connected": connected,
        "operation": operation,
        "mode": "execute" if execute else "preview",
        "worktrees": projections,
        "recovery_copies": _recovery_copies(status["surfaces"] + projections),
        "changed": changed,
    }
    if operation == "status" or not execute or not changed:
        return packet
    with _rollback_on_error() as changes:
        if operation == "install":
            _change_shared_copies(status, changes, install=True)
            for item in projections:
                _link(item, changes)
        else:
            _remove_links(projections, changes)
            _change_shared_copies(status, changes, install=False)
        readback = _manage(
            context,
            skill_id,
            operation="status",
            surfaces=surfaces,
            execute=False,
            source_root=source_root,
        )
        expected = "current" if operation == "install" else "missing"
        if readback["status"] != expected or any(
            item["status"] != expected for item in readback["worktrees"]
        ):
            raise ValueError("repository skill readback failed")
    return {**readback, "operation": operation, "mode": "execute", "changed": True}


def sync_repository_skills(
    project: str | Path,
    *,
    execute: bool = False,
) -> dict[str, Any]:
    project_root = resolve_project_root(project, require_exists=True)
    context = resolve_repository_context(project_root)
    store = _store(context.common_dir)
    if execute:
        with exclusive_file_lock(store, operation="shared-project-skill"):
            return _sync(context, store, execute=True)
    return _sync(context, store, execute=False)


def _sync(
    context: RepositoryContext,
    store: Path,
    *,
    execute: bool,
) -> dict[str, Any]:
    roots = _worktrees(context)
    projections = []
    for skill_id, surface in _installed_skills(store):
        projections.extend(_projections(roots, store, skill_id, (surface,)))
    _refuse_blocked_projections(projections)
    changed = [item for item in projections if item["status"] != "current"]
    if execute and changed:
        with _rollback_on_error() as changes:
            for item in changed:
                _link(item, changes)
            for item in changed:
                if not is_shared_skill_link(
                    Path(item["project"]), Path(item["target"])
                ):
                    raise ValueError("shared skill synchronization readback failed")
    return {
        "operation": "sync",
        "mode": "execute" if execute else "preview",
        "changed": bool(changed),
        "worktrees": projections,
        "recovery_copies": _recovery_copies(projections),
    }
