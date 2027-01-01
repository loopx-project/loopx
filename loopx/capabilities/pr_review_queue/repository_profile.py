"""Trusted Base-branch repository review profile overlay for `loopx pr-review`.

Loads `.loopx/pr-review-profile.json` strictly from the target PR's trusted base
ref/commit (`base_oid` preferred, else `base_ref`) — never from an unmerged PR
head or dirty working tree — so a PR cannot weaken or tamper with its own
required evidence contract.
"""
from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
from typing import Any
from urllib.parse import quote

from .review_body import (
    REVIEW_PROFILE_DIGEST_MARKER,
    parse_published_review_profile_digest,
)

REPOSITORY_REVIEW_PROFILE_PATH = ".loopx/pr-review-profile.json"
REPOSITORY_REVIEW_PROFILE_SCHEMA = "pr_review_repository_profile_v1"
REPOSITORY_REVIEW_PROFILE_APPLIED_SCHEMA = "pr_review_repository_profile_applied_v1"

_TOP_LEVEL_KEYS = frozenset({
    "schema_version",
    "profile_id",
    "profile_revision",
    "description",
    "path_area_overrides",
    "required_evidence_overlays",
    "validation_guidance",
})
_PATH_OVERRIDE_KEYS = frozenset({
    "path_prefix",
    "path_glob",
    "area",
    "label",
    "classification",
})
_EVIDENCE_OVERLAY_KEYS = frozenset({
    "evidence_id",
    "mode",
    "when_areas",
    "title",
    "rule",
    "fields",
    "verdict_values",
    "blocking_verdicts",
})
_VALIDATION_GUIDANCE_KEYS = frozenset({
    "label",
    "command",
    "when_areas",
    "note",
})

_PROFILE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
_AREA_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")
_EVIDENCE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,63}$")
_FIELD_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_VERDICT_RE = re.compile(r"^[a-z][a-z0-9_]{1,47}$")

ALLOWED_AREA_CLASSIFICATIONS = frozenset({
    "test_or_example",
    "product_runtime",
    "public_docs",
    "behavioral_policy",
    "other",
})
ALLOWED_OVERLAY_MODES = frozenset({
    "add",
    "replace_guidance",
    "augment_guidance",
})

BUILTIN_AREA_TO_CLASSIFICATION: dict[str, str] = {
    "product_runtime": "product_runtime",
    "app_or_ui_surface": "product_runtime",
    "ci_or_release": "product_runtime",
    "build_or_config": "product_runtime",
    "public_entry_or_policy": "behavioral_policy",
    "agent_instruction_surface": "behavioral_policy",
    "public_docs": "public_docs",
    "test_or_example": "test_or_example",
    "other": "other",
}

BUILTIN_EVIDENCE_IDS = frozenset({
    "problem_context",
    "architecture_flow",
    "changed_line_classification",
    "repository_reuse",
    "symbol_map",
    "walkthroughs",
    "validation_matrix",
    "failure_analysis",
    "code_volume",
    "scope_fit",
    "change_proportionality",
    "authority_semantics",
    "typed_state_rule",
    "observable_semantics",
    "default_off_isolation",
    "behavior_change_disclosure",
    "domain_neutrality",
    "guidance_vs_obligation",
    "durable_smoke_value",
    "semantic_alignment",
})

MAX_PATH_OVERRIDES = 64
MAX_EVIDENCE_OVERLAYS = 32
MAX_VALIDATION_GUIDANCE = 16
MAX_OVERLAY_FIELDS = 16
MAX_OVERLAY_VERDICTS = 12


class ReviewProfileValidationError(ValueError):
    """Typed error raised when a repository `.loopx/pr-review-profile.json` is invalid."""

    def __init__(self, message: str, *, error_code: str = "invalid_review_profile_schema") -> None:
        super().__init__(message)
        self.error_code = error_code


def normalize_repo_relpath(raw_path: str) -> str:
    """Normalize a repository-relative POSIX path without resolving symlinks."""
    text = str(raw_path or "").strip()
    while text.startswith("./"):
        text = text[2:]
    return text


def pr_touches_review_profile(paths: Sequence[str]) -> bool:
    """Return True when the PR diff touches `.loopx/pr-review-profile.json`."""
    return any(
        normalize_repo_relpath(path) == REPOSITORY_REVIEW_PROFILE_PATH
        for path in paths
        if isinstance(path, str)
    )


def _validate_safe_relpath_pattern(value: Any, *, field_name: str, allow_glob: bool) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ReviewProfileValidationError(f"{field_name} must be a non-empty string")
    raw = value.strip()
    if len(raw) > 200:
        raise ReviewProfileValidationError(f"{field_name} exceeds 200 characters")
    if raw.startswith("/") or "\\" in raw or any(ord(ch) < 32 for ch in raw):
        raise ReviewProfileValidationError(f"{field_name} must be a safe relative POSIX path")
    normalized = normalize_repo_relpath(raw)
    if not normalized:
        raise ReviewProfileValidationError(f"{field_name} must not be empty after normalization")
    segments = [seg for seg in normalized.split("/") if seg]
    if any(seg in {".", ".."} for seg in segments):
        raise ReviewProfileValidationError(f"{field_name} must not contain '.' or '..' segments")
    if not allow_glob and any(ch in normalized for ch in "*?[]"):
        raise ReviewProfileValidationError(f"{field_name} must not contain glob metacharacters; use path_glob")
    if normalized == REPOSITORY_REVIEW_PROFILE_PATH:
        raise ReviewProfileValidationError(
            f"{field_name} cannot override governance file {REPOSITORY_REVIEW_PROFILE_PATH}"
        )
    return normalized


