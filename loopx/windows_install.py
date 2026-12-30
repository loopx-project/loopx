from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any
from collections.abc import Sequence

from .file_lock import exclusive_file_lock
from .hosts.oar_distribution import stage_installed_oar
from .control_plane.runtime.file_paths import windows_extended_path
from .release_manifest import write_release_manifest
from .skill_install_readback import (
    PACKAGED_HOST_SKILL_IDS,
    SKILL_INSTALL_READBACK_FILENAME,
    write_skill_install_readback,
)
from .slash_command_install import install_slash_commands, materialize_loopx_entry_skill


POINTER_SCHEMA_VERSION = "loopx_windows_release_pointer_v0"
LAUNCHER_POINTER_FILENAME = "loopx-current-release.json"
COPY_DIRECTORIES = ("loopx", "scripts", "skills", "docs", "man", "examples", "apps", ".github")
COPY_FILES = ("README.md", "README.zh-CN.md", "LICENSE", "pyproject.toml", "setup.py", "MANIFEST.in")
REQUIRED_DEEP_CHECKS = {
    "command_package_same_root",
    "representative_cli_commands",
    "representative_cli_imports",
    "representative_package_paths",
}


def _resolve_python(requested: str) -> Path:
    # This fresh interpreter does not inherit the CLI's UTF-8 stream settings.
    result = subprocess.run(
        [
            requested,
            "-c",
            "import sys; sys.stdout.reconfigure(encoding='utf-8'); "
            "print(sys.executable); raise SystemExit(sys.version_info < (3, 11))",
        ],
        check=False,
        capture_output=True,
        text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"Python 3.11+ is required; selected runtime failed validation: {requested}"
        )
    return Path(result.stdout.strip()).resolve()


def _release_id(requested: str | None, releases_dir: Path) -> str:
    base = requested or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = base
    suffix = 2
    while (releases_dir / candidate).exists():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def _ensure_chat_bundle(
    *,
    bundle_builder: Path,
    source_root: Path,
    python: Path,
    pointer: Path,
) -> None:
    command = [str(python), str(bundle_builder), "ensure"]
    if pointer.is_file():
        pointer_payload = json.loads(pointer.read_text(encoding="utf-8"))
        previous_root = pointer_payload.get("release_root")
        if isinstance(previous_root, str) and previous_root.strip():
            previous = Path(previous_root) / "loopx/web/chat"
            if (previous / "index.html").is_file():
                command.extend(["--previous", str(previous)])
    subprocess.run(
        command,
        cwd=source_root,
        check=True,
        stdout=sys.stderr,
    )


def _copy_release(source_root: Path, target: Path) -> None:
    source_root = windows_extended_path(source_root)
    target = windows_extended_path(target)
    development_files = shutil.ignore_patterns(
        "__pycache__", "*.pyc", "node_modules", ".next", "dist", "build", "coverage"
    )
    npm_bundle = source_root / "loopx/control_plane/oar/node_modules"

    def ignored(directory: str, names: list[str]) -> list[str]:
        # The archive's qualified OAR runtime is shipped product data, including
        # its dist/ assets and licenses. Other npm/build trees remain excluded.
        current = Path(directory)
        if current.is_relative_to(npm_bundle):
            return []
        excluded = development_files(directory, names)
        if current == npm_bundle.parent:
            excluded.discard("node_modules")
        return list(excluded)

    for name in COPY_DIRECTORIES:
        source = source_root / name
        if source.exists():
            shutil.copytree(source, target / name, ignore=ignored)
    for name in COPY_FILES:
        source = source_root / name
        if source.exists():
            shutil.copy2(source, target / name)
    stage_installed_oar(source_root, target, prebuilt=os.environ.get("LOOPX_PREBUILT_RUNTIME") == "1")


def _entry_command(release_root: Path, python: Path, args: Sequence[str]) -> list[str]:
    return [str(python), "-I", str(release_root / "scripts" / "loopx_entry.py"), *args]


