"""Locate the legacy React dashboard tree across its deprecation migration."""
from __future__ import annotations

from pathlib import Path

LEGACY_DASHBOARD_CANDIDATES: tuple[str, ...] = (
    "deprecated/dashboard",
    "apps/presentation/dashboard",
)


def legacy_dashboard_relpath(repo_root: Path) -> str:
    """Return the relative POSIX path to the legacy dashboard inside repo_root.

    Prefers ``deprecated/dashboard`` once relocated, falling back to
    ``apps/presentation/dashboard`` while the tree remains at its original path.
    """
    for candidate in LEGACY_DASHBOARD_CANDIDATES:
        if (repo_root / candidate / "package.json").is_file():
            return candidate
    for candidate in LEGACY_DASHBOARD_CANDIDATES:
        if (repo_root / candidate).is_dir():
            return candidate
    return LEGACY_DASHBOARD_CANDIDATES[-1]


def legacy_dashboard_dir(repo_root: Path) -> Path:
    """Return the absolute path to the legacy dashboard directory inside repo_root."""
    return repo_root / legacy_dashboard_relpath(repo_root)
