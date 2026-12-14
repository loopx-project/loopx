"""Qualify whether the installed runtime proves a selected update source is active.

``loopx update check`` cannot call a release active just because a newer tag or
branch exists: the installed archive has to carry source lineage that proves the
selected update source reached the runtime. This module owns that decision so the
question keeps one home instead of growing inside the self-update command surface.
"""

from __future__ import annotations

import re
from typing import Any

from .doctor_git import GitRevisionRelation


RUNTIME_ACTIVATION_QUALIFICATION_SCHEMA_VERSION = (
    "loopx_runtime_activation_qualification_v0"
)
_FULL_COMMIT_PATTERN = re.compile(r"[0-9a-fA-F]{40}")


def _immutable_source_commit(source: dict[str, Any]) -> str | None:
    """Return the selected source commit when the ref is an immutable full SHA.

    A full commit SHA is its own commit identity: ``scripts/install.sh`` installs
    it without a branch-resolution service, so the qualification can compare it
    against the installed manifest instead of reporting that the trusted target
    source lineage is unavailable.
    """

    ref = str(source.get("ref") or "")
    return ref.lower() if _FULL_COMMIT_PATTERN.fullmatch(ref) else None


def _normalized_commit(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped.lower() if stripped else None


def _validated_revision_relation(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        relation = GitRevisionRelation(value)
    except ValueError:
        return None
    return None if relation is GitRevisionRelation.UNKNOWN else relation.value


def _doctor_stale_only_from_commit_behind(install_freshness: dict[str, Any]) -> bool:
    """Return True when doctor marked requires_upgrade solely due to commit staleness."""
    if install_freshness.get("status") != "stale":
        return False
    if install_freshness.get("manifest_source_freshness_relation") != "installed_behind":
        return False
    age_hours = install_freshness.get("release_age_hours")
    stale_after = install_freshness.get("stale_after_hours")
    if (
        isinstance(age_hours, (int, float))
        and not isinstance(age_hours, bool)
        and isinstance(stale_after, (int, float))
        and not isinstance(stale_after, bool)
        and age_hours > stale_after
    ):
        return False
    return True


def runtime_activation_qualification(
    *,
    install_freshness: dict[str, Any],
    source: dict[str, Any],
    resolved_source_commit: str | None = None,
    resolved_revision_relation: str | None = None,
    selected_source_unresolved: bool = False,
) -> dict[str, Any]:
    """Return the typed activation qualification for an archive-snapshot install."""

    installed_commit = install_freshness.get("manifest_source_git_commit")
    installed_norm = _normalized_commit(installed_commit)
    doctor_target_commit = install_freshness.get("freshness_source_git_commit")
    doctor_target_norm = _normalized_commit(doctor_target_commit)
    target_commit = doctor_target_commit
    revision_relation = install_freshness.get("manifest_source_freshness_relation")
    immutable_commit = _immutable_source_commit(source)
    resolved_norm = _normalized_commit(resolved_source_commit)
    selected_commit = immutable_commit or resolved_norm
    validated_resolved_relation = _validated_revision_relation(
        resolved_revision_relation
    )
    target_superseded = False
    if selected_commit:
        if doctor_target_norm != selected_commit:
            # A selected immutable ref or freshly resolved remote ref supersedes a
            # doctor comparison for a different or older source. Its commit can
            # prove equality, or carry an explicitly verified ancestry relation.
            target_superseded = True
            target_commit = selected_commit
            if installed_norm and installed_norm == selected_commit:
                revision_relation = "same"
            elif (
                validated_resolved_relation is not None
                and validated_resolved_relation != "same"
            ):
                revision_relation = validated_resolved_relation
            else:
                revision_relation = None
        elif installed_norm and installed_norm == selected_commit:
            revision_relation = "same"
        elif (
            revision_relation not in {"installed_behind", "installed_ahead", "diverged"}
            and validated_resolved_relation
            in {"installed_behind", "installed_ahead", "diverged"}
        ):
            revision_relation = validated_resolved_relation
    qualified_repo = install_freshness.get("manifest_source_repo")
    qualified_ref = install_freshness.get("manifest_source_ref")
    selected_repo = source.get("repo")
    selected_ref = source.get("ref")
    package_matches_runtime = install_freshness.get(
        "manifest_package_version_matches_runtime"
    )
    requires_upgrade = install_freshness.get("requires_upgrade")
    target_norm = _normalized_commit(target_commit)
    has_commit_pair = bool(installed_norm and target_norm)
    commits_match = has_commit_pair and installed_norm == target_norm
    repo_matches = all(
        isinstance(value, str) and bool(value)
        for value in (qualified_repo, selected_repo)
    ) and (
        str(qualified_repo).removesuffix(".git").lower()
        == str(selected_repo).removesuffix(".git").lower()
    )
    ref_matches = all(
        isinstance(value, str) and bool(value)
        for value in (qualified_ref, selected_ref)
    ) and (
        str(qualified_ref).removeprefix("refs/heads/")
        == str(selected_ref).removeprefix("refs/heads/")
    )
    source_identity_matches = repo_matches and (ref_matches or bool(selected_commit))

    if package_matches_runtime is False:
        decision = "release_or_install_successor_required"
        runtime_active: bool | None = False
        successor_kind = "release_or_install"
        reason = "release manifest package version does not match the active runtime"
    elif source.get("channel") == "github_archive_url_override":
        decision = "activation_qualification_required"
        runtime_active = None
        successor_kind = "activation_qualification"
        reason = "custom archive URL is not identified by the selected GitHub ref"
    elif selected_source_unresolved:
        decision = "activation_qualification_required"
        runtime_active = None
        successor_kind = "activation_qualification"
        reason = "selected mutable source ref could not be resolved to a current commit"
    elif not source_identity_matches:
        decision = "activation_qualification_required"
        runtime_active = None
        successor_kind = "activation_qualification"
        reason = "trusted source lineage does not identify the selected update source"
    elif has_commit_pair and (
        commits_match or revision_relation == "installed_ahead"
    ):
        decision = "runtime_active"
        runtime_active = True
        successor_kind = None
        reason = "installed source contains the trusted target source commit"
    elif has_commit_pair and revision_relation in {"installed_behind", "diverged"}:
        decision = "release_or_install_successor_required"
        runtime_active = False
        successor_kind = "release_or_install"
        reason = "installed source does not contain the trusted target source commit"
    elif has_commit_pair and selected_commit:
        decision = "activation_qualification_required"
        runtime_active = None
        successor_kind = "activation_qualification"
        reason = (
            "installed source commit does not match the selected immutable source commit"
            if immutable_commit
            else "installed source commit does not match the resolved target source commit"
        )
    else:
        decision = "activation_qualification_required"
        runtime_active = None
        successor_kind = "activation_qualification"
        reason = "trusted installed-versus-target source lineage is unavailable"

    if decision == "release_or_install_successor_required":
        requires_upgrade = True
    elif (
        decision == "runtime_active"
        and target_superseded
        and requires_upgrade is True
        and _doctor_stale_only_from_commit_behind(install_freshness)
    ):
        requires_upgrade = False

    target_source_label = install_freshness.get("freshness_source_label")
    if (
        (target_superseded or not target_source_label)
        and isinstance(selected_repo, str)
        and selected_repo
        and isinstance(selected_ref, str)
        and selected_ref
    ):
        target_source_label = f"{selected_repo}@{selected_ref}"

    return {
        "schema_version": RUNTIME_ACTIVATION_QUALIFICATION_SCHEMA_VERSION,
        "decision": decision,
        "runtime_active": runtime_active,
        "installed_release_id": install_freshness.get("release_id"),
        "installed_version": install_freshness.get("current_version"),
        "installed_source_commit": installed_commit,
        "target_source_label": target_source_label,
        "target_source_commit": target_commit,
        "revision_relation": revision_relation,
        "qualified_source": {
            "repo": qualified_repo,
            "ref": qualified_ref,
        },
        "source_identity_matches": source_identity_matches,
        "package_version_matches_runtime": package_matches_runtime,
        "requires_upgrade": requires_upgrade,
        "selected_source": {
            "repo": selected_repo,
            "ref": selected_ref,
        },
        "successor": {
            "required": runtime_active is not True,
            "kind": successor_kind,
        },
        "reason": reason,
    }
