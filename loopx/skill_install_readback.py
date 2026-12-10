from __future__ import annotations

from typing import Mapping, Sequence, cast

from datetime import datetime, timezone
import hashlib
import json
import os
from email.parser import Parser
from pathlib import Path
import shutil
import tempfile

from . import __version__
from .doctor_git import git_metadata_for_root
from .slash_command_files import MANAGED_MARKER_PREFIX as LOOPX_MANAGED_SLASH_COMMAND_MARKER

SKILL_INSTALL_READBACK_SCHEMA_VERSION = "loopx_skill_install_readback_v1"
SKILL_INSTALL_READBACK_FILENAME = ".loopx-skill-install.json"
SKILL_VERSION_MARKER_SCHEMA_VERSION = "loopx_installed_skill_version_v0"
SKILL_VERSION_MARKER_FILENAME = ".loopx-skill-version.json"
SKILL_INSTALL_OWNER = "loopx_install_script"
SKILL_INSTALL_INTEGRATION_MODE = "fixed_install_script"
PYTHON_DISTRIBUTION_SKILL_INSTALL_OWNER = "loopx_workflow_skills_cli"
PYTHON_DISTRIBUTION_SKILL_INSTALL_MODE = "python_distribution_cli"
SKILL_INSTALL_OWNERS = {
    SKILL_INSTALL_OWNER,
    PYTHON_DISTRIBUTION_SKILL_INSTALL_OWNER,
}
SKILL_INSTALL_INTEGRATION_MODES = {
    SKILL_INSTALL_INTEGRATION_MODE,
    PYTHON_DISTRIBUTION_SKILL_INSTALL_MODE,
}
SKILL_INSTALL_PROFILES = {
    (SKILL_INSTALL_OWNER, SKILL_INSTALL_INTEGRATION_MODE),
    (
        PYTHON_DISTRIBUTION_SKILL_INSTALL_OWNER,
        PYTHON_DISTRIBUTION_SKILL_INSTALL_MODE,
    ),
}
PACKAGED_HOST_SKILL_IDS = [
    "loopx-project",
    "loopx-pr-program",
    "loopx-pr-review",
    "loopx-doc-registry",
    "loopx-benchmark",
    "loopx-self-repair",
    "loopx-performance-diagnosis",
]
ARK_MANAGED_AGENT_REQUIRED_SKILL_IDS = [
    "loopx",
    *PACKAGED_HOST_SKILL_IDS,
]


def _user_home() -> Path:
    return Path.home().expanduser()


def alternate_loopx_skills_root(skills_dir: Path) -> Path | None:
    """Return the alternate LoopX root that can shadow the target root.

    The fixed installer historically wrote the same managed skill set into both
    ``~/.codex/skills`` and ``~/.agents/skills``. ARK-managed agent sessions and
    Codex sessions can both discover those roots, which duplicates LoopX skills
    in the loaded skill catalog. Callers may explicitly pass an alternate root;
    otherwise this returns the other well-known root when the target is one of
    them.
    """

    codex_root = Path(os.environ.get("CODEX_HOME") or (_user_home() / ".codex")) / "skills"
    agents_root = _user_home() / ".agents" / "skills"
    try:
        target = skills_dir.expanduser().resolve()
    except OSError:
        return None
    if target == codex_root.expanduser().resolve():
        return agents_root
    if target == agents_root.expanduser().resolve():
        return codex_root
    return None


def _managed_command_facade(path: Path) -> bool:
    try:
        existing = (path / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        return False
    return LOOPX_MANAGED_SLASH_COMMAND_MARKER in existing


def _replacement_paths_are_safe(candidate: Path, replacement: Path, target: Path) -> bool:
    replacement_skill = replacement / "SKILL.md"
    if (
        candidate.is_symlink()
        or replacement.is_symlink()
        or replacement_skill.is_symlink()
    ):
        return False
    try:
        candidate_resolved = candidate.resolve()
        protected_paths = (target, replacement.resolve(), replacement_skill.resolve())
    except OSError:
        return False
    return all(
        path != candidate_resolved and not path.is_relative_to(candidate_resolved)
        for path in protected_paths
    )


def _manifest_stat_signature(path: Path) -> tuple[int, int, int, int, int] | None:
    try:
        stat_result = path.stat()
    except OSError:
        return None
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_size,
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
    )