def _doctor_failure_summary(stdout: str) -> str | None:
    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None

    failed: dict[str, list[tuple[str, str]]] = {}
    scopes = [("doctor", payload.get("checks"))]
    release_candidate = payload.get("release_candidate")
    if isinstance(release_candidate, dict):
        scopes.append(("release candidate", release_candidate.get("checks")))
    for scope, checks in scopes:
        if not isinstance(checks, list):
            continue
        for item in checks:
            if not (
                isinstance(item, dict)
                and item.get("required")
                and not item.get("ok")
                and isinstance(item.get("id"), str)
            ):
                continue
            check_id = f"{scope}.{item['id'].strip()}"
            fields = failed.setdefault(check_id, [])
            for key in ("detail", "recommended_action"):
                value = item.get(key)
                if isinstance(value, str) and value.strip():
                    fields.append((key, value))
    if not failed:
        return None
    check_ids = sorted(failed)
    summary_limit = 2000
    summary_prefix = "failed checks="
    included_ids: list[str] = []
    for check_id in check_ids:
        omitted_after = len(check_ids) - len(included_ids) - 1
        omission_marker = (
            f"; {omitted_after} additional required failed check IDs omitted"
            if omitted_after
            else ""
        )
        candidate = (
            summary_prefix + ", ".join([*included_ids, check_id]) + omission_marker
        )
        if len(candidate) > summary_limit:
            break
        included_ids.append(check_id)
    omitted_ids = len(check_ids) - len(included_ids)
    summary = summary_prefix + ", ".join(included_ids)
    if omitted_ids:
        marker = (
            f"; {omitted_ids} required failed check IDs omitted by the summary limit"
        )
        while included_ids and len(summary + marker) > summary_limit:
            included_ids.pop()
            omitted_ids += 1
            summary = summary_prefix + ", ".join(included_ids)
            marker = f"; {omitted_ids} required failed check IDs omitted by the summary limit"
        summary += marker

    diagnostic_fields: list[tuple[str, str]] = []
    for check_id in check_ids:
        for key, value in failed[check_id]:
            diagnostic_fields.append((f"{check_id} {key}=", value))
    for key in ("error", "recommended_action"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            diagnostic_fields.append((f"{key}=", value))

    if not diagnostic_fields:
        return summary
    separator_size = len("; ") * len(diagnostic_fields)
    prefix_size = sum(len(prefix) for prefix, _ in diagnostic_fields)
    content_budget = max(
        0,
        (summary_limit - len(summary) - separator_size - prefix_size)
        // len(diagnostic_fields),
    )
    details: list[str] = []
    for prefix, value in diagnostic_fields:
        detail = " ".join(value.split())
        limit = min(400, content_budget)
        if len(detail) > limit:
            detail = (
                detail[: max(0, limit - 3)] + "..." if limit >= 3 else detail[:limit]
            )
        if detail:
            details.append(prefix + detail)
    if details:
        summary += "; " + "; ".join(details)
    return summary


def _validate_candidate(
    release_root: Path,
    *,
    python: Path,
    skills_dir: Path,
) -> None:
    env = dict(os.environ)
    env["LOOPX_RELEASE_ROOT"] = str(release_root)
    env["CODEX_HOME"] = str(skills_dir.parent)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    candidate_pointer = release_root / ".candidate-current-release.json"
    _atomic_json(
        candidate_pointer,
        {
            "schema_version": POINTER_SCHEMA_VERSION,
            "release_id": release_root.name,
            "release_root": str(release_root),
            "python": str(python),
        },
    )
    env["LOOPX_COMMAND_PATH"] = str(release_root / "scripts" / "loopx.ps1")
    env["LOOPX_CURRENT_RELEASE_FILE"] = str(candidate_pointer)
    try:
        result = subprocess.run(
            _entry_command(release_root, python, ["--format", "json", "doctor", "--deep"]),
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=120,
        )
    finally:
        candidate_pointer.unlink(missing_ok=True)
    if result.returncode != 0:
        summary = _doctor_failure_summary(result.stdout)
        if summary is not None:
            raise RuntimeError(
                "release candidate doctor failed: "
                f"failed checks={summary}, stderr={result.stderr[-2000:]!r}"
            )
        raise RuntimeError(
            "release candidate doctor failed: "
            f"stdout={result.stdout[-2000:]!r}, stderr={result.stderr[-2000:]!r}"
        )
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("release candidate doctor did not return JSON") from exc
    checks = {
        str(item.get("id")): item
        for item in payload.get("checks", [])
        if isinstance(item, dict)
    }
    missing = sorted(REQUIRED_DEEP_CHECKS - checks.keys())
    failed = sorted(
        check_id
        for check_id in REQUIRED_DEEP_CHECKS
        if not checks.get(check_id, {}).get("ok")
    )
    if missing or failed:
        raise RuntimeError(
            f"release candidate validation incomplete: missing={missing}, failed={failed}"
        )


def _upgrade_authority_archive(
    release_root: Path,
    *,
    python: Path,
    skills_dir: Path,
) -> None:
    env = dict(os.environ)
    env["LOOPX_RELEASE_ROOT"] = str(release_root)
    env["CODEX_HOME"] = str(skills_dir.parent)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        _entry_command(
            release_root,
            python,
            [
                "--format",
                "json",
                "authority-archive",
                "upgrade",
                "--all-known",
                "--execute",
            ],
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "Authority format upgrade failed before launcher activation; "
            "backups and candidate retained. "
            f"stdout={result.stdout[-2000:]!r}, stderr={result.stderr[-2000:]!r}"
        )


def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        temporary = Path(handle.name)
    os.replace(temporary, path)


def _atomic_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path)


