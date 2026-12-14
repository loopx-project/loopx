from __future__ import annotations

from typing import Any

import pytest

from loopx import __version__
from loopx.activation_qualification import runtime_activation_qualification
from loopx.self_update import build_update_plan

INSTALLED_COMMIT = "1" * 40
NEWER_LOCAL_MAIN = "2" * 40
PREBUILT_AHEAD_COMMIT = "3" * 40
PREBUILT_OLD_COMMIT = "4" * 40


def _doctor_snapshot(
    *,
    installed_commit: str | None = INSTALLED_COMMIT,
    freshness_commit: str | None = NEWER_LOCAL_MAIN,
    freshness_label: str | None = "example/loopx@main",
    relation: str | None = "installed_behind",
    status: str = "stale",
    requires_upgrade: bool = True,
    release_age_hours: float | None = 0.25,
    stale_after_hours: int = 168,
    source_ref: str = "main",
) -> dict[str, Any]:
    return {
        "path": {
            "loopx": "/home/user/.local/bin/loopx",
            "loopx_realpath": "/home/user/.local/share/loopx/releases/fixture/scripts/loopx",
        },
        "package": {
            "release_root": "/home/user/.local/share/loopx/releases/fixture",
        },
        "install_freshness": {
            "status": status,
            "requires_upgrade": requires_upgrade,
            "current_version": __version__,
            "release_id": "fixture",
            "release_age_hours": release_age_hours,
            "stale_after_hours": stale_after_hours,
            "manifest_package_version": __version__,
            "manifest_package_version_matches_runtime": True,
            "manifest_source_repo": "example/loopx",
            "manifest_source_ref": source_ref,
            "manifest_source_git_commit": installed_commit,
            "freshness_source_label": freshness_label,
            "freshness_source_git_commit": freshness_commit,
            "manifest_source_freshness_relation": relation,
        },
        "release_manifest": {
            "available": True,
            "manifest": {
                "source": {
                    "repo": "example/loopx",
                    "ref": source_ref,
                    "git_commit": installed_commit,
                }
            },
        },
    }


def _artifact(commit: str) -> dict[str, Any]:
    return {
        "schema_version": "loopx_runtime_artifact_v1",
        "source_revision": commit,
        "package_version": __version__,
        "channel": "main",
        "size": 1024,
        "sha256": "a" * 64,
        "urls": [f"https://example.invalid/loopx-runtime-{commit}.tar.gz"],
    }


def test_prebuilt_check_clears_superseded_commit_staleness_in_activation_qualification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Installed release matching prebuilt runtime must not report requires_upgrade=True in activation."""
    doctor = _doctor_snapshot(
        installed_commit=INSTALLED_COMMIT,
        freshness_commit=NEWER_LOCAL_MAIN,
        relation="installed_behind",
        status="stale",
        requires_upgrade=True,
        release_age_hours=0.25,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.resolve_artifact",
        lambda _repo, _ref: _artifact(INSTALLED_COMMIT),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.target_direction",
        lambda _repo, _current, _target: "identical",
    )

    payload = build_update_plan(
        repo="example/loopx",
        ref="main",
        action="check",
        doctor_payload=doctor,
        resolve_remote=True,
    )

    activation = payload["runtime_activation_qualification"]
    assert activation["decision"] == "runtime_active"
    assert activation["runtime_active"] is True
    assert activation["target_source_commit"] == INSTALLED_COMMIT
    assert activation["target_source_label"] == "example/loopx@main"
    assert activation["revision_relation"] == "same"
    assert activation["requires_upgrade"] is False
    assert activation["successor"] == {"required": False, "kind": None}
    # Local doctor snapshot remains truthful about its checkout comparison.
    assert payload["current"]["install_freshness_status"] == "stale"
    assert payload["current"]["requires_upgrade"] is True


@pytest.mark.parametrize(
    ("status", "release_age_hours"),
    [
        ("repair_recommended", 0.25),
        ("missing", 0.25),
        ("stale", 200.0),
    ],
)
def test_prebuilt_check_preserves_requires_upgrade_for_non_commit_local_health_issues(
    status: str,
    release_age_hours: float,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Skill repair, missing binary, or age staleness must remain requires_upgrade=True."""
    doctor = _doctor_snapshot(
        installed_commit=INSTALLED_COMMIT,
        freshness_commit=NEWER_LOCAL_MAIN,
        relation="installed_behind",
        status=status,
        requires_upgrade=True,
        release_age_hours=release_age_hours,
        stale_after_hours=168,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.resolve_artifact",
        lambda _repo, _ref: _artifact(INSTALLED_COMMIT),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.target_direction",
        lambda _repo, _current, _target: "identical",
    )

    payload = build_update_plan(
        repo="example/loopx",
        ref="main",
        action="check",
        doctor_payload=doctor,
        resolve_remote=True,
    )

    activation = payload["runtime_activation_qualification"]
    assert activation["decision"] == "runtime_active"
    assert activation["requires_upgrade"] is True


