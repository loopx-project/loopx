"""Deliver managed skills with opt-in Git-repository-scoped sharing.

Git membership and filesystem effects stay in this Python provider. Goal
activation and quality policy retain their existing owners.
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any, Iterable, Iterator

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
    _install_copies,
    _normalize_surfaces,
    _read_managed_marker,
    _uninstall_copies,
    inspect_project_skill,
    project_skill_digest,
    project_skill_target,
)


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
    marker = _read_managed_marker(target, skill_id=skill_id, surface=surface)
    if marker is None or project_skill_digest(target) != marker.get("source_digest"):
        raise ValueError(f"refusing unmanaged or locally modified skill: {target}")
    return "local_copy"


def _refuse_blocked_projections(projections: list[dict[str, Any]]) -> None:
    errors = [item["error"] for item in projections if item["status"] == "blocked"]
    if errors:
        raise ValueError("\n".join(errors))


@contextmanager
def _rollback_on_error(paths: list[Path], common_dir: Path) -> Iterator[None]:
    """Retain original files, copies and links until the whole operation reads back."""
    with tempfile.TemporaryDirectory(
        prefix=".loopx-skill-rollback-", dir=common_dir
    ) as name:
        saved = []
        for index, path in enumerate(dict.fromkeys(paths)):
            backup = Path(name) / str(index)
            if path.is_symlink():
                backup.symlink_to(os.readlink(path), target_is_directory=True)
            elif path.is_dir():
                shutil.copytree(path, backup)
            elif path.exists():
                shutil.copy2(path, backup)
            saved.append((path, backup))
        try:
            yield
        except BaseException:
            for path, backup in reversed(saved):
                if path.is_symlink() or path.is_file():
                    path.unlink()
                elif path.is_dir():
                    shutil.rmtree(path)
                if backup.is_symlink():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.symlink_to(os.readlink(backup), target_is_directory=True)
                elif backup.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(backup), path)
            raise


def _link(item: dict[str, Any]) -> None:
    target = Path(item["target"])
    shared = Path(item["shared_target"])
    if target.is_symlink() and target.resolve() == shared.resolve():
        return
    root = Path(item["project"])
    _assert_project_boundary(root, target)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".loopx-skill-link-", dir=target.parent
    ) as name:
        link = Path(name) / target.name
        link.symlink_to(shared, target_is_directory=True)
        if target.is_dir():
            shutil.move(str(target), Path(name) / "previous")
        os.replace(link, target)


def _installed_skills(store: Path) -> list[tuple[str, str]]:
    skills = []
    for surface, relative in PROJECT_SKILL_SURFACE_ROOTS.items():
        root = store / relative
        if not root.exists():
            continue
        _assert_project_boundary(store, root / ".boundary-probe")
        for target in sorted(root.iterdir()):
            _assert_project_boundary(store, target)
            marker = _read_managed_marker(target, skill_id=target.name, surface=surface)
            if (
                marker is None
                or project_skill_digest(target) != marker.get("source_digest")
            ):
                raise ValueError(
                    f"shared skill is unmanaged or locally modified: {target}"
                )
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
    context = resolve_repository_context(project)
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
        "changed": changed,
    }
    if operation == "status" or not execute or not changed:
        return packet
    paths = [Path(item["target"]) for item in status["surfaces"] + projections]
    with _rollback_on_error(paths, context.common_dir):
        if operation == "install":
            _install_copies(status, execute=True)
            for item in projections:
                _link(item)
        else:
            for item in projections:
                target = Path(item["target"])
                if target.is_symlink():
                    target.unlink()
            _uninstall_copies(status, execute=True)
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
    context = resolve_repository_context(project)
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
        with _rollback_on_error(
            [Path(item["target"]) for item in changed], context.common_dir
        ):
            for item in changed:
                _link(item)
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
    }
