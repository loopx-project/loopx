from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from datetime import datetime, timezone
from functools import partial
from importlib.metadata import Distribution, PackageNotFoundError, distribution
import json
import os
import re
import shlex
import sys
from pathlib import Path

from . import __version__, doctor_git
from .command_invocation import resolve_command_path
from .control_plane.runtime.promotion_readiness import (
    PROMOTION_READINESS_CLASSIFICATION,
    PROMOTION_READINESS_RUNTIME_INDEX,
)
from .control_plane.runtime.time import chronology_key
from .install_contract import (
    NO_CLONE_INSTALL_URL,
    local_install_command,
    no_clone_upgrade_command,
    powershell_literal,
)
from .paths import configured_runtime_route, default_runtime_route, global_registry_path
from .python_install_owner import (
    PythonInstallOwner,
    SPLIT_UPDATE_GUIDANCE,
    core_upgrade_requires_matched_release,
    distribution_record_path,
    installed_loopx_distribution,
    python_distribution_upgrade_command,
    resolve_python_install_owner,
    verified_distribution_console,
)
from .capabilities.project_skill_delivery import discover_project_scoped_skill_ids
from .registry_writability import probe_registry_write_path
from .release_manifest import load_release_manifest, release_runtime_identity, release_version_tag
from .skill_install_readback import (
    ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
    PACKAGED_HOST_SKILL_IDS,
    configured_host_skills_dir,
    inspect_skill_install_readback,
    skill_install_doctor_checks,
)


PROMOTION_READINESS_CLASSIFICATIONS = {
    PROMOTION_READINESS_CLASSIFICATION,
}
PROMOTION_READINESS_FRESHNESS_HOURS = 24
INSTALL_FRESHNESS_STALE_HOURS = 168
RELEASE_ID_TIMESTAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")
REQUIRED_INSTALLED_SKILL_PHRASES = {
    "loopx-project": (
        "--classification <PUBLIC_SAFE_PROGRESS_CLASSIFICATION>",
        "--delivery-batch-scale <ACTUAL_DELIVERY_BATCH_SCALE>",
        "--delivery-outcome <ACTUAL_DELIVERY_OUTCOME>",
    ),
    "loopx-pr-review": (
        "keeps ordinary queue discovery open-only",
        "explicit `--state merged|all`",
        "thin host adapter",
        "agent_response_contract.review_execution_contract",
        "pull_requests[review_action_kind!=null].review_plan",
        "completion_gate",
        "loopx-pr-merge",
    ),
    "loopx-pr-program": (
        "one `continuous_monitor` todo",
        "result_completeness.complete=true",
        "diff_snapshot.py",
        "Product requirements set priority",
        "Quiet monitor polls",
    ),
    "loopx-doc-registry": (
        "Use even when the user does not mention LoopX or doc registry",
        "use `.loopx/registry.json` as the project-local doc registry",
        "not a substitute for project-local authority registration",
    ),
    "loopx-benchmark": (
        "builtin `benchmark-toolkit` capability owns provider-neutral",
        "without a per-Goal enable switch",
        "Respect the selected todo's required capabilities, any external provider binding, host permissions, and user gates.",
        "For a generic library microbenchmark",
    ),
    "loopx-self-repair": (
        "Reuse evidence before collecting more",
        "scripts/find_pattern.py",
        "references/targeted-diagnostics.md",
        "references/pattern-lookup.md",
        "Repair at the lowest durable layer",
    ),
}


def _safe_path_check(path: Path, predicate: Callable[[Path], bool]) -> bool:
    try:
        return predicate(path)
    except OSError:
        return False


def _path_exists(path: Path) -> bool:
    """``Path.exists()`` that reports an unsearchable parent as absent instead of raising.

    Doctor diagnoses broken environments (for example a host sandbox that denies
    ``~/.codex`` or a project ``.loopx``); one unreadable path must not abort the run.
    """
    return _safe_path_check(path, Path.exists)


def _path_is_file(path: Path) -> bool:
    """``Path.is_file()`` that reports an unsearchable parent as absent instead of raising."""
    return _safe_path_check(path, Path.is_file)


def user_local_bin() -> Path:
    return Path.home() / ".local" / "bin"


def codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser()


def codex_skill_roots() -> tuple[Path, ...]:
    roots = (codex_home() / "skills", Path.home() / ".agents" / "skills")
    unique: list[Path] = []
    seen: set[str] = set()
    for root in roots:
        key = os.path.normcase(os.path.abspath(root))
        if key not in seen:
            seen.add(key)
            unique.append(root)
    return tuple(unique)


def command_release_root(command_realpath: Path | None) -> Path | None:
    if (
        command_realpath
        and command_realpath.name == "loopx"
        and command_realpath.parent.name == "scripts"
    ):
        return command_realpath.parent.parent
    return None


def _current_invocation(*, inspect_distribution_launcher: bool) -> tuple[Path | None, bool]:
    """Return the invocation path and whether a verified module owns the route."""
    if not sys.argv or not sys.argv[0]:
        return None, False
    path = Path(sys.argv[0]).expanduser()
    if os.name == "nt" and path.name.lower() == "loopx" and len(sys.orig_argv) > 1:
        # pip's Windows console wrapper strips .exe from sys.argv[0].
        original = Path(sys.orig_argv[1])
        if original.suffix.lower() == ".exe" and original.with_suffix("") == path:
            path = original
    if not path.is_absolute():
        path = Path.cwd() / path
    try:
        path = path.resolve()
    except OSError:
        path = path.absolute()
    if path.exists() and path.name.lower() in {"loopx", "loopx.exe"}:
        return path, False
    module_path = Path(__file__).resolve()
    entrypoint = module_path.with_name("entrypoint.py")
    if path != entrypoint and (not inspect_distribution_launcher or path != module_path.with_name("cli.py")):
        return None, False
    installed = _python_distribution_owning_module(module_path)
    if installed is None:
        return None, False
    if installed.name == "loopx-core":
        return (path, True) if path == entrypoint else (None, False)
    # Source metadata can list the module without recording an installed script.
    if not inspect_distribution_launcher or installed.read_text("RECORD") is None:
        return None, False

    # The package updater invokes Doctor with its interpreter. Resolve that
    # distribution's console script even if the shell names a different CLI.
    script_name = "loopx.exe" if os.name == "nt" else "loopx"
    scripts = {
        distribution_record_path(item)
        for item in installed.files or ()
        if Path(item.as_posix()).name.lower() == script_name
    }
    if len(scripts) == 1:
        script = verified_distribution_console(scripts.pop())
        if script is not None and os.access(script, os.X_OK):
            return script, True
    return None, True


def current_script_invocation_path() -> Path | None:
    """Return the launcher eligible under the existing service activation policy."""
    return _current_invocation(inspect_distribution_launcher=False)[0]


def doctor_invocation_path() -> tuple[Path | None, bool]:
    """Resolve Doctor's invocation while retaining ownership if its launcher is unavailable."""
    return _current_invocation(inspect_distribution_launcher=True)


def _python_distribution_owning_module(module_path: Path) -> Distribution | None:
    try:
        installed = installed_loopx_distribution(distribution)
    except PackageNotFoundError:
        return None
    expected = module_path.resolve()
    module_suffix = os.path.join("loopx", "doctor.py")
    for item in installed.files or ():
        entry = item.as_posix()
        if os.path.normcase(entry).endswith(module_suffix) and distribution_record_path(item).resolve() == expected:
            return installed
    return None


def python_distribution_install(module_path: Path) -> dict[str, Any]:
    """Identify a wheel/sdist install that owns the imported LoopX module."""
    installed = _python_distribution_owning_module(module_path)
    if installed is None:
        return {"available": False}
    installer = (installed.read_text("INSTALLER") or "").strip() or "unknown"
    owner = resolve_python_install_owner(default_installer=installer, prefix=Path(sys.prefix))
    is_core = getattr(installed, "name", "loopx") == "loopx-core"
    return {
        "available": True,
        "kind": "python_distribution",
        "version": installed.version,
        "installer": owner.manager,
        "installer_environment": owner.environment,
        "root": str(Path(cast(Path, installed.locate_file(""))).resolve()),
        **({"distribution_name": "loopx-core",
            "requires_matched_release": core_upgrade_requires_matched_release()} if is_core else {}),
    }


def is_release_snapshot(root: Path | None) -> bool:
    return bool(root and "releases" in root.parts)


def command_root_summary(
    command_path: Path | None,
    command_realpath: Path | None,
    *,
    release_root: Path | None = None,
) -> dict[str, Any]:
    root = release_root or command_release_root(command_realpath)
    return {
        "command": str(command_path) if command_path else None,
        "realpath": str(command_realpath) if command_realpath else None,
        "root": str(root) if root else None,
        "release_id": cast(Path, root).name if is_release_snapshot(root) else None,
        "is_release_snapshot": is_release_snapshot(root),
    }


def parse_release_id_time(release_id: str | None) -> datetime | None:
    if not release_id or not RELEASE_ID_TIMESTAMP_RE.match(release_id):
        return None
    try:
        return datetime.strptime(release_id, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def short_revision(value: Any, *, length: int = 12) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:length] if len(text) > length else text


