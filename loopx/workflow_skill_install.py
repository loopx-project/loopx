from __future__ import annotations

from typing import Any, Iterator, Mapping, cast

from contextlib import contextmanager
from importlib.metadata import PackageNotFoundError, distribution
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sys
import tempfile

from . import __version__
from .hosts.agy import antigravity_config_home
from .file_lock import exclusive_file_lock
from .python_install_owner import installed_loopx_distribution, interpreter_invocation
from .skill_install_readback import (
    ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
    PACKAGED_HOST_SKILL_IDS,
    PYTHON_DISTRIBUTION_SKILL_INSTALL_MODE,
    PYTHON_DISTRIBUTION_SKILL_INSTALL_OWNER,
    SKILL_INSTALL_OWNERS,
    SKILL_INSTALL_READBACK_FILENAME,
    SKILL_VERSION_MARKER_FILENAME,
    configured_host_skills_dir,
    hash_skill_tree,
    inspect_skill_install_readback,
    retire_duplicate_managed_skills,
    write_skill_install_readback,
)
from .slash_command_install import (
    agy_entry_cli_bin,
    inspect_skill_facades,
    materialize_loopx_entry_skill,
)
from .workflow_skills.ego_delivery import reconcile_ego_browser_skill


WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION = "loopx_workflow_skill_install_v0"
MANAGED_ENTRY_STATUSES = {
    "created",
    "updated",
    "unchanged",
    "upgraded_legacy_managed",
}
MANAGED_ENTRY_PREVIEW_STATUSES = {*MANAGED_ENTRY_STATUSES, "would_create"}
_PACKAGED_SKILL_SENTINEL = PurePosixPath(
    "share/loopx/skills/loopx-project/SKILL.md"
)
# `exclusive_file_lock` appends `.lock`, so the sibling it guards keeps the
# lock file at the path installs have always used.
_INSTALL_LOCK_STEM = ".loopx-workflow-skills"


def _valid_source_root(path: Path, *, require_bundled_scorer: bool = False) -> bool:
    return all(
        (path / skill_id / "SKILL.md").is_file()
        for skill_id in PACKAGED_HOST_SKILL_IDS
    ) and (not require_bundled_scorer or
           (path / "loopx-self-repair/scripts/lexical_retrieval.py").is_file())


def resolve_workflow_skill_source() -> dict[str, Any]:
    """Find canonical skills belonging to the active runtime installation."""

    checkout_root = Path(__file__).resolve().parents[1]
    # A frozen executable must not borrow skills from an unrelated checkout or
    # Python installation, even when its own bundle omitted the data files.
    if getattr(sys, "frozen", False):
        bundle_root = Path(getattr(sys, "_MEIPASS", checkout_root)).resolve()
        # Prefer the existing wheel data layout, but preserve the checkout-like
        # layout that older frozen bundles could already discover.
        bundled_skills = next(
            (
                candidate
                for candidate in (
                    bundle_root / "share" / "loopx" / "skills",
                    bundle_root / "skills",
                )
                if _valid_source_root(candidate, require_bundled_scorer=True)
            ),
            None,
        )
        available = bundled_skills is not None
        return {
            "available": available,
            "kind": "frozen_bundle" if available else "missing",
            "skills_root": bundled_skills if available else None,
            "source_root": bundle_root,
            "distribution_version": __version__ if available else None,
            "reason": (
                "workflow skills are available from the frozen application bundle"
                if available
                else "the frozen LoopX bundle does not contain the packaged workflow skills; "
                "rebuild it with the complete share/loopx/skills tree from the same LoopX "
                "version (PyInstaller --add-data SOURCE:share/loopx/skills)"
            ),
        }

    checkout_skills = checkout_root / "skills"
    if _valid_source_root(checkout_skills):
        return {
            "available": True,
            "kind": "source_checkout",
            "skills_root": checkout_skills,
            "source_root": checkout_root,
            "reason": "workflow skills are available from the source checkout",
        }

    try:
        installed = installed_loopx_distribution(distribution)
    except PackageNotFoundError:
        installed = None
    if installed is not None:
        for item in installed.files or ():
            item_path = PurePosixPath(item.as_posix())
            if not item_path.as_posix().endswith(_PACKAGED_SKILL_SENTINEL.as_posix()):
                continue
            sentinel = Path(item.locate()).resolve()
            skills_root = sentinel.parents[1]
            if _valid_source_root(skills_root):
                return {
                    "available": True,
                    "kind": "python_distribution",
                    "skills_root": skills_root,
                    "source_root": Path(cast(Path, installed.locate_file(""))).resolve(),
                    "distribution_version": installed.version,
                    "reason": "workflow skills are available from the installed Python distribution",
                }

        # Standard pip rewrites wheel ``data_files`` into ``<target>/share``
        # for ``--target`` installs, but keeps ``../../share`` RECORD rows.
        # ``importlib.metadata.files`` filters those parent-relative rows, so
        # validate the public distribution root fallback explicitly.
        distribution_root = Path(cast(Path, installed.locate_file(""))).resolve()
        target_skills = distribution_root / "share" / "loopx" / "skills"
        if _valid_source_root(target_skills):
            return {
                "available": True,
                "kind": "python_distribution",
                "skills_root": target_skills,
                "source_root": distribution_root,
                "distribution_version": installed.version,
                "reason": "workflow skills are available from the installed Python distribution",
            }

    return {
        "available": False,
        "kind": "missing",
        "skills_root": None,
        "source_root": checkout_root,
        "reason": (
            "the active LoopX installation does not contain the packaged workflow skills; "
            "upgrade LoopX before installing host skills"
        ),
    }


