"""Private directory layout for reward-memory outcome receipts."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ...history import load_registry
from ...materials import find_registry_goal, goal_repo
from ...paths import PATH_SEGMENT_UNSAFE_RE


def _identity_token(value: str, *, fallback: str) -> str:
    readable = PATH_SEGMENT_UNSAFE_RE.sub("-", str(value or "")).strip("-") or fallback
    digest = hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()[:12]
    return f"{readable[:60]}-{digest}"


def _goal_repo(registry_path: Path, goal_id: str) -> Path:
    goal = find_registry_goal(load_registry(registry_path), goal_id)
    resolved = goal_repo(goal) if goal else None
    if resolved is None:
        raise ValueError(f"goal `{goal_id}` repository is unavailable")
    repo = Path(resolved)
    if not repo.is_dir():
        raise ValueError(f"goal `{goal_id}` repository is unavailable")
    return repo


def _codex_app_outcome_directory(repo: Path, *, goal_id: str, agent_id: str) -> Path:
    return (
        repo
        / ".local"
        / "loopx"
        / "reward-memory-app-outcomes"
        / _identity_token(goal_id, fallback="goal")
        / _identity_token(agent_id, fallback="agent")
    )


def codex_app_outcome_candidate_sidecar_path(
    repo: Path,
    *,
    goal_id: str,
    agent_id: str,
    candidate_id: str,
) -> Path:
    directory = _codex_app_outcome_directory(repo, goal_id=goal_id, agent_id=agent_id)
    return directory / f"{_identity_token(candidate_id, fallback='candidate')}.json"


def codex_app_outcome_directory_missing(
    registry_path: Path, *, goal_id: str, agent_id: str
) -> bool:
    """Prove that this Goal and Agent have no stored App outcome namespace."""
    try:
        repo = _goal_repo(registry_path, goal_id)
    except (OSError, RuntimeError, TypeError, ValueError):
        # Keep the existing owner's diagnostic when the project source is uncertain.
        return False
    try:
        _codex_app_outcome_directory(repo, goal_id=goal_id, agent_id=agent_id).stat()
    except FileNotFoundError:
        return True
    except OSError:
        # An unreadable namespace still needs the owner's fail-open readback.
        return False
    return False
