from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .core import (
        PROJECT_SKILL_MANAGED_MARKER,
        PROJECT_SKILL_MARKER_SCHEMA_VERSION,
        PROJECT_SKILL_SCOPE,
        PROJECT_SKILL_SCOPE_FILE,
        PROJECT_SKILL_SURFACES,
        PROJECT_SKILL_SURFACE_ROOTS,
        canonical_project_skill_source,
        classify_host_skill_sources,
        discover_project_scoped_skill_ids,
        install_project_skill,
        inspect_project_skill,
        project_skill_digest,
        project_skill_target,
        uninstall_project_skill,
    )

__all__ = [
    "PROJECT_SKILL_MANAGED_MARKER",
    "PROJECT_SKILL_MARKER_SCHEMA_VERSION",
    "PROJECT_SKILL_SCOPE",
    "PROJECT_SKILL_SCOPE_FILE",
    "PROJECT_SKILL_SURFACES",
    "PROJECT_SKILL_SURFACE_ROOTS",
    "canonical_project_skill_source",
    "classify_host_skill_sources",
    "discover_project_scoped_skill_ids",
    "install_project_skill",
    "inspect_project_skill",
    "project_skill_digest",
    "project_skill_target",
    "uninstall_project_skill",
]


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".core", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