def _copy_path(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_symlink():
        target.symlink_to(os.readlink(source), target_is_directory=source.is_dir())
    elif source.is_dir():
        shutil.copytree(source, target, symlinks=True)
    else:
        shutil.copy2(source, target)


def _skill_mutation_paths(skills_dir: Path) -> list[Path]:
    from .workflow_skills.ego_delivery import ego_skill_mutation_paths

    codex_home = skills_dir.parent
    paths = {
        *(skills_dir / skill_id for skill_id in PACKAGED_HOST_SKILL_IDS),
        skills_dir / "loopx",
        skills_dir / SKILL_INSTALL_READBACK_FILENAME,
        *ego_skill_mutation_paths(skills_dir),
    }
    slash_plan = install_slash_commands(
        execute=False,
        surfaces=["codex"],
        cli_bin="loopx",
        codex_home=str(codex_home),
    )
    raw_installed = slash_plan.get("installed")
    for item in raw_installed if isinstance(raw_installed, list) else ():
        if not isinstance(item, dict) or not item.get("path"):
            continue
        path = Path(str(item["path"]))
        if path.is_relative_to(skills_dir):
            relative = path.relative_to(skills_dir)
            if relative.parts:
                paths.add(skills_dir / relative.parts[0])
        else:
            paths.add(path)
    return sorted(paths, key=lambda item: str(item))


def _snapshot_paths(
    paths: Sequence[Path], backup_root: Path
) -> list[tuple[Path, Path | None]]:
    snapshots: list[tuple[Path, Path | None]] = []
    for index, path in enumerate(paths):
        if not path.exists() and not path.is_symlink():
            snapshots.append((path, None))
            continue
        backup = backup_root / str(index)
        _copy_path(path, backup)
        snapshots.append((path, backup))
    return snapshots


def _restore_paths(
    snapshots: Sequence[tuple[Path, Path | None]],
    *,
    skill_paths: Sequence[Path] = (),
) -> list[Path]:
    skill_entries = set(skill_paths)
    retained: list[Path] = []
    try:
        for path, backup in reversed(snapshots):
            # A skill may be absent after deletion but before its copy starts.
            if path.is_symlink() or path.is_dir() or (
                path in skill_entries and path.exists()
            ):
                # A failed installation may have left user edits in a skill.
                # Keep that state outside the temporary snapshot cleanup; its
                # contents cannot be distinguished from installer writes here.
                recovery_dir = Path(
                    tempfile.mkdtemp(
                        prefix=f".{path.name}.install-recovery.",
                        dir=path.parent,
                    )
                )
                recovery = recovery_dir / path.name
                path.replace(recovery)
                retained.append(recovery)
            else:
                _remove_path(path)
            if backup is not None:
                _copy_path(backup, path)
    except Exception as exc:
        if retained:
            raise RuntimeError(
                f"{exc}; interrupted skill state retained at: "
                + ", ".join(str(path) for path in retained)
            ) from exc
        raise
    return retained


def _install_skills(
    release_root: Path, skills_dir: Path, installed_at: str
) -> list[str]:
    from .workflow_skills.ego_delivery import reconcile_ego_browser_skill

    skills_dir.mkdir(parents=True, exist_ok=True)
    installed_ids: list[str] = []
    for skill_id in PACKAGED_HOST_SKILL_IDS:
        source = release_root / "skills" / skill_id
        target = skills_dir / skill_id
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target)
        installed_ids.append(skill_id)
    entry = materialize_loopx_entry_skill(
        skills_dir=skills_dir,
        execute=True,
        cli_bin="loopx",
    )
    if entry.get("status") in {"created", "updated", "unchanged", "upgraded_legacy_managed"}:
        installed_ids.append("loopx")
    install_slash_commands(
        execute=True,
        surfaces=["codex"],
        cli_bin="loopx",
        codex_home=str(skills_dir.parent),
    )
    write_skill_install_readback(
        skills_dir=skills_dir,
        skill_ids=installed_ids,
        source_root=release_root,
        installed_at=installed_at,
    )
    ego = reconcile_ego_browser_skill(skills_dir=skills_dir, execute=True)
    print(f"Ego skill: {ego['status']}: {ego['reason']}", file=sys.stderr)
    if not ego["ok"]:
        raise RuntimeError(ego["reason"])
    return installed_ids