def _read_target_skill_manifest(manifest_path: Path) -> tuple[object, object]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}, None
    skills = manifest.get("skills") if isinstance(manifest, dict) else None
    items = skills.get("items") if isinstance(skills, dict) else None
    return manifest, items


def workflow_install_owns_entry(skills_dir: Path) -> bool:
    manifest, items = _read_target_skill_manifest(skills_dir / SKILL_INSTALL_READBACK_FILENAME)
    owner = manifest.get("owner") if isinstance(manifest, dict) else None
    return (
        isinstance(owner, str)
        and owner in SKILL_INSTALL_OWNERS
        and isinstance(items, dict)
        and "loopx" in items
    )


def retire_duplicate_managed_skills(
    skills_dir: Path,
    *,
    alternate_root: Path | None = None,
    execute: bool,
    retire_legacy_aliases: bool = False,
) -> dict[str, object]:
    """Retire LoopX-managed skill copies from the alternate well-known root.

    The fixed installer overwrites within the target root, but it historically
    left an older managed copy in the other well-known root. That makes hosts
    that discover both roots load duplicate LoopX skills. This helper retires
    only copies that the alternate root's own readback records as LoopX-managed
    (or command facades carrying the managed marker), so user-modified files
    are never deleted.
    """

    target = Path(skills_dir).expanduser().resolve()
    alternate = (
        Path(alternate_root).expanduser().resolve()
        if alternate_root
        else alternate_loopx_skills_root(target)
    )
    retired: list[str] = []
    would_retire: list[str] = []
    skipped: list[str] = []
    if alternate is None or not alternate.is_dir() or alternate.resolve() == target:
        return {
            "ok": True,
            "schema_version": SKILL_INSTALL_READBACK_SCHEMA_VERSION,
            "target_root": str(target),
            "alternate_root": str(alternate) if alternate else None,
            "retired": retired,
            "would_retire": would_retire,
            "skipped": skipped,
            "reason": "no alternate LoopX skills root configured",
        }

    manifest_path = alternate / SKILL_INSTALL_READBACK_FILENAME
    managed_ids: set[str] = set()
    recorded_hashes: dict[str, str] = {}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        manifest = None
    if isinstance(manifest, dict) and manifest.get("owner") in SKILL_INSTALL_OWNERS:
        raw_ids = manifest.get("materialized_skill_ids")
        if isinstance(raw_ids, list):
            managed_ids.update(
                item for item in raw_ids
                if isinstance(item, str) and item not in {"", ".", ".."}
                and Path(item).name == item and "\\" not in item
            )
        items = manifest.get("skills")
        if isinstance(items, dict) and isinstance(items.get("items"), dict):
            for skill_id, item in items["items"].items():
                if isinstance(item, dict) and isinstance(item.get("sha256"), str):
                    recorded_hashes[str(skill_id)] = item["sha256"]

    candidate_dirs: list[Path] = []
    seen_candidates: set[Path] = set()
    if managed_ids:
        for skill_id in managed_ids:
            candidate = alternate / skill_id
            if candidate not in seen_candidates:
                seen_candidates.add(candidate)
                candidate_dirs.append(candidate)
    if alternate.is_dir():
        for path in sorted(
            [alternate / "loopx", *alternate.glob("loopx-*"), *alternate.glob("loop-global-*")]
        ):
            if path.is_dir() and path not in seen_candidates:
                seen_candidates.add(path)
                candidate_dirs.append(path)

    target_manifest_path = target / SKILL_INSTALL_READBACK_FILENAME
    target_manifest_loaded = False
    target_manifest_sig: tuple[int, int, int, int, int] | None = None
    target_manifest: object = {}
    target_items: object = None

    for candidate in sorted(candidate_dirs):
        if not candidate.is_dir() or not (candidate / "SKILL.md").is_file():
            continue
        skill_id = candidate.name
        replacement_id = (
            skill_id.replace("loop-global-", "loopx-global-", 1)
            if retire_legacy_aliases and skill_id.startswith("loop-global-")
            else skill_id
        )
        replacement = target / replacement_id
        if not _replacement_paths_are_safe(candidate, replacement, target):
            skipped.append(skill_id)
            continue
        replacement_skill = replacement / "SKILL.md"
        if not replacement_skill.is_file():
            skipped.append(skill_id)
            continue

        candidate_is_facade = _managed_command_facade(candidate)
        replacement_is_facade = _managed_command_facade(replacement)
        # Never replace a rich workflow with a command facade that merely refers
        # back to that skill.
        if not candidate_is_facade and replacement_is_facade:
            skipped.append(skill_id)
            continue
        if not replacement_is_facade:
            current_sig = _manifest_stat_signature(target_manifest_path)
            if not target_manifest_loaded or current_sig != target_manifest_sig:
                target_manifest_loaded = True
                target_manifest_sig = None
                target_manifest, target_items = {}, None
                if current_sig is not None:
                    manifest_read, items_read = _read_target_skill_manifest(target_manifest_path)
                    if _manifest_stat_signature(target_manifest_path) == current_sig:
                        target_manifest, target_items = manifest_read, items_read
                        target_manifest_sig = current_sig
            if (
                not isinstance(target_manifest, dict)
                or target_manifest.get("owner") not in SKILL_INSTALL_OWNERS
                or not isinstance(target_items, dict)
                or target_items.get(replacement_id) != hash_skill_tree(replacement)
            ):
                skipped.append(skill_id)
                continue
        managed = skill_id in managed_ids
        marker_managed = candidate_is_facade
        if not managed and not marker_managed:
            skipped.append(skill_id)
            continue
        recorded_hash = recorded_hashes.get(skill_id)
        if recorded_hash:
            tree = hash_skill_tree(candidate)
            if not tree.get("available") or tree.get("sha256") != recorded_hash:
                skipped.append(skill_id)
                continue
        elif not marker_managed:
            skipped.append(skill_id)
            continue
        else:
            # A legacy marker owns generated files, not arbitrary attachments.
            files = [p for p in candidate.rglob("*") if p.is_file() or p.is_symlink()]
            if any(p.is_symlink() or p.relative_to(candidate).as_posix()
                   not in {"SKILL.md", "agents/openai.yaml"} for p in files):
                skipped.append(skill_id)
                continue
            metadata = candidate / "agents" / "openai.yaml"
            if metadata.exists() and LOOPX_MANAGED_SLASH_COMMAND_MARKER not in metadata.read_text(encoding="utf-8"):
                skipped.append(skill_id)
                continue
        if (
            not replacement_is_facade
            and _manifest_stat_signature(target_manifest_path) != target_manifest_sig
        ):
            skipped.append(skill_id)
            continue
        if execute:
            shutil.rmtree(candidate)
            retired.append(skill_id)
        else:
            would_retire.append(skill_id)

    if execute and retired and managed_ids:
        remaining_ids = sorted(managed_ids - set(retired))
        if not remaining_ids:
            manifest_path.unlink(missing_ok=True)
        else:
            manifest["materialized_skill_ids"] = remaining_ids
            manifest_skills = manifest.get("skills")
            manifest_items = manifest_skills.get("items") if isinstance(manifest_skills, dict) else None
            if isinstance(manifest_items, dict):
                for skill_id in retired:
                    manifest_items.pop(skill_id, None)
                manifest_skills["digest"] = _skills_digest(manifest_items)
            _write_json_atomic(manifest_path, manifest)

    return {
        "ok": True,
        "schema_version": SKILL_INSTALL_READBACK_SCHEMA_VERSION,
        "target_root": str(target),
        "alternate_root": str(alternate),
        "retired": retired,
        "would_retire": would_retire,
        "skipped": skipped,
        "reason": "retired alternate LoopX-managed copies" if execute else "dry-run",
    }


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _raise_walk_error(error: OSError) -> None:
    raise error


