"""Fail-closed source revision admission for benchmark runs."""

from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from loopx.control_plane.content_digest import BARE_SHA256_PATTERN
from .benchmark_regular_file_io import read_regular_bytes

BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION = "benchmark_source_revision_fence_v0"
_FULL_GIT_OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


class BenchmarkSourceRevisionFenceError(ValueError):
    """The source checkout or revision observation cannot be trusted."""


@dataclass(frozen=True)
class BenchmarkSourceRevisionFence:
    """Private exact evidence behind one source admission decision."""

    source_checkout: Path
    expected_revision: str
    local_revision: str
    observed_reference_revision: str
    source_clean: bool
    admitted: bool
    reason_code: str
    companion_checkout: Path | None = None
    expected_companion_revision: str | None = None
    companion_local_revision: str | None = None
    observed_companion_reference_revision: str | None = None
    companion_clean: bool | None = None
    companion_manifest_relpath: str | None = None
    expected_companion_manifest_sha256: str | None = None
    observed_companion_manifest_sha256: str | None = None

    @property
    def local_matches_expected(self) -> bool:
        return self.local_revision == self.expected_revision

    @property
    def observed_reference_matches_expected(self) -> bool:
        return self.observed_reference_revision == self.expected_revision

    @property
    def companion_fence_configured(self) -> bool:
        return self.companion_checkout is not None

    @property
    def companion_local_matches_expected(self) -> bool | None:
        if not self.companion_fence_configured:
            return None
        return self.companion_local_revision == self.expected_companion_revision

    @property
    def companion_observed_reference_matches_expected(self) -> bool | None:
        if not self.companion_fence_configured:
            return None
        return (
            self.observed_companion_reference_revision
            == self.expected_companion_revision
        )

    @property
    def companion_manifest_verified(self) -> bool | None:
        if self.expected_companion_manifest_sha256 is None:
            return None
        return (
            self.observed_companion_manifest_sha256
            == self.expected_companion_manifest_sha256
        )


def _normalize_revision(value: str, *, field: str) -> str:
    if not isinstance(value, str):
        raise BenchmarkSourceRevisionFenceError(f"{field}_invalid")
    revision = value.strip().lower()
    if not _FULL_GIT_OBJECT_ID.fullmatch(revision):
        raise BenchmarkSourceRevisionFenceError(f"{field}_invalid")
    return revision


def _git_text(
    source: Path,
    *args: str,
    error_code: str = "source_revision_git_readback_failed",
) -> str:
    try:
        completed = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(source), *args],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        raise BenchmarkSourceRevisionFenceError(error_code) from exc
    if completed.returncode:
        raise BenchmarkSourceRevisionFenceError(error_code)
    return completed.stdout.strip()


def _inspect_checkout_root(
    checkout: str | Path,
    *,
    prefix: str,
    local_revision_field: str,
) -> tuple[Path, str, bool]:
    if not isinstance(checkout, (str, Path)):
        raise BenchmarkSourceRevisionFenceError(f"{prefix}_checkout_invalid")
    requested = Path(checkout).expanduser()
    if requested.is_symlink():
        raise BenchmarkSourceRevisionFenceError(f"{prefix}_checkout_symlink_denied")
    try:
        resolved = requested.resolve(strict=True)
    except OSError as exc:
        raise BenchmarkSourceRevisionFenceError(f"{prefix}_checkout_missing") from exc
    if not resolved.is_dir():
        raise BenchmarkSourceRevisionFenceError(f"{prefix}_checkout_not_directory")

    git_error = f"{prefix}_revision_git_readback_failed"
    try:
        repository_root = Path(
            _git_text(resolved, "rev-parse", "--show-toplevel", error_code=git_error)
        ).resolve(strict=True)
    except OSError as exc:
        raise BenchmarkSourceRevisionFenceError(
            f"{prefix}_checkout_root_unreadable"
        ) from exc
    if repository_root != resolved:
        raise BenchmarkSourceRevisionFenceError(
            f"{prefix}_checkout_must_be_repository_root"
        )

    local = _normalize_revision(
        _git_text(resolved, "rev-parse", "HEAD", error_code=git_error),
        field=local_revision_field,
    )
    clean = not bool(
        _git_text(
            resolved,
            "status",
            "--porcelain",
            "--untracked-files=all",
            error_code=git_error,
        )
    )
    return resolved, local, clean


