"""Installation-provider target resolution before the existing activation path.

Kept in the Python bootstrap/OS provider: upgrading or repairing an installation
must not first require a working Node/control-plane runtime. This extends the
existing self_update owner and does not add Goal lifecycle vocabulary.
"""

from __future__ import annotations

from collections.abc import Callable
import json
import re
import subprocess
from typing import Any
from urllib.parse import urlsplit

from .update_artifact import SHA, resolve_artifact, target_direction
from ..activation_qualification import runtime_activation_qualification
from ..python_install_owner import SPLIT_UPDATE_GUIDANCE


def pin_pip_update_target(
    command: list[str], *, installed_version: object, timeout_seconds: int,
) -> str:
    """Resolve the real pip target and return an immutable install requirement."""
    result = subprocess.run(
        [*command[:-1], "--dry-run", "--quiet", "--disable-pip-version-check", "--report", "-", command[-1]],
        text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=timeout_seconds,
    )
    if result.returncode:
        raise ValueError("pip could not resolve the in-place update target. Inspect the pip installation source.")

    unverified = "pip could not verify the exact LoopX package for an in-place update."
    try:
        report = json.loads(result.stdout)
        if report["version"] not in {"0", "1"} or not isinstance(report["install"], list):
            raise ValueError
        packages = {
            re.sub(r"[-_.]+", "-", item["metadata"]["name"].lower()): item
            for item in report["install"]
        }
        if len(packages) != len(report["install"]):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError(unverified) from None

    target = packages.get("loopx")
    requirements = target["metadata"].get("requires_dist", []) if target is not None else []
    if not isinstance(requirements, list) or not all(isinstance(item, str) for item in requirements):
        raise ValueError(unverified)
    if "loopx-core" in packages or any(
        re.match(r"^\s*loopx[-_.]+core(?=$|[\s\[(;@<>=!~])", item, re.IGNORECASE)
        for item in requirements
    ):
        raise ValueError(f"The selected LoopX package changes file ownership to the split layout. {SPLIT_UPDATE_GUIDANCE}")

    if target is None:
        # Keep the existing distribution selected while preserving pip's normal
        # dependency handling and the runtime's post-install validation.
        if not isinstance(installed_version, str) or not re.fullmatch(r"[0-9A-Za-z.!+_-]+", installed_version):
            raise ValueError(unverified)
        return f"loopx=={installed_version}"
    try:
        download = target["download_info"]
        url = download["url"].partition("#")[0]
        archive = download["archive_info"]
        legacy = re.fullmatch(r"sha256=([0-9a-fA-F]{64})", archive.get("hash", ""))
        digest = archive.get("hashes", {}).get("sha256") or (legacy[1] if legacy else "")
        if urlsplit(url).scheme not in {"https", "http", "file"} or any(character.isspace() for character in url):
            raise ValueError
        if not re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError):
        raise ValueError(unverified) from None
    return f"loopx @ {url}#sha256={digest}"