def install_windows(
    *,
    source_root: Path,
    install_root: Path,
    bin_dir: Path,
    skills_dir: Path,
    python_requested: str,
    install_skills: bool,
    requested_release_id: str | None = None,
) -> dict[str, Any]:
    if os.name != "nt":
        raise RuntimeError("the PowerShell 7 installer is supported only on native Windows")
    source_root = source_root.expanduser().resolve()
    install_root = install_root.expanduser().resolve()
    bin_dir = bin_dir.expanduser().resolve()
    skills_dir = skills_dir.expanduser().resolve()
    python = _resolve_python(python_requested)
    bundle_builder = source_root / "scripts/chat_bundle.py"
    releases_dir = install_root / "releases"
    releases_dir.mkdir(parents=True, exist_ok=True)
    installed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    with exclusive_file_lock(install_root / ".install-guard"):
        if bundle_builder.is_file():
            pointer = install_root / "current-release.json"
            _ensure_chat_bundle(
                bundle_builder=bundle_builder,
                source_root=source_root,
                python=python,
                pointer=pointer,
            )
        release_id = _release_id(requested_release_id, releases_dir)
        release_root = releases_dir / release_id
        temporary = Path(tempfile.mkdtemp(prefix=f".{release_id}.", dir=releases_dir))
        try:
            _copy_release(source_root, temporary)
            (temporary / ".loopx-python").write_text(str(python) + "\n", encoding="utf-8")
            manifest_env = dict(os.environ)
            manifest_env["LOOPX_PROMOTION_MODE"] = "windows_local_checkout"
            write_release_manifest(
                release_root=temporary,
                release_id=release_id,
                source_root=source_root,
                installed_at=installed_at,
                env=manifest_env,
            )
            _validate_candidate(temporary, python=python, skills_dir=skills_dir)
            os.replace(temporary, release_root)
        except Exception:
            shutil.rmtree(temporary, ignore_errors=True)
            raise

        _upgrade_authority_archive(
            release_root,
            python=python,
            skills_dir=skills_dir,
        )

        launcher = bin_dir / "loopx.ps1"
        pointer = install_root / "current-release.json"
        launcher_pointer = bin_dir / LAUNCHER_POINTER_FILENAME
        pointer_payload = {
            "schema_version": POINTER_SCHEMA_VERSION,
            "release_id": release_id,
            "release_root": str(release_root),
            "python": str(python),
            "installed_at": installed_at,
        }
        mutation_paths = [launcher, pointer, launcher_pointer]
        skill_paths = _skill_mutation_paths(skills_dir) if install_skills else []
        mutation_paths.extend(skill_paths)
        with tempfile.TemporaryDirectory(
            prefix=".install-rollback.", dir=install_root
        ) as rollback_dir:
            snapshots = _snapshot_paths(mutation_paths, Path(rollback_dir))
            try:
                installed_skill_ids = (
                    _install_skills(release_root, skills_dir, installed_at)
                    if install_skills
                    else []
                )
                _atomic_copy(release_root / "scripts" / "loopx.ps1", launcher)
                _atomic_json(pointer, pointer_payload)
                # This sidecar is the launcher-visible promotion point. Keeping
                # it last prevents a fresh shell from observing a partially
                # updated launcher, skill set, or release pointer.
                _atomic_json(launcher_pointer, pointer_payload)
            except Exception as exc:
                rollback_error: Exception | None = None
                retained: list[Path] = []
                try:
                    retained = _restore_paths(snapshots, skill_paths=skill_paths)
                except Exception as restore_exc:  # pragma: no cover - filesystem failure
                    rollback_error = restore_exc
                # Keep the candidate: physical data may already have upgraded.
                # Launcher rollback alone cannot restore storage compatibility.
                if rollback_error is not None:
                    raise RuntimeError(
                        "Windows installation failed and rollback was incomplete: "
                        f"{rollback_error}"
                    ) from exc
                if retained:
                    raise RuntimeError(
                        f"{exc}; filesystem snapshots restored. "
                        "Interrupted skill state retained at: "
                        + ", ".join(str(path) for path in retained)
                    ) from exc
                raise

    return {
        "ok": True,
        "release_id": release_id,
        "release_root": str(release_root),
        "launcher": str(launcher),
        "pointer": str(pointer),
        "launcher_pointer": str(launcher_pointer),
        "skills_dir": str(skills_dir),
        "installed_skill_ids": installed_skill_ids,
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Install LoopX for native Windows PowerShell 7.")
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--install-root", required=True)
    parser.add_argument("--bin-dir", required=True)
    parser.add_argument("--skills-dir", required=True)
    parser.add_argument("--python", default="python")
    parser.add_argument("--release-id")
    parser.add_argument("--skip-skills", action="store_true")
    args = parser.parse_args(argv)
    try:
        payload = install_windows(
            source_root=Path(args.source_root),
            install_root=Path(args.install_root),
            bin_dir=Path(args.bin_dir),
            skills_dir=Path(args.skills_dir),
            python_requested=args.python,
            install_skills=not args.skip_skills,
            requested_release_id=args.release_id,
        )
    except Exception as exc:
        print(f"loopx Windows installer error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