def _inspect_companion_manifest(
    companion_root: Path,
    *,
    manifest_relpath: str,
    expected_sha256: str,
) -> tuple[str, str, str]:
    if not isinstance(manifest_relpath, str):
        raise BenchmarkSourceRevisionFenceError("companion_manifest_relpath_invalid")
    raw_rel = manifest_relpath.strip()
    if (
        not raw_rel
        or "\x00" in raw_rel
        or "\\" in raw_rel
        or raw_rel.startswith("/")
        or raw_rel.startswith("~")
        or Path(raw_rel).is_absolute()
    ):
        raise BenchmarkSourceRevisionFenceError("companion_manifest_relpath_invalid")
    parts = raw_rel.split("/")
    if any(part in ("", ".", "..") for part in parts) or ":" in parts[0]:
        raise BenchmarkSourceRevisionFenceError("companion_manifest_relpath_invalid")

    if not isinstance(expected_sha256, str):
        raise BenchmarkSourceRevisionFenceError(
            "expected_companion_manifest_sha256_invalid"
        )
    normalized_sha256 = expected_sha256.strip().lower()
    if not BARE_SHA256_PATTERN.fullmatch(normalized_sha256):
        raise BenchmarkSourceRevisionFenceError(
            "expected_companion_manifest_sha256_invalid"
        )

    cursor = companion_root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise BenchmarkSourceRevisionFenceError(
                "companion_manifest_symlink_denied"
            )
    try:
        resolved_manifest = cursor.resolve(strict=True)
    except OSError as exc:
        raise BenchmarkSourceRevisionFenceError("companion_manifest_missing") from exc
    try:
        resolved_manifest.relative_to(companion_root)
    except ValueError as exc:
        raise BenchmarkSourceRevisionFenceError(
            "companion_manifest_escape_denied"
        ) from exc
    if not resolved_manifest.is_file():
        raise BenchmarkSourceRevisionFenceError("companion_manifest_not_file")
    try:
        observed_sha256 = hashlib.sha256(
            read_regular_bytes(cursor, reject_hardlinks=False)
        ).hexdigest()
    except OSError as exc:
        raise BenchmarkSourceRevisionFenceError(
            "companion_manifest_unreadable"
        ) from exc
    return "/".join(parts), normalized_sha256, observed_sha256


