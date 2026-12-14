from __future__ import annotations

import ast
import hashlib
import os
import re
import stat
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path


# One alphabet for repository-relative file-name segments. Callers keep their
# own fallback, truncation and digest policy.
PATH_SEGMENT_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")

DEFAULT_RUNTIME_ROOT = Path.home() / ".loopx"
LEGACY_RUNTIME_ROOT = Path.home() / ".codex" / "loopx"
DEFAULT_PROJECT_REGISTRY = Path(".loopx") / "registry.json"
DEFAULT_PROJECT_GOALS = Path(".loopx") / "goals"
LEGACY_PROJECT_GOALS = Path(".codex") / "goals"
RESTORED_RUNTIME_MARKER = ".loopx-restored-inert"
GLOBAL_REGISTRY_FILENAME = "registry.global.json"
SHELL_DEFAULT_GLOBAL_REGISTRY = '"$HOME/.loopx/registry.global.json"'
SHELL_LEGACY_GLOBAL_REGISTRY = '"$HOME/.codex/loopx/registry.global.json"'
OPERATION_DELIVERY_JOURNAL_DIR_ENV = "LOOPX_OPERATION_DELIVERY_JOURNAL_DIR"


def operation_delivery_journal_roots(
    runtime_root: Path, *, configured_directory: str | None = None,
) -> tuple[Path, ...]:
    """Return the historical location and the selected journal, in that order."""
    runtime = runtime_root.expanduser().resolve()
    legacy = runtime.parent / f".{runtime.name}-operation-delivery"
    configured = (
        os.environ.get(OPERATION_DELIVERY_JOURNAL_DIR_ENV, "")
        if configured_directory is None else configured_directory
    )
    if not configured:
        return (legacy,)
    directory = Path(configured).expanduser()
    if not directory.is_absolute():
        raise ValueError(f"{OPERATION_DELIVERY_JOURNAL_DIR_ENV} must be an absolute directory")
    namespace = hashlib.sha256(os.fsencode(runtime)).hexdigest()
    selected = directory.resolve() / f"operation-delivery-{namespace}"
    if selected.resolve().is_relative_to(runtime):
        raise ValueError(f"{OPERATION_DELIVERY_JOURNAL_DIR_ENV} must retain the journal outside the runtime snapshot")
    return legacy, selected


def operation_delivery_journal_root(runtime_root: Path) -> Path:
    """Locate the dispatch journal that must survive recovery of a runtime."""
    return operation_delivery_journal_roots(runtime_root)[-1]


def operation_delivery_route_directory(runtime_root: Path) -> Path:
    """Locate the account's journal binding independently of the restored runtime."""
    runtime = runtime_root.expanduser().resolve()
    namespace = hashlib.sha256(os.fsencode(runtime)).hexdigest()
    directory = Path.home().resolve() / ".loopx-operation-delivery-routes" / namespace
    if directory.is_relative_to(runtime):
        return runtime.parent / f".{runtime.name}-operation-delivery-route"
    return directory


class RuntimeRouteStatus(StrEnum):
    """Local filesystem discovery vocabulary; never persisted Goal authority."""
    FRESH = "fresh"
    CURRENT = "current"
    LEGACY = "legacy"
    CONFLICT = "conflict"
    INVALID = "invalid"
    CONFIGURED = "configured"


def codex_automation_database(home: Path) -> Path:
    """Use the current App store, retaining the legacy layout on older installs."""
    current = home / "sqlite/codex.db"
    legacy = home / "sqlite/codex-dev.db"
    if not current.exists() and legacy.is_file():
        return legacy
    return current


def default_goal_state_file(project: Path, goal_id: str) -> Path:
    return project / DEFAULT_PROJECT_GOALS / goal_id / "ACTIVE_GOAL_STATE.md"


def legacy_goal_state_file(project: Path, goal_id: str) -> Path:
    return project / LEGACY_PROJECT_GOALS / goal_id / "ACTIVE_GOAL_STATE.md"


# Single owner for the goal-id traversal rule; callers keep their own fields and errors.
def validate_goal_id_path_segment(goal_id: str) -> str:
    """Return a goal id that is safe to use as one path segment."""

    value = str(goal_id or "").strip()
    if not value:
        raise ValueError("goal id is required")
    if value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError("goal id must be a single path segment")
    if Path(value).name != value:
        raise ValueError("goal id must not include path traversal")
    return value


