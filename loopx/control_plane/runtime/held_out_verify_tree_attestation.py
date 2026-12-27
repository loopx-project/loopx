"""Public-safe validator for held_out_verify_tree_attestation_v0 receipts.

Owned inside LoopX core runtime so installed ``loopx-core`` distributions
(including ``loopx pr-review``) can validate private VerifyTree attestations
without importing repo-only ``loopx.control_plane.testing`` modules.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from ...public_safe_text import find_private_text_match, find_public_safe_local_path
from ..content_digest import BARE_SHA256_PATTERN
from .public_safety import validate_public_safe_value

HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION = (
    "held_out_verify_tree_attestation_v0"
)

_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_SAFE_ATTESTATION_TOKEN_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.:@+/\-]{0,159}$"
)
_PRIVATE_SUITE_REF_RE = re.compile(
    r"(?:^|[\s/\\'\"`(\[:=])suites[/\\]", re.IGNORECASE
)
_HELD_OUT_VERIFY_TREE_ATTESTATION_FIELDS = frozenset(
    {
        "schema_version",
        "pack_id",
        "tier",
        "candidate_core_sha",
        "pinned_tree_sha",
        "manifest_sha256",
        "passed_count",
        "failed_count",
        "skipped_count",
        "exit_code",
        "generated_at",
        "attestation_sha256",
    }
)


def _contains_private_verify_tree_text(value: object) -> bool:
    if isinstance(value, Mapping):
        return any(
            _contains_private_verify_tree_text(key)
            or _contains_private_verify_tree_text(item)
            for key, item in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_contains_private_verify_tree_text(item) for item in value)
    if not isinstance(value, str):
        return False
    return (
        find_public_safe_local_path(value) is not None
        or _PRIVATE_SUITE_REF_RE.search(value) is not None
        or find_private_text_match(value) is not None
    )


def _is_safe_attestation_token(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or ".." in text:
        return False
    if _SAFE_ATTESTATION_TOKEN_RE.fullmatch(text) is None:
        return False
    return not _contains_private_verify_tree_text(text)


def _is_valid_iso_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


@dataclass(frozen=True)
class _HeldOutVerifyTreeAttestationCheck:
    qualified: bool
    errors: list[str]
    qualification_issues: list[str]


def _inspect_held_out_verify_tree_attestation(
    raw_attestation: object,
    *,
    expected_commit: str | None = None,
) -> _HeldOutVerifyTreeAttestationCheck:
    """Separate hard structural/public-safe errors from passing qualification status."""
    if not isinstance(raw_attestation, Mapping):
        return _HeldOutVerifyTreeAttestationCheck(
            qualified=False,
            errors=["held_out_verify_tree_attestation_must_be_object"],
            qualification_issues=[],
        )

    errors: list[str] = []
    qualification_issues: list[str] = []
    private_leak = _contains_private_verify_tree_text(raw_attestation)
    if not private_leak:
        try:
            validate_public_safe_value(
                raw_attestation, path="held_out_verify_tree_attestation"
            )
        except ValueError:
            private_leak = True
    if private_leak:
        errors.append("held_out_verify_tree_attestation_private_content")

    unknown = sorted(
        str(key)
        for key in raw_attestation
        if str(key) not in _HELD_OUT_VERIFY_TREE_ATTESTATION_FIELDS
    )
    if unknown:
        errors.append(
            f"held_out_verify_tree_attestation_unexpected_fields:{','.join(unknown)}"
        )

    missing = sorted(
        field
        for field in _HELD_OUT_VERIFY_TREE_ATTESTATION_FIELDS
        if field not in raw_attestation
    )
    if missing:
        errors.append(
            f"held_out_verify_tree_attestation_missing_fields:{','.join(missing)}"
        )

    if (
        "schema_version" in raw_attestation
        and raw_attestation.get("schema_version")
        != HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION
    ):
        errors.append("held_out_verify_tree_attestation_invalid_schema_version")

    if "pack_id" in raw_attestation and not _is_safe_attestation_token(
        raw_attestation.get("pack_id")
    ):
        errors.append("held_out_verify_tree_attestation_invalid_pack_id")

    if "tier" in raw_attestation and not _is_safe_attestation_token(
        raw_attestation.get("tier")
    ):
        errors.append("held_out_verify_tree_attestation_invalid_tier")

    if "candidate_core_sha" in raw_attestation:
        raw_core_sha = raw_attestation.get("candidate_core_sha")
        if (
            not isinstance(raw_core_sha, str)
            or _HEX_SHA_RE.fullmatch(raw_core_sha.strip().lower()) is None
        ):
            errors.append(
                "held_out_verify_tree_attestation_invalid_candidate_core_sha"
            )
        elif (
            expected_commit is not None
            and raw_core_sha.strip().lower() != expected_commit.strip().lower()
        ):
            qualification_issues.append(
                "held_out_verify_tree_attestation_commit_mismatch"
            )

    if "pinned_tree_sha" in raw_attestation:
        raw_tree_sha = raw_attestation.get("pinned_tree_sha")
        if (
            not isinstance(raw_tree_sha, str)
            or _HEX_SHA_RE.fullmatch(raw_tree_sha.strip().lower()) is None
        ):
            errors.append(
                "held_out_verify_tree_attestation_invalid_pinned_tree_sha"
            )

    for digest_field in ("manifest_sha256", "attestation_sha256"):
        if digest_field in raw_attestation:
            raw_digest = raw_attestation.get(digest_field)
            if (
                not isinstance(raw_digest, str)
                or BARE_SHA256_PATTERN.fullmatch(raw_digest) is None
            ):
                errors.append(
                    f"held_out_verify_tree_attestation_invalid_{digest_field}"
                )

    for count_field in ("passed_count", "failed_count", "skipped_count"):
        if count_field in raw_attestation:
            raw_count = raw_attestation.get(count_field)
            if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
                errors.append(
                    f"held_out_verify_tree_attestation_invalid_{count_field}"
                )

    if "exit_code" in raw_attestation:
        raw_exit = raw_attestation.get("exit_code")
        if isinstance(raw_exit, bool) or not isinstance(raw_exit, int):
            errors.append("held_out_verify_tree_attestation_invalid_exit_code")

    if "generated_at" in raw_attestation and not _is_valid_iso_timestamp(
        raw_attestation.get("generated_at")
    ):
        errors.append("held_out_verify_tree_attestation_invalid_generated_at")

    exit_code_val = raw_attestation.get("exit_code")
    failed_count_val = raw_attestation.get("failed_count")
    if (
        not isinstance(exit_code_val, bool)
        and isinstance(exit_code_val, int)
        and not isinstance(failed_count_val, bool)
        and isinstance(failed_count_val, int)
        and failed_count_val >= 0
        and (exit_code_val != 0 or failed_count_val != 0)
    ):
        qualification_issues.append("held_out_verify_tree_attestation_failed")

    deduped_errors = sorted(set(errors))
    deduped_qualification = sorted(set(qualification_issues))
    return _HeldOutVerifyTreeAttestationCheck(
        qualified=(not deduped_errors and not deduped_qualification),
        errors=deduped_errors,
        qualification_issues=deduped_qualification,
    )


def validate_held_out_verify_tree_attestation(
    raw_attestation: object,
    *,
    expected_commit: str | None = None,
) -> tuple[bool, list[str]]:
    """Validate whether a public-safe held_out_verify_tree_attestation_v0 receipt qualifies."""
    check = _inspect_held_out_verify_tree_attestation(
        raw_attestation, expected_commit=expected_commit
    )
    return check.qualified, sorted(set([*check.errors, *check.qualification_issues]))