def _compile_posix_glob(pattern: str) -> re.Pattern[str]:
    """Compile a segment-aware POSIX glob (`*` within segment, `**` across segments)."""
    parts: list[str] = ["^"]
    idx = 0
    length = len(pattern)
    while idx < length:
        ch = pattern[idx]
        if ch == "*":
            if idx + 1 < length and pattern[idx + 1] == "*":
                if idx + 2 < length and pattern[idx + 2] == "/":
                    parts.append("(?:.*/)?")
                    idx += 3
                else:
                    parts.append(".*")
                    idx += 2
            else:
                parts.append("[^/]*")
                idx += 1
        elif ch == "?":
            parts.append("[^/]")
            idx += 1
        else:
            parts.append(re.escape(ch))
            idx += 1
    parts.append("$")
    return re.compile("".join(parts))


def _validate_when_areas(value: Any, *, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        raise ReviewProfileValidationError(f"{field_name} must be a non-empty array of area ids")
    seen: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, str) or not _AREA_ID_RE.fullmatch(entry.strip()):
            raise ReviewProfileValidationError(f"{field_name}[{index}] must be a valid area id")
        area = entry.strip()
        if area not in seen:
            seen.append(area)
    return seen


def _validate_string_list(
    value: Any,
    *,
    field_name: str,
    pattern: re.Pattern[str],
    max_items: int,
    forbid: frozenset[str] = frozenset(),
) -> list[str]:
    if not isinstance(value, list) or not value:
        raise ReviewProfileValidationError(f"{field_name} must be a non-empty array")
    if len(value) > max_items:
        raise ReviewProfileValidationError(f"{field_name} exceeds maximum of {max_items} entries")
    result: list[str] = []
    for index, entry in enumerate(value):
        if not isinstance(entry, str) or not pattern.fullmatch(entry.strip()):
            raise ReviewProfileValidationError(f"{field_name}[{index}] is invalid")
        item = entry.strip()
        if item in forbid:
            raise ReviewProfileValidationError(f"{field_name}[{index}] cannot be '{item}'")
        if item in result:
            raise ReviewProfileValidationError(f"{field_name}[{index}] duplicates '{item}'")
        result.append(item)
    return result