def build_install_freshness(
    *,
    command_path: Path | None,
    release_root: Path | None,
    repo_root: Path,
    skills: dict[str, dict[str, Any]],
    release_manifest: dict[str, Any] | None = None,
    comparison_source: dict[str, Any] | None = None,
    freshness_source: dict[str, Any] | None = None,
    require_installed_skills: bool = True,
    doctor_agent_type: str | None = None,
    python_distribution: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    reference = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    release_id = cast(Path, release_root).name if is_release_snapshot(release_root) else None
    release_time = parse_release_id_time(release_id)
    age_hours: float | None = None
    if release_time:
        age_hours = round(max(0, (reference - release_time.astimezone(timezone.utc)).total_seconds()) / 3600, 2)

    skills_ready = bool(skills) and all(
        skill.get("exists")
        and skill.get("required_phrases")
        and not skill.get("route_conflict")
        for skill in skills.values()
    )
    distribution_install = (
        python_distribution
        if isinstance(python_distribution, dict) and python_distribution.get("available")
        else None
    )
    externally_managed_skills = skills_ready and any(
        skill.get("managed_externally") for skill in skills.values()
    )
    skill_problem = require_installed_skills and not skills_ready
    if command_path is None:
        status = "missing"
        reason = "loopx is not on PATH"
        requires_upgrade = True
    elif skill_problem:
        status = "repair_recommended"
        reason = "installed LoopX skills are missing or stale"
        requires_upgrade = True
    elif distribution_install:
        status = "python_distribution"
        reason = "LoopX is installed as a managed Python distribution"
        requires_upgrade = False
    elif release_id and age_hours is not None and age_hours > INSTALL_FRESHNESS_STALE_HOURS:
        status = "stale"
        reason = f"default release snapshot is older than {INSTALL_FRESHNESS_STALE_HOURS} hours"
        requires_upgrade = True
    elif release_id and age_hours is not None:
        status = "fresh"
        reason = "default release snapshot timestamp is within the freshness window"
        requires_upgrade = False
    elif is_release_snapshot(release_root):
        status = "unknown"
        reason = "default release snapshot has a non-timestamp release id"
        requires_upgrade = False
    else:
        status = "live_checkout"
        reason = "current command is not a timestamped release snapshot"
        requires_upgrade = False

    manifest = release_manifest if isinstance(release_manifest, dict) else {}
    manifest_body = cast(dict[str, Any], manifest.get("manifest")) if isinstance(manifest.get("manifest"), dict) else {}
    manifest_package = (
        cast(dict[str, Any], manifest_body.get("package")) if isinstance(manifest_body.get("package"), dict) else {}
    )
    manifest_package_version = manifest_package.get("version")
    manifest_package_version_tag = manifest_package.get("version_tag") or (
        release_version_tag(manifest_package_version)
        if isinstance(manifest_package_version, str)
        else None
    )
    current_version_tag = release_version_tag(__version__)
    manifest_package_version_matches_runtime = (
        manifest_package_version == __version__
        if isinstance(manifest_package_version, str) and manifest_package_version
        else None
    )
    manifest_source = (
        cast(dict[str, Any], manifest_body.get("source")) if isinstance(manifest_body.get("source"), dict) else {}
    )
    no_clone_command = no_clone_upgrade_command(
        manifest_source.get("ref"),
        doctor_agent_type=doctor_agent_type,
        skip_skills=externally_managed_skills,
    )
    doctor_agent_arg = (
        f" --agent-type {shlex.quote(doctor_agent_type)}"
        if doctor_agent_type
        else ""
    )
    contributor_upgrade_command = (
        f"{local_install_command(repo_root, skip_skills=externally_managed_skills)}\n"
        f"loopx doctor{doctor_agent_arg}"
    )
    distribution_owner = PythonInstallOwner(
        str(distribution_install.get("installer") or "unknown"),
        distribution_install.get("installer_environment"),
    ) if distribution_install else None
    distribution_name = str((distribution_install or {}).get("distribution_name") or "loopx")
    matched_release = (distribution_install or {}).get("requires_matched_release")
    requires_matched_release = matched_release is True
    upgrade_command: str | None = no_clone_command
    if distribution_owner:
        upgrade_command = None if requires_matched_release else python_distribution_upgrade_command(
            owner=distribution_owner,
            python_executable=sys.executable,
            doctor_command=f"loopx doctor{doctor_agent_arg}",
            distribution_name=distribution_name,
            standalone_core_qualified=matched_release is False,
        )
    manifest_source_git_commit = manifest_source.get("git_commit")
    manifest_source_revision = (
        manifest_source_git_commit
        or manifest_source.get("git_ref")
        or manifest_source.get("ref")
    )
    comparison = comparison_source if isinstance(comparison_source, dict) else {}
    comparison_source_git_commit = comparison.get("git_commit")
    comparison_source_label = comparison.get("label") or "comparison_source"
    comparison_revision_relation = comparison.get("revision_relation")
    manifest_source_matches_comparison = (
        manifest_source_git_commit == comparison_source_git_commit
        if manifest_source_git_commit and comparison_source_git_commit
        else None
    )
    trusted = freshness_source if isinstance(freshness_source, dict) else {}
    freshness_source_git_commit = trusted.get("git_commit")
    freshness_source_label = trusted.get("label") or "trusted release source"
    freshness_revision_relation = trusted.get("revision_relation")
    manifest_source_matches_freshness_source = (
        manifest_source_git_commit == freshness_source_git_commit
        if manifest_source_git_commit and freshness_source_git_commit
        else None
    )
    source_commit_is_behind = (
        manifest_source_matches_freshness_source is False
        and freshness_revision_relation == doctor_git.GitRevisionRelation.INSTALLED_BEHIND
    )

    if (
        not distribution_install
        and release_id
        and source_commit_is_behind
        and command_path is not None
        and not skill_problem
    ):
        status = "stale"
        reason = f"release manifest source commit is behind {freshness_source_label} commit"
        requires_upgrade = True

    if (
        not distribution_install
        and manifest_package_version_matches_runtime is False
        and command_path is not None
        and not skill_problem
    ):
        status = "repair_recommended"
        reason = "release manifest package version differs from runtime package version"
        requires_upgrade = True

    manifest_skills = (
        cast(dict[str, Any], manifest_body.get("skills")) if isinstance(manifest_body.get("skills"), dict) else {}
    )
    return {
        "schema_version": "loopx_install_freshness_v0",
        "status": status,
        "requires_upgrade": requires_upgrade,
        "reason": reason,
        "current_version": __version__,
        "current_version_tag": current_version_tag,
        "stale_after_hours": INSTALL_FRESHNESS_STALE_HOURS,
        "release_id": release_id,
        "release_age_hours": age_hours,
        "upgrade_command": upgrade_command,
        **({"upgrade_guidance": SPLIT_UPDATE_GUIDANCE + " Keep the current environment for rollback."}
           if requires_matched_release else {}),
        "no_clone_upgrade_command": no_clone_command,
        "contributor_upgrade_command": contributor_upgrade_command,
        "doctor_after_upgrade": f"loopx doctor{doctor_agent_arg}",
        "installed_skills_required": require_installed_skills,
        "install_kind": (
            "python_distribution" if distribution_install else "release_or_checkout"
        ),
        "python_distribution_version": (
            distribution_install.get("version") if distribution_install else None
        ),
        "python_distribution_installer": (
            distribution_install.get("installer") if distribution_install else None
        ),
        "python_distribution_installer_environment": (
            distribution_install.get("installer_environment") if distribution_install else None
        ),
        "externally_managed_skills": externally_managed_skills,
        "release_manifest_available": manifest.get("available"),
        "release_manifest_path": manifest.get("path"),
        "release_manifest_reason": manifest.get("reason"),
        "manifest_package_version": manifest_package_version,
        "manifest_package_version_tag": manifest_package_version_tag,
        "manifest_package_version_matches_runtime": manifest_package_version_matches_runtime,
        "manifest_source_kind": manifest_source.get("kind"),
        "manifest_source_repo": manifest_source.get("repo"),
        "manifest_source_ref": manifest_source.get("ref"),
        "manifest_source_git_commit": manifest_source_git_commit,
        "manifest_source_git_commit_short": short_revision(manifest_source_git_commit),
        "manifest_source_git_ref": manifest_source.get("git_ref"),
        "manifest_source_git_dirty": manifest_source.get("git_dirty"),
        "manifest_source_revision": manifest_source_revision,
        "manifest_source_revision_short": short_revision(manifest_source_revision),
        "comparison_source_label": comparison_source_label if comparison else None,
        "comparison_source_root": comparison.get("root"),
        "comparison_source_git_commit": comparison_source_git_commit,
        "comparison_source_git_commit_short": short_revision(comparison_source_git_commit),
        "comparison_source_git_ref": comparison.get("git_ref"),
        "comparison_source_git_dirty": comparison.get("git_dirty"),
        "manifest_source_matches_comparison": manifest_source_matches_comparison,
        "manifest_source_comparison_relation": (
            comparison_revision_relation.value
            if isinstance(comparison_revision_relation, doctor_git.GitRevisionRelation)
            else comparison_revision_relation
        ),
        "freshness_source_label": freshness_source_label if trusted else None,
        "freshness_source_root": trusted.get("root"),
        "freshness_source_git_commit": freshness_source_git_commit,
        "freshness_source_git_commit_short": short_revision(freshness_source_git_commit),
        "freshness_source_git_ref": trusted.get("git_ref"),
        "manifest_source_matches_freshness_source": manifest_source_matches_freshness_source,
        "manifest_source_freshness_relation": (
            freshness_revision_relation.value
            if isinstance(freshness_revision_relation, doctor_git.GitRevisionRelation)
            else freshness_revision_relation
        ),
        "manifest_archive_sha256": manifest_source.get("archive_sha256"),
        "manifest_skills_digest": manifest_skills.get("digest"),
    }


def parse_event_time(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def add_promotion_readiness_freshness(
    event: dict[str, Any],
    *,
    now: datetime | None = None,
    freshness_hours: int = PROMOTION_READINESS_FRESHNESS_HOURS,
) -> dict[str, Any]:
    result = dict(event)
    result["freshness_window_hours"] = freshness_hours
    if not result.get("available"):
        result.update(
            {
                "freshness_status": "missing",
                "is_fresh": False,
                "requires_readiness_run": True,
                "age_seconds": None,
                "age_hours": None,
            }
        )
        return result

    reference = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    generated_at = parse_event_time(result.get("generated_at"))
    if generated_at is None:
        result.update(
            {
                "freshness_status": "unknown",
                "is_fresh": False,
                "requires_readiness_run": True,
                "age_seconds": None,
                "age_hours": None,
            }
        )
        return result

    age_seconds = max(0, int((reference - generated_at).total_seconds()))
    is_fresh = age_seconds <= freshness_hours * 3600
    result.update(
        {
            "freshness_status": "fresh" if is_fresh else "stale",
            "is_fresh": is_fresh,
            "requires_readiness_run": not is_fresh,
            "age_seconds": age_seconds,
            "age_hours": round(age_seconds / 3600, 2),
            "freshness_reference_time": reference.isoformat(),
        }
    )
    return result


def skill_has_required_phrases(skill_path: Path, phrases: tuple[str, ...]) -> bool:
    try:
        text = " ".join(skill_path.read_text(encoding="utf-8").split())
    except OSError:
        return False
    return all(phrase in text for phrase in phrases)


def installed_skill_summary(skills_roots: tuple[Path, ...]) -> dict[str, dict[str, Any]]:
    if not skills_roots:
        raise ValueError("at least one Codex skill root is required")
    primary_root = skills_roots[0]
    summaries: dict[str, dict[str, Any]] = {}
    for skill_name in PACKAGED_HOST_SKILL_IDS:
        phrases = REQUIRED_INSTALLED_SKILL_PHRASES.get(skill_name, ())
        candidates = [
            (root, root / skill_name / "SKILL.md")
            for root in skills_roots
            if _path_exists(root / skill_name / "SKILL.md")
        ]
        selected = candidates[0] if len(candidates) == 1 else None
        selected_root = selected[0] if selected else None
        skill_path = selected[1] if selected else primary_root / skill_name / "SKILL.md"
        route_conflict = len(candidates) > 1
        summaries[skill_name] = {
            "path": str(skill_path),
            "candidate_paths": [str(path) for _, path in candidates],
            "route_count": len(candidates),
            "route_conflict": route_conflict,
            "source_root": str(selected_root) if selected_root else None,
            "managed_externally": bool(selected_root and selected_root != primary_root),
            "exists": bool(candidates),
            "required_phrases": bool(
                selected and skill_has_required_phrases(skill_path, phrases)
            ),
        }
    return summaries


def installed_skill_check(
    check_id: str,
    *,
    actual_ok: bool,
    detail: str,
    applicable: bool,
) -> dict[str, Any]:
    return {
        "id": check_id,
        "required": False,
        "ok": actual_ok if applicable else True,
        "applicable": applicable,
        "detail": (
            detail
            if applicable
            else "not applicable: skill delivery is owned by the selected host integration"
        ),
    }


def optional_installation_script_check(
    check_id: str,
    *,
    exists: bool,
    path: Path,
    distribution_install: bool,
) -> dict[str, Any]:
    """Report release scripts only where the installation includes them."""
    applicable = not distribution_install
    return {
        "id": check_id,
        "required": False,
        "ok": exists if applicable else True,
        "applicable": applicable,
        "detail": (
            str(path)
            if applicable
            else "not applicable: Python package installs do not include release installer scripts"
        ),
    }


def _promotion_goal_segment(goal_id: object) -> str | None:
    segment = str(goal_id or "").strip()
    if not segment or segment in {".", ".."} or "/" in segment or "\\" in segment:
        return None
    return segment


def _promotion_artifact_exists(
    raw_path: object,
    *,
    extension: str,
    runtime_root: Path,
    goal_id: str | None,
) -> bool:
    """Stored path, or the same-named regular file copied into this goal's runs."""

    text = str(raw_path or "")
    path = Path(text)
    # Path("") is ".", so a missing path still probes the working directory.
    # That matches the previous ``Path(stored).exists()`` check.
    if str(path):
        try:
            if path.exists():
                return True
        except (OSError, RuntimeError):
            # A historical path can name an account that does not exist here.
            # It is evidence of missing promotion output, not a doctor failure.
            pass
    segment = _promotion_goal_segment(goal_id)
    stored = text.strip()
    if segment is None or not stored:
        return False
    from .control_plane.quota.ledger_readback import relocated_run_artifact_path

    runs_dir = runtime_root / "goals" / segment / "runs"
    return relocated_run_artifact_path(runs_dir, segment, stored, extension) is not None


_JSON_ESCAPABLE_CHARS = frozenset('"\\/\b\f\n\r\t')
_GLOB_METACHARS = frozenset("*?[")


def _legacy_promotion_readiness_indexes(
    goals_dir: Path,
    goal_id: str | None,
) -> list[tuple[Path, str | None, str]]:
    if goal_id:
        if any(ch in _GLOB_METACHARS for ch in goal_id) or Path(goal_id).is_absolute():
            return [
                (path, path.parent.parent.name, "goal_run_history_legacy")
                for path in goals_dir.glob(f"{goal_id}/runs/index.jsonl")
            ]
        candidate = goals_dir / goal_id / "runs" / "index.jsonl"
        if _path_exists(candidate):
            return [(candidate, candidate.parent.parent.name, "goal_run_history_legacy")]
        return []

    indexes: list[tuple[Path, str | None, str]] = []
    try:
        entries = os.scandir(goals_dir)
    except OSError:
        return indexes
    with entries:
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=True):
                    continue
            except OSError:
                continue
            candidate = Path(entry.path) / "runs" / "index.jsonl"
            if _path_exists(candidate):
                indexes.append((candidate, entry.name, "goal_run_history_legacy"))
    return indexes


def _scan_promotion_readiness_index(
    index_path: Path,
    *,
    current_goal_id: str | None,
    source: str,
    runtime_root: Path,
    classifications: set[str],
) -> list[dict[str, Any]]:
    # Sound RFC 8259 prefilter: any JSON string matching an ASCII classification
    # token containing no JSON-escapable punctuation/control characters must
    # contain either the literal token or a `\u` escape.
    prefilter_tokens: tuple[str, ...] | None = None
    if classifications and all(
        tok and tok.isascii() and not any(ch in _JSON_ESCAPABLE_CHARS for ch in tok)
        for tok in classifications
    ):
        prefilter_tokens = tuple(classifications)

    matches: list[dict[str, Any]] = []
    single_token = (
        prefilter_tokens[0]
        if prefilter_tokens is not None and len(prefilter_tokens) == 1
        else None
    )
    try:
        with index_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if single_token is not None:
                    if single_token not in line and "\\u" not in line:
                        continue
                elif prefilter_tokens is not None:
                    if "\\u" not in line and not any(tok in line for tok in prefilter_tokens):
                        continue
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                classification = str(item.get("classification") or "")
                if classification not in classifications:
                    continue
                # Legacy indexes live under goals/<id>/runs. A release-ledger row
                # remaps only when its own goal id and path use that same shape.
                remap_goal_id = current_goal_id or _promotion_goal_segment(item.get("goal_id"))
                matches.append(
                    {
                        "available": True,
                        "source": source,
                        "goal_id": str(item.get("goal_id") or current_goal_id or "") or None,
                        "generated_at": item.get("generated_at"),
                        "classification": classification,
                        "evidence_scope": item.get("evidence_scope") or (
                            "goal_run_history" if current_goal_id else "runtime_release"
                        ),
                        "dashboard_readiness": item.get("dashboard_readiness"),
                        "delivery_batch_scale": item.get("delivery_batch_scale"),
                        "delivery_outcome": item.get("delivery_outcome"),
                        "recommended_action": item.get("recommended_action"),
                        "json_exists": _promotion_artifact_exists(
                            item.get("json_path"),
                            extension=".json",
                            runtime_root=runtime_root,
                            goal_id=remap_goal_id,
                        ),
                        "markdown_exists": _promotion_artifact_exists(
                            item.get("markdown_path"),
                            extension=".md",
                            runtime_root=runtime_root,
                            goal_id=remap_goal_id,
                        ),
                    }
                )
    except OSError:
        return []
    return matches


def latest_promotion_readiness_event(runtime_root: Path, goal_id: str | None = None) -> dict[str, Any]:
    goals_dir = runtime_root / "goals"
    runtime_index = runtime_root / PROMOTION_READINESS_RUNTIME_INDEX
    goals_exists = _path_exists(goals_dir)
    runtime_index_is_file = _path_is_file(runtime_index)
    if not goals_exists and not runtime_index_is_file:
        return {
            "available": False,
            "runtime_root": str(runtime_root),
            "reason": "promotion readiness ledger does not exist",
        }

    classifications = set(PROMOTION_READINESS_CLASSIFICATIONS)
    runtime_matches: list[dict[str, Any]] = []
    if runtime_index_is_file:
        runtime_matches = _scan_promotion_readiness_index(
            runtime_index,
            current_goal_id=None,
            source="runtime_release_ledger",
            runtime_root=runtime_root,
            classifications=classifications,
        )

    legacy_matches: list[dict[str, Any]] = []
    if not runtime_matches and goals_exists:
        for index_path, current_goal_id, source in _legacy_promotion_readiness_indexes(
            goals_dir,
            goal_id,
        ):
            legacy_matches.extend(
                _scan_promotion_readiness_index(
                    index_path,
                    current_goal_id=current_goal_id,
                    source=source,
                    runtime_root=runtime_root,
                    classifications=classifications,
                )
            )

    matches = runtime_matches or legacy_matches
    if not matches:
        return {
            "available": False,
            "runtime_root": str(runtime_root),
            "goal_id": goal_id,
            "reason": (
                f"no canary promotion readiness run found for `{goal_id}`"
                if goal_id
                else "no canary promotion readiness run found"
            ),
        }
    matches.sort(
        key=lambda item: chronology_key(item.get("generated_at")),
        reverse=True,
    )
    latest = matches[0]
    latest["runtime_root"] = str(runtime_root)
    return latest


def _oar_runtime_from_effect_readiness(
    typescript_control_plane: Mapping[str, object],
) -> dict[str, object]:
    """Derive OAR runtime readiness from the single Node observation made for Effect."""
    from .control_plane.runtime.node_probe import (
        MINIMUM_NODE_VERSION_TEXT,
        _parse_node_version,
        is_supported_node_version,
    )
    from .hosts.oar_client import (
        legacy_execution_engine_env_error,
        oar_package_manifest_path,
    )

    has_detected_key = "detected_node_version" in typescript_control_plane
    raw_detected = typescript_control_plane.get("detected_node_version")
    detected_node_version = (
        raw_detected if isinstance(raw_detected, str) and raw_detected else None
    )
    raw_status = str(typescript_control_plane.get("status") or "")
    if raw_status == "probe_failed":
        node_status = "probe_failed"
        node_ready = False
    elif detected_node_version is not None:
        if _parse_node_version(detected_node_version) is None:
            node_status = "probe_failed"
            node_ready = False
        elif is_supported_node_version(detected_node_version):
            node_status = "ready"
            node_ready = True
        else:
            node_status = "unsupported"
            node_ready = False
    elif not has_detected_key and raw_status == "ready":
        node_status = "ready"
        node_ready = True
    elif raw_status in {"missing", "unsupported", "probe_failed"}:
        node_status = raw_status
        node_ready = False
    else:
        node_status = "probe_failed" if raw_status else "missing"
        node_ready = False

    pkg_path = oar_package_manifest_path()
    oar_version: str | None = None
    if pkg_path.is_file():
        try:
            oar_version = (
                str(json.loads(pkg_path.read_text(encoding="utf-8")).get("version") or "")
                or None
            )
        except (OSError, json.JSONDecodeError):
            oar_version = None

    legacy_error = legacy_execution_engine_env_error()
    result: dict[str, object] = {
        "schema_version": "loopx_oar_readiness_v0",
        "ready": node_ready and oar_version is not None and legacy_error is None,
        "engine_selected": True,
        "node_status": node_status,
        "detected_node_version": detected_node_version,
        "minimum_node_version": MINIMUM_NODE_VERSION_TEXT,
        "oar_package_installed": oar_version is not None,
        "oar_version": oar_version,
        "process_containment": (
            "windows_job_object" if os.name == "nt" else "posix_process_group"
        ),
    }
    if legacy_error is not None:
        result["legacy_engine_error"] = legacy_error
    return result


def _oar_runtime_doctor_check(
    oar_runtime: Mapping[str, object], effect_readiness: Mapping[str, object],
) -> dict[str, object]:
    if oar_runtime.get("ready"):
        detail = (
            f"ready (node={oar_runtime.get('detected_node_version')}, "
            f"@botiverse/oar={oar_runtime.get('oar_version')})"
        )
    else:
        parts: list[str] = []
        from .control_plane.runtime.node_probe import MINIMUM_NODE_VERSION_TEXT

        min_node = str(oar_runtime.get("minimum_node_version") or MINIMUM_NODE_VERSION_TEXT)
        node_status = oar_runtime.get("node_status")
        if node_status != "ready":
            detected = oar_runtime.get("detected_node_version")
            if node_status == "unsupported" and detected:
                parts.append(f"node {detected} < {min_node} (unsupported)")
            elif node_status == "probe_failed":
                lifecycle = effect_readiness.get("runtime_lifecycle")
                code = lifecycle.get("diagnostic_code") if isinstance(lifecycle, Mapping) else None
                parts.append(f"node probe_failed ({code})" if code else "node probe_failed")
            else:
                parts.append(f"node {node_status} (requires >={min_node})")
        if not oar_runtime.get("oar_package_installed"):
            parts.append("@botiverse/oar not installed")
        legacy_error = oar_runtime.get("legacy_engine_error")
        if isinstance(legacy_error, str) and legacy_error:
            parts.append(legacy_error)
        detail = "; ".join(parts) or "unavailable"
    return {
        "id": "oar_runtime",
        "required": True,
        "ok": bool(oar_runtime.get("ready")),
        "detail": detail,
    }


def collect_doctor(
    *,
    deep: bool = False,
    agent_type: str | None = None,
    installation_only: bool = False,
    registry_path: Path | None = None,
    runtime_root_override: str | None = None,
    zcode_cli: str | None = None,
    zcode_desktop: str | None = None,
    zcode_source: str | None = None,
) -> dict[str, Any]:
    if any(value is not None for value in (zcode_cli, zcode_desktop, zcode_source)):
        from .host_loop_activation import normalize_agent_type

        if installation_only or not agent_type or normalize_agent_type(agent_type) != "zcode":
            raise ValueError("ZCode paths require --agent-type zcode and host integration scope")
    if installation_only:
        from .release_candidate import collect_installation_doctor

        return collect_installation_doctor(deep=deep)
    from .control_plane.runtime.runtime_projection_route import (
        collect_runtime_projection_route_diagnostics,
    )
    from .control_plane.effect_runtime import collect_effect_runtime_readiness

    local_state_route = (
        configured_runtime_route(registry_path=registry_path, runtime_root_override=runtime_root_override)
        if registry_path is not None or runtime_root_override is not None
        else default_runtime_route()
    )
    selected_runtime_root = Path(str(local_state_route["selected_runtime_root"]))

    from .host_loop_activation import (
        agent_type_uses_host_managed_skills,
        normalize_agent_type,
    )

    canonical_agent_type = normalize_agent_type(agent_type) if agent_type else None
    host_managed_skill_delivery = bool(
        canonical_agent_type
        and agent_type_uses_host_managed_skills(canonical_agent_type)
    )
    installed_skills_required = not host_managed_skill_delivery
    host_skill_install_readback = (
        inspect_skill_install_readback(
            skills_dir=configured_host_skills_dir(os.environ),
            required_skill_ids=ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
            source_root=Path(__file__).resolve().parents[1],
        )
        if canonical_agent_type == "ark-managed-agent"
        else None
    )
    loopx_path = resolve_command_path("loopx")
    invocation_path, module_owns_route = doctor_invocation_path()
    loopx_canary_path = resolve_command_path("loopx-canary")
    command_path = invocation_path if module_owns_route else loopx_path or invocation_path
    if module_owns_route:
        command_detail = str(invocation_path) if invocation_path else "installed Python console script unavailable"
    elif loopx_path:
        command_detail = str(loopx_path)
    elif invocation_path:
        command_detail = f"loopx was not found on PATH; using current invocation {invocation_path}"
    else:
        command_detail = "loopx was not found on PATH"
    canary_path = loopx_canary_path
    command_realpath = command_path.resolve() if command_path else None
    canary_realpath = canary_path.resolve() if canary_path else None
    loopx_canary_realpath = loopx_canary_path.resolve() if loopx_canary_path else None
    module_path = Path(__file__).resolve()
    python_distribution = python_distribution_install(module_path)
    package_dir = module_path.parent
    repo_root = package_dir.parent
    install_script = repo_root / "scripts" / (
        "install-windows.ps1" if os.name == "nt" else "install-local.sh"
    )
    wrapper_script = repo_root / "scripts" / (
        "loopx.ps1" if os.name == "nt" else "loopx"
    )
    active_release_root_text = os.environ.get("LOOPX_RELEASE_ROOT")
    release_root = (
        Path(active_release_root_text).expanduser().resolve()
        if active_release_root_text
        else command_release_root(command_realpath)
    )
    canary_root = command_release_root(canary_realpath)
    release_manifest = load_release_manifest(release_root)
    comparison_source = None
    if canary_realpath and command_realpath and canary_realpath != command_realpath:
        comparison_source = doctor_git.git_metadata_for_root(
            command_release_root(canary_realpath)
        )
        comparison_source["label"] = "loopx-canary"
    path_entries = os.environ.get("PATH", "").split(os.pathsep)
    local_bin = user_local_bin()
    zcode_skill_repair_command = None
    skill_roots: tuple[Path, ...]
    if canonical_agent_type == "zcode":
        from .slash_command_install import inspect_skill_facades
        from .zcode_goal_mode import zcode_home

        selected_zcode_home = zcode_home()
        skill_roots = (selected_zcode_home / "skills",)
        skills = inspect_skill_facades(skill_roots[0])
        project_skill = skills["loopx"]
        home_arg = (
            powershell_literal(selected_zcode_home)
            if os.name == "nt"
            else shlex.quote(str(selected_zcode_home))
        )
        zcode_skill_repair_command = (
            "loopx slash-commands --install --surface zcode "
            f"--zcode-home {home_arg}"
        )
    elif canonical_agent_type in {"agy", "antigravity-app"}:
        from .hosts.agy import antigravity_config_home
        from .slash_command_install import inspect_skill_facades

        agy_cfg_skills = antigravity_config_home() / "skills"
        if _path_exists(agy_cfg_skills / "loopx-project" / "SKILL.md"):
            skill_roots = (agy_cfg_skills,)
            skills = installed_skill_summary(skill_roots)
            project_skill = skills["loopx-project"]
        elif _path_exists(agy_cfg_skills / "loopx" / "SKILL.md"):
            skill_roots = (agy_cfg_skills,)
            skills = inspect_skill_facades(agy_cfg_skills, host_surface="antigravity-app")
            project_skill = skills["loopx"]
        else:
            skill_roots = (agy_cfg_skills, *codex_skill_roots())
            skills = installed_skill_summary(skill_roots)
            project_skill = skills["loopx-project"]
    else:
        skill_roots = codex_skill_roots()
        skills = installed_skill_summary(skill_roots)
        project_skill = skills["loopx-project"]
    skill_path = Path(str(project_skill["path"]))
    project_scoped_skill_ids = discover_project_scoped_skill_ids(
        repo_root / "skills"
    )
    globally_visible_project_skills = [
        skill_name
        for skill_name in project_scoped_skill_ids
        if any(_path_exists(root / skill_name) for root in skill_roots)
    ]
    default_release = command_root_summary(
        command_path,
        command_realpath,
        release_root=release_root,
    )
    default_release["release_manifest_available"] = release_manifest.get("available")
    default_release["release_manifest_path"] = release_manifest.get("path")
    release_manifest_body = (
        cast(dict[str, Any], release_manifest.get("manifest"))
        if isinstance(release_manifest.get("manifest"), dict)
        else {}
    )
    release_manifest_source = (
        cast(dict[str, Any], release_manifest_body.get("source"))
        if isinstance(release_manifest_body.get("source"), dict)
        else {}
    )
    if comparison_source:
        comparison_root = comparison_source.get("root")
        comparison_source["revision_relation"] = doctor_git.git_revision_relation(
            Path(str(comparison_root)) if comparison_root else None,
            installed_commit=release_manifest_source.get("git_commit"),
            comparison_commit=comparison_source.get("git_commit"),
        )
    freshness_source = doctor_git.trusted_release_ref_for_root(
        Path(str(comparison_source.get("root")))
        if comparison_source and comparison_source.get("root")
        else None,
        repository=release_manifest_source.get("repo"),
        ref=release_manifest_source.get("ref"),
    )
    if freshness_source:
        freshness_source["revision_relation"] = doctor_git.git_revision_relation(
            Path(str(freshness_source.get("root"))),
            installed_commit=release_manifest_source.get("git_commit"),
            comparison_commit=freshness_source.get("git_commit"),
        )
    default_release["promotion_mode"] = release_manifest_source.get("promotion_mode")
    release_provenance = {
        "runtime_root": str(selected_runtime_root),
        "default_release": default_release,
        "live_canary": {
            **command_root_summary(canary_path, canary_realpath),
            "separate_from_default": bool(canary_realpath and command_realpath and canary_realpath != command_realpath),
        },
        "current_invocation": {
            "module_path": str(module_path),
            "repo_root": str(repo_root),
            "source": (
                "python_distribution"
                if python_distribution.get("available")
                else "release_snapshot"
                if is_release_snapshot(repo_root)
                else "live_checkout"
            ),
        },
        "promotion_readiness": add_promotion_readiness_freshness(
            latest_promotion_readiness_event(selected_runtime_root)
        ),
    }
    freshness_projection = partial(
        build_install_freshness,
        command_path=command_path,
        release_root=release_root,
        repo_root=repo_root,
        skills=skills,
        release_manifest=release_manifest,
        comparison_source=comparison_source,
        freshness_source=freshness_source,
        doctor_agent_type=canonical_agent_type,
        python_distribution=python_distribution,
        now=datetime.now(timezone.utc),
    )
    install_freshness = freshness_projection(require_installed_skills=installed_skills_required)
    zcode_installation_requires_upgrade = False
    if zcode_skill_repair_command:
        install_freshness["skill_repair_command"] = zcode_skill_repair_command
        # Reuse the installation owner without Skill admission: the aggregate
        # classification reports only its first problem and can hide another repair.
        zcode_installation_requires_upgrade = bool(
            freshness_projection(require_installed_skills=False)["requires_upgrade"]
        )
        if command_path is not None and not all(
            skill.get("required_phrases") for skill in skills.values()
        ):
            surface_repair = zcode_skill_repair_command + "\nloopx doctor --agent-type zcode"
            install_freshness["upgrade_command"] = (
                install_freshness["upgrade_command"] + "\n" + surface_repair
                if zcode_installation_requires_upgrade else surface_repair
            )
    externally_managed_skills = bool(
        install_freshness.get("externally_managed_skills")
    )
    external_skill_delivery = externally_managed_skills and all(
        skill.get("managed_externally") for skill in skills.values()
    )
    if installed_skills_required:
        skill_delivery_status = (
            "ready"
            if all(
                skill.get("exists") and skill.get("required_phrases")
                for skill in skills.values()
            )
            else "repair_recommended"
        )
    elif host_skill_install_readback:
        skill_delivery_status = str(host_skill_install_readback["status"])
    else:
        skill_delivery_status = "external_readback_required"
    skill_delivery = {
        "agent_type": canonical_agent_type,
        "owner": (
            (
                "external_skill_manager"
                if external_skill_delivery
                else "loopx_surface_installer"
            )
            if installed_skills_required
            else (
                "loopx_install_script"
                if canonical_agent_type == "ark-managed-agent"
                else "custom_agent_host"
            )
        ),
        "mode": "surface_managed" if installed_skills_required else "host_managed",
        "codex_skills_root_applicable": installed_skills_required
        and not external_skill_delivery
        and canonical_agent_type != "zcode",
        "installed_skills_required_for_freshness": installed_skills_required,
        "skill_roots": [str(root) for root in skill_roots],
        "status": skill_delivery_status,
        **(
            {"repair_command": zcode_skill_repair_command}
            if zcode_skill_repair_command else {}
        ),
        **(
            {"filesystem_readback": host_skill_install_readback}
            if host_skill_install_readback
            else {}
        ),
    }
    default_global_registry = global_registry_path(selected_runtime_root)
    # The caller may have selected its registry explicitly; every diagnostic
    # below reads that same file, so a moved registry is not reported empty.
    diagnostic_registry_path = (
        registry_path if registry_path is not None else default_global_registry
    )
    global_registry_writability = (
        probe_registry_write_path(default_global_registry, create_parent=True)
        if local_state_route["status"] not in {"conflict", "invalid"}
        else {"ok": False, "error": local_state_route["recommended_action"]}
    )
    runtime_projection_routes = (
        collect_runtime_projection_route_diagnostics(
            registry_path=diagnostic_registry_path,
            runtime_root=selected_runtime_root,
        )
        if _path_exists(diagnostic_registry_path)
        and local_state_route["status"] not in {"conflict", "invalid"}
        else {
            "schema_version": "runtime_projection_route_diagnostics_v0",
            "registry": str(diagnostic_registry_path.resolve()),
            "runtime_root": str(selected_runtime_root.resolve()),
            "goal_filter": None,
            "activation_state_filter": None,
            "available": False,
            "goal_count": 0,
            "healthy": True,
            "counts": {},
            "items": [],
        }
    )
    from .capabilities.decision_context.freshness import (
        capture_host_diagnostics_detail,
        collect_capture_host_diagnostics,
    )
    from .capabilities.machine_configuration.verify_tree_packs import (
        collect_verify_tree_pack_doctor_diagnostics,
    )
    from .control_plane.agents.host_delivery_diagnosis import (
        collect_host_delivery_diagnosis_route,
        host_delivery_diagnosis_check,
    )

    host_delivery_diagnosis = collect_host_delivery_diagnosis_route(
        registry_path=diagnostic_registry_path,
        route_status=str(local_state_route["status"]),
    )

    from .cli_commands.quota_context_prune import (
        collect_context_delivery_storage_diagnostics,
    )

    decision_context_capture = collect_capture_host_diagnostics(selected_runtime_root)
    verify_tree_packs_check, verify_tree_packs = collect_verify_tree_pack_doctor_diagnostics(
        selected_runtime_root,
        repo_root=repo_root,
    )
    context_delivery_storage = collect_context_delivery_storage_diagnostics(
        selected_runtime_root
    )
    typescript_control_plane = collect_effect_runtime_readiness(deep=deep)
    oar_runtime = _oar_runtime_from_effect_readiness(typescript_control_plane)
    typescript_runtime_required = True
    deep_validation = None
    if deep:
        from .release_candidate import collect_deep_install_checks

        invocation_root_text = os.environ.get("LOOPX_RELEASE_ROOT")
        invocation_root = (
            Path(invocation_root_text).expanduser().resolve()
            if invocation_root_text
            else release_root
        )
        deep_validation = collect_deep_install_checks(
            command_path=command_path,
            invocation_path=invocation_path,
            package_root=repo_root,
            invocation_root=invocation_root,
            distribution_root=python_distribution.get("root"),
        )
    checks = [
        {
            "id": "command_available",
            "required": True,
            "ok": command_path is not None,
            "detail": command_detail,
        },
        {
            "id": "command_on_path",
            "required": False,
            "ok": loopx_path is not None,
            "detail": str(loopx_path) if loopx_path else "loopx was not found on PATH",
        },
        {
            "id": "command_resolves",
            "required": True,
            "ok": bool(command_realpath and command_realpath.exists()),
            "detail": str(command_realpath) if command_realpath else "no command realpath",
        },
        {
            "id": "default_command_is_release_snapshot",
            "required": False,
            "ok": bool(release_root and "releases" in release_root.parts),
            "detail": str(release_root) if release_root else "default command is not a release snapshot",
        },
        {
            "id": "canary_command_on_path",
            "required": False,
            "ok": canary_path is not None,
            "detail": str(canary_path) if canary_path else "loopx-canary was not found on PATH",
        },
        {
            "id": "canary_separate_from_default",
            "required": False,
            "ok": bool(canary_realpath and command_realpath and canary_realpath != command_realpath),
            "detail": str(canary_realpath) if canary_realpath else "no canary realpath",
        },
        {
            "id": "module_importable",
            "required": True,
            "ok": module_path.exists(),
            "detail": str(module_path),
        },
        optional_installation_script_check(
            "install_script_exists",
            exists=install_script.exists(),
            path=install_script,
            distribution_install=bool(python_distribution.get("available")),
        ),
        optional_installation_script_check(
            "wrapper_script_exists",
            exists=wrapper_script.exists(),
            path=wrapper_script,
            distribution_install=bool(python_distribution.get("available")),
        ),
        {
            "id": "local_bin_on_path",
            "required": False,
            "ok": str(local_bin) in path_entries,
            "detail": str(local_bin),
        },
        installed_skill_check(
            "installed_skill_exists",
            actual_ok=bool(project_skill.get("exists")),
            detail=str(skill_path),
            applicable=installed_skills_required,
        ),
        installed_skill_check(
            "installed_skill_delivery_hints",
            actual_ok=bool(project_skill.get("required_phrases")),
            detail=str(skill_path),
            applicable=installed_skills_required,
        ),
        installed_skill_check(
            "installed_required_skills",
            actual_ok=all(skill.get("exists") for skill in skills.values()),
            detail=",".join(sorted(skills)),
            applicable=installed_skills_required,
        ),
        installed_skill_check(
            "installed_required_skill_routes",
            actual_ok=all(
                skill.get("required_phrases") and not skill.get("route_conflict")
                for skill in skills.values()
            ),
            detail=",".join(
                f"{name}=valid:{skill.get('required_phrases')};"
                f"routes:{skill.get('route_count')};path:{skill.get('path')}"
                for name, skill in sorted(skills.items())
            ),
            applicable=installed_skills_required,
        ),
        {
            "id": "project_scoped_skills_absent_globally",
            "required": False,
            "ok": not globally_visible_project_skills,
            "detail": (
                "none"
                if not globally_visible_project_skills
                else ",".join(globally_visible_project_skills)
            ),
        },
        *skill_install_doctor_checks(host_skill_install_readback),
        {
            "id": "local_state_route_unambiguous",
            "required": True,
            "ok": local_state_route["status"] not in {"conflict", "invalid"},
            "detail": str(local_state_route["recommended_action"] or local_state_route["status"]),
        },
        {
            "id": "global_registry_writable",
            "required": True,
            "ok": bool(global_registry_writability.get("ok")),
            "detail": str(default_global_registry)
            if global_registry_writability.get("ok")
            else str(global_registry_writability.get("error") or default_global_registry),
        },
        {
            "id": "runtime_projection_routes_healthy",
            "required": False,
            "ok": bool(runtime_projection_routes.get("healthy", True)),
            "detail": json.dumps(
                runtime_projection_routes.get("counts") or {},
                ensure_ascii=False,
                sort_keys=True,
            ),
        },
        host_delivery_diagnosis_check(host_delivery_diagnosis),
        {
            "id": "decision_context_capture_hosts_healthy",
            "required": False,
            "ok": bool(decision_context_capture["healthy"]),
            "detail": capture_host_diagnostics_detail(decision_context_capture),
        },
        verify_tree_packs_check,
        {
            "id": "context_delivery_storage_healthy",
            "required": False,
            "ok": bool(context_delivery_storage["healthy"]),
            "detail": (
                f"total_ephemeral={context_delivery_storage['total_ephemeral_count']} "
                f"(top={context_delivery_storage['top_level_ephemeral_count']}, "
                f"session_subdirs={context_delivery_storage['session_ephemeral_count']}, "
                f"aged_excess={context_delivery_storage['aged_excess_estimate']})"
            ),
        },
        {
            "id": "typescript_effect_runtime_ready",
            "required": typescript_runtime_required,
            "ok": bool(typescript_control_plane.get("ready")),
            "detail": str(typescript_control_plane.get("status")),
        },
    ]
    checks.append(_oar_runtime_doctor_check(oar_runtime, typescript_control_plane))
    from .desktop_installation import desktop_installation_status

    desktop_installation = desktop_installation_status(release_manifest_source.get("git_commit"))
    if desktop_installation["apps"]:
        checks.append({
            "id": "desktop_app_runtime_pairing",
            "required": False,
            "ok": desktop_installation["status"] == "paired",
            "detail": desktop_installation["recommended_action"] or "App bundle and CLI source revisions match; running App not verified",
        })
    if deep_validation:
        checks.extend(deep_validation["checks"])
    from .release_candidate import collect_companion_distribution_diagnostics

    runtime_identity = release_runtime_identity()
    companions, companion_checks, companion_fix = collect_companion_distribution_diagnostics(
        runtime_identity=runtime_identity,
    )
    checks.extend(companion_checks)
    payload: dict[str, Any] = {
        "ok": all(check["ok"] for check in checks if check["required"]),
        "mode": "deep" if deep else "standard",
        "service_runtime_identity": runtime_identity,
        "agent_type": canonical_agent_type,
        "python": {
            "executable": sys.executable,
            "version": sys.version.split()[0],
        },
        "path": {
            "loopx": str(command_path) if command_path else None,
            "loopx_realpath": str(command_realpath) if command_realpath else None,
            "loopx_on_path": str(loopx_path) if loopx_path else None,
            "current_invocation": str(invocation_path) if invocation_path else None,
            "loopx_canary": str(loopx_canary_path) if loopx_canary_path else None,
            "loopx_canary_realpath": str(loopx_canary_realpath) if loopx_canary_realpath else None,
            "user_local_bin": str(local_bin),
            "user_local_bin_on_path": str(local_bin) in path_entries,
        },
        "package": {
            "module_path": str(module_path),
            "repo_root": str(repo_root),
            "release_root": str(release_root) if release_root else None,
            "canary_root": str(canary_root) if canary_root else None,
            "install_script": str(install_script),
            "wrapper_script": str(wrapper_script),
            "release_manifest_path": release_manifest.get("path"),
            "install_kind": (
                "python_distribution"
                if python_distribution.get("available")
                else "release_snapshot"
                if release_root
                else "live_checkout"
            ),
            "python_distribution": python_distribution,
        },
        "release_manifest": release_manifest,
        "desktop_installation": desktop_installation,
        "release_provenance": release_provenance,
        "local_state_route": local_state_route,
        "global_registry_writability": global_registry_writability,
        "runtime_projection_routes": runtime_projection_routes,
        "decision_context_capture": decision_context_capture,
        "context_delivery_storage": context_delivery_storage,
        "host_prompt_delivery": host_delivery_diagnosis,
        "typescript_control_plane": typescript_control_plane,
        "oar_runtime": oar_runtime,
        "install_freshness": install_freshness,
        "upgrade_hint": install_freshness,
        "skill": {
            "path": str(skill_path),
            "exists": bool(project_skill.get("exists")),
            "delivery_hints": bool(project_skill.get("required_phrases")),
            "route_conflict": bool(project_skill.get("route_conflict")),
            "candidate_paths": (
                list(candidate_paths)
                if isinstance((candidate_paths := project_skill.get("candidate_paths")), (list, tuple))
                else []
            ),
        },
        "skill_delivery": skill_delivery,
        "skills": skills,
        "project_scoped_skill_ids": list(project_scoped_skill_ids),
        "globally_visible_project_skills": globally_visible_project_skills,
        "checks": checks,
        "fix": (
            "Set `LOOPX_SKILLS_DIR=<PROJECT_WORKSPACE>/.agents/skills` and rerun "
            f"`{local_install_command(repo_root)}`; then rerun doctor "
            "with the same environment. Filesystem readback proves materialization; "
            "the host must still report its runtime loaded-skill readback."
            if canonical_agent_type == "ark-managed-agent"
            else (
                "Do not infer custom-host skill delivery from `~/.codex/skills`; "
                "verify the host-managed loaded-skill readback from `loopx agent-onboard`."
            )
            if canonical_agent_type
            and agent_type_uses_host_managed_skills(canonical_agent_type)
            else (
                (
                    f"Upgrade this installation with:\n\n```\n{install_freshness['upgrade_command']}\n```"
                    if install_freshness["upgrade_command"]
                    else (
                        "Run `loopx workflow-skills --install`, then "
                        "`loopx slash-commands --install`, and rerun doctor. "
                        + (
                            install_freshness.get("upgrade_guidance")
                            or "Use the original package manager "
                            f"({python_distribution.get('installer') or 'unknown installer'}) to upgrade this installation."
                        )
                    )
                )
                if python_distribution.get("available")
                else (
                    f"Run `{local_install_command(repo_root, skip_skills=externally_managed_skills)}` "
                    "and start a new shell. "
                    + (
                        f"Ensure `{local_bin}` is on the Windows user PATH."
                        if os.name == "nt"
                        else (
                            f"Or export PATH=\"{local_bin}:$PATH\". For no-clone repair, run "
                            f"`curl -fsSL {NO_CLONE_INSTALL_URL} | bash`."
                        )
                    )
                )
            )
        ),
    }
    if companions:
        payload["companion_distributions"] = companions
    if verify_tree_packs is not None:
        payload["verify_tree_packs"] = verify_tree_packs
    if companion_fix:
        payload["fix"] = f"{companion_fix}\n{payload['fix']}"
    if canonical_agent_type == "zcode":
        from .zcode_goal_mode.diagnostics import collect_zcode_host_diagnostics

        payload["zcode"] = collect_zcode_host_diagnostics(
            cli_path=zcode_cli, desktop_path=zcode_desktop, source_root=zcode_source,
        )
        skill_fix = (
            f"Run `{zcode_skill_repair_command}` and then `loopx doctor --agent-type zcode` "
            "with the same ZCode home. User-owned files are preserved; resolve any reported "
            "name collision before installing. Filesystem checks do not verify runtime skill loading."
        )
        if (
            payload["ok"] and command_path is not None
            and not zcode_installation_requires_upgrade
        ):
            payload["fix"] = skill_fix
        else:
            payload["fix"] += "\nAfter restoring the LoopX installation/runtime, " + skill_fix
    if canonical_agent_type in {"agy", "antigravity-app"}:
        from .hosts.agy import (
            ANTIGRAVITY_HOOKS_CONFIG_FILENAME,
            ANTIGRAVITY_MCP_CONFIG_FILENAME,
            ANTIGRAVITY_SIDECAR_FILENAME,
            agy_home,
            antigravity_config_home,
        )
        from .slash_command_install import inspect_skill_facades

        agy_cfg_home = antigravity_config_home()
        legacy_agy_home = agy_home()
        agy_workflow_readback = inspect_skill_install_readback(
            skills_dir=agy_cfg_home / "skills",
            required_skill_ids=ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS,
            source_root=repo_root,
        )
        agy_facades = inspect_skill_facades(
            agy_cfg_home / "skills",
            host_surface="antigravity-app",
        )
        workflow_skill_ids = set(
            agy_workflow_readback.get("materialized_skill_ids") or ()
        )
        agy_facades_ready = all(
            item.get("required_phrases") or name in workflow_skill_ids
            for name, item in agy_facades.items()
        )
        legacy_loopx_exists = _path_is_file(legacy_agy_home / "skills" / "loopx.md")
        agy_ready = bool(
            agy_workflow_readback.get("ready")
            or agy_facades_ready
            or legacy_loopx_exists
        )
        payload["antigravity"] = {
            "config_home": str(agy_cfg_home),
            "legacy_cli_home": str(legacy_agy_home),
            "skills_dir": str(agy_cfg_home / "skills"),
            "legacy_skills_dir": str(legacy_agy_home / "skills"),
            "workflow_skills_readback": agy_workflow_readback,
            "command_facades": agy_facades,
            "command_facades_ready": agy_facades_ready,
            "legacy_cli_loopx_skill_exists": legacy_loopx_exists,
            "mcp_config_path": str(agy_cfg_home / ANTIGRAVITY_MCP_CONFIG_FILENAME),
            "mcp_config_exists": _path_is_file(
                agy_cfg_home / ANTIGRAVITY_MCP_CONFIG_FILENAME
            ),
            "hooks_config_path": str(agy_cfg_home / ANTIGRAVITY_HOOKS_CONFIG_FILENAME),
            "hooks_config_exists": _path_is_file(
                agy_cfg_home / ANTIGRAVITY_HOOKS_CONFIG_FILENAME
            ),
            "sidecar_config_path": str(agy_cfg_home / "sidecars" / "loopx-antigravity-heartbeat" / ANTIGRAVITY_SIDECAR_FILENAME),
            "sidecar_config_exists": _path_is_file(
                agy_cfg_home / "sidecars" / "loopx-antigravity-heartbeat" / ANTIGRAVITY_SIDECAR_FILENAME
            ),
            "repair_commands": [
                "loopx workflow-skills --install --host-surface antigravity-app",
                "loopx slash-commands --install --surface antigravity-app --with-agy-mcp --with-agy-hooks",
            ],
        }
        checks.append(
            {
                "id": "antigravity_host_surface_ready",
                "required": False,
                "ok": agy_ready,
                "applicable": True,
                "detail": (
                    f"{agy_cfg_home / 'skills'} (ready={agy_ready})"
                ),
            }
        )
    if deep_validation:
        payload["release_candidate"] = deep_validation
    return payload


def render_doctor_markdown(payload: dict[str, Any]) -> str:
    release_provenance = payload.get("release_provenance") or {}
    default_release = release_provenance.get("default_release") or {}
    typescript_control_plane = (
        cast(dict[str, Any], payload.get("typescript_control_plane"))
        if isinstance(payload.get("typescript_control_plane"), dict)
        else {}
    )
    typescript_runtime_lifecycle = (
        cast(dict[str, Any], typescript_control_plane.get("runtime_lifecycle"))
        if isinstance(typescript_control_plane.get("runtime_lifecycle"), dict)
        else {}
    )
    # Installation-only scope never reads host state, so the section is absent
    # there rather than rendered as an empty value a reader would misread.
    host_prompt_delivery = (
        payload.get("host_prompt_delivery")
        if isinstance(payload.get("host_prompt_delivery"), dict)
        else None
    )
    host_prompt_delivery_lines: list[str] = []
    if host_prompt_delivery:
        stale_ticks = [
            str(lane.get("last_observed_at"))
            for lane in host_prompt_delivery.get("lanes") or []
            if isinstance(lane, dict) and lane.get("window_state") == "stale"
        ]
        host_prompt_delivery_lines = [
            f"- host_prompt_delivery: `{host_prompt_delivery.get('status')}`"
            f" (reason=`{host_prompt_delivery.get('reason')}`,"
            f" lanes=`{host_prompt_delivery.get('lane_count')}`,"
            f" stale=`{(host_prompt_delivery.get('counts') or {}).get('stale')}`)"
            f" last_ticks=`{','.join(stale_ticks) or 'none'}`"
            f" labels_withheld=`{bool(host_prompt_delivery.get('labels_withheld'))}`"
        ]
    lines = [
        "# LoopX Doctor",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- agent_type: `{payload.get('agent_type')}`",
        f"- loopx: `{(payload.get('path') or {}).get('loopx')}`",
        f"- loopx_realpath: `{(payload.get('path') or {}).get('loopx_realpath')}`",
        f"- loopx_canary: `{(payload.get('path') or {}).get('loopx_canary')}`",
        f"- loopx_canary_realpath: `{(payload.get('path') or {}).get('loopx_canary_realpath')}`",
        f"- release_root: `{(payload.get('package') or {}).get('release_root')}`",
        f"- canary_root: `{(payload.get('package') or {}).get('canary_root')}`",
        f"- default_promotion_mode: `{default_release.get('promotion_mode')}`",
        f"- installed_skill: `{(payload.get('skill') or {}).get('path')}`",
        f"- installed_skill_delivery_hints: `{(payload.get('skill') or {}).get('delivery_hints')}`",
        f"- installed_required_skills: `{','.join(sorted((payload.get('skills') or {}).keys()))}`",
        f"- skill_delivery_mode: `{(payload.get('skill_delivery') or {}).get('mode')}`",
        f"- skill_delivery_status: `{(payload.get('skill_delivery') or {}).get('status')}`",
        f"- global_registry_writable: `{(payload.get('global_registry_writability') or {}).get('ok')}`",
        f"- local_state_route: `{(payload.get('local_state_route') or {}).get('status')}`"
        f" (selected=`{(payload.get('local_state_route') or {}).get('selected_runtime_root')}`;"
        f" target=`{(payload.get('local_state_route') or {}).get('target_runtime_root')}`)",
        f"- runtime_projection_routes_healthy: `{(payload.get('runtime_projection_routes') or {}).get('healthy')}`"
        f" (registry=`{(payload.get('runtime_projection_routes') or {}).get('registry')}`,"
        f" goals=`{(payload.get('runtime_projection_routes') or {}).get('goal_count')}`,"
        f" counts=`{json.dumps((payload.get('runtime_projection_routes') or {}).get('counts') or {}, sort_keys=True)}`)",
        *host_prompt_delivery_lines,
        f"- decision_context_capture_hosts_healthy: `{(payload.get('decision_context_capture') or {}).get('healthy')}`"
        f" (hosts=`{(payload.get('decision_context_capture') or {}).get('host_count')}`,"
        f" unhealthy=`{(payload.get('decision_context_capture') or {}).get('unhealthy_count')}`)",
        *(
            [
                f"- context_delivery_storage_healthy: `{payload['context_delivery_storage'].get('healthy')}`"
                f" (total=`{payload['context_delivery_storage'].get('total_ephemeral_count')}`,"
                f" top=`{payload['context_delivery_storage'].get('top_level_ephemeral_count')}`,"
                f" session_subdirs=`{payload['context_delivery_storage'].get('session_ephemeral_count')}`,"
                f" aged_excess=`{payload['context_delivery_storage'].get('aged_excess_estimate')}`)"
            ]
            if isinstance(payload.get("context_delivery_storage"), dict)
            else []
        ),
        f"- user_local_bin_on_path: `{(payload.get('path') or {}).get('user_local_bin_on_path')}`",
        f"- python: `{(payload.get('python') or {}).get('executable')}`",
        f"- typescript_control_plane: `{typescript_control_plane.get('status')}`",
        f"- oar_runtime: `ready={(payload.get('oar_runtime') or {}).get('ready')}`"
        f" (version=`{(payload.get('oar_runtime') or {}).get('oar_version')}`,"
        f" engine_selected=`{(payload.get('oar_runtime') or {}).get('engine_selected')}`)",
        f"- typescript_runtime_state: `{typescript_runtime_lifecycle.get('state')}`",
        f"- typescript_runtime_diagnostic: `{typescript_runtime_lifecycle.get('diagnostic_code')}`",
        "- typescript_runtime_locator_state: "
        f"`{(typescript_runtime_lifecycle or {}).get('locator_state')}`",
        "- typescript_runtime_recorded_pid_alive: "
        f"`{(typescript_runtime_lifecycle or {}).get('recorded_pid_alive')}`",
        "",
        "## Checks",
    ]
    for check in payload.get("checks") or []:
        required = "required" if check.get("required") else "optional"
        lines.append(f"- {check.get('id')} ({required}): `{check.get('ok')}` - {check.get('detail')}")
    companions = payload.get("companion_distributions")
    if isinstance(companions, list) and companions:
        lines.extend(["", "## Companion Distributions"])
        for item in companions:
            if not isinstance(item, dict):
                continue
            lines.append(
                f"- {item.get('distribution')}: version=`{item.get('version')}`, "
                f"core_version=`{item.get('core_version')}`, ready=`{item.get('ready')}`, "
                f"reason=`{item.get('reason')}`"
            )
    verify_tree_packs = payload.get("verify_tree_packs")
    if isinstance(verify_tree_packs, list) and verify_tree_packs:
        lines.extend(["", "## VerifyTree Packs"])
        for pack in verify_tree_packs:
            if not isinstance(pack, dict):
                continue
            lines.append(
                f"- `{pack.get('pack_id')}` (`{pack.get('repository')}`): "
                f"status=`{pack.get('status')}`, access_mode=`{pack.get('access_mode')}`, "
                f"tiers=`{','.join(pack.get('tiers') or [])}`"
            )
    provenance = cast(dict[str, Any], payload.get("release_provenance")) if isinstance(payload.get("release_provenance"), dict) else {}
    if provenance:
        default_release = cast(dict[str, Any], provenance.get("default_release")) if isinstance(provenance.get("default_release"), dict) else {}
        live_canary = cast(dict[str, Any], provenance.get("live_canary")) if isinstance(provenance.get("live_canary"), dict) else {}
        current = cast(dict[str, Any], provenance.get("current_invocation")) if isinstance(provenance.get("current_invocation"), dict) else {}
        readiness = (
            cast(dict[str, Any], provenance.get("promotion_readiness"))
            if isinstance(provenance.get("promotion_readiness"), dict)
            else {}
        )
        lines.extend(
            [
                "",
                "## Release Provenance",
                (
                    "- default_release: "
                    f"root=`{default_release.get('root')}`, "
                    f"release_id=`{default_release.get('release_id')}`, "
                    f"is_release_snapshot=`{default_release.get('is_release_snapshot')}`"
                ),
                (
                    "- live_canary: "
                    f"root=`{live_canary.get('root')}`, "
                    f"separate_from_default=`{live_canary.get('separate_from_default')}`"
                ),
                (
                    "- current_invocation: "
                    f"source=`{current.get('source')}`, "
                    f"repo_root=`{current.get('repo_root')}`"
                ),
                (
                    "- latest_promotion_readiness: "
                    f"available=`{readiness.get('available')}`, "
                    f"goal=`{readiness.get('goal_id')}`, "
                    f"generated_at=`{readiness.get('generated_at')}`, "
                    f"classification=`{readiness.get('classification')}`, "
                    f"outcome=`{readiness.get('delivery_outcome')}`, "
                    f"freshness=`{readiness.get('freshness_status')}`, "
                    f"age_hours=`{readiness.get('age_hours')}`, "
                    f"requires_readiness_run=`{readiness.get('requires_readiness_run')}`"
                ),
            ]
        )
    freshness = cast(dict[str, Any], payload.get("install_freshness")) if isinstance(payload.get("install_freshness"), dict) else {}
    if freshness:
        manifest_source_repo = freshness.get("manifest_source_repo") or freshness.get("manifest_source_kind")
        manifest_source_ref = (
            freshness.get("manifest_source_git_ref")
            or freshness.get("manifest_source_ref")
            or freshness.get("manifest_source_git_commit_short")
            or "n/a"
        )
        lines.extend(
            [
                "",
                "## Install Freshness",
                f"- schema_version: `{freshness.get('schema_version')}`",
                f"- status: `{freshness.get('status')}`",
                f"- install_kind: `{freshness.get('install_kind')}`",
                f"- requires_upgrade: `{freshness.get('requires_upgrade')}`",
                f"- current_version: `{freshness.get('current_version')}`",
                f"- current_version_tag: `{freshness.get('current_version_tag')}`",
                f"- python_distribution_version: `{freshness.get('python_distribution_version')}`",
                f"- python_distribution_installer: `{freshness.get('python_distribution_installer')}`",
                f"- manifest_package_version: `{freshness.get('manifest_package_version')}`",
                f"- manifest_package_version_tag: `{freshness.get('manifest_package_version_tag')}`",
                f"- manifest_package_version_matches_runtime: `{freshness.get('manifest_package_version_matches_runtime')}`",
                f"- release_id: `{freshness.get('release_id')}`",
                f"- release_age_hours: `{freshness.get('release_age_hours')}`",
                f"- reason: `{freshness.get('reason')}`",
                f"- release_manifest_available: `{freshness.get('release_manifest_available')}`",
                f"- manifest_source: `{manifest_source_repo}` @ `{manifest_source_ref}`",
                f"- manifest_source_git_commit: `{freshness.get('manifest_source_git_commit_short')}`",
                f"- manifest_source_git_dirty: `{freshness.get('manifest_source_git_dirty')}`",
                f"- comparison_source: `{freshness.get('comparison_source_label')}` @ `{freshness.get('comparison_source_git_commit_short')}`",
                f"- manifest_source_matches_comparison: `{freshness.get('manifest_source_matches_comparison')}`",
                f"- manifest_source_comparison_relation: `{freshness.get('manifest_source_comparison_relation')}`",
                f"- freshness_source: `{freshness.get('freshness_source_label')}` @ `{freshness.get('freshness_source_git_commit_short')}`",
                f"- manifest_source_matches_freshness_source: `{freshness.get('manifest_source_matches_freshness_source')}`",
                f"- manifest_source_freshness_relation: `{freshness.get('manifest_source_freshness_relation')}`",
                f"- manifest_archive_sha256: `{freshness.get('manifest_archive_sha256')}`",
                f"- manifest_skills_digest: `{freshness.get('manifest_skills_digest')}`",
            ]
        )
        if freshness.get("upgrade_guidance"):
            lines.append(f"- Upgrade: {freshness['upgrade_guidance']}")
        else:
            lines.extend([
                "- upgrade_command:",
                "```bash",
                str(freshness.get("upgrade_command") or ""),
                "```",
            ])
    if typescript_control_plane:
        lines.extend(
            [
                "",
                "## TypeScript Control Plane",
                f"- status: `{typescript_control_plane.get('status')}`",
                f"- ready: `{typescript_control_plane.get('ready')}`",
                f"- required_for: `{','.join(typescript_control_plane.get('required_for') or [])}`",
                f"- default_cli_blocking: `{typescript_control_plane.get('default_cli_blocking')}`",
                f"- minimum_node_version: `{typescript_control_plane.get('minimum_node_version')}`",
                f"- detected_node_version: `{typescript_control_plane.get('detected_node_version')}`",
                f"- semantic_probe: `{typescript_control_plane.get('semantic_probe')}`",
                "- locator_state: "
                f"`{(typescript_runtime_lifecycle or {}).get('locator_state')}`",
                "- recorded_pid_alive: "
                f"`{(typescript_runtime_lifecycle or {}).get('recorded_pid_alive')}`",
            ]
        )
        runtime_identity = typescript_control_plane.get("runtime_identity")
        if isinstance(runtime_identity, dict):
            lines.append(
                "- runtime_identity: "
                f"node=`{runtime_identity.get('node_version')}`, "
                f"sqlite=`{runtime_identity.get('sqlite_version')}`, "
                "sqlite_authority_qualified="
                f"`{runtime_identity.get('sqlite_authority_qualified')}`"
            )
        recommended_action = typescript_control_plane.get("recommended_action")
        if recommended_action:
            lines.append(f"- recommended_action: {recommended_action}")
    if payload.get("agent_type") == "zcode":
        lines.extend(["", "## ZCode Skill Delivery"])
        for name, skill in sorted((payload.get("skills") or {}).items()):
            lines.append(
                f"- {name}: `{skill.get('readback_status')}` — {skill.get('reason')} "
                f"(`{skill.get('path')}`)"
            )
        repair_command = (payload.get("skill_delivery") or {}).get("repair_command")
        if repair_command:
            lines.extend([
                "", "Refresh managed facades (user files are preserved):",
                "```", str(repair_command), "```",
            ])
        zcode = payload.get("zcode")
        if isinstance(zcode, dict):
            from .zcode_goal_mode.diagnostics import render_zcode_diagnostics_markdown

            lines.extend(render_zcode_diagnostics_markdown(zcode))
    restart = payload.get("effect_runtime_restart")
    if isinstance(restart, dict):
        previous = restart.get("previous_runtime_identity")
        previous_text = (
            f"Node {previous.get('node_version')} / SQLite "
            f"{previous.get('sqlite_version')}"
            if isinstance(previous, dict)
            else "no runtime was serving"
        )
        lines.extend(
            [
                "",
                "## Effect Runtime Restart",
                f"- status: `{restart.get('status')}`",
                f"- stopped_runtime: {previous_text}",
            ]
        )
    if not payload.get("ok"):
        lines.extend(["", "## Fix", str(payload.get("fix"))])
        writable = payload.get("global_registry_writability")
        if isinstance(writable, dict) and not writable.get("ok") and writable.get("recommended_action"):
            lines.append(str(writable.get("recommended_action")))
    return "\n".join(lines)