def registered_goal_state_file(
    project: Path, goal_id: str, registry: dict[str, object] | None = None
) -> Path:
    """Keep an existing registration on its declared path until migration."""

    if isinstance(registry, dict):
        goals = registry.get("goals")
        if isinstance(goals, list):
            for goal in goals:
                if not isinstance(goal, dict) or goal.get("id") != goal_id:
                    continue
                value = goal.get("state_file")
                if isinstance(value, str) and value:
                    path = Path(value).expanduser()
                    return path if path.is_absolute() else project / path
        declared_root = registry.get("common_runtime_root")
        if declared_root and Path(str(declared_root)).expanduser() == LEGACY_RUNTIME_ROOT:
            return legacy_goal_state_file(project, goal_id)
    return default_goal_state_file(project, goal_id)


def require_single_goal_state_route(project: Path, goal_id: str, selected: Path) -> None:
    """Avoid bootstrapping a second default state file for the same Goal."""

    current = default_goal_state_file(project, goal_id)
    legacy = legacy_goal_state_file(project, goal_id)
    if selected == current and legacy.exists():
        raise ValueError(
            f"legacy Goal state exists at {legacy}; restore its registration or "
            "migrate it explicitly before bootstrapping this Goal"
        )
    if selected == legacy and current.exists():
        raise ValueError(
            f"new Goal state already exists at {current}; resolve the route "
            "conflict before bootstrapping this Goal"
        )


def default_public_scan_root() -> str:
    """Return the bounded LoopX package root used by public scans."""

    return str(Path(__file__).resolve().parent)


def default_registry_path() -> Path:
    value = os.environ.get("LOOPX_REGISTRY")
    if value:
        return Path(value).expanduser()
    return DEFAULT_PROJECT_REGISTRY


def _is_redirected_path(path: Path) -> bool:
    """Reject symlinks, junctions and other Windows reparse-point routes."""
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        return True
    try:
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
    except FileNotFoundError:
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


_WORKBENCH_SIBLING_DIRS = frozenset({"workbench", "loochat"})


def _is_default_root_sibling_workspace(root: Path, path: Path) -> bool:
    """LoopX Workbench keeps standalone workspace state under ~/.loopx/workbench
    (and legacy ~/.loopx/loochat) independently of Core's Goal runtime route.
    Only real, unlinked directories directly under DEFAULT_RUNTIME_ROOT qualify.
    """
    return (
        root == DEFAULT_RUNTIME_ROOT
        and path.name in _WORKBENCH_SIBLING_DIRS
        and not _is_redirected_path(path)
        and path.is_dir()
    )


def _runtime_root_has_machine_state(root: Path) -> bool:
    """Separate a HOME project's declared files from machine-owned state."""

    if not root.is_dir():
        return False
    project_registry = root / DEFAULT_PROJECT_REGISTRY.name
    project_owned: set[str] = set()
    if root == DEFAULT_RUNTIME_ROOT and project_registry.is_file() and not _is_redirected_path(project_registry):
        from .control_plane.projects.registry_codec import load_registry
        from .file_lock import _lock_path, lock_holder_paths, lock_incident_path

        try:
            registry = load_registry(project_registry)
        except (OSError, ValueError):
            return True  # Unclassified existing state requires an explicit route.
        project_owned = {
            project_registry.name, _lock_path(project_registry).name,
            lock_incident_path(project_registry).name,
            *(holder.name for holder in lock_holder_paths(project_registry)),
        }
        goal_root = root / DEFAULT_PROJECT_GOALS.name
        declared_dirs = set()
        for goal in registry.get("goals", []):
            if not isinstance(goal, dict) or not isinstance(goal.get("state_file"), str):
                continue
            state = Path(goal["state_file"]).expanduser()
            state = state if state.is_absolute() else root.parent / state
            if state.name == "ACTIVE_GOAL_STATE.md" and state.parent.parent == goal_root:
                declared_dirs.add(state.parent)
        if goal_root.is_dir() and not _is_redirected_path(goal_root) and all(
            child in declared_dirs and child.is_dir() and not _is_redirected_path(child)
            for child in goal_root.iterdir()
        ):
            project_owned.add(goal_root.name)
    return any(
        child.name not in project_owned
        and not _is_route_observation(child)
        and not _is_default_root_sibling_workspace(root, child)
        for child in root.iterdir()
    )