def test_prebuilt_ahead_without_local_checkout_proves_successor_and_requires_upgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When compare API proves prebuilt target is ahead, activation must require upgrade."""
    doctor = _doctor_snapshot(
        installed_commit=INSTALLED_COMMIT,
        freshness_commit=None,
        freshness_label=None,
        relation=None,
        status="fresh",
        requires_upgrade=False,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.resolve_artifact",
        lambda _repo, _ref: _artifact(PREBUILT_AHEAD_COMMIT),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.target_direction",
        lambda _repo, _current, _target: "ahead",
    )

    payload = build_update_plan(
        repo="example/loopx",
        ref="main",
        action="check",
        doctor_payload=doctor,
        resolve_remote=True,
    )

    activation = payload["runtime_activation_qualification"]
    assert activation["decision"] == "release_or_install_successor_required"
    assert activation["runtime_active"] is False
    assert activation["target_source_commit"] == PREBUILT_AHEAD_COMMIT
    assert activation["target_source_label"] == "example/loopx@main"
    assert activation["revision_relation"] == "installed_behind"
    assert activation["requires_upgrade"] is True
    assert activation["successor"] == {
        "required": True,
        "kind": "release_or_install",
    }
    assert payload["plan"]["apply_supported"] is True


def test_prebuilt_diverged_marks_successor_required_while_blocking_default_apply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doctor = _doctor_snapshot(
        installed_commit=INSTALLED_COMMIT,
        freshness_commit=None,
        freshness_label=None,
        relation=None,
        status="fresh",
        requires_upgrade=False,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.resolve_artifact",
        lambda _repo, _ref: _artifact(PREBUILT_AHEAD_COMMIT),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.target_direction",
        lambda _repo, _current, _target: "diverged",
    )

    payload = build_update_plan(
        repo="example/loopx",
        ref="main",
        action="check",
        doctor_payload=doctor,
        resolve_remote=True,
    )

    activation = payload["runtime_activation_qualification"]
    assert activation["decision"] == "release_or_install_successor_required"
    assert activation["runtime_active"] is False
    assert activation["revision_relation"] == "diverged"
    assert activation["requires_upgrade"] is True
    assert payload["plan"]["apply_supported"] is False


def test_prebuilt_behind_proves_installed_ahead_while_blocking_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doctor = _doctor_snapshot(
        installed_commit=INSTALLED_COMMIT,
        freshness_commit=NEWER_LOCAL_MAIN,
        relation="installed_behind",
        status="stale",
        requires_upgrade=True,
        release_age_hours=0.25,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.resolve_artifact",
        lambda _repo, _ref: _artifact(PREBUILT_OLD_COMMIT),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.target_direction",
        lambda _repo, _current, _target: "behind",
    )

    payload = build_update_plan(
        repo="example/loopx",
        ref="main",
        action="check",
        doctor_payload=doctor,
        resolve_remote=True,
    )

    activation = payload["runtime_activation_qualification"]
    assert activation["decision"] == "runtime_active"
    assert activation["runtime_active"] is True
    assert activation["revision_relation"] == "installed_ahead"
    assert activation["requires_upgrade"] is False
    assert payload["plan"]["apply_supported"] is False


def test_prebuilt_unknown_direction_fails_closed_with_mutable_ref_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doctor = _doctor_snapshot(
        installed_commit=INSTALLED_COMMIT,
        freshness_commit=None,
        freshness_label=None,
        relation=None,
        status="fresh",
        requires_upgrade=False,
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.resolve_artifact",
        lambda _repo, _ref: _artifact(PREBUILT_AHEAD_COMMIT),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.update_source.target_direction",
        lambda _repo, _current, _target: "unknown",
    )

    payload = build_update_plan(
        repo="example/loopx",
        ref="main",
        action="check",
        doctor_payload=doctor,
        resolve_remote=True,
    )

    activation = payload["runtime_activation_qualification"]
    assert activation["decision"] == "activation_qualification_required"
    assert activation["runtime_active"] is None
    assert activation["revision_relation"] is None
    assert (
        activation["reason"]
        == "installed source commit does not match the resolved target source commit"
    )
    assert payload["plan"]["apply_supported"] is False


def test_activation_qualification_ignores_mismatched_same_and_normalizes_hex_case() -> None:
    freshness = _doctor_snapshot(
        installed_commit="a" * 40,
        freshness_commit=NEWER_LOCAL_MAIN,
        relation="installed_behind",
        status="stale",
        requires_upgrade=True,
    )["install_freshness"]
    source = {"repo": "example/loopx", "ref": "main", "channel": "github_archive_stable"}

    # Mismatched commits must never trust resolved_revision_relation="same" or unknown tokens.
    bogus = runtime_activation_qualification(
        install_freshness=freshness,
        source=source,
        resolved_source_commit="b" * 40,
        resolved_revision_relation="same",
    )
    assert bogus["decision"] == "activation_qualification_required"
    assert bogus["revision_relation"] is None

    # Uppercase resolved commit matching lowercase installed commit resolves cleanly.
    upper_match = runtime_activation_qualification(
        install_freshness=freshness,
        source=source,
        resolved_source_commit="A" * 40,
    )
    assert upper_match["decision"] == "runtime_active"
    assert upper_match["runtime_active"] is True
    assert upper_match["revision_relation"] == "same"
    assert upper_match["requires_upgrade"] is False
    assert upper_match["target_source_commit"] == "a" * 40