def hash_skill_tree(
    root: Path,
    *,
    ignored_relative_paths: Sequence[str] = (),
) -> dict[str, object]:
    unavailable = {
        "available": False,
        "sha256": None,
        "file_count": 0,
    }
    digest = hashlib.sha256()
    file_count = 0
    ignored = set(ignored_relative_paths)
    try:
        if not root.is_dir():
            return unavailable
        files: list[Path] = []
        for dirpath, _dirnames, filenames in os.walk(root, onerror=_raise_walk_error):
            parent = Path(dirpath)
            for name in filenames:
                candidate = parent / name
                if candidate.is_file():
                    files.append(candidate)
        for path in sorted(files):
            relative = path.relative_to(root).as_posix()
            if relative in ignored:
                continue
            file_hash = _sha256_file(path)
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(file_hash.encode("ascii"))
            digest.update(b"\n")
            file_count += 1
    except OSError:
        return unavailable
    return {
        "available": True,
        "sha256": digest.hexdigest(),
        "file_count": file_count,
    }


def _source_readback(
    source_root: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, object]:
    source_env = os.environ if env is None else env
    resolved_commit = source_env.get("LOOPX_RESOLVED_SOURCE_GIT_COMMIT")
    if resolved_commit:
        return {
            "kind": "github_archive",
            "revision": resolved_commit,
            "revision_kind": "git_commit",
            "git_dirty": False,
        }

    release_manifest_path = source_root / "release.json"
    try:
        release_manifest = json.loads(release_manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        release_manifest = {}
    release_source = (
        cast(dict[str, object], release_manifest.get("source"))
        if isinstance(release_manifest.get("source"), dict)
        else {}
    )
    if release_source:
        revision_kind, revision = next(
            (
                (kind, release_source.get(field))
                for kind, field in (
                    ("git_commit", "git_commit"),
                    ("archive_sha256", "archive_sha256"),
                    ("source_ref", "ref"),
                )
                if release_source.get(field)
            ),
            (None, None),
        )
        return {
            "kind": "release_snapshot",
            "revision": revision,
            "revision_kind": revision_kind,
            "git_dirty": release_source.get("git_dirty"),
        }

    for metadata_path in sorted(source_root.glob("loopx-*.dist-info/METADATA")):
        try:
            package_metadata = Parser().parsestr(metadata_path.read_text(encoding="utf-8"))
        except OSError:
            continue
        if package_metadata.get("Name", "").strip().lower() != "loopx":
            continue
        version = package_metadata.get("Version", "").strip()
        if version:
            return {
                "kind": "python_distribution",
                "revision": version,
                "revision_kind": "package_version",
                "git_dirty": False,
            }

    metadata = git_metadata_for_root(source_root)
    commit = metadata["git_commit"]
    return {
        "kind": "local_checkout",
        "revision": commit,
        "revision_kind": "git_commit" if commit else None,
        "git_dirty": metadata["git_dirty"] if commit is not None else None,
    }


def _source_revision_for_root(source_root: Path) -> str | None:
    revision = _source_readback(source_root, env={}).get("revision")
    return str(revision) if revision else None


def _skills_digest(items: Mapping[str, object]) -> str:
    return hashlib.sha256(
        json.dumps(items, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _write_json_atomic(target: Path, payload: Mapping[str, object]) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f"{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _normalized_install_identity(
    *,
    owner: str,
    integration_mode: str,
    loopx_version: str,
) -> dict[str, str]:
    if owner not in SKILL_INSTALL_OWNERS:
        raise ValueError(f"unsupported skill install owner: {owner}")
    if integration_mode not in SKILL_INSTALL_INTEGRATION_MODES:
        raise ValueError(f"unsupported skill install integration mode: {integration_mode}")
    if (owner, integration_mode) not in SKILL_INSTALL_PROFILES:
        raise ValueError(
            "skill install owner and integration mode do not form a supported profile"
        )
    normalized_version = loopx_version.strip()
    if not normalized_version:
        raise ValueError("loopx_version must not be empty")
    return {
        "owner": owner,
        "integration_mode": integration_mode,
        "loopx_version": normalized_version,
    }


def build_skill_install_readback(
    *,
    skills_dir: Path,
    skill_ids: Sequence[str],
    source_root: Path,
    source_kind_override: str | None = None,
    source_revision_override: str | None = None,
    installed_at: str | None = None,
    owner: str = SKILL_INSTALL_OWNER,
    integration_mode: str = SKILL_INSTALL_INTEGRATION_MODE,
    loopx_version: str = __version__,
) -> dict[str, object]:
    identity = _normalized_install_identity(
        owner=owner, integration_mode=integration_mode, loopx_version=loopx_version,
    )
    normalized_ids = sorted(
        {skill_id.strip() for skill_id in skill_ids if skill_id.strip()}
    )
    items = {
        skill_id: hash_skill_tree(skills_dir / skill_id) for skill_id in normalized_ids
    }
    skills_digest = _skills_digest(items)
    source = _source_readback(source_root)
    if source_revision_override:
        source["revision"] = source_revision_override
        source["revision_kind"] = "package_version"
    elif not source.get("revision"):
        source["revision"] = skills_digest
        source["revision_kind"] = "skills_digest"
    if source_kind_override:
        source["kind"] = source_kind_override
    return {
        "schema_version": SKILL_INSTALL_READBACK_SCHEMA_VERSION,
        **identity,
        "installed_at": installed_at
        or datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "source": source,
        "materialized_skill_ids": normalized_ids,
        "skills": {
            "digest": skills_digest,
            "items": items,
        },
    }


def write_skill_install_readback(
    *,
    skills_dir: Path,
    skill_ids: Sequence[str],
    source_root: Path,
    source_kind_override: str | None = None,
    source_revision_override: str | None = None,
    installed_at: str | None = None,
    owner: str = SKILL_INSTALL_OWNER,
    integration_mode: str = SKILL_INSTALL_INTEGRATION_MODE,
    loopx_version: str = __version__,
) -> Path:
    identity = _normalized_install_identity(
        owner=owner, integration_mode=integration_mode, loopx_version=loopx_version,
    )
    normalized_ids = sorted(
        {skill_id.strip() for skill_id in skill_ids if skill_id.strip()}
    )
    for skill_id in normalized_ids:
        skill_dir = skills_dir / skill_id
        if not skill_dir.is_dir():
            raise FileNotFoundError(
                f"cannot record the LoopX version for missing skill: {skill_id}"
            )
    skills_dir.mkdir(parents=True, exist_ok=True)
    for skill_id in normalized_ids:
        _write_json_atomic(
            skills_dir / skill_id / SKILL_VERSION_MARKER_FILENAME,
            {
                "schema_version": SKILL_VERSION_MARKER_SCHEMA_VERSION,
                "skill_id": skill_id,
                **identity,
            },
        )
    payload = build_skill_install_readback(
        skills_dir=skills_dir,
        skill_ids=normalized_ids,
        source_root=source_root,
        source_kind_override=source_kind_override,
        source_revision_override=source_revision_override,
        installed_at=installed_at,
        **identity,
    )
    target = skills_dir / SKILL_INSTALL_READBACK_FILENAME
    _write_json_atomic(target, payload)
    return target


def configured_host_skills_dir(env: Mapping[str, str]) -> Path | None:
    value = env.get("LOOPX_SKILLS_DIR")
    return Path(value).expanduser() if value and value.strip() else None


def inspect_skill_install_readback(
    *,
    skills_dir: Path | None,
    required_skill_ids: Sequence[str],
    source_root: Path | None = None,
    expected_source_revision_override: str | None = None,
    expected_loopx_version_override: str | None = None,
) -> dict[str, object]:
    expected_source_revision = (
        expected_source_revision_override
        or (_source_revision_for_root(source_root) if source_root else None)
    )
    expected_loopx_version = expected_loopx_version_override or __version__
    required_ids = sorted(
        {skill_id.strip() for skill_id in required_skill_ids if skill_id.strip()}
    )
    if skills_dir is None:
        return {
            "schema_version": SKILL_INSTALL_READBACK_SCHEMA_VERSION,
            "status": "skills_dir_not_configured",
            "ready": False,
            "skills_dir": None,
            "manifest_path": None,
            "required_skill_ids": required_ids,
            "materialized_skill_ids": [],
            "missing_skill_ids": required_ids,
            "digest_mismatches": [],
            "version_marker_mismatches": [],
            "integrity_ok": False,
            "manifest_digest_valid": False,
            "integration_mode": None,
            "loopx_version": None,
            "expected_loopx_version": expected_loopx_version,
            "loopx_version_matches": None,
            "source_revision": None,
            "expected_source_revision": expected_source_revision,
            "source_revision_matches": None,
            "source_dirty": None,
            "reason": "LOOPX_SKILLS_DIR is not configured for this host check",
        }

    root = skills_dir.expanduser()
    manifest_path = root / SKILL_INSTALL_READBACK_FILENAME
    manifest_error: str | None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        manifest = None
        manifest_error = "install readback manifest is missing"
    except (OSError, json.JSONDecodeError) as error:
        manifest = None
        manifest_error = f"install readback manifest is unreadable: {error}"
    else:
        manifest_error = None

    def materialized(skill_id: str) -> bool:
        try:
            return (root / skill_id / "SKILL.md").is_file()
        except OSError:
            return False

    materialized_ids = sorted(
        skill_id for skill_id in required_ids if materialized(skill_id)
    )
    missing_ids = sorted(set(required_ids) - set(materialized_ids))
    manifest_skills = (
        cast(dict[str, object], manifest.get("skills"))
        if isinstance(manifest, dict) and isinstance(manifest.get("skills"), dict)
        else {}
    )
    manifest_items = (
        cast(dict[str, object], manifest_skills.get("items"))
        if isinstance(manifest_skills.get("items"), dict)
        else {}
    )
    digest_mismatches = [
        skill_id
        for skill_id in materialized_ids
        if manifest_items.get(skill_id) != hash_skill_tree(root / skill_id)
    ]
    manifest_ids = (
        {str(skill_id) for skill_id in cast(list[object], manifest.get("materialized_skill_ids"))}
        if isinstance(manifest, dict)
        and isinstance(manifest.get("materialized_skill_ids"), list)
        else set()
    )
    source = (
        cast(dict[str, object], manifest.get("source"))
        if isinstance(manifest, dict) and isinstance(manifest.get("source"), dict)
        else {}
    )
    source_revision = source.get("revision")
    source_revision_matches = (
        source_revision == expected_source_revision
        if source_revision and expected_source_revision
        else None
    )
    raw_loopx_version = (
        manifest.get("loopx_version") if isinstance(manifest, dict) else None
    )
    installed_loopx_version = (
        raw_loopx_version.strip()
        if isinstance(raw_loopx_version, str) and raw_loopx_version.strip()
        else None
    )
    loopx_version_matches = (
        installed_loopx_version == expected_loopx_version
        if installed_loopx_version and expected_loopx_version
        else None
    )
    manifest_owner = manifest.get("owner") if isinstance(manifest, dict) else None
    manifest_integration_mode = (
        manifest.get("integration_mode") if isinstance(manifest, dict) else None
    )
    version_marker_mismatches: list[str] = []
    for skill_id in materialized_ids:
        try:
            marker = json.loads(
                (root / skill_id / SKILL_VERSION_MARKER_FILENAME).read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, UnicodeError, json.JSONDecodeError):
            marker = None
        if marker != {
            "schema_version": SKILL_VERSION_MARKER_SCHEMA_VERSION,
            "skill_id": skill_id,
            "owner": manifest_owner,
            "integration_mode": manifest_integration_mode,
            "loopx_version": installed_loopx_version,
        }:
            version_marker_mismatches.append(skill_id)
    manifest_valid = bool(
        isinstance(manifest, dict)
        and manifest.get("schema_version") == SKILL_INSTALL_READBACK_SCHEMA_VERSION
        and (
            manifest.get("owner"),
            manifest.get("integration_mode"),
        )
        in SKILL_INSTALL_PROFILES
        and set(required_ids).issubset(manifest_ids)
        and source_revision
        and installed_loopx_version
    )
    manifest_digest_valid = bool(
        isinstance(manifest_skills.get("digest"), str)
        and manifest_skills.get("digest") == _skills_digest(manifest_items)
    )
    integrity_ok = (
        manifest_valid
        and manifest_digest_valid
        and not digest_mismatches
        and not version_marker_mismatches
        and source_revision_matches is not False
        and loopx_version_matches is not False
    )
    ready = not missing_ids and integrity_ok
    if ready:
        status = "ready_for_host_load"
        reason = "required workflow skills match the managed install readback"
    elif manifest_error:
        status, reason = "manifest_missing_or_invalid", manifest_error
    elif missing_ids:
        status = "required_skills_missing"
        reason = f"missing required workflow skills: {','.join(missing_ids)}"
    elif not manifest_valid:
        status = "manifest_contract_invalid"
        reason = "install readback does not satisfy the managed install contract"
    elif not manifest_digest_valid:
        status = "manifest_digest_mismatch"
        reason = "install readback skill manifest digest does not match its items"
    elif loopx_version_matches is False or version_marker_mismatches:
        status = "loopx_version_mismatch"
        reason = (
            "installed workflow skill version markers do not match the install "
            f"readback: {','.join(version_marker_mismatches)}"
            if version_marker_mismatches
            else f"installed workflow skills use LoopX {installed_loopx_version}; "
            f"the active CLI uses {expected_loopx_version}"
        )
    elif digest_mismatches:
        status = "skill_digest_mismatch"
        reason = f"skill content differs from install readback: {','.join(digest_mismatches)}"
    elif source_revision_matches is False:
        status = "source_revision_mismatch"
        reason = (
            "installed workflow skills came from a different LoopX revision "
            "than the active CLI"
        )
    else:
        status = "manifest_contract_invalid"
        reason = "install readback does not satisfy the managed install contract"

    return {
        "schema_version": SKILL_INSTALL_READBACK_SCHEMA_VERSION,
        "status": status,
        "ready": ready,
        "skills_dir": str(root),
        "manifest_path": str(manifest_path),
        "required_skill_ids": required_ids,
        "materialized_skill_ids": materialized_ids,
        "missing_skill_ids": missing_ids,
        "digest_mismatches": digest_mismatches,
        "version_marker_mismatches": version_marker_mismatches,
        "integrity_ok": integrity_ok,
        "manifest_digest_valid": manifest_digest_valid,
        "integration_mode": manifest.get("integration_mode")
        if isinstance(manifest, dict)
        else None,
        "loopx_version": installed_loopx_version,
        "expected_loopx_version": expected_loopx_version,
        "loopx_version_matches": loopx_version_matches,
        "source_revision": source_revision,
        "expected_source_revision": expected_source_revision,
        "source_revision_matches": source_revision_matches,
        "source_dirty": source.get("git_dirty"),
        "reason": reason,
    }


def skill_install_doctor_checks(
    readback: dict[str, object] | None,
) -> list[dict[str, object]]:
    """Expose an optional host installation check only when readback applies."""
    if not readback:
        return []
    return [{
        "id": "host_skill_installation_readback",
        "required": False,
        "ok": bool(readback.get("ready")),
        "applicable": True,
        "detail": str(readback.get("reason")),
    }]