def _is_route_observation(path: Path) -> bool:
    """Known host observations/leases do not declare a machine state route.

    Keep every unknown file, directory or redirected entry authoritative for
    discovery. This recognizes existing producer layouts, never deletes them.
    """
    from .rollout_event_log import DEFAULT_ROLLOUT_EVENT_LOG_NAME

    if _is_redirected_path(path):
        return False
    # Lock metadata beside the root's own global registry. The native effect
    # runtime locks every registry it writes through, and the Windows holder
    # record plus the timeout incident channel persist after release (see
    # docs/reference/protocols/file-lock-acquisition-v0.md), so neither a
    # later read nor an archive restored on another platform may read them
    # back as a second authority. Spelled here because file_lock imports this
    # module.
    global_lock_name = GLOBAL_REGISTRY_FILENAME + ".lock"
    if path.name in {
        global_lock_name,
        GLOBAL_REGISTRY_FILENAME + ".ts-effect.lock",
        f"{global_lock_name}.holder",
        f"{global_lock_name}.holder.json",
        f"{global_lock_name}.incidents.jsonl",
    }:
        return path.is_file()
    if path.name == "lark-consumers" and path.is_dir():
        import re

        return all(
            not _is_redirected_path(child) and child.is_file()
            and re.fullmatch(r"[0-9a-f]{32}\.lock", child.name)
            for child in path.iterdir()
        )
    if path.name != "runtime" or not path.is_dir():
        return False
    for goals in path.iterdir():
        if goals.name != "goals" or _is_redirected_path(goals) or not goals.is_dir():
            return False
        for goal in goals.iterdir():
            if _is_redirected_path(goal) or not goal.is_dir():
                return False
            for entry in goal.iterdir():
                if (_is_redirected_path(entry) or not entry.is_file()
                        or entry.name not in {DEFAULT_ROLLOUT_EVENT_LOG_NAME,
                                              DEFAULT_ROLLOUT_EVENT_LOG_NAME + ".lock"}):
                    return False
    return True


def default_runtime_route() -> dict[str, object]:
    """Inspect the two default routes without creating either one."""

    current = global_registry_path(DEFAULT_RUNTIME_ROOT)
    legacy = global_registry_path(LEGACY_RUNTIME_ROOT)
    roots = (DEFAULT_RUNTIME_ROOT, LEGACY_RUNTIME_ROOT)
    unreadable: OSError | None = None
    try:
        current_exists = current.exists() or current.is_symlink()
        legacy_exists = legacy.exists() or legacy.is_symlink()
        invalid = any(
            _is_redirected_path(path) or not path.is_file()
            for path, present in ((current, current_exists), (legacy, legacy_exists))
            if present
        )
        invalid = invalid or any(
            _is_redirected_path(root) or (root.exists() and not root.is_dir()) for root in roots
        )
        # Machine configuration and extension activation can predate the first
        # Goal registry. Preserve any existing state in an owned default root;

        current_state, legacy_state = (
            _runtime_root_has_machine_state(root) for root in roots
        ) if not invalid else (False, False)
    except OSError as error:
        # A root that can be seen but not searched or listed (for example inside a host
        # sandbox) cannot be classified; report it instead of failing with a traceback.
        unreadable = error
        current_exists = legacy_exists = current_state = legacy_state = False
        invalid = True
    if invalid:
        status = RuntimeRouteStatus.INVALID
    elif current_state and legacy_state:
        status = RuntimeRouteStatus.CONFLICT
    elif legacy_state:
        status = RuntimeRouteStatus.LEGACY
    elif current_state:
        status = RuntimeRouteStatus.CURRENT
    else:
        status = RuntimeRouteStatus.FRESH
    selected = LEGACY_RUNTIME_ROOT if status == "legacy" else DEFAULT_RUNTIME_ROOT
    recommended_action = None
    if status == "conflict":
        recommended_action = (
            "Use --registry alone with a concrete registry file that declares its runtime "
            "to follow the registered Goal sources. Use --runtime-root for an explicit "
            "single-runtime operation. Inspect both roots before migration."
        )
    elif status == "invalid" and unreadable is not None:
        recommended_action = (
            f"A default runtime root cannot be inspected ({unreadable.strerror}: "
            f"{unreadable.filename}). Allow read access to it, or pass --runtime-root "
            "or --registry explicitly."
        )
    elif status == "invalid":
        recommended_action = (
            "A default runtime root is linked or not a directory, or a default "
            "registry path is not a regular file; inspect it before continuing."
        )
    elif status == "legacy":
        recommended_action = (
            "Preview `loopx migrate-local-state`; existing state remains on its legacy route."
            if legacy_exists else
            "Existing machine state remains on its legacy route without a Goal registry. "
            "Ordinary registration will use that route; directory migration requires "
            "a registered global registry."
        )
    return {
        "status": status,
        "selected_runtime_root": str(selected),
        "target_runtime_root": str(DEFAULT_RUNTIME_ROOT),
        "legacy_runtime_root": str(LEGACY_RUNTIME_ROOT),
        "target_registry_exists": current_exists,
        "legacy_registry_exists": legacy_exists,
        "recommended_action": recommended_action,
    }