def default_workflow_skills_dir(
    env: Mapping[str, str] | None = None,
    *,
    host_surface: str | None = None,
    agy_home: str | None = None,
) -> Path:
    if agy_home or host_surface in {"agy", "antigravity-app"}:
        return antigravity_config_home(agy_home) / "skills"
    source_env = os.environ if env is None else env
    configured = str(source_env.get("CODEX_HOME") or "").strip()
    codex_root = Path(configured).expanduser() if configured else Path.home() / ".codex"
    return codex_root / "skills"


@contextmanager
def _exclusive_install_lock(skills_dir: Path) -> Iterator[None]:
    skills_dir.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(
        skills_dir / _INSTALL_LOCK_STEM,
        operation="workflow_skill_install",
    ):
        yield


def _backfill_missing_skill_md(source_dir: Path, target_dir: Path) -> str:
    """Safely backfill only a missing SKILL.md inside an existing regular writable skill directory."""
    if target_dir.is_symlink() or not target_dir.is_dir():
        return "preserved_incomplete"
    skill_md = target_dir / "SKILL.md"
    if skill_md.is_file() and not skill_md.is_symlink():
        return "preserved_existing"
    if skill_md.exists() or skill_md.is_symlink():
        return "preserved_incomplete"
    source_md = source_dir / "SKILL.md"
    if not source_md.is_file() or not os.access(target_dir, os.W_OK):
        return "preserved_incomplete"
    fd, tmp_name = tempfile.mkstemp(prefix=".SKILL.md.tmp.", dir=target_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(source_md.read_bytes())
        tmp_path.replace(skill_md)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        return "preserved_incomplete"
    return "backfilled_skill_md"


class _InterruptedSkillInstall(RuntimeError):
    """An existing recovery copy must be inspected by its owner."""


def _install_one_skill(source: Path, target: Path) -> str:
    # Wheel/frozen skill data already includes this resource. A source install
    # materializes the same canonical file, then uses the existing hash/atomic
    # install path so repeated installs and drift readback include the scorer.
    if source.name == "loopx-self-repair" and not (source / "scripts/lexical_retrieval.py").is_file():
        with tempfile.TemporaryDirectory(prefix="loopx-repair-skill-") as staging:
            bundle = Path(staging) / source.name
            shutil.copytree(source, bundle)
            shutil.copy2((Path(__file__).parent / "capabilities" / "context_providers"
                          / "lexical_retrieval.py"),
                         bundle / "scripts/lexical_retrieval.py")
            return _install_one_skill(bundle, target)
    ignored = (SKILL_VERSION_MARKER_FILENAME,)
    stale_backups = sorted(target.parent.glob(f".{target.name}.previous.*"))
    if stale_backups:
        raise _InterruptedSkillInstall(
            f"workflow skill backup requires inspection: {stale_backups[0]}"
        )
    if target.is_dir() and hash_skill_tree(
        source, ignored_relative_paths=ignored
    ) == hash_skill_tree(target, ignored_relative_paths=ignored):
        return "unchanged"

    temporary = Path(
        tempfile.mkdtemp(prefix=f".{target.name}.tmp.", dir=target.parent)
    )
    backup: Path | None = None
    try:
        shutil.copytree(source, temporary, dirs_exist_ok=True)
        if target.exists():
            backup = target.with_name(f".{target.name}.previous.{os.getpid()}")
            if backup.exists():
                raise _InterruptedSkillInstall(
                    f"workflow skill backup requires inspection: {backup}"
                )
            target.replace(backup)
        temporary.replace(target)
    except BaseException:
        if not target.exists() and backup and backup.exists():
            backup.replace(target)
        raise
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    if backup and backup.exists():
        shutil.rmtree(backup)
    return "updated" if backup else "created"


def _load_manifest(skills_dir: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(
            (skills_dir / SKILL_INSTALL_READBACK_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _antigravity_workflow_conflicts(skills_dir: Path) -> list[str]:
    manifest = _load_manifest(skills_dir) or {}
    owner = manifest.get("owner")
    skills = manifest.get("skills")
    items = (
        skills.get("items", {}) if isinstance(owner, str) and owner in SKILL_INSTALL_OWNERS
        and isinstance(skills, dict) else {}
    )
    conflicts = []
    for skill_id in PACKAGED_HOST_SKILL_IDS:
        target = skills_dir / skill_id
        if target.is_symlink():
            conflicts.append(skill_id)
            continue
        if not target.exists():
            continue
        recorded = items.get(skill_id) if isinstance(items, dict) else None
        if (
            isinstance(recorded, dict)
            and recorded.get("available") is True
            and recorded == hash_skill_tree(target)
            and not any(path.is_symlink() for path in target.rglob("*"))
        ):
            continue
        if (
            skill_id == "loopx-pr-review"
            and target.is_dir()
            and {path.name for path in target.iterdir()} == {"SKILL.md"}
            and not (target / "SKILL.md").is_symlink()
            and inspect_skill_facades(skills_dir, host_surface="antigravity-app")[skill_id][
                "readback_status"
            ] == "ready"
        ):
            continue  # The canonical slash facade can be replaced by its full workflow.
        conflicts.append(skill_id)
    return conflicts


def _uninstall_managed_skills(skills_dir: Path) -> dict[str, Any]:
    manifest = _load_manifest(skills_dir)
    if not manifest or manifest.get("owner") not in SKILL_INSTALL_OWNERS:
        return {
            "ok": False,
            "removed": [],
            "preserved_modified": [],
            "reason": "no LoopX-managed workflow-skill readback is available",
        }

    skills = manifest.get("skills")
    items = skills.get("items") if isinstance(skills, dict) else {}
    if not isinstance(items, dict):
        items = {}
    managed_ids = [
        str(item)
        for item in manifest.get("materialized_skill_ids") or []
        if str(item).strip()
    ]
    removed: list[str] = []
    preserved_modified: list[str] = []
    for skill_id in managed_ids:
        target = skills_dir / skill_id
        recorded = items.get(skill_id)
        if not target.exists():
            continue
        if not isinstance(recorded, dict) or recorded != hash_skill_tree(target):
            preserved_modified.append(skill_id)
            continue
        shutil.rmtree(target)
        removed.append(skill_id)

    manifest_path = skills_dir / SKILL_INSTALL_READBACK_FILENAME
    if not preserved_modified:
        manifest_path.unlink(missing_ok=True)
    return {
        "ok": not preserved_modified,
        "removed": removed,
        "preserved_modified": preserved_modified,
        "reason": (
            "removed LoopX-managed workflow skills"
            if not preserved_modified
            else "preserved workflow skills whose content changed after installation"
        ),
    }


def workflow_skill_install(
    *,
    skills_dir: Path | None = None,
    execute: bool = False,
    uninstall: bool = False,
    cli_bin: str | None = None,
    host_surface: str | None = None,
    agy_home: str | None = None,
    preserve_existing: bool = False,
) -> dict[str, Any]:
    target_root = (
        skills_dir
        or default_workflow_skills_dir(
            host_surface=host_surface,
            agy_home=agy_home,
        )
    ).expanduser().resolve()
    source = resolve_workflow_skill_source()
    source_root = Path(source["source_root"])
    frozen_source_revision = (
        str(source["distribution_version"])
        if source.get("kind") == "frozen_bundle"
        and source.get("distribution_version")
        else None
    )
    before = inspect_skill_install_readback(
        skills_dir=target_root,
        required_skill_ids=ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
        source_root=source_root,
        expected_source_revision_override=frozen_source_revision,
        expected_loopx_version_override=__version__,
    )
    if uninstall:
        ego = reconcile_ego_browser_skill(
            skills_dir=target_root, execute=execute, uninstall=True,
        )
        if not ego.get("ok"):
            return {
                "ok": False,
                "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
                "operation": "uninstall" if execute else "uninstall_preview",
                "skills_dir": str(target_root),
                "source": _public_source(source),
                "before": before,
                "ego_browser": ego,
                "reason": ego["reason"],
            }
        result = (
            _uninstall_managed_skills(target_root)
            if execute
            else {
                "ok": True,
                "removed": [],
                "preserved_modified": [],
                "reason": "uninstall preview; pass --uninstall to execute",
            }
        )
        return {
            "ok": bool(result["ok"]) and bool(ego.get("ok")),
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": "uninstall" if execute else "uninstall_preview",
            "skills_dir": str(target_root),
            "source": _public_source(source),
            "before": before,
            "result": result,
            "ego_browser": ego,
        }

    if not source.get("available"):
        return {
            "ok": False,
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": "install" if execute else "inspect",
            "skills_dir": str(target_root),
            "source": _public_source(source),
            "before": before,
            "reason": source["reason"],
        }

    reuse_agy_entry = cli_bin is None and host_surface in {"agy", "antigravity-app"}
    prior_cli_bin = agy_entry_cli_bin(target_root) if reuse_agy_entry else None
    effective_cli_bin = cli_bin or prior_cli_bin or "loopx"
    # Auto-repair never replaces an existing entry. Previewing it as an
    # explicit upgrade can reject a custom file before repairing its siblings.
    entry_preview = {} if execute and preserve_existing else materialize_loopx_entry_skill(
        skills_dir=target_root,
        execute=False,
        cli_bin=effective_cli_bin,
        host_surface=host_surface,
    )
    ego_preview = reconcile_ego_browser_skill(skills_dir=target_root)
    if not ego_preview.get("ok"):
        return {
            "ok": False,
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": "install" if execute else "inspect",
            "skills_dir": str(target_root),
            "source": _public_source(source),
            "before": before,
            "ego_browser": ego_preview,
            "reason": ego_preview["reason"],
        }

    if not execute:
        install_command = [
            "loopx",
            "workflow-skills",
            "--install",
            "--skills-dir",
            str(target_root),
        ]
        if host_surface is not None:
            install_command.extend(["--host-surface", host_surface])
        return {
            "ok": True,
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": "inspect",
            "skills_dir": str(target_root),
            "source": _public_source(source),
            "before": before,
            "entry": entry_preview,
            "ego_browser": ego_preview,
            "host_surface": host_surface,
            "install_required": (
                not before.get("ready")
                or ego_preview.get("status") == "would_refresh"
                or entry_preview.get("status") != "unchanged"
                or entry_preview.get("metadata_status") in {
                    "would_create", "updated", "upgraded_legacy_managed",
                }
            ),
            "install_command": interpreter_invocation(install_command[0], install_command[1:]),
        }

    if not preserve_existing and entry_preview["status"] not in MANAGED_ENTRY_PREVIEW_STATUSES:
        return {
            "ok": False,
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": "install",
            "skills_dir": str(target_root),
            "source": _public_source(source),
            "before": before,
            "entry": entry_preview,
            "reason": "the managed $loopx entry skill cannot be materialized safely",
        }

    installed: dict[str, str] = {}
    with _exclusive_install_lock(target_root):
        if host_surface in {"agy", "antigravity-app"}:
            conflicts = _antigravity_workflow_conflicts(target_root)
            if conflicts:
                return {
                    "ok": False,
                    "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
                    "operation": "install",
                    "skills_dir": str(target_root),
                    "source": _public_source(source),
                    "before": before,
                    "conflicting_skill_ids": conflicts,
                    "reason": (
                        f"existing Antigravity workflow directories were preserved ({', '.join(conflicts)}). "
                        "Move or rename them before retrying"
                    ),
                }
        if reuse_agy_entry:
            effective_cli_bin = agy_entry_cli_bin(target_root) or "loopx"
        preserved_any = False
        for skill_id in PACKAGED_HOST_SKILL_IDS:
            target = target_root / skill_id
            if preserve_existing and (target.exists() or target.is_symlink()):
                installed[skill_id] = _backfill_missing_skill_md(
                    Path(source["skills_root"]) / skill_id,
                    target,
                )
                preserved_any = True
                continue
            try:
                installed[skill_id] = _install_one_skill(Path(source["skills_root"]) / skill_id, target)
            except _InterruptedSkillInstall:
                if not preserve_existing:
                    raise
                # Leave the interrupted installation and its recovery copy intact.
                # Other packaged skills and the generated CLI entry remain repairable.
                installed[skill_id] = "preserved_incomplete"
                preserved_any = True
        entry_target = target_root / "loopx"
        if preserve_existing and (entry_target.exists() or entry_target.is_symlink()):
            # Generate outside the user's directory, then apply the same one-file
            # repair as for packaged skills. Never touch existing companion files.
            with tempfile.TemporaryDirectory() as staging:
                materialize_loopx_entry_skill(
                    skills_dir=Path(staging), execute=True, cli_bin=effective_cli_bin, host_surface=host_surface,
                )
                status = _backfill_missing_skill_md(Path(staging) / "loopx", entry_target)
            entry = {"status": status, "skill_path": str(entry_target / "SKILL.md")}
            preserved_any = True
        else:
            entry = materialize_loopx_entry_skill(
                skills_dir=target_root,
                execute=True,
                cli_bin=effective_cli_bin,
                host_surface=host_surface,
            )
            if entry["status"] not in MANAGED_ENTRY_STATUSES:
                return {
                    "ok": False,
                    "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
                    "operation": "install",
                    "skills_dir": str(target_root),
                    "source": _public_source(source),
                    "installed": installed,
                    "entry": entry,
                    "reason": "the managed $loopx entry skill could not be materialized",
                }
        if not preserved_any:
            write_skill_install_readback(
                skills_dir=target_root,
                skill_ids=ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
                source_root=source_root,
                source_kind_override=(
                    "frozen_bundle" if frozen_source_revision else None
                ),
                source_revision_override=frozen_source_revision,
                owner=PYTHON_DISTRIBUTION_SKILL_INSTALL_OWNER,
                integration_mode=PYTHON_DISTRIBUTION_SKILL_INSTALL_MODE,
                loopx_version=__version__,
            )

    if preserve_existing and preserved_any:
        incomplete_skill_ids = [
            skill_id
            for skill_id in PACKAGED_HOST_SKILL_IDS
            if installed.get(skill_id) == "preserved_incomplete"
            or not (target_root / skill_id / "SKILL.md").is_file()
        ]
        if entry.get("status") == "preserved_incomplete":
            incomplete_skill_ids.append("loopx")
        all_present = not incomplete_skill_ids
        return {
            "ok": all_present,
            "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
            "operation": "install",
            "preserve_existing": True,
            "skills_dir": str(target_root),
            "source": _public_source(source),
            "host_surface": host_surface,
            "installed": installed,
            "entry": entry,
            **(
                {
                    "incomplete_skill_ids": incomplete_skill_ids,
                    "reason": "incomplete skill directories could not be safely repaired",
                }
                if not all_present
                else {}
            ),
        }

    reconciliation = retire_duplicate_managed_skills(target_root, execute=True)
    ego = reconcile_ego_browser_skill(skills_dir=target_root, execute=True)
    after = inspect_skill_install_readback(
        skills_dir=target_root,
        required_skill_ids=ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
        source_root=source_root,
        expected_source_revision_override=frozen_source_revision,
        expected_loopx_version_override=__version__,
    )
    return {
        "ok": bool(after.get("ready")) and bool(ego.get("ok")),
        "schema_version": WORKFLOW_SKILL_INSTALL_SCHEMA_VERSION,
        "operation": "install",
        "skills_dir": str(target_root),
        "source": _public_source(source),
        "host_surface": host_surface,
        "installed": installed,
        "entry": entry,
        "after": after,
        "skill_reconciliation": reconciliation,
        "ego_browser": ego,
        "rollback_command": interpreter_invocation(
            "loopx",
            [
                "workflow-skills",
                "--uninstall",
                "--skills-dir",
                str(target_root),
            ]
        ),
    }


def _public_source(source: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "available": bool(source.get("available")),
        "kind": source.get("kind"),
        "distribution_version": source.get("distribution_version"),
        "reason": source.get("reason"),
    }


def render_workflow_skill_install_markdown(payload: Mapping[str, Any]) -> str:
    source = payload.get("source") or {}
    readback = payload.get("after") or payload.get("before") or {}
    lines = [
        "# LoopX Workflow Skills",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- operation: `{payload.get('operation')}`",
        f"- skills_dir: `{payload.get('skills_dir')}`",
        f"- source: `{source.get('kind')}`",
        f"- ready_before: `{(payload.get('before') or {}).get('ready')}`",
        f"- installed_loopx_version: `{readback.get('loopx_version')}`",
        f"- active_loopx_version: `{readback.get('expected_loopx_version')}`",
        f"- loopx_version_matches: `{readback.get('loopx_version_matches')}`",
    ]
    if payload.get("install_command"):
        lines.append(f"- install: `{payload['install_command']}`")
    if payload.get("rollback_command"):
        lines.append(f"- rollback: `{payload['rollback_command']}`")
    ego = payload.get("ego_browser") or {}
    if ego:
        lines.append(f"- ego_browser: `{ego.get('status')}` — {ego.get('reason')}")
    result = payload.get("result") or {}
    if result:
        lines.extend(
            [
                f"- removed: `{','.join(result.get('removed') or [])}`",
                f"- preserved_modified: `{','.join(result.get('preserved_modified') or [])}`",
                f"- reason: {result.get('reason')}",
            ]
        )
    if payload.get("reason"):
        lines.append(f"- reason: {payload['reason']}")
    return "\n".join(lines) + "\n"


_TURN_SKILL_FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---(?:\s*\n|\Z)", re.DOTALL)
_TURN_SKILL_DESC_RE = re.compile(r"^description\s*:\s*(.+)$", re.MULTILINE)
_TURN_SKILL_DESC_MAX_CHARS = 180


def _extract_skill_description(skill_md: Path) -> str:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    front = _TURN_SKILL_FRONTMATTER_RE.match(text)
    if not front:
        return ""
    match = _TURN_SKILL_DESC_RE.search(front.group(1))
    if not match:
        return ""
    raw = match.group(1).strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in {'"', "'"}:
        raw = raw[1:-1]
    collapsed = " ".join(raw.split())
    if len(collapsed) > _TURN_SKILL_DESC_MAX_CHARS:
        return collapsed[: _TURN_SKILL_DESC_MAX_CHARS - 3].rstrip() + "..."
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
    """Return public-safe LoopX workflow skill descriptors aligned with `loopx quota`."""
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


def ensure_turn_codex_workflow_skills(codex_home: Path) -> dict[str, Any]:
    """Ensure packaged LoopX workflow skills are loaded in `CODEX_HOME/skills` without overwriting user files."""
    home = codex_home.expanduser()
    if not home.is_dir() or home.is_symlink():
        return {"ok": True, "status": "skipped_missing_home", "installed_skill_ids": []}
    skills_dir = home / "skills"
    if skills_dir.is_symlink():
        return {"ok": False, "status": "skipped_symlink_skills_dir", "installed_skill_ids": []}
    # Use the same complete set as workflow_skill_install's readback. The
    # generated entry lives alongside the seven source-backed skill directories.
    required = ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS

    def present(skill_id: str) -> bool:
        directory = skills_dir / skill_id
        document = directory / "SKILL.md"
        return not directory.is_symlink() and not document.is_symlink() and document.is_file()

    missing = [skill_id for skill_id in required if not present(skill_id)]
    if not missing:
        return {"ok": True, "status": "already_loaded", "installed_skill_ids": list(required)}
    if not os.access(home, os.W_OK) or (skills_dir.exists() and not os.access(skills_dir, os.W_OK)):
        result = {"reason": "skills directory is not writable for automatic workflow skill backfill"}
    else:
        try:
            result = workflow_skill_install(skills_dir=skills_dir, execute=True, preserve_existing=True)
        except OSError as exc:
            result = {"reason": str(exc)}
    # Trust what the next Host can actually read, including a partially
    # successful install or a preserved but incomplete entry directory.
    installed = [skill_id for skill_id in required if present(skill_id)]
    incomplete = [skill_id for skill_id in required if skill_id not in installed]
    if result.get("ok") and not incomplete:
        return {
            "ok": True,
            "status": "installed",
            "missing_skill_ids": missing,
            "installed_skill_ids": installed,
        }
    return {
        "ok": False,
        "status": "repair_required",
        "missing_skill_ids": missing,
        "incomplete_skill_ids": incomplete,
        "installed_skill_ids": installed,
        "reason": str(result.get("reason") or "one or more workflow skill directories could not be safely repaired"),
    }


def prepare_codex_workflow_skills(codex_home: Path) -> None:
    """Report packaged IDs only. The installer error may include private paths."""
    result = ensure_turn_codex_workflow_skills(codex_home)
    if result["status"] == "repair_required":
        missing = ", ".join(result["incomplete_skill_ids"])
        print(
            f"LoopX workflow skills repair_required ({missing}). "
            "Check permissions and interrupted install backups before restoring missing SKILL.md files. "
            "Continuing with the available skills.",
            file=sys.stderr,
        )
