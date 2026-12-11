"""Align `loopx turn` workflow-skill discovery and loading with `loopx quota`.

Reuses LoopX's canonical packaged skill catalog (`PACKAGED_HOST_SKILL_IDS`),
installed host skills directory, and `workflow_skill_install` without leaking
local filesystem paths into public-safe Turn prompts or crossing symlink
isolation boundaries.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import os
from pathlib import Path
import re
from typing import Any

from ...skill_install_readback import (
    PACKAGED_HOST_SKILL_IDS,
    configured_host_skills_dir,
)
from ...workflow_skill_install import (
    resolve_workflow_skill_source,
    workflow_skill_install,
)
from ..quota.execution_prompt_rules import WORKFLOW_SKILLS_ROUTING_RULE

_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---(?:\s*\n|\Z)", re.DOTALL)
_DESCRIPTION_LINE_RE = re.compile(r"^description\s*:\s*(.+)$", re.MULTILINE)
_DESCRIPTION_MAX_CHARS = 180


def _extract_skill_description(skill_md: Path) -> str:
    """Extract a bounded, single-line public-safe description from SKILL.md frontmatter."""
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    front = _FRONTMATTER_RE.match(text)
    if not front:
        return ""
    match = _DESCRIPTION_LINE_RE.search(front.group(1))
    if not match:
        return ""
    raw = match.group(1).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
        raw = raw[1:-1]
    collapsed = " ".join(raw.split())
    if len(collapsed) > _DESCRIPTION_MAX_CHARS:
        return collapsed[: _DESCRIPTION_MAX_CHARS - 3].rstrip() + "..."
    return collapsed


def _installed_skill_md(skills_dir: Path | None, skill_id: str) -> Path | None:
    if skills_dir is None:
        return None
    candidate = skills_dir / skill_id / "SKILL.md"
    return candidate if candidate.is_file() else None


def discover_turn_workflow_skills(
    *,
    project: Path | None = None,
    skills_dir: Path | None = None,
) -> list[dict[str, str]]:
    """Return public-safe LoopX workflow skill descriptors aligned with `loopx quota`.

    Order is deterministic: canonical `PACKAGED_HOST_SKILL_IDS` (starting with
    `loopx-project`), followed by any additional project-scoped `loopx-*` skills
    under `<project>/.agents/skills`. Never includes local filesystem paths.
    """
    installed_root = skills_dir
    if installed_root is None:
        try:
            installed_root = configured_host_skills_dir(os.environ)
        except OSError:
            installed_root = None

    packaged_root: Path | None = None
    try:
        source = resolve_workflow_skill_source()
        if source.get("available") and source.get("skills_root"):
            packaged_root = Path(source["skills_root"])
    except Exception:
        packaged_root = None

    discovered: list[dict[str, str]] = []
    seen: set[str] = set()
    for skill_id in PACKAGED_HOST_SKILL_IDS:
        installed_md = _installed_skill_md(installed_root, skill_id)
        packaged_md = _installed_skill_md(packaged_root, skill_id)
        skill_md = installed_md or packaged_md
        if skill_md is None:
            continue
        discovered.append({
            "skill_id": skill_id,
            "source_scope": "installed" if installed_md is not None else "packaged",
            "description": _extract_skill_description(skill_md),
        })
        seen.add(skill_id)

    if project is not None:
        project_skills_root = Path(project) / ".agents" / "skills"
        if project_skills_root.is_dir() and not project_skills_root.is_symlink():
            for entry in sorted(project_skills_root.iterdir(), key=lambda p: p.name):
                skill_id = entry.name
                if skill_id in seen or not skill_id.startswith("loopx-"):
                    continue
                if entry.is_symlink() or not entry.is_dir():
                    continue
                skill_md = entry / "SKILL.md"
                if not skill_md.is_file():
                    continue
                discovered.append({
                    "skill_id": skill_id,
                    "source_scope": "project",
                    "description": _extract_skill_description(skill_md),
                })
                seen.add(skill_id)
    return discovered


def format_turn_workflow_skills_prompt_block(
    *,
    skills: Sequence[Mapping[str, str]] | None = None,
    include_catalog: bool = False,
) -> str:
    """Format deterministic, public-safe workflow-skill routing (and optional catalog)."""
    if not include_catalog or not skills:
        return WORKFLOW_SKILLS_ROUTING_RULE
    lines = [WORKFLOW_SKILLS_ROUTING_RULE, "Loaded LoopX workflow skills (public-safe catalog):"]
    for item in skills:
        skill_id = str(item.get("skill_id") or "").strip()
        if not skill_id:
            continue
        desc = str(item.get("description") or "").strip()
        lines.append(f"- {skill_id}: {desc}" if desc else f"- {skill_id}")
    return "\n".join(lines)


def ensure_turn_codex_workflow_skills(codex_home: Path) -> dict[str, Any]:
    """Ensure `loopx-project` and packaged LoopX workflow skills are loaded in `CODEX_HOME/skills`.

    Idempotent and non-destructive:
    - Returns immediately when all `PACKAGED_HOST_SKILL_IDS` are already present.
    - Never creates a missing `codex_home` directory or follows a symlinked `skills/` root.
    - Degrades gracefully when `codex_home` is read-only or packaged skill sources are absent.
    """
    home = codex_home.expanduser()
    if not home.is_dir() or home.is_symlink():
        return {
            "ok": True,
            "status": "skipped_missing_home",
            "installed_skill_ids": [],
        }
    skills_dir = home / "skills"
    if skills_dir.is_symlink():
        return {
            "ok": False,
            "status": "skipped_symlink_skills_dir",
            "installed_skill_ids": [],
        }
    missing = [
        skill_id
        for skill_id in PACKAGED_HOST_SKILL_IDS
        if not (skills_dir / skill_id / "SKILL.md").is_file()
    ]
    if not missing:
        return {
            "ok": True,
            "status": "already_loaded",
            "installed_skill_ids": list(PACKAGED_HOST_SKILL_IDS),
        }
    if not os.access(home, os.W_OK) or (skills_dir.exists() and not os.access(skills_dir, os.W_OK)):
        return {
            "ok": True,
            "status": "skipped_unwritable",
            "missing_skill_ids": missing,
            "installed_skill_ids": [],
        }
    source = resolve_workflow_skill_source()
    if not source.get("available"):
        return {
            "ok": True,
            "status": "skipped_source_unavailable",
            "missing_skill_ids": missing,
            "installed_skill_ids": [],
        }
    try:
        result = workflow_skill_install(
            skills_dir=skills_dir,
            execute=True,
            preserve_existing=True,
        )
    except OSError:
        return {
            "ok": True,
            "status": "skipped_install_error",
            "missing_skill_ids": missing,
            "installed_skill_ids": [],
        }
    return {
        "ok": bool(result.get("ok")),
        "status": "installed" if result.get("ok") else "install_incomplete",
        "missing_skill_ids": missing,
        "installed_skill_ids": list(PACKAGED_HOST_SKILL_IDS) if result.get("ok") else [],
    }