def select_default_runtime_root() -> Path:
    route = default_runtime_route()
    if route["status"] == "conflict":
        conflict = (
            "Both default LoopX registries exist."
            if route["target_registry_exists"] and route["legacy_registry_exists"]
            else "Both default LoopX runtime roots contain state."
        )
        raise ValueError(f"{conflict} {route['recommended_action']}")
    if route["status"] == "invalid":
        raise ValueError(str(route["recommended_action"]))
    return Path(str(route["selected_runtime_root"]))


def configured_runtime_route(
    *, registry_path: Path | None = None, runtime_root_override: str | None = None,
) -> dict[str, object]:
    """Diagnose the caller's selected route, preserving default-route facts."""
    route = default_runtime_route()
    from .control_plane.projects.registry_codec import load_registry

    try:
        registry = load_registry(registry_path) if registry_path and registry_path.exists() else {}
        if not runtime_root_override and not registry.get("common_runtime_root"):
            return route
        selected = resolve_runtime_root(registry, runtime_root_override, registry_path=registry_path)
        invalid = _is_redirected_path(selected) or (selected.exists() and not selected.is_dir())
        route.update(
            default_status=route["status"],
            status=RuntimeRouteStatus.INVALID if invalid else RuntimeRouteStatus.CONFIGURED,
            selected_runtime_root=str(selected),
            recommended_action="Configured runtime root must be an unlinked directory." if invalid else None,
        )
    except (OSError, ValueError) as error:
        route.update(default_status=route["status"], status=RuntimeRouteStatus.INVALID, recommended_action=str(error))
    return route


def shell_selected_global_registry() -> str:
    selected = select_default_runtime_root()
    return (
        SHELL_LEGACY_GLOBAL_REGISTRY
        if selected == LEGACY_RUNTIME_ROOT
        else SHELL_DEFAULT_GLOBAL_REGISTRY
    )


def global_registry_path(runtime_root: Path | None = None) -> Path:
    selected = runtime_root if runtime_root is not None else select_default_runtime_root()
    return selected / GLOBAL_REGISTRY_FILENAME


def _expand_user_path(value: str | Path, *, field: str) -> Path:
    try:
        return Path(value).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{field} could not expand home directory: {exc}") from exc


def registry_project_root(registry_path: Path) -> Path:
    """Return the project root that owns a registry path.

    Project registries conventionally live at ``<project>/.loopx/registry.json``.
    Standalone fixtures and global registries live directly under their owning
    root.  Keeping this rule here prevents relative runtime paths from silently
    depending on the caller's current working directory.
    """

    expanded = _expand_user_path(registry_path, field="registry_path").resolve()
    parent = expanded.parent
    return parent.parent if parent.name == ".loopx" else parent


def goal_state_file_from_record(
    goal: Mapping[str, object],
    *,
    registry_path: Path,
) -> Path | None:
    """Resolve the state file a Goal record declares, for hook payloads.

    Absolute values win. A project registry already owns its project, so a
    relative value resolves there as it always has. A global registry lives in
    the runtime root instead, which would point the hook at a file the project
    never wrote; there the Goal's own repo decides, with the registry directory
    as the last fallback, which is the rule the retired-goal route already uses.
    """

    value = goal.get("state_file")
    if not value:
        return None
    path = Path(str(value)).expanduser()
    if path.is_absolute():
        return path
    expanded = registry_path.expanduser()
    if expanded.parent.name == ".loopx":
        return registry_project_root(expanded) / path
    repo = goal.get("repo")
    if repo:
        return Path(str(repo)).expanduser() / path
    return expanded.parent / path