def install_python_package(
    payload: dict[str, Any], command: list[str], *, installed_version: object,
    timeout_seconds: int, progress: Callable[[str], None],
) -> subprocess.CompletedProcess[str] | dict[str, Any]:
    """Apply the owning package manager command after validating a pip target."""
    install_command = command
    artifact_url = ""
    if payload["install_lifecycle"]["execution_driver"] == "python_pip":
        progress("Checking the Python package selected by pip")
        try:
            requirement = pin_pip_update_target(command, installed_version=installed_version, timeout_seconds=timeout_seconds)
        except ValueError as exc:
            reason = str(exc)
            return {
                **payload, "ok": False, "changes_applied": False, "execution": None,
                "error": reason, "recommended_action": reason,
                "plan": {**payload.get("plan", {}), "apply_supported": False,
                         "blocked_reason": reason, "mutates_release_install": False},
                "next_action": {"kind": "review_update_target", "command": None,
                                "mutating": False, "requires_explicit_approval": False, "reason": reason},
            }
        install_command = [*command[:-1], requirement]
        artifact_url = requirement.partition(" @ ")[2].partition("#")[0]
    progress("Updating CLI through its Python package manager")
    try:
        result = subprocess.run(
            install_command, text=True, encoding="utf-8", errors="replace",
            capture_output=True, timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        if artifact_url:
            raise subprocess.TimeoutExpired(command, exc.timeout) from None
        raise
    if artifact_url:
        # The retained worker output must not expose a signed artifact URL.
        result.stdout = result.stdout.replace(artifact_url, "<verified LoopX package>")
        result.stderr = result.stderr.replace(artifact_url, "<verified LoopX package>")
    return result


def _blocked_direction_reason(direction: str, *, current: object) -> str:
    if direction == "behind":
        return (
            "Target revision is older than the installed commit (downgrade); "
            "inspect it and explicitly use --allow-downgrade if a downgrade is intended"
        )
    if direction == "diverged":
        return (
            "Target revision diverged from the installed commit; "
            "inspect both revisions and explicitly use --allow-downgrade if switching histories is intended"
        )
    if not isinstance(current, str) or not SHA.fullmatch(current):
        return (
            "Installed release manifest has no full source commit SHA to verify lineage; "
            "inspect the target and explicitly use --allow-downgrade if intended"
        )
    return (
        "Target lineage could not be verified against GitHub (API unavailable, rate-limited, or commit unknown); "
        "retry online, authenticate GitHub CLI (`gh auth login`), or explicitly use --allow-downgrade after inspecting the target"
    )


def prepare_target(payload: dict[str, Any], *, freshness: dict, resolve_remote: bool,
                   allow_downgrade: bool) -> dict[str, Any]:
    if payload["install_lifecycle"]["owner"] != "loopx_release_snapshot" or not payload["install_lifecycle"]["loopx_apply_supported"]:
        return payload
    source = payload["source"]
    target = None
    reason = None
    if source["distribution"] == "runtime":
        if resolve_remote:
            try:
                artifact = resolve_artifact(source["repo"], source["ref"])
                source["artifact"] = artifact
                target = artifact["source_revision"]
                version = artifact["package_version"]
                payload["source_version_check"].update(attempted=True, status="available",
                    version=version, version_tag="v" + version,
                    matches_current=version == freshness.get("current_version"),
                    reason="Version and revision come from the same qualified runtime metadata")
            except ValueError as exc:
                reason = str(exc)
        else:
            source["target_status"] = "not_resolved"
    else:
        check = payload.get("source_commit_check", {})
        target = check.get("target_commit")
        if not target and not source.get("explicit_archive") and resolve_remote:
            reason = "Source target could not be locked; retry online or select a full commit SHA"
    source["resolved_revision"] = target
    current = freshness.get("manifest_source_git_commit")
    direction = target_direction(source["repo"], current, target) if target and resolve_remote and (
        source["distribution"] == "runtime" or payload["execute_requested"]) else (
        "identical" if current and current == target else "unknown")
    source["direction"] = direction
    source["allow_downgrade"] = allow_downgrade
    if target:
        source["target_status"] = "resolved"
        payload["source_commit_check"].update(status="available", target_commit=target,
            matches_current=current == target,
            reason="Target revision resolved before installation")
        payload["runtime_activation_qualification"] = runtime_activation_qualification(
            install_freshness=freshness, source=source, resolved_source_commit=target,
            selected_source_unresolved=False)
    # An explicit arbitrary archive remains a developer compatibility path.
    # Never infer direction from SHA ordering, release age or UI timestamps.
    if target and direction not in {"ahead", "identical"} and not allow_downgrade and (
        source["distribution"] == "runtime" or payload["execute_requested"]):
        reason = _blocked_direction_reason(direction, current=current)
    if resolve_remote and reason:
        source["target_status"] = "blocked"
        payload["plan"].update(apply_supported=False, blocked_reason=reason, mutates_release_install=False)
        payload["recommended_action"] = reason
        payload["error"] = reason
        payload["ok"] = not payload["execute_requested"]
        payload["next_action"] = {"kind": "review_update_target", "mutating": False,
            "requires_explicit_approval": False, "command": None, "reason": reason}
    elif target and source["distribution"] == "runtime":
        recommendation = "Target revision is already installed; apply revalidates it" if current == target else "Prebuilt target resolved; review the installation and activation result"
        payload["recommended_action"] = recommendation
        payload["next_action"]["reason"] = recommendation
    payload["plan"]["distribution"] = source["distribution"]
    return payload