def inspect_benchmark_source_revision_fence(
    source_checkout: str | Path,
    *,
    expected_revision: str,
    observed_reference_revision: str,
    companion_checkout: str | Path | None = None,
    verify_tree_checkout: str | Path | None = None,
    expected_companion_revision: str | None = None,
    observed_companion_reference_revision: str | None = None,
    companion_manifest_relpath: str | None = None,
    expected_companion_manifest_sha256: str | None = None,
) -> BenchmarkSourceRevisionFence:
    """Compare clean primary (and optional companion pack) checkouts with pins.

    The caller owns any network fetch or provider API read used to obtain
    observed reference revisions. This helper performs only local readback;
    it never fetches, checks out, installs, or launches a benchmark run.
    """

    if companion_checkout is not None and verify_tree_checkout is not None:
        raise BenchmarkSourceRevisionFenceError("companion_checkout_ambiguous")
    selected_companion_checkout = (
        companion_checkout
        if companion_checkout is not None
        else verify_tree_checkout
    )

    companion_any = any(
        item is not None
        for item in (
            selected_companion_checkout,
            expected_companion_revision,
            observed_companion_reference_revision,
            companion_manifest_relpath,
            expected_companion_manifest_sha256,
        )
    )
    if companion_any and (
        selected_companion_checkout is None
        or expected_companion_revision is None
        or observed_companion_reference_revision is None
    ):
        raise BenchmarkSourceRevisionFenceError("companion_fence_incomplete")
    if (companion_manifest_relpath is None) != (
        expected_companion_manifest_sha256 is None
    ):
        raise BenchmarkSourceRevisionFenceError("companion_manifest_fence_incomplete")

    expected = _normalize_revision(expected_revision, field="expected_revision")
    observed = _normalize_revision(
        observed_reference_revision,
        field="observed_reference_revision",
    )
    source, local, source_clean = _inspect_checkout_root(
        source_checkout,
        prefix="source",
        local_revision_field="local_revision",
    )

    resolved_companion: Path | None = None
    expected_companion: str | None = None
    observed_companion: str | None = None
    companion_local: str | None = None
    companion_clean: bool | None = None
    normalized_manifest_relpath: str | None = None
    normalized_expected_manifest_sha256: str | None = None
    observed_manifest_sha256: str | None = None

    if companion_any:
        assert selected_companion_checkout is not None
        assert expected_companion_revision is not None
        assert observed_companion_reference_revision is not None
        expected_companion = _normalize_revision(
            expected_companion_revision,
            field="expected_companion_revision",
        )
        observed_companion = _normalize_revision(
            observed_companion_reference_revision,
            field="observed_companion_reference_revision",
        )
        resolved_companion, companion_local, companion_clean = _inspect_checkout_root(
            selected_companion_checkout,
            prefix="companion",
            local_revision_field="companion_local_revision",
        )
        if resolved_companion == source:
            raise BenchmarkSourceRevisionFenceError(
                "companion_checkout_must_be_distinct"
            )
        if companion_manifest_relpath is not None:
            assert expected_companion_manifest_sha256 is not None
            (
                normalized_manifest_relpath,
                normalized_expected_manifest_sha256,
                observed_manifest_sha256,
            ) = _inspect_companion_manifest(
                resolved_companion,
                manifest_relpath=companion_manifest_relpath,
                expected_sha256=expected_companion_manifest_sha256,
            )

    if not source_clean:
        admitted = False
        reason_code = "source_checkout_dirty"
    elif local != expected:
        admitted = False
        reason_code = "local_revision_mismatch"
    elif observed != expected:
        admitted = False
        reason_code = "observed_reference_revision_mismatch"
    elif companion_any and not companion_clean:
        admitted = False
        reason_code = "companion_checkout_dirty"
    elif companion_any and companion_local != expected_companion:
        admitted = False
        reason_code = "companion_local_revision_mismatch"
    elif companion_any and observed_companion != expected_companion:
        admitted = False
        reason_code = "companion_observed_reference_revision_mismatch"
    elif (
        normalized_expected_manifest_sha256 is not None
        and observed_manifest_sha256 != normalized_expected_manifest_sha256
    ):
        admitted = False
        reason_code = "companion_manifest_sha256_mismatch"
    else:
        admitted = True
        reason_code = "revision_fence_satisfied"

    return BenchmarkSourceRevisionFence(
        source_checkout=source,
        expected_revision=expected,
        local_revision=local,
        observed_reference_revision=observed,
        source_clean=source_clean,
        admitted=admitted,
        reason_code=reason_code,
        companion_checkout=resolved_companion,
        expected_companion_revision=expected_companion,
        companion_local_revision=companion_local,
        observed_companion_reference_revision=observed_companion,
        companion_clean=companion_clean,
        companion_manifest_relpath=normalized_manifest_relpath,
        expected_companion_manifest_sha256=normalized_expected_manifest_sha256,
        observed_companion_manifest_sha256=observed_manifest_sha256,
    )


def compact_benchmark_source_revision_fence_receipt(
    fence: BenchmarkSourceRevisionFence,
) -> dict[str, Any]:
    """Return a public-safe decision receipt without paths or revisions."""

    receipt: dict[str, Any] = {
        "schema_version": BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION,
        "admitted": fence.admitted,
        "reason_code": fence.reason_code,
        "source_clean": fence.source_clean,
        "local_matches_expected": fence.local_matches_expected,
        "observed_reference_matches_expected": (
            fence.observed_reference_matches_expected
        ),
        "source_path_recorded": False,
        "revision_values_recorded": False,
        "network_access_performed": False,
        "write_performed": False,
    }
    if fence.companion_fence_configured:
        receipt.update(
            {
                "companion_fence_configured": True,
                "companion_clean": bool(fence.companion_clean),
                "companion_local_matches_expected": bool(
                    fence.companion_local_matches_expected
                ),
                "companion_observed_reference_matches_expected": bool(
                    fence.companion_observed_reference_matches_expected
                ),
                "companion_manifest_verified": fence.companion_manifest_verified,
            }
        )
    return receipt