def _validated_runtime_root_value(raw: object, *, field: str) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, (str, Path)):
        raise ValueError(f"{field} must be a path string")
    text = str(raw)
    if not text:
        return None
    if not text.strip():
        raise ValueError(f"{field} must not be whitespace-only")
    return text


def resolve_runtime_root(
    registry: dict[str, object],
    override: str | None = None,
    *,
    registry_path: Path | None = None,
) -> Path:
    field = "runtime_root"
    value = _validated_runtime_root_value(override, field=field)
    if value is None:
        field = "common_runtime_root"
        raw_declared = registry.get("common_runtime_root") if isinstance(registry, dict) else None
        value = _validated_runtime_root_value(raw_declared, field=field)
    if value is None:
        return select_default_runtime_root()

    runtime_root = _expand_user_path(value, field=field)
    if runtime_root.is_absolute() or registry_path is None:
        return runtime_root
    return registry_project_root(registry_path) / runtime_root


def effective_runtime_root(
    registry_path: Path,
    runtime_root_override: str | Path | None,
) -> Path:
    """Resolve the one runtime root every writer hook of a CLI call must share.

    ``--runtime-root`` wins when given; otherwise the registry's
    ``common_runtime_root`` applies, and a relative value resolves against the
    registry's project root rather than the caller's working directory. Todo,
    follow-up, handoff-mode, and task-lease hooks all consume this value so one
    goal never splits into two candidate lineages.
    """

    override = _validated_runtime_root_value(runtime_root_override, field="runtime_root")
    if override is not None:
        return resolve_runtime_root({}, override, registry_path=registry_path)
    # The codec imports path constants; load it at this call boundary to avoid
    # a module cycle. No capture or drain owner participates in route selection.
    from .control_plane.projects.registry_codec import load_registry

    registry = load_registry(registry_path)
    return resolve_runtime_root(registry, None, registry_path=registry_path)


def rel_or_abs(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


GIT_BYTE_PATH_PREFIX = "git-bytes:"


def display_path_text(path: Path | str) -> str:
    """Render a pathname so a UTF-8 reader can always parse the report.

    ``os.fsdecode`` keeps the bytes of a name that is not valid UTF-8 as lone
    surrogates (PEP 383). A report that printed such a name verbatim writes
    bytes no strict UTF-8 reader accepts, and the JSON consumer then cannot
    read the finding that named the file. An ordinary name is returned
    unchanged; any other name keeps its exact bytes in a ``git-bytes:``
    labelled ``repr``, the marker the issue-fix artifact already uses.

    A legal name can spell the reserved label itself (``git-bytes:b"x"`` is a
    valid POSIX filename), and writing it verbatim would make one label stand
    for two different Git records. Such a name is escaped as well, so the label
    space stays disjoint: an ordinary name never opens with the prefix, and two
    escaped labels differ exactly when their byte strings do. Recover the
    record behind a label with :func:`display_path_bytes`.
    """

    text = str(path)
    if not text.startswith(GIT_BYTE_PATH_PREFIX) and _is_utf8(text):
        return text
    return f"{GIT_BYTE_PATH_PREFIX}{os.fsencode(text)!r}"


def display_report_text(text: str) -> str:
    """Render a diagnostic string so a UTF-8 reader can always parse it.

    A message often names a file the report cannot spell.  Escaping the whole
    sentence would hide what the finding is about, so each maximal run of
    PEP 383 surrogate-escaped bytes is written as a ``git-bytes:`` label inside
    the message; :func:`display_path_bytes` recovers those bytes, and ordinary
    text keeps its original spelling.
    """

    if _is_utf8(text):
        return text
    parts: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if run:
            parts.append(f"{GIT_BYTE_PATH_PREFIX}{os.fsencode(''.join(run))!r}")
            run.clear()

    for character in text:
        if 0xDC80 <= ord(character) <= 0xDCFF:
            run.append(character)
        else:
            flush()
            parts.append(character)
    flush()
    return "".join(parts)


def display_path_bytes(text: str) -> bytes:
    """Recover the pathname bytes a display label names."""

    if not text.startswith(GIT_BYTE_PATH_PREFIX):
        return os.fsencode(text)
    record = ast.literal_eval(text[len(GIT_BYTE_PATH_PREFIX):])
    if not isinstance(record, (bytes, bytearray)):
        raise ValueError("a git-bytes label must carry a bytes literal")
    return bytes(record)


def _is_utf8(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True
