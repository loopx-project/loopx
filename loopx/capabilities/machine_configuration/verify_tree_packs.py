"""Machine-private VerifyTree pack configuration and public-safe mount resolution.

Local filesystem paths live exclusively inside ``~/.loopx/machine/configuration.json``
and are never projected into public inspections, Dashboard updates, Turn context
sources, ``doctor`` summaries, or ``canary premerge`` advisories.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..issue_fix.github_public import _REPO_PATTERN as _REPO_SLUG_RE
from .builtins import build_builtin_machine_configuration_registry
from .contract import MachineConfigurationNamespace
from .store import machine_configuration_store_path, read_machine_configuration

VERIFY_TREE_PACKS_NAMESPACE = "verify_tree_packs"
VERIFY_TREE_PACKS_MACHINE_SCHEMA = "verify_tree_packs_machine_configuration_v0"
VERIFY_TREE_PACKS_TURN_CONTEXT_SCHEMA = "external_verify_tree_packs_context_v0"
VERIFY_TREE_PACKS_HOOK_ID = "verify_tree_packs.turn_context"
VERIFY_TREE_PACKS_CAPABILITY_ID = "verify-tree-packs"
VERIFY_TREE_PACKS_CONTEXT_KIND = "external_verify_tree_packs"

VERIFY_TREE_PACK_ACCESS_MODES: tuple[str, ...] = ("read_only", "read_write_pr")
VERIFY_TREE_PACK_TIERS: tuple[str, ...] = ("L2_private_deep", "L3_held_out")
EXTERNAL_PACK_BINDINGS_RELATIVE_PATH = Path("tests/verify_tree/external_pack_bindings.json")

_MAX_PACKS = 32
_PACK_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_GIT_SHA_RE = re.compile(r"^[0-9a-f]{40,64}$")
_SHA256_HEX_RE = re.compile(r"^(?:sha256:)?([0-9a-f]{64})$")


def _normalize_sha256(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip().lower()
    matched = _SHA256_HEX_RE.fullmatch(cleaned)
    if matched is None:
        return None
    return f"sha256:{matched.group(1)}"


def _normalize_pack_id(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].pack_id must be a string")
    pack_id = value.strip()
    if not pack_id or pack_id in {".", ".."} or not _PACK_ID_RE.fullmatch(pack_id):
        raise ValueError(
            "verify_tree_packs.packs[].pack_id must be a safe identifier without path separators"
        )
    return pack_id


def _normalize_repository_slug(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].repository must be a string")
    repo = value.strip()
    if not _REPO_SLUG_RE.fullmatch(repo):
        raise ValueError(
            "verify_tree_packs.packs[].repository must be an owner/repo slug"
        )
    owner, name = repo.split("/", 1)
    if owner in {".", ".."} or name in {".", ".."}:
        raise ValueError(
            "verify_tree_packs.packs[].repository must be an owner/repo slug"
        )
    return repo


def _normalize_local_path(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].local_path must be a string")
    raw = value.strip()
    if not raw or any(ch in raw for ch in ("\x00", "\n", "\r")):
        raise ValueError(
            "verify_tree_packs.packs[].local_path must be a non-empty single-line path"
        )
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise ValueError(
            "verify_tree_packs.packs[].local_path must be an absolute non-root path"
        )
    normalized = os.path.normpath(raw)
    resolved_check = Path(normalized)
    if resolved_check.parent == resolved_check:
        raise ValueError(
            "verify_tree_packs.packs[].local_path must be an absolute non-root path"
        )
    return normalized


def _normalize_access_mode(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError("verify_tree_packs.packs[].access_mode must be a string")
    mode = value.strip()
    if mode not in VERIFY_TREE_PACK_ACCESS_MODES:
        raise ValueError(
            "verify_tree_packs.packs[].access_mode must be read_only or read_write_pr"
        )
    return mode


def _normalize_tiers(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        raise TypeError("verify_tree_packs.packs[].tiers must be a list of tier names")
    tiers: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            raise TypeError("verify_tree_packs.packs[].tiers entries must be strings")
        tier = item.strip()
        if tier not in VERIFY_TREE_PACK_TIERS:
            raise ValueError(
                "verify_tree_packs.packs[].tiers must be a subset of "
                + ", ".join(VERIFY_TREE_PACK_TIERS)
            )
        if tier in seen:
            raise ValueError(f"verify_tree_packs.packs[].tiers contains duplicate tier: {tier}")
        seen.add(tier)
        tiers.append(tier)
    if not tiers:
        raise ValueError("verify_tree_packs.packs[].tiers must not be empty")
    return tiers


def normalize_verify_tree_packs_machine_configuration(
    raw: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate and normalize the local ``verify_tree_packs`` namespace."""

    unknown = sorted(set(raw) - {"schema_version", "packs"})
    if unknown:
        raise ValueError(
            "verify_tree_packs contains unsupported fields: " + ", ".join(unknown)
        )
    schema_version = str(raw.get("schema_version") or "").strip()
    if schema_version != VERIFY_TREE_PACKS_MACHINE_SCHEMA:
        raise ValueError(
            f"verify_tree_packs must use {VERIFY_TREE_PACKS_MACHINE_SCHEMA}"
        )
    raw_packs = raw.get("packs")
    if not isinstance(raw_packs, (list, tuple)):
        raise TypeError("verify_tree_packs.packs must be a list")
    if len(raw_packs) > _MAX_PACKS:
        raise ValueError(f"verify_tree_packs.packs supports at most {_MAX_PACKS} packs")
    normalized_packs: list[dict[str, Any]] = []
    seen_pack_ids: set[str] = set()
    allowed_pack_fields = {"pack_id", "repository", "local_path", "access_mode", "tiers"}
    for entry in raw_packs:
        if not isinstance(entry, Mapping):
            raise TypeError("verify_tree_packs.packs entries must be JSON objects")
        unknown_pack = sorted(set(entry) - allowed_pack_fields)
        if unknown_pack:
            raise ValueError(
                "verify_tree_packs.packs entry contains unsupported fields: "
                + ", ".join(unknown_pack)
            )
        missing_pack = sorted(allowed_pack_fields - set(entry))
        if missing_pack:
            raise ValueError(
                "verify_tree_packs.packs entry is missing required fields: "
                + ", ".join(missing_pack)
            )
        pack_id = _normalize_pack_id(entry.get("pack_id"))
        if pack_id in seen_pack_ids:
            raise ValueError(f"verify_tree_packs.packs contains duplicate pack_id: {pack_id}")
        seen_pack_ids.add(pack_id)
        normalized_packs.append(
            {
                "pack_id": pack_id,
                "repository": _normalize_repository_slug(entry.get("repository")),
                "local_path": _normalize_local_path(entry.get("local_path")),
                "access_mode": _normalize_access_mode(entry.get("access_mode")),
                "tiers": _normalize_tiers(entry.get("tiers")),
            }
        )
    return {
        "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
        "packs": normalized_packs,
    }