def parse_repository_review_profile(
    raw: str | bytes | Mapping[str, Any],
    *,
    source_ref: str | None = None,
    repository: str | None = None,
) -> dict[str, Any]:
    """Validate and normalize a repository `.loopx/pr-review-profile.json` contract."""
    if isinstance(raw, (str, bytes)):
        try:
            decoded = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ReviewProfileValidationError(
                f"malformed JSON in {REPOSITORY_REVIEW_PROFILE_PATH}: {exc}",
                error_code="invalid_review_profile_json",
            ) from None
    elif isinstance(raw, Mapping):
        decoded = dict(raw)
    else:
        raise ReviewProfileValidationError(f"{REPOSITORY_REVIEW_PROFILE_PATH} must be a JSON object")

    if not isinstance(decoded, Mapping):
        raise ReviewProfileValidationError(f"{REPOSITORY_REVIEW_PROFILE_PATH} must be a JSON object")

    unknown_top = sorted(set(decoded.keys()) - _TOP_LEVEL_KEYS)
    if unknown_top:
        raise ReviewProfileValidationError(
            f"unknown top-level fields in {REPOSITORY_REVIEW_PROFILE_PATH}: {', '.join(unknown_top)}"
        )
    if decoded.get("schema_version") != REPOSITORY_REVIEW_PROFILE_SCHEMA:
        raise ReviewProfileValidationError(
            f"schema_version must equal '{REPOSITORY_REVIEW_PROFILE_SCHEMA}'"
        )
    raw_profile_id = decoded.get("profile_id")
    if not isinstance(raw_profile_id, str) or not _PROFILE_ID_RE.fullmatch(raw_profile_id.strip()):
        raise ReviewProfileValidationError("profile_id must match ^[a-z0-9][a-z0-9._-]{1,63}$")
    profile_id = raw_profile_id.strip()

    raw_revision = decoded.get("profile_revision")
    if type(raw_revision) is not int or raw_revision < 1:
        raise ReviewProfileValidationError("profile_revision must be a positive integer")

    description = ""
    if decoded.get("description") is not None:
        if not isinstance(decoded["description"], str) or len(decoded["description"].strip()) > 400:
            raise ReviewProfileValidationError("description must be a string up to 400 characters")
        description = decoded["description"].strip()

    raw_overrides = decoded.get("path_area_overrides", [])
    if not isinstance(raw_overrides, list) or len(raw_overrides) > MAX_PATH_OVERRIDES:
        raise ReviewProfileValidationError(
            f"path_area_overrides must be an array of at most {MAX_PATH_OVERRIDES} items"
        )
    path_overrides: list[dict[str, Any]] = []
    area_classifications: dict[str, str] = {}
    area_labels: dict[str, str] = {}
    for index, entry in enumerate(raw_overrides):
        if not isinstance(entry, Mapping):
            raise ReviewProfileValidationError(f"path_area_overrides[{index}] must be an object")
        unknown = sorted(set(entry.keys()) - _PATH_OVERRIDE_KEYS)
        if unknown:
            raise ReviewProfileValidationError(
                f"path_area_overrides[{index}] has unknown fields: {', '.join(unknown)}"
            )
        has_prefix = entry.get("path_prefix") is not None
        has_glob = entry.get("path_glob") is not None
        if has_prefix == has_glob:
            raise ReviewProfileValidationError(
                f"path_area_overrides[{index}] must specify exactly one of path_prefix or path_glob"
            )
        path_prefix = (
            _validate_safe_relpath_pattern(
                entry["path_prefix"],
                field_name=f"path_area_overrides[{index}].path_prefix",
                allow_glob=False,
            )
            if has_prefix
            else None
        )
        path_glob = (
            _validate_safe_relpath_pattern(
                entry["path_glob"],
                field_name=f"path_area_overrides[{index}].path_glob",
                allow_glob=True,
            )
            if has_glob
            else None
        )
        raw_area = entry.get("area")
        if not isinstance(raw_area, str) or not _AREA_ID_RE.fullmatch(raw_area.strip()):
            raise ReviewProfileValidationError(f"path_area_overrides[{index}].area is invalid")
        area = raw_area.strip()
        raw_classification = entry.get("classification")
        if area in BUILTIN_AREA_TO_CLASSIFICATION:
            expected_cls = BUILTIN_AREA_TO_CLASSIFICATION[area]
            if raw_classification is not None and raw_classification != expected_cls:
                raise ReviewProfileValidationError(
                    f"path_area_overrides[{index}].classification cannot reclassify built-in area '{area}'"
                )
            classification = expected_cls
        else:
            if not isinstance(raw_classification, str) or raw_classification not in ALLOWED_AREA_CLASSIFICATIONS:
                raise ReviewProfileValidationError(
                    f"path_area_overrides[{index}].classification is required for custom area '{area}' "
                    f"and must be one of {sorted(ALLOWED_AREA_CLASSIFICATIONS)}"
                )
            classification = raw_classification
            prev_cls = area_classifications.get(area)
            if prev_cls is not None and prev_cls != classification:
                raise ReviewProfileValidationError(
                    f"path_area_overrides[{index}] conflicts with earlier classification for area '{area}'"
                )
            area_classifications[area] = classification
        label = None
        if entry.get("label") is not None:
            if not isinstance(entry["label"], str) or not entry["label"].strip() or len(entry["label"].strip()) > 64:
                raise ReviewProfileValidationError(
                    f"path_area_overrides[{index}].label must be a non-empty string up to 64 characters"
                )
            label = entry["label"].strip()
            area_labels[area] = label
        normalized_rule: dict[str, Any] = {
            **({"path_prefix": path_prefix} if path_prefix is not None else {}),
            **({"path_glob": path_glob} if path_glob is not None else {}),
            "area": area,
            "classification": classification,
            **({"label": label} if label is not None else {}),
        }
        path_overrides.append(normalized_rule)

    raw_overlays = decoded.get("required_evidence_overlays", [])
    if not isinstance(raw_overlays, list) or len(raw_overlays) > MAX_EVIDENCE_OVERLAYS:
        raise ReviewProfileValidationError(
            f"required_evidence_overlays must be an array of at most {MAX_EVIDENCE_OVERLAYS} items"
        )
    evidence_overlays: list[dict[str, Any]] = []
    seen_evidence_ids: set[str] = set()
    for index, entry in enumerate(raw_overlays):
        if not isinstance(entry, Mapping):
            raise ReviewProfileValidationError(f"required_evidence_overlays[{index}] must be an object")
        unknown = sorted(set(entry.keys()) - _EVIDENCE_OVERLAY_KEYS)
        if unknown:
            raise ReviewProfileValidationError(
                f"required_evidence_overlays[{index}] has unknown fields: {', '.join(unknown)}"
            )
        raw_eid = entry.get("evidence_id")
        if not isinstance(raw_eid, str) or not _EVIDENCE_ID_RE.fullmatch(raw_eid.strip()):
            raise ReviewProfileValidationError(f"required_evidence_overlays[{index}].evidence_id is invalid")
        evidence_id = raw_eid.strip()
        if evidence_id in seen_evidence_ids:
            raise ReviewProfileValidationError(
                f"required_evidence_overlays[{index}] duplicates evidence_id '{evidence_id}'"
            )
        seen_evidence_ids.add(evidence_id)

        mode = entry.get("mode")
        if not isinstance(mode, str) or mode not in ALLOWED_OVERLAY_MODES:
            raise ReviewProfileValidationError(
                f"required_evidence_overlays[{index}].mode must be one of {sorted(ALLOWED_OVERLAY_MODES)}"
            )
        raw_rule = entry.get("rule")
        if not isinstance(raw_rule, str) or not raw_rule.strip() or len(raw_rule.strip()) > 1000:
            raise ReviewProfileValidationError(
                f"required_evidence_overlays[{index}].rule must be a non-empty string up to 1000 characters"
            )
        rule_text = raw_rule.strip()
        when_areas = _validate_when_areas(
            entry.get("when_areas"),
            field_name=f"required_evidence_overlays[{index}].when_areas",
        )
        title = None
        if entry.get("title") is not None:
            if not isinstance(entry["title"], str) or not entry["title"].strip() or len(entry["title"].strip()) > 120:
                raise ReviewProfileValidationError(
                    f"required_evidence_overlays[{index}].title must be a non-empty string up to 120 characters"
                )
            title = entry["title"].strip()

        overlay_record: dict[str, Any] = {
            "evidence_id": evidence_id,
            "mode": mode,
            "when_areas": when_areas,
            **({"title": title} if title is not None else {}),
            "rule": rule_text,
        }
        if mode == "add":
            if evidence_id in BUILTIN_EVIDENCE_IDS:
                raise ReviewProfileValidationError(
                    f"required_evidence_overlays[{index}] cannot use mode='add' for built-in '{evidence_id}'; "
                    "use replace_guidance or augment_guidance"
                )
            fields = _validate_string_list(
                entry.get("fields"),
                field_name=f"required_evidence_overlays[{index}].fields",
                pattern=_FIELD_ID_RE,
                max_items=MAX_OVERLAY_FIELDS,
                forbid=frozenset({"status"}),
            )
            overlay_record["fields"] = fields
            verdict_values: list[str] = []
            if entry.get("verdict_values") is not None:
                verdict_values = _validate_string_list(
                    entry["verdict_values"],
                    field_name=f"required_evidence_overlays[{index}].verdict_values",
                    pattern=_VERDICT_RE,
                    max_items=MAX_OVERLAY_VERDICTS,
                )
                overlay_record["verdict_values"] = verdict_values
            blocking_verdicts: list[str] = []
            if entry.get("blocking_verdicts") is not None:
                if not verdict_values:
                    raise ReviewProfileValidationError(
                        f"required_evidence_overlays[{index}].blocking_verdicts requires verdict_values"
                    )
                blocking_verdicts = _validate_string_list(
                    entry["blocking_verdicts"],
                    field_name=f"required_evidence_overlays[{index}].blocking_verdicts",
                    pattern=_VERDICT_RE,
                    max_items=MAX_OVERLAY_VERDICTS,
                )
                unknown_blockers = [v for v in blocking_verdicts if v not in verdict_values]
                if unknown_blockers:
                    raise ReviewProfileValidationError(
                        f"required_evidence_overlays[{index}].blocking_verdicts must be a subset of verdict_values"
                    )
                overlay_record["blocking_verdicts"] = blocking_verdicts
        else:
            if evidence_id not in BUILTIN_EVIDENCE_IDS:
                raise ReviewProfileValidationError(
                    f"required_evidence_overlays[{index}] mode='{mode}' requires an existing built-in evidence_id"
                )
            for forbidden in ("fields", "verdict_values", "blocking_verdicts"):
                if entry.get(forbidden) is not None:
                    raise ReviewProfileValidationError(
                        f"required_evidence_overlays[{index}] mode='{mode}' cannot override '{forbidden}'"
                    )
        evidence_overlays.append(overlay_record)

    raw_guidance = decoded.get("validation_guidance", [])
    if not isinstance(raw_guidance, list) or len(raw_guidance) > MAX_VALIDATION_GUIDANCE:
        raise ReviewProfileValidationError(
            f"validation_guidance must be an array of at most {MAX_VALIDATION_GUIDANCE} items"
        )
    validation_guidance: list[dict[str, Any]] = []
    for index, entry in enumerate(raw_guidance):
        if not isinstance(entry, Mapping):
            raise ReviewProfileValidationError(f"validation_guidance[{index}] must be an object")
        unknown = sorted(set(entry.keys()) - _VALIDATION_GUIDANCE_KEYS)
        if unknown:
            raise ReviewProfileValidationError(
                f"validation_guidance[{index}] has unknown fields: {', '.join(unknown)}"
            )
        label_val = entry.get("label")
        cmd_val = entry.get("command")
        if not isinstance(label_val, str) or not label_val.strip() or len(label_val.strip()) > 160:
            raise ReviewProfileValidationError(f"validation_guidance[{index}].label is invalid")
        if not isinstance(cmd_val, str) or not cmd_val.strip() or len(cmd_val.strip()) > 400:
            raise ReviewProfileValidationError(f"validation_guidance[{index}].command is invalid")
        note_val = None
        if entry.get("note") is not None:
            if not isinstance(entry["note"], str) or len(entry["note"].strip()) > 400:
                raise ReviewProfileValidationError(f"validation_guidance[{index}].note is invalid")
            note_val = entry["note"].strip() or None
        when_areas = _validate_when_areas(
            entry.get("when_areas"),
            field_name=f"validation_guidance[{index}].when_areas",
        )
        validation_guidance.append({
            "label": label_val.strip(),
            "command": cmd_val.strip(),
            "when_areas": when_areas,
            **({"note": note_val} if note_val is not None else {}),
        })

    canonical_contract: dict[str, Any] = {
        "schema_version": REPOSITORY_REVIEW_PROFILE_SCHEMA,
        "profile_id": profile_id,
        "profile_revision": raw_revision,
        **({"description": description} if description else {}),
        "path_area_overrides": path_overrides,
        "required_evidence_overlays": evidence_overlays,
        "validation_guidance": validation_guidance,
    }
    digest = "sha256:" + sha256(
        json.dumps(canonical_contract, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    return {
        **canonical_contract,
        "profile_digest": digest,
        "area_classifications": area_classifications,
        "area_labels": area_labels,
        **({"source_ref": str(source_ref).strip()} if source_ref and str(source_ref).strip() else {}),
        **({"repository": str(repository).strip()} if repository and str(repository).strip() else {}),
    }


def match_profile_file_area(
    path: str,
    profile: Mapping[str, Any] | None,
) -> tuple[str, str] | None:
    """Resolve `(area, classification)` for a file path from a Base-branch profile.

    `.loopx/pr-review-profile.json` is pinned to `public_entry_or_policy` and
    cannot be reclassified by any profile rule.
    """
    normalized = normalize_repo_relpath(path)
    if normalized == REPOSITORY_REVIEW_PROFILE_PATH:
        return ("public_entry_or_policy", "behavioral_policy")
    if not isinstance(profile, Mapping):
        return None
    overrides = profile.get("path_area_overrides")
    if not isinstance(overrides, Sequence):
        return None
    best: tuple[int, int, str, str] | None = None
    for index, rule in enumerate(overrides):
        if not isinstance(rule, Mapping):
            continue
        area = str(rule.get("area") or "").strip()
        classification = str(rule.get("classification") or "").strip()
        if not area or not classification:
            continue
        matched = False
        specificity = 0
        raw_glob = rule.get("path_glob")
        raw_prefix = rule.get("path_prefix")
        if isinstance(raw_glob, str) and raw_glob:
            if _compile_posix_glob(raw_glob).match(normalized) is not None:
                matched = True
                # Rank globs by non-wildcard literal length, favoring concrete rules.
                specificity = 1000 + len(raw_glob.replace("*", "").replace("?", ""))
        elif isinstance(raw_prefix, str) and raw_prefix:
            prefix = raw_prefix.rstrip("/")
            if normalized == prefix or normalized.startswith(prefix + "/"):
                matched = True
                specificity = len(prefix)
        if not matched:
            continue
        candidate = (specificity, -index, area, classification)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    return (best[2], best[3]) if best is not None else None


def resolve_trusted_base_ref(pr: Mapping[str, Any]) -> str | None:
    """Select the immutable PR base commit (`baseRefOid`/`base_oid`) or `baseRefName`/`base_ref`."""
    for key in ("baseRefOid", "base_oid", "baseRefName", "base_ref"):
        value = pr.get(key)
        if isinstance(value, str):
            text = value.strip()
            if text and not text.startswith("-"):
                return text
    return None


def load_repository_review_profile_from_git(
    repo_root: Path,
    base_ref: str,
    *,
    repository: str | None = None,
) -> dict[str, Any] | None:
    """Read `.loopx/pr-review-profile.json` strictly from a trusted git `base_ref`."""
    trusted_ref = str(base_ref or "").strip()
    if not trusted_ref or trusted_ref.startswith("-"):
        raise ReviewProfileValidationError("base_ref must be a non-empty trusted git revision")
    proc = subprocess.run(
        ["git", "show", f"{trusted_ref}:{REPOSITORY_REVIEW_PROFILE_PATH}"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        if any(
            marker in stderr
            for marker in ("does not exist in", "exists on disk, but not in", "path '", "fatal: invalid object name")
        ):
            return None
        raise ReviewProfileValidationError(
            f"failed to read {REPOSITORY_REVIEW_PROFILE_PATH} from base_ref '{trusted_ref}': {stderr}",
            error_code="review_profile_read_error",
        )
    return parse_repository_review_profile(
        proc.stdout,
        source_ref=trusted_ref,
        repository=repository,
    )


def load_repository_review_profile_from_github(
    repository: str,
    base_ref: str,
    *,
    cwd: Path | None = None,
    run_gh_json: Callable[..., Any] | None = None,
) -> dict[str, Any] | None:
    """Read `.loopx/pr-review-profile.json` from GitHub strictly at the PR's trusted `base_ref`."""
    repo = str(repository or "").strip()
    trusted_ref = str(base_ref or "").strip()
    if not repo or not trusted_ref or trusted_ref.startswith("-"):
        return None
    if run_gh_json is None:
        from .github_source import run_gh_json as default_run_gh_json
        run_gh_json = default_run_gh_json
    endpoint = f"repos/{repo}/contents/{REPOSITORY_REVIEW_PROFILE_PATH}?ref={quote(trusted_ref, safe='')}"
    try:
        payload = run_gh_json(["api", endpoint], cwd=cwd)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        # CalledProcessError includes the endpoint in str(exc). A base
        # SHA containing 404 is not evidence that the profile is absent.
        streams = (exc.stderr, exc.stdout) if isinstance(exc, subprocess.CalledProcessError) else (str(exc),)
        message = "\n".join(
            stream.decode("utf-8", errors="replace") if isinstance(stream, bytes) else stream
            for stream in streams if isinstance(stream, (str, bytes))
        )
        try:
            response = json.loads(exc.stdout) if isinstance(exc, subprocess.CalledProcessError) and exc.stdout else None
        except (ValueError, UnicodeError):
            response = None
        status = response.get("status") if isinstance(response, dict) else None
        if str(status) == "404" or (status is None and re.search(r"\bHTTP 404\b", message)):
            return None
        raise ReviewProfileValidationError(
            f"failed to fetch {REPOSITORY_REVIEW_PROFILE_PATH} from {repo}@{trusted_ref}: {message}",
            error_code="review_profile_read_error",
        ) from None
    if not isinstance(payload, Mapping) or not payload:
        return None
    if payload.get("type") != "file":
        raise ReviewProfileValidationError(
            f"{REPOSITORY_REVIEW_PROFILE_PATH} on {repo}@{trusted_ref} must be a regular file"
        )
    encoded = payload.get("content")
    if not isinstance(encoded, str):
        raise ReviewProfileValidationError(
            f"{REPOSITORY_REVIEW_PROFILE_PATH} on {repo}@{trusted_ref} is missing file content"
        )
    try:
        raw_bytes = base64.b64decode(encoded)
    except Exception as exc:
        raise ReviewProfileValidationError(
            f"failed to decode {REPOSITORY_REVIEW_PROFILE_PATH}: {exc}",
            error_code="invalid_review_profile_json",
        ) from None
    return parse_repository_review_profile(
        raw_bytes,
        source_ref=trusted_ref,
        repository=repo,
    )


def _read_local_pinned_profile(
    cwd: Path, trusted_ref: str,
) -> tuple[bool, bytes | None]:
    """Return whether an immutable local tree established the profile's contents or absence."""
    from .github_source import _read_git

    if re.fullmatch(r"[0-9a-f]{40}", trusted_ref) is None:
        return False, None
    try:
        raw = _read_git(
            ["ls-tree", "-z", "--full-tree", trusted_ref, "--", ".loopx", REPOSITORY_REVIEW_PROFILE_PATH],
            cwd=cwd,
        ).decode()
        entries = {}
        for item in raw.split("\0"):
            if item:
                fields, path = item.split("\t", 1)
                entries[path] = fields.split()
        parent = entries.get(".loopx")
        if parent is not None and parent[1] != "tree":
            return False, None
        entry = entries.get(REPOSITORY_REVIEW_PROFILE_PATH)
        if entry is None:
            return True, None
        mode, kind, blob = entry
        if kind != "blob" or mode not in {"100644", "100755"}:
            return False, None
        return True, _read_git(["cat-file", "blob", blob], cwd=cwd)
    except (OSError, subprocess.SubprocessError, UnicodeError, ValueError, IndexError):
        return False, None


def attach_base_review_profiles_from_github(
    pull_requests: Sequence[dict[str, Any]],
    *,
    repository: str | None,
    cwd: Path | None = None,
    run_gh_json: Callable[..., Any] | None = None,
) -> None:
    """Attach each trusted Base profile using a matching local tree or GitHub."""
    if not pull_requests:
        return
    from .github_source import _origin_matches_repository, absent_base_profiles, run_gh_json as default_runner

    repo = (repository or "").strip().casefold()
    pending: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in pull_requests:
        if not isinstance(row, dict) or isinstance(row.get("base_review_profile"), Mapping):
            continue
        row_repo = str(row.get("repository") or repository or "").strip()
        trusted_ref = resolve_trusted_base_ref(row)
        if row_repo and trusted_ref:
            pending.setdefault((row_repo.casefold(), trusted_ref), []).append(row)

    checkout = cwd if cwd is not None else Path.cwd()
    # Only unresolved refs need the existing batched GitHub lookup.
    for (key, ref), rows in list(pending.items()):
        try:
            origin_matches = _origin_matches_repository(key, checkout)
        except (OSError, subprocess.SubprocessError, UnicodeError):
            origin_matches = False
        if not origin_matches or ref not in (rows[0].get("baseRefOid"), rows[0].get("base_oid")):
            continue
        proven, raw = _read_local_pinned_profile(checkout, ref)
        if not proven:
            continue
        del pending[key, ref]
        if raw is not None:
            profile = parse_repository_review_profile(
                raw, source_ref=ref, repository=str(rows[0].get("repository") or repository).strip(),
            )
            for row in rows:
                row["base_review_profile"] = profile

    refs = [ref for (key, ref), rows in pending.items() if key == repo
            and ref in (rows[0].get("baseRefOid"), rows[0].get("base_oid"))]
    missing = absent_base_profiles(refs, repository=repo, cwd=cwd, run_gh_json=run_gh_json or default_runner)
    for (key, ref), rows in pending.items():
        if key == repo and ref in missing:
            continue
        row_repo = str(rows[0].get("repository") or repository).strip()
        profile = load_repository_review_profile_from_github(row_repo, ref, cwd=cwd, run_gh_json=run_gh_json)
        if profile is not None:
            for row in rows:
                row["base_review_profile"] = profile


def _revalidate_profile_mapping(
    candidate: Mapping[str, Any],
    *,
    source_ref: str | None = None,
    repository: str | None = None,
) -> dict[str, Any]:
    """Re-validate a raw or previously normalized profile mapping strictly."""
    resolved_source_ref = str(candidate.get("source_ref") or source_ref or "").strip() or None
    resolved_repository = str(candidate.get("repository") or repository or "").strip() or None
    contract_only = (
        {k: v for k, v in candidate.items() if k in _TOP_LEVEL_KEYS}
        if "profile_digest" in candidate
        else candidate
    )
    return parse_repository_review_profile(
        contract_only,
        source_ref=resolved_source_ref,
        repository=resolved_repository,
    )


def resolve_pr_base_review_profile(
    pr: Mapping[str, Any],
    *,
    repository: str | None = None,
    repository_profiles: Mapping[tuple[str | None, str], Mapping[str, Any] | None] | None = None,
) -> dict[str, Any] | None:
    """Resolve the trusted Base-branch review profile for one PR (never from PR head)."""
    effective_repo = str(pr.get("repository") or repository or "").strip() or None
    trusted_ref = resolve_trusted_base_ref(pr)
    raw_inline = pr.get("base_review_profile")
    if isinstance(raw_inline, Mapping):
        return _revalidate_profile_mapping(
            raw_inline,
            source_ref=trusted_ref,
            repository=effective_repo,
        )
    if repository_profiles and trusted_ref:
        for key in (
            (effective_repo, trusted_ref),
            (effective_repo.casefold() if effective_repo else None, trusted_ref),
            (None, trusted_ref),
        ):
            if key in repository_profiles:
                candidate = repository_profiles[key]
                if candidate is None:
                    return None
                return _revalidate_profile_mapping(
                    candidate,
                    source_ref=trusted_ref,
                    repository=effective_repo,
                )
    return None


def area_classification(area: str, profile: Mapping[str, Any] | None = None) -> str:
    """Resolve a built-in or profile-defined area into its semantic review class."""
    if area in BUILTIN_AREA_TO_CLASSIFICATION:
        return BUILTIN_AREA_TO_CLASSIFICATION[area]
    if isinstance(profile, Mapping):
        mapping = profile.get("area_classifications")
        if isinstance(mapping, Mapping):
            resolved = mapping.get(area)
            if isinstance(resolved, str) and resolved in ALLOWED_AREA_CLASSIFICATIONS:
                return resolved
    return "other"


def is_behavior_bearing_areas(
    areas: Sequence[str] | set[str],
    profile: Mapping[str, Any] | None = None,
) -> bool:
    """Return True if any area represents code or behavioral policy changes."""
    return any(
        area_classification(str(area), profile) in {"product_runtime", "behavioral_policy"}
        for area in areas
    )


def _overlay_matches_areas(overlay: Mapping[str, Any], areas: set[str]) -> bool:
    when_areas = overlay.get("when_areas")
    if not isinstance(when_areas, Sequence) or isinstance(when_areas, (str, bytes)) or not when_areas:
        return True
    return bool(areas & {str(a) for a in when_areas})


def apply_repository_profile_to_review_plan(
    *,
    plan: dict[str, Any],
    item: Mapping[str, Any],
    areas: set[str],
) -> dict[str, Any]:
    """Overlay a trusted Base-branch profile onto `pull_request_review_plan_v1`.

    When no Base-branch profile exists and the PR does not touch
    `.loopx/pr-review-profile.json`, returns `plan` completely unchanged.
    """
    raw_profile = item.get("repository_review_profile")
    profile = (
        _revalidate_profile_mapping(raw_profile)
        if isinstance(raw_profile, Mapping)
        else None
    )
    key_files = item.get("key_files")
    file_paths = [
        str(entry.get("path") or "")
        for entry in (key_files if isinstance(key_files, Sequence) and not isinstance(key_files, (str, bytes)) else ())
        if isinstance(entry, Mapping)
    ]
    governance_change = bool(item.get("governance_profile_change")) or pr_touches_review_profile(file_paths)

    if profile is None:
        if governance_change:
            plan["repository_profile"] = {
                "schema_version": REPOSITORY_REVIEW_PROFILE_APPLIED_SCHEMA,
                "status": "absent_on_base_modified_in_pr",
                "profile_path": REPOSITORY_REVIEW_PROFILE_PATH,
                "governance_contract_change": True,
                "disclosure": (
                    f"This PR modifies {REPOSITORY_REVIEW_PROFILE_PATH}, which is not yet on the "
                    "trusted base branch. Unmerged PR head profile changes are never applied during "
                    "review and require explicit governance review disclosure."
                ),
            }
        return plan

    required_evidence: list[str] = list(plan.get("required_evidence_ids") or [])
    result_template = plan.get("result_template")
    template_evidence = (
        dict(result_template.get("evidence") or {})
        if isinstance(result_template, Mapping)
        else {}
    )
    added_contracts: dict[str, dict[str, Any]] = {}
    added_ids: list[str] = []
    guidance_overlays: dict[str, dict[str, Any]] = {}

    for overlay in profile.get("required_evidence_overlays") or []:
        if not isinstance(overlay, Mapping) or not _overlay_matches_areas(overlay, areas):
            continue
        eid = str(overlay["evidence_id"])
        mode = str(overlay["mode"])
        if mode == "add":
            if eid not in required_evidence:
                required_evidence.append(eid)
            template_evidence.setdefault(eid, {"status": "unverified"})
            added_ids.append(eid)
            added_contracts[eid] = {
                "evidence_id": eid,
                "mode": "add",
                **({"title": overlay["title"]} if overlay.get("title") else {}),
                "rule": overlay["rule"],
                "fields": list(overlay.get("fields") or []),
                **(
                    {"verdict_values": list(overlay["verdict_values"])}
                    if overlay.get("verdict_values")
                    else {}
                ),
                **(
                    {"blocking_verdicts": list(overlay["blocking_verdicts"])}
                    if overlay.get("blocking_verdicts")
                    else {}
                ),
            }
        elif mode in {"replace_guidance", "augment_guidance"} and eid in required_evidence:
            guidance_overlays[eid] = {
                "mode": mode,
                **({"title": overlay["title"]} if overlay.get("title") else {}),
                "rule": overlay["rule"],
            }

    validation_guidance = [
        {
            "label": entry["label"],
            "command": entry["command"],
            **({"note": entry["note"]} if entry.get("note") else {}),
        }
        for entry in (profile.get("validation_guidance") or [])
        if isinstance(entry, Mapping) and _overlay_matches_areas(entry, areas)
    ]

    applied_overrides = [
        rule
        for rule in (profile.get("path_area_overrides") or [])
        if isinstance(rule, Mapping) and str(rule.get("area") or "") in areas
    ]

    profile_digest = str(profile["profile_digest"])
    plan["required_evidence_ids"] = required_evidence
    if isinstance(plan.get("target"), dict):
        plan["target"]["review_profile_digest"] = profile_digest
    if isinstance(result_template, dict):
        result_template["evidence"] = template_evidence
        result_template["review_profile_digest"] = profile_digest

    applied_payload: dict[str, Any] = {
        "schema_version": REPOSITORY_REVIEW_PROFILE_APPLIED_SCHEMA,
        "status": "applied",
        "profile_id": profile["profile_id"],
        "profile_revision": profile["profile_revision"],
        "profile_digest": profile_digest,
        "body_marker": REVIEW_PROFILE_DIGEST_MARKER,
        "required_body_line": f"{REVIEW_PROFILE_DIGEST_MARKER} {profile_digest}",
        **({"source_ref": profile["source_ref"]} if profile.get("source_ref") else {}),
        "profile_path": REPOSITORY_REVIEW_PROFILE_PATH,
        "governance_contract_change": governance_change,
        "applied_area_overrides": applied_overrides,
        "added_evidence_ids": added_ids,
        "added_evidence_contracts": added_contracts,
        "guidance_overlays": guidance_overlays,
        "validation_guidance": validation_guidance,
    }
    if governance_change:
        applied_payload["disclosure"] = (
            f"This PR modifies {REPOSITORY_REVIEW_PROFILE_PATH}. Review continues strictly under "
            "the trusted base branch profile above; PR head profile edits cannot weaken active "
            "required evidence slots and require explicit governance review disclosure."
        )
    plan["repository_profile"] = applied_payload
    return plan


def check_profile_review_result(
    *,
    plan: Mapping[str, Any],
    result: Mapping[str, Any],
    evidence: Mapping[str, Any],
    valid_statuses: Sequence[str],
    blockers: list[str],
    errors: list[str],
) -> set[str]:
    """Validate `review_profile_digest` and profile-added required evidence slots.

    Returns the set of custom profile evidence IDs handled here so the caller
    does not try to look them up in the built-in contract requirements map.
    """
    profile_block = plan.get("repository_profile")
    if not isinstance(profile_block, Mapping) or profile_block.get("status") != "applied":
        return set()
    expected_digest = profile_block.get("profile_digest")
    if isinstance(expected_digest, str) and expected_digest:
        observed_digest = result.get("review_profile_digest")
        if observed_digest != expected_digest:
            blockers.append("review_profile_digest:stale_or_missing")
        body_binding = parse_published_review_profile_digest(
            str(result.get("review_body") or "")
        )
        if body_binding.status == "missing":
            errors.append("review_body:review_profile_digest_missing")
        elif body_binding.status == "ambiguous":
            errors.append("review_body:review_profile_digest_ambiguous")
        elif body_binding.status == "invalid":
            errors.append("review_body:review_profile_digest_invalid")
        elif body_binding.digest != expected_digest or (
            isinstance(observed_digest, str)
            and observed_digest
            and body_binding.digest != observed_digest
        ):
            errors.append("review_body:review_profile_digest_mismatch")
    raw_contracts = profile_block.get("added_evidence_contracts")
    if not isinstance(raw_contracts, Mapping):
        return set()
    handled: set[str] = set()
    for eid, contract in raw_contracts.items():
        if not isinstance(eid, str) or not isinstance(contract, Mapping):
            continue
        handled.add(eid)
        row = evidence.get(eid)
        if not isinstance(row, Mapping):
            blockers.append(f"{eid}:missing")
            continue
        status = row.get("status")
        if status != "verified":
            blockers.append(f"{eid}:not_verified")
        if status not in valid_statuses:
            errors.append(f"{eid}:invalid_status")
        detail = {k: v for k, v in row.items() if k not in {"status", "verdict"}}
        if not any(v not in (None, "", [], {}) for v in detail.values()):
            blockers.append(f"{eid}:missing_evidence_detail")
        if status == "verified":
            for field in contract.get("fields") or []:
                val = row.get(field)
                if val is None or (isinstance(val, str) and not val.strip()) or val in ([], {}):
                    blockers.append(f"{eid}:missing_field:{field}")
        verdict_values = contract.get("verdict_values") or []
        if verdict_values:
            verdict = row.get("verdict")
            if verdict not in verdict_values:
                blockers.append(f"{eid}:missing_or_invalid_verdict")
            elif verdict in (contract.get("blocking_verdicts") or []):
                blockers.append(f"{eid}:blocking_verdict:{verdict}")
    return handled


def evaluate_prior_review_profile_status(
    item: Mapping[str, Any],
    *,
    repository: str | None,
    exact_head: str | None,
    prior_review_body: str | None = None,
) -> dict[str, Any] | None:
    """Detect whether the selected exact-head review explicitly binds the active Base-branch profile."""
    profile = item.get("repository_review_profile")
    if not isinstance(profile, Mapping):
        return None
    active_digest = str(profile.get("profile_digest") or "").strip()
    if not active_digest:
        return None
    binding = parse_published_review_profile_digest(str(prior_review_body or ""))
    matches_active = binding.status == "bound" and binding.digest == active_digest
    repo_flag = f" --repo {repository}" if repository else ""
    fresh_cmd = (
        f"loopx --format json pr-review{repo_flag} --target-exact-head {exact_head} "
        f"--fresh-audit-exact-head {exact_head}"
        if exact_head
        else None
    )
    return {
        "schema_version": "pr_review_profile_audit_status_v1",
        "profile_id": profile.get("profile_id"),
        "profile_revision": profile.get("profile_revision"),
        "active_profile_digest": active_digest,
        "observed_profile_digest": binding.digest,
        "observed_profile_binding_status": binding.status,
        "prior_review_matches_profile": matches_active,
        "fresh_audit_recommended": not matches_active,
        **({"fresh_audit_command": fresh_cmd} if fresh_cmd and not matches_active else {}),
    }