def project_verify_tree_packs_public(value: Mapping[str, Any]) -> dict[str, Any]:
    """Return a public-safe view of ``verify_tree_packs`` with ``local_path`` stripped."""

    normalized = normalize_verify_tree_packs_machine_configuration(value)
    return {
        "schema_version": normalized["schema_version"],
        "packs": [
            {
                "pack_id": pack["pack_id"],
                "repository": pack["repository"],
                "local_path_configured": True,
                "access_mode": pack["access_mode"],
                "tiers": list(pack["tiers"]),
            }
            for pack in normalized["packs"]
        ],
    }


def _apply_verify_tree_packs_public_update(
    current: Mapping[str, Any] | None,
    update: Mapping[str, Any],
) -> dict[str, Any]:
    """Reject Dashboard writes to machine-private pack locators."""

    unknown = sorted(set(update) - {"schema_version"})
    if unknown:
        raise ValueError(
            "verify_tree_packs public update cannot write local-only fields: "
            + ", ".join(unknown)
        )
    if current is not None:
        return normalize_verify_tree_packs_machine_configuration(current)
    schema_version = str(update.get("schema_version") or "").strip()
    if schema_version != VERIFY_TREE_PACKS_MACHINE_SCHEMA:
        raise ValueError(
            f"verify_tree_packs must use {VERIFY_TREE_PACKS_MACHINE_SCHEMA}"
        )
    return {"schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA, "packs": []}


def _apply_verify_tree_packs_local_update(
    current: Mapping[str, Any] | None,
    update: Mapping[str, Any],
) -> dict[str, Any]:
    """Allow the local operator CLI to configure ``verify_tree_packs``."""

    base = (
        normalize_verify_tree_packs_machine_configuration(current)
        if current is not None
        else {"schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA, "packs": []}
    )
    unknown = sorted(set(update) - {"schema_version", "packs"})
    if unknown:
        raise ValueError(
            "verify_tree_packs update contains unsupported fields: " + ", ".join(unknown)
        )
    return normalize_verify_tree_packs_machine_configuration({**base, **dict(update)})


def verify_tree_packs_machine_configuration_namespace() -> MachineConfigurationNamespace:
    """Return the built-in ``verify_tree_packs`` machine-configuration contract."""

    return MachineConfigurationNamespace(
        namespace=VERIFY_TREE_PACKS_NAMESPACE,
        schema_versions=frozenset({VERIFY_TREE_PACKS_MACHINE_SCHEMA}),
        normalize=normalize_verify_tree_packs_machine_configuration,
        project_public=project_verify_tree_packs_public,
        apply_public_update=_apply_verify_tree_packs_public_update,
        local_only_fields=frozenset({"packs"}),
        apply_local_update=_apply_verify_tree_packs_local_update,
        title="External VerifyTree packs",
        description=(
            "Optional local checkouts of external VerifyTree packs for maintainers. "
            "Local filesystem paths stay machine-private inside configuration.json; "
            "public projections and Turn admissions expose only pack status, tiers, "
            "revisions, and contribution rules."
        ),
        documentation={"path": "docs/architecture/rfcs/verify-tree-v0.md"},
        default_configuration={
            "schema_version": VERIFY_TREE_PACKS_MACHINE_SCHEMA,
            "packs": [],
        },
    )


def read_configured_verify_tree_packs(runtime_root: Path) -> list[dict[str, Any]] | None:
    """Read normalized ``verify_tree_packs`` entries without probing unrelated owners."""

    store_path = machine_configuration_store_path(runtime_root)
    if not store_path.is_file() and not store_path.is_symlink():
        return None
    configuration = read_machine_configuration(
        runtime_root,
        registry=build_builtin_machine_configuration_registry(),
        namespace_ids=(VERIFY_TREE_PACKS_NAMESPACE,),
    )
    if configuration is None:
        return None
    raw = configuration.get("namespaces", {}).get(VERIFY_TREE_PACKS_NAMESPACE)
    if raw is None:
        return None
    return [dict(item) for item in raw["packs"]]


def _load_external_pack_bindings(repo_root: Path | None) -> dict[str, dict[str, str | None]]:
    if repo_root is None:
        return {}
    bindings_path = repo_root / EXTERNAL_PACK_BINDINGS_RELATIVE_PATH
    if not bindings_path.is_file():
        return {}
    try:
        payload = json.loads(bindings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}
    if not isinstance(payload, Mapping):
        return {}
    bindings: dict[str, dict[str, str | None]] = {}
    packs_field = payload.get("packs")
    entries: list[tuple[str, Mapping[str, Any]]] = []
    if isinstance(packs_field, list):
        for item in packs_field:
            if isinstance(item, Mapping) and isinstance(item.get("pack_id"), str):
                entries.append((item["pack_id"].strip(), item))
    elif isinstance(packs_field, Mapping):
        for pack_id, item in packs_field.items():
            if isinstance(item, Mapping):
                entries.append((str(pack_id).strip(), item))
    else:
        for pack_id, item in payload.items():
            if isinstance(item, Mapping):
                entries.append((str(pack_id).strip(), item))
    for pack_id, item in entries:
        if not pack_id:
            continue
        raw_rev = item.get("pinned_revision") or item.get("revision") or item.get("git_head")
        pinned_rev = (
            raw_rev.strip().lower()
            if isinstance(raw_rev, str) and _GIT_SHA_RE.fullmatch(raw_rev.strip().lower())
            else None
        )
        manifest_sha = _normalize_sha256(item.get("manifest_sha256"))
        repo_slug = (
            item["repository"].strip()
            if isinstance(item.get("repository"), str) and item["repository"].strip()
            else None
        )
        bindings[pack_id] = {
            "repository": repo_slug,
            "pinned_revision": pinned_rev,
            "manifest_sha256": manifest_sha,
        }
    return bindings


def _resolve_pack_git_head(local_dir: Path) -> str | None:
    if not local_dir.is_dir() or not (local_dir / ".git").exists():
        return None
    try:
        completed = subprocess.run(
            ["git", "-C", str(local_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=2.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    head = completed.stdout.strip().lower()
    return head if _GIT_SHA_RE.fullmatch(head) else None


_MANIFEST_V2_SCHEMA_VERSION = "domain_verify_tree_pack_manifest_v2"
_DISCOVERY_PATTERN_RE = re.compile(r"^[A-Za-z0-9_.*-]+$")
_BARE_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_safe_rel_subpath(raw_path: object) -> str | None:
    if not isinstance(raw_path, str) or not raw_path:
        return None
    norm = raw_path.replace("\\", "/")
    if norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith("/"):
        return None
    parts = norm.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return None
    return norm


def _is_strictly_inside(child_real: Path, parent_real: Path) -> bool:
    return child_real != parent_real and child_real.is_relative_to(parent_real)


def _compile_discovery_pattern(pattern: object) -> re.Pattern[str] | None:
    if (
        not isinstance(pattern, str)
        or not pattern
        or ".." in pattern
        or not pattern.endswith(".py")
        or _DISCOVERY_PATTERN_RE.fullmatch(pattern) is None
    ):
        return None
    escaped = re.sub(r"([.+^${}()|\[\]\\-])", r"\\\1", pattern).replace("*", ".*")
    return re.compile(f"^{escaped}$")


def _sha256_bytes_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _compute_v2_manifest_sha256(
    *,
    pack_dir: Path,
    raw_manifest_sha: str,
    parsed: Mapping[str, Any],
) -> str | None:
    if "suites" in parsed:
        return None
    discovery = parsed.get("suite_discovery")
    if not isinstance(discovery, Mapping):
        return None
    dir_rel = _is_safe_rel_subpath(discovery.get("dir"))
    if dir_rel is None:
        return None
    allow_empty_raw = discovery.get("allow_empty", False)
    if not isinstance(allow_empty_raw, bool):
        return None
    pattern_re = _compile_discovery_pattern(discovery.get("pattern"))
    if pattern_re is None:
        return None

    try:
        pack_dir_real = pack_dir.resolve(strict=True)
        discovery_abs = pack_dir / dir_rel
        discovery_real = discovery_abs.resolve(strict=True)
    except OSError:
        return None
    if not discovery_abs.is_dir() or not _is_strictly_inside(discovery_real, pack_dir_real):
        return None

    suites: list[tuple[str, str]] = []
    helpers: list[tuple[str, str]] = []
    artifacts: list[tuple[str, str]] = []
    visited_dirs: set[Path] = set()
    stack: list[Path] = [discovery_abs]

    while stack:
        cur_dir = stack.pop()
        try:
            cur_real = cur_dir.resolve(strict=True)
        except OSError:
            return None
        if not _is_strictly_inside(cur_real, pack_dir_real):
            return None
        if cur_real in visited_dirs:
            continue
        visited_dirs.add(cur_real)

        try:
            entries = sorted(cur_dir.iterdir(), key=lambda p: p.name)
        except OSError:
            return None
        for entry in entries:
            name = entry.name
            is_sym = entry.is_symlink()
            if not is_sym and entry.is_dir() and (name == "__pycache__" or name.startswith(".")):
                continue
            try:
                entry_real = entry.resolve(strict=True)
            except OSError:
                return None
            if not _is_strictly_inside(entry_real, pack_dir_real):
                return None
            if entry.is_dir():
                if name == "__pycache__" or name.startswith("."):
                    continue
                stack.append(entry)
                continue
            if not entry.is_file():
                return None
            if name.endswith(".py"):
                rel_posix = entry.relative_to(pack_dir).as_posix()
                try:
                    file_sha = _sha256_bytes_file(entry)
                except OSError:
                    return None
                if name.startswith("_"):
                    helpers.append((rel_posix, file_sha))
                elif pattern_re.fullmatch(name) is not None:
                    suites.append((rel_posix, file_sha))
                else:
                    return None

    if not suites and not allow_empty_raw:
        return None

    raw_artifacts = parsed.get("artifacts")
    if raw_artifacts is not None:
        if not isinstance(raw_artifacts, list):
            return None
        seen_artifacts: set[str] = set()
        for entry in raw_artifacts:
            if not isinstance(entry, Mapping):
                return None
            art_rel = _is_safe_rel_subpath(entry.get("path"))
            art_sha = entry.get("sha256")
            if art_rel is None or art_rel in seen_artifacts:
                return None
            seen_artifacts.add(art_rel)
            if not isinstance(art_sha, str) or _BARE_SHA256_RE.fullmatch(art_sha) is None:
                return None
            art_abs = pack_dir / art_rel
            try:
                art_real = art_abs.resolve(strict=True)
            except OSError:
                return None
            if not art_abs.is_file() or not _is_strictly_inside(art_real, pack_dir_real):
                return None
            try:
                actual_art_sha = _sha256_bytes_file(art_abs)
            except OSError:
                return None
            if actual_art_sha != art_sha:
                return None
            artifacts.append((art_rel, actual_art_sha))

    canonical_lines = [
        _MANIFEST_V2_SCHEMA_VERSION,
        f"manifest\t{raw_manifest_sha}",
        *[f"suite\t{rel}\t{sha}" for rel, sha in sorted(suites, key=lambda item: item[0])],
        *[f"helper\t{rel}\t{sha}" for rel, sha in sorted(helpers, key=lambda item: item[0])],
        *[f"artifact\t{rel}\t{sha}" for rel, sha in sorted(artifacts, key=lambda item: item[0])],
    ]
    canonical_bytes = ("\n".join(canonical_lines) + "\n").encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


def _resolve_manifest_sha256(local_dir: Path, pack_id: str) -> str | None:
    manifest_path = local_dir / "packs" / pack_id / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return None
    try:
        manifest_bytes = manifest_path.read_bytes()
        parsed = json.loads(manifest_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, Mapping) or parsed.get("schema_version") != _MANIFEST_V2_SCHEMA_VERSION:
        return None
    if parsed.get("pack_id") != pack_id or not isinstance(parsed.get("tier"), str) or not str(parsed.get("tier")).strip():
        return None
    raw_digest = hashlib.sha256(manifest_bytes).hexdigest()
    v2_digest = _compute_v2_manifest_sha256(
        pack_dir=manifest_path.parent,
        raw_manifest_sha=raw_digest,
        parsed=parsed,
    )
    return f"sha256:{v2_digest}" if v2_digest is not None else None


def _pack_policy_fields(
    *,
    status: str,
    access_mode: str,
    tiers: list[str],
) -> tuple[str, str | None]:
    tiers_text = ",".join(tiers)
    policy_summary = (
        f"{status}; access_mode={access_mode}; tiers={tiers_text}; local_path_redacted"
    )
    if status == "missing_checkout":
        # Non-mounted pack entries must not advertise mounted contribution guidance.
        return policy_summary, None
    if access_mode == "read_write_pr":
        contribution_rule = (
            "Mounted read_write_pr pack: maintainers may open L2/L3 verification "
            "follow-up PRs in this pack repository; local_path stays machine-private."
        )
    else:
        contribution_rule = (
            "Mounted read_only pack: use for local verification only; do not modify "
            "or open PRs against this external pack."
        )
    return policy_summary, contribution_rule


def resolve_verify_tree_pack_statuses(
    runtime_root: Path,
    *,
    repo_root: Path | None = None,
    include_mount_flag: bool = False,
) -> list[dict[str, Any]]:
    """Resolve live mount status for configured VerifyTree packs without exposing ``local_path``."""

    packs = read_configured_verify_tree_packs(runtime_root)
    if not packs:
        return []
    bindings = _load_external_pack_bindings(repo_root)
    resolved: list[dict[str, Any]] = []
    for pack in packs:
        pack_id = str(pack["pack_id"])
        repository = str(pack["repository"])
        access_mode = str(pack["access_mode"])
        tiers = list(pack["tiers"])
        local_dir = Path(str(pack["local_path"]))
        mounted = local_dir.is_dir() and (
            (local_dir / ".git").exists()
            or (local_dir / "packs" / pack_id / "manifest.json").is_file()
        )
        git_head = _resolve_pack_git_head(local_dir) if mounted else None
        manifest_sha = _resolve_manifest_sha256(local_dir, pack_id) if mounted else None
        binding = bindings.get(pack_id)
        binding_repo_ok = (
            binding is None
            or not binding.get("repository")
            or binding.get("repository") == repository
        )
        verified = bool(
            mounted
            and binding is not None
            and binding_repo_ok
            and git_head is not None
            and manifest_sha is not None
            and binding.get("pinned_revision") == git_head
            and binding.get("manifest_sha256") == manifest_sha
        )
        if not mounted:
            status = "missing_checkout"
            pinned_revision = None
            manifest_sha256 = None
        else:
            status = "mounted_verified" if verified else "mounted_unverified"
            pinned_revision = git_head or (binding.get("pinned_revision") if binding else None)
            manifest_sha256 = manifest_sha or (binding.get("manifest_sha256") if binding else None)
        policy_summary, contribution_rule = _pack_policy_fields(
            status=status,
            access_mode=access_mode,
            tiers=tiers,
        )
        summary: dict[str, Any] = {
            "pack_id": pack_id,
            "repository": repository,
            "status": status,
            "access_mode": access_mode,
            "tiers": tiers,
            "pinned_revision": pinned_revision,
            "manifest_sha256": manifest_sha256,
            "policy_summary": policy_summary,
        }
        if contribution_rule is not None:
            summary["contribution_rule"] = contribution_rule
        if include_mount_flag:
            summary["mounted"] = mounted
        resolved.append(summary)
    return resolved


def _resolve_goal_repo_root(registry_path: Path, goal_id: str) -> Path | None:
    from ...agent_registry import load_goal_from_registry
    from ...paths import registry_project_root

    goal = load_goal_from_registry(registry_path, goal_id)
    if not isinstance(goal, Mapping) or not goal.get("repo"):
        return Path.cwd()
    repo = Path(str(goal["repo"])).expanduser()
    if not repo.is_absolute():
        repo = registry_project_root(registry_path) / repo
    return repo if repo.exists() else Path.cwd()


def read_external_verify_tree_packs_turn_context(
    *,
    runtime_root: Path,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Build the public-safe ``external_verify_tree_packs`` Turn context payload."""

    target_repo = repo_root or _resolve_goal_repo_root(registry_path, goal_id)
    packs = resolve_verify_tree_pack_statuses(runtime_root, repo_root=target_repo)
    return {
        "ok": True,
        "status": "read",
        "schema_version": VERIFY_TREE_PACKS_TURN_CONTEXT_SCHEMA,
        "goal_id": goal_id,
        "agent_id": agent_id,
        "packs": packs,
    }


def extend_turn_start_dispatch(
    dispatch: dict[str, Any],
    *,
    runtime_root: Path,
    registry_path: Path,
    goal_id: str,
    agent_id: str | None,
    repo_root: Path | None = None,
) -> dict[str, Any]:
    """Attach ``external_verify_tree_packs`` Turn context only when packs are configured."""

    if not agent_id:
        return dispatch
    store_path = machine_configuration_store_path(runtime_root)
    if not store_path.is_file() and not store_path.is_symlink():
        return dispatch
    try:
        configured = read_configured_verify_tree_packs(runtime_root)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        configured = None
        config_error = True
    else:
        config_error = False
        if not configured:
            return dispatch

    from ...command_invocation import loopx_cli_argv
    from ...control_plane.capability_hooks import (
        TURN_START_HOOK_RESULT_SCHEMA_VERSION,
        TurnStartHookRegistration,
        dispatch_turn_start_hooks,
        merge_turn_start_dispatch,
    )

    snapshot: dict[str, Any] | None = None

    def produce() -> dict[str, Any]:
        nonlocal snapshot
        if config_error:
            return {
                "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
                "hook_id": VERIFY_TREE_PACKS_HOOK_ID,
                "capability_id": VERIFY_TREE_PACKS_CAPABILITY_ID,
                "phase": "turn_start",
                "status": "unavailable",
                "observation_count": 0,
                "agent_read_required": False,
                "external_reads_performed": False,
                "external_writes_performed": False,
                "local_private_state_mutated": False,
                "private_content_returned": False,
                "provider_payload_returned": False,
                "error_code": "verify_tree_packs_configuration_invalid",
            }
        try:
            snapshot = read_external_verify_tree_packs_turn_context(
                runtime_root=runtime_root,
                registry_path=registry_path,
                goal_id=goal_id,
                agent_id=agent_id,
                repo_root=repo_root,
            )
        except (OSError, TypeError, ValueError):
            return {
                "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
                "hook_id": VERIFY_TREE_PACKS_HOOK_ID,
                "capability_id": VERIFY_TREE_PACKS_CAPABILITY_ID,
                "phase": "turn_start",
                "status": "unavailable",
                "observation_count": 0,
                "agent_read_required": False,
                "external_reads_performed": False,
                "external_writes_performed": False,
                "local_private_state_mutated": False,
                "private_content_returned": False,
                "provider_payload_returned": False,
                "error_code": "verify_tree_packs_unavailable",
            }
        packs = snapshot.get("packs") or []
        return {
            "schema_version": TURN_START_HOOK_RESULT_SCHEMA_VERSION,
            "hook_id": VERIFY_TREE_PACKS_HOOK_ID,
            "capability_id": VERIFY_TREE_PACKS_CAPABILITY_ID,
            "phase": "turn_start",
            "status": "observed" if packs else "empty",
            "observation_count": len(packs),
            "agent_read_required": bool(packs),
            "external_reads_performed": False,
            "external_writes_performed": False,
            "local_private_state_mutated": False,
            "private_content_returned": False,
            "provider_payload_returned": False,
            "error_code": None,
        }

    command = shlex.join(
        [
            *loopx_cli_argv(),
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "machine-config",
            "inspect",
            "--format",
            "json",
        ]
    )
    hook = TurnStartHookRegistration(
        hook_id=VERIFY_TREE_PACKS_HOOK_ID,
        capability_id=VERIFY_TREE_PACKS_CAPABILITY_ID,
        requested_read_scope=("machine_configuration",),
        requested_write_scope=(),
        producer=produce,
        context_reader=lambda: (
            dict(snapshot)
            if snapshot is not None
            else {"ok": False, "error": "verify_tree_packs_snapshot_missing"}
        ),
        required_read={
            "kind": VERIFY_TREE_PACKS_CONTEXT_KIND,
            "command": command,
            "reason": (
                "Inspect mounted external VerifyTree pack status and contribution policy "
                "before work. Local paths stay private; packs grant no Goal or merge authority."
            ),
            "ordering": "before_work",
        },
    )
    extra = dispatch_turn_start_hooks((hook,))
    return merge_turn_start_dispatch(dispatch, extra, include_contexts=True)


def collect_verify_tree_pack_doctor_diagnostics(
    runtime_root: Path,
    *,
    repo_root: Path | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    """Return a non-failing doctor check and optional public-safe pack summaries."""

    try:
        packs = resolve_verify_tree_pack_statuses(runtime_root, repo_root=repo_root)
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return (
            {
                "id": "verify_tree_packs",
                "required": False,
                "ok": False,
                "applicable": True,
                "detail": "unavailable: verify_tree_packs configuration is unreadable or invalid",
            },
            None,
        )
    if not packs:
        return (
            {
                "id": "verify_tree_packs",
                "required": False,
                "ok": True,
                "applicable": False,
                "detail": "skipped_unmounted_public_contributor",
            },
            None,
        )
    verified = sum(1 for item in packs if item.get("status") == "mounted_verified")
    unverified = sum(1 for item in packs if item.get("status") == "mounted_unverified")
    missing = sum(1 for item in packs if item.get("status") == "missing_checkout")
    detail = f"configured={len(packs)}, mounted_verified={verified}, mounted_unverified={unverified}"
    if missing:
        detail = f"{detail}, missing_checkout={missing}"
    return (
        {
            "id": "verify_tree_packs",
            "required": False,
            "ok": True,
            "applicable": True,
            "detail": detail,
        },
        packs,
    )


def _safe_suite_relpath(raw_path: object) -> str | None:
    if not isinstance(raw_path, str):
        return None
    norm = raw_path.strip().replace("\\", "/").lstrip("./")
    if not norm or norm.startswith("/") or ".." in norm.split("/"):
        return None
    return norm


def _read_pack_manifest_tree(
    local_dir: Path,
    pack_id: str,
) -> tuple[str | None, list[dict[str, Any]], int]:
    """Read public-safe pack->suite metadata from a mounted pack manifest without leaking local_dir."""
    manifest_path = local_dir / "packs" / pack_id / "manifest.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return None, [], 0
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return None, [], 0
    if not isinstance(manifest, Mapping):
        return None, [], 0
    description = (
        str(manifest["description"]).strip()[:240]
        if isinstance(manifest.get("description"), str) and manifest["description"].strip()
        else None
    )
    raw_suites = manifest.get("suites")
    if not isinstance(raw_suites, list):
        return description, [], 0
    suites: list[dict[str, Any]] = []
    verified_count = 0
    pack_root = local_dir / "packs" / pack_id
    for item in raw_suites[:128]:
        if not isinstance(item, Mapping):
            continue
        suite_id = str(item.get("id") or "").strip()
        rel = _safe_suite_relpath(item.get("path"))
        if not suite_id and not rel:
            continue
        if not suite_id:
            suite_id = Path(rel or "suite").stem
        domain = str(item.get("domain") or "general").strip()[:64] or "general"
        declared_sha = str(item.get("sha256") or "").strip().lower()
        lines = item.get("lines") if isinstance(item.get("lines"), int) and item.get("lines", 0) >= 0 else None
        sha_verified = False
        if rel is not None:
            suite_file = pack_root / rel
            if suite_file.is_file() and not suite_file.is_symlink():
                try:
                    actual_sha = hashlib.sha256(suite_file.read_bytes()).hexdigest()
                    sha_verified = bool(declared_sha and actual_sha == declared_sha) or not declared_sha
                except OSError:
                    sha_verified = False
        if sha_verified:
            verified_count += 1
        suites.append(
            {
                "id": suite_id[:128],
                "domain": domain,
                "path": rel or f"suites/{suite_id}.py",
                "sha256_short": declared_sha[:12] if len(declared_sha) >= 12 else None,
                "lines": lines,
                "sha256_verified": sha_verified,
            }
        )
    return description, suites, verified_count


def _build_public_repo_verify_tree(repo_root: Path | None) -> dict[str, Any] | None:
    """Summarize public L0/L1 VerifyTree leaves from the core checkout without absolute paths."""
    if repo_root is None or not repo_root.is_dir():
        return None
    vt_dir = repo_root / "tests" / "verify_tree"
    candidates: list[tuple[str, str, Path]] = []
    release_inv = repo_root / "tests" / "control_plane" / "test_verify_tree_release_invariants.py"
    if release_inv.is_file():
        candidates.append(
            (
                "release_invariants_file_sqlite",
                "control_plane",
                release_inv,
            )
        )
    if vt_dir.is_dir():
        for py in sorted(vt_dir.glob("test_*.py")):
            if py.is_file() and not py.is_symlink():
                stem = py.stem.removeprefix("test_nextgen_").removesuffix("_tree")
                candidates.append((stem, "portable_cli", py))
    if not candidates:
        return None
    suites: list[dict[str, Any]] = []
    for sid, domain, fpath in candidates:
        rel = fpath.relative_to(repo_root).as_posix()
        try:
            raw_bytes = fpath.read_bytes()
            sha_short = hashlib.sha256(raw_bytes).hexdigest()[:12]
            line_count = raw_bytes.count(b"\n") + 1
        except OSError:
            sha_short = None
            line_count = None
        suites.append(
            {
                "id": sid,
                "domain": domain,
                "path": rel,
                "sha256_short": sha_short,
                "lines": line_count,
                "sha256_verified": sha_short is not None,
            }
        )
    return {
        "pack_id": "loopx-self-host",
        "tier": "L0_L1_public",
        "suites": suites,
        "suite_count": len(suites),
        "verified_suite_count": sum(1 for s in suites if s["sha256_verified"]),
    }


def build_mounted_verify_tree_explorer(
    runtime_root: Path,
    *,
    repo_root: Path | None = None,
    acceptance_contract: Mapping[str, Any] | None = None,
    include_local_suites: bool = False,
) -> dict[str, Any]:
    """Build a unified Public L0/L1 + Mounted Private L2/L3 tree projection.

    Never serializes ``local_path`` or suite source contents. Suite manifests are
    included only when ``include_local_suites=True`` (loopback local Owner transport).
    """
    bound_gates: dict[str, dict[str, str]] = {}
    if isinstance(acceptance_contract, Mapping):
        raw_tree = acceptance_contract.get("acceptance_tree")
        if isinstance(raw_tree, Mapping) and isinstance(raw_tree.get("gates"), list):
            for gate in raw_tree["gates"]:
                if isinstance(gate, Mapping) and isinstance(gate.get("external_pack_id"), str):
                    ext_id = gate["external_pack_id"].strip()
                    if ext_id:
                        bound_gates[ext_id] = {
                            "gate_id": str(gate.get("id") or ""),
                            "verdict": str(gate.get("verdict") or "unverified"),
                        }

    public_pack = _build_public_repo_verify_tree(repo_root)
    configured = read_configured_verify_tree_packs(runtime_root) or []
    statuses_by_id = {
        str(row["pack_id"]): row
        for row in resolve_verify_tree_pack_statuses(runtime_root, repo_root=repo_root)
    }
    external_packs: list[dict[str, Any]] = []
    seen_pack_ids: set[str] = set()
    mounted_repos: list[tuple[Path, str, str]] = []

    for entry in configured:
        pack_id = str(entry["pack_id"])
        seen_pack_ids.add(pack_id)
        local_dir = Path(str(entry["local_path"]))
        repository = str(entry["repository"])
        access_mode = str(entry["access_mode"])
        status_row = statuses_by_id.get(pack_id, {})
        mount_status = str(status_row.get("status") or "missing_checkout")
        if mount_status != "missing_checkout":
            mounted_repos.append((local_dir, repository, access_mode))
        desc, suites, verified_suites = (
            _read_pack_manifest_tree(local_dir, pack_id)
            if include_local_suites and mount_status != "missing_checkout"
            else (None, [], 0)
        )
        bound = bound_gates.get(pack_id)
        external_packs.append(
            {
                "pack_id": pack_id,
                "repository": repository,
                "tiers": list(entry["tiers"]),
                "access_mode": access_mode,
                "mount_status": mount_status,
                "git_head": status_row.get("pinned_revision"),
                "manifest_sha256": status_row.get("manifest_sha256"),
                "description": desc,
                "suite_count": len(suites),
                "verified_suite_count": verified_suites,
                "bound_gate_id": bound["gate_id"] if bound else None,
                "bound_gate_verdict": bound["verdict"] if bound else None,
                "suites": suites,
                "local_path_redacted": True,
            }
        )

    # Also surface any sibling packs inside an already-mounted private VerifyTree repository
    # (e.g., `loopx-held-out-bench`) so the local Owner Workbench shows the complete private tree.
    if include_local_suites:
        seen_dirs: set[Path] = set()
        for local_dir, repository, access_mode in mounted_repos:
            if local_dir in seen_dirs:
                continue
            seen_dirs.add(local_dir)
            packs_dir = local_dir / "packs"
            if not packs_dir.is_dir():
                continue
            git_head = _resolve_pack_git_head(local_dir)
            for manifest_file in sorted(packs_dir.glob("*/manifest.json")):
                sibling_id = manifest_file.parent.name
                if sibling_id in seen_pack_ids or not _PACK_ID_RE.fullmatch(sibling_id):
                    continue
                seen_pack_ids.add(sibling_id)
                desc, suites, verified_suites = _read_pack_manifest_tree(local_dir, sibling_id)
                try:
                    raw_m = json.loads(manifest_file.read_text(encoding="utf-8"))
                    raw_tier = str(raw_m.get("tier") or "L3_held_out").strip()
                except (OSError, json.JSONDecodeError, ValueError):
                    raw_tier = "L3_held_out"
                tiers = [raw_tier] if raw_tier in VERIFY_TREE_PACK_TIERS else ["L3_held_out"]
                bound = bound_gates.get(sibling_id)
                external_packs.append(
                    {
                        "pack_id": sibling_id,
                        "repository": repository,
                        "tiers": tiers,
                        "access_mode": access_mode,
                        "mount_status": "available_in_mounted_repo",
                        "git_head": git_head,
                        "manifest_sha256": _resolve_manifest_sha256(local_dir, sibling_id),
                        "description": desc,
                        "suite_count": len(suites),
                        "verified_suite_count": verified_suites,
                        "bound_gate_id": bound["gate_id"] if bound else None,
                        "bound_gate_verdict": bound["verdict"] if bound else None,
                        "suites": suites,
                        "local_path_redacted": True,
                    }
                )

    return {
        "schema_version": "mounted_verify_tree_explorer_v0",
        "public_pack": public_pack,
        "external_packs": external_packs,
        "total_external_packs": len(external_packs),
        "total_external_suites": sum(int(p["suite_count"]) for p in external_packs),
        "unbound_external_pack_ids": [
            str(p["pack_id"])
            for p in external_packs
            if p["mount_status"] != "missing_checkout" and not p["bound_gate_id"]
        ],
    }


def bind_mounted_verify_tree_packs_to_goal(
    *,
    registry_path: Path,
    runtime_root: Path,
    goal_id: str,
    expected_provider_revision: str,
    operation_id: str,
) -> dict[str, Any]:
    """Bind all mounted external L2/L3 VerifyTree packs as Tier-3 GateNodes on the Goal's AcceptanceTree."""
    from ...control_plane.goals.acceptance import (
        goal_acceptance_route,
        inspect_goal_acceptance,
        load_goal_from_registry,
        mutate_goal_acceptance_tree,
        public_goal_acceptance,
    )

    route = goal_acceptance_route(registry_path, goal_id, str(runtime_root))
    goal = load_goal_from_registry(route["registry_path"], goal_id) or {}
    repo_val = goal.get("repo") or goal.get("project")
    repo_root = Path(str(repo_val)) if isinstance(repo_val, str) and repo_val.strip() else None
    basis = inspect_goal_acceptance(**route)
    contract = basis.get("goal_acceptance_contract")
    explorer = build_mounted_verify_tree_explorer(
        runtime_root,
        repo_root=repo_root,
        acceptance_contract=contract if isinstance(contract, Mapping) else None,
        include_local_suites=True,
    )
    mounted_packs = [
        p for p in explorer["external_packs"] if p["mount_status"] != "missing_checkout"
    ]
    if not mounted_packs:
        raise ValueError("No mounted external VerifyTree packs are configured on this machine")

    has_tree = isinstance(contract, Mapping) and isinstance(contract.get("acceptance_tree"), Mapping)
    new_gates = [
        {
            "id": f"gate.pack.{str(p['pack_id']).replace('-', '_')}",
            "title": f"External {','.join(p['tiers'])} VerifyTree pack ({p['pack_id']})",
            "tier": "owner_gated",
            "external_pack_id": str(p["pack_id"]),
        }
        for p in mounted_packs
        if not p["bound_gate_id"]
    ]
    if not has_tree:
        boot_gates = [
            {
                "id": "gate.public.l0_l1",
                "title": "Public L0/L1 repository VerifyTree contract suites pass",
                "tier": "default_on",
            },
            *new_gates,
        ]
        result = public_goal_acceptance(
            mutate_goal_acceptance_tree(
                **route,
                tree_operation="bootstrap",
                document={"gates": boot_gates},
                expected_provider_revision=expected_provider_revision,
                operation_id=operation_id,
                execute=True,
            )
        )
    elif new_gates:
        result = public_goal_acceptance(
            mutate_goal_acceptance_tree(
                **route,
                tree_operation="evolve",
                document={"append_gates": new_gates},
                expected_provider_revision=expected_provider_revision,
                operation_id=operation_id,
                execute=True,
            )
        )
    else:
        result = public_goal_acceptance(basis)

    updated_contract = result.get("goal_acceptance_contract")
    result["mounted_verify_tree"] = build_mounted_verify_tree_explorer(
        runtime_root,
        repo_root=repo_root,
        acceptance_contract=updated_contract if isinstance(updated_contract, Mapping) else None,
        include_local_suites=True,
    )
    return result


class VerifyTreePacksAcceptanceHttpMixin:
    """Capability-layer HTTP extension for ``GoalAcceptanceRequestMixin``."""

    server: Any

    def _inspect_mounted_verify_tree(
        self, *, runtime_root: Path, repo_root: Path | None, acceptance_contract: Any
    ) -> dict[str, Any] | None:
        explorer = build_mounted_verify_tree_explorer(
            runtime_root,
            repo_root=repo_root,
            acceptance_contract=acceptance_contract if isinstance(acceptance_contract, Mapping) else None,
            include_local_suites=True,
        )
        return explorer if (explorer["external_packs"] or explorer["public_pack"]) else None

    def _dispatch_capability_acceptance_action(
        self, *, action: str, goal_id: str, revision: str, body: dict[str, Any]
    ) -> dict[str, Any] | None:
        if action == "bind-mounted-packs":
            op_id = body.get("operation_id")
            if not isinstance(op_id, str) or not op_id:
                raise ValueError("bind-mounted-packs requires operation_id")
            return bind_mounted_verify_tree_packs_to_goal(
                registry_path=self.server.registry_path,
                runtime_root=self.server.runtime_root,
                goal_id=goal_id,
                expected_provider_revision=revision,
                operation_id=op_id,
            )
        return None


__all__ = [
    "EXTERNAL_PACK_BINDINGS_RELATIVE_PATH",
    "VerifyTreePacksAcceptanceHttpMixin",
    "VERIFY_TREE_PACKS_CAPABILITY_ID",
    "VERIFY_TREE_PACKS_CONTEXT_KIND",
    "VERIFY_TREE_PACKS_HOOK_ID",
    "VERIFY_TREE_PACKS_MACHINE_SCHEMA",
    "VERIFY_TREE_PACKS_NAMESPACE",
    "VERIFY_TREE_PACKS_TURN_CONTEXT_SCHEMA",
    "VERIFY_TREE_PACK_ACCESS_MODES",
    "VERIFY_TREE_PACK_TIERS",
    "bind_mounted_verify_tree_packs_to_goal",
    "build_mounted_verify_tree_explorer",
    "collect_verify_tree_pack_doctor_diagnostics",
    "extend_turn_start_dispatch",
    "normalize_verify_tree_packs_machine_configuration",
    "project_verify_tree_packs_public",
    "read_configured_verify_tree_packs",
    "read_external_verify_tree_packs_turn_context",
    "resolve_verify_tree_pack_statuses",
    "verify_tree_packs_machine_configuration_namespace",
]
