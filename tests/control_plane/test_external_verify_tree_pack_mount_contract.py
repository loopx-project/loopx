"""Black-box contract tests for optional private VerifyTree pack bindings.

Verifies that:
1. Default public ``external_pack_bindings.json`` omits daily-churn
   ``pinned_revision`` and ``manifest_sha256`` pins so private-repo iteration
   never breaks public drift checks.
2. Ordinary contributors without ``LOOPX_PRIVATE_VERIFY_TREES_DIR`` resolve
   ``external_pack_bindings.json`` cleanly with typed status
   ``skipped_unmounted_public_contributor`` (neither erroring nor faking
   ``passed``).
3. Mounted unpinned checkouts verify as ``mounted_verified`` when git HEAD,
   manifest JSON/metadata, and declared suite files/checksums are valid (while
   failing closed on corrupt/empty/missing manifest or suites), reporting
   observed revision and manifest digest for provenance.
4. Mounted explicitly pinned checkouts (setting ``pinned_revision`` and/or
   ``manifest_sha256``) enforce exact fail-closed git revision and manifest
   SHA-256 verification.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

BINDINGS_PATH = Path(__file__).resolve().parents[1] / "verify_tree" / "external_pack_bindings.json"
EXPECTED_SCHEMA_VERSION = "external_verify_tree_pack_bindings_v0"
EXPECTED_MOUNT_ENV_VAR = "LOOPX_PRIVATE_VERIFY_TREES_DIR"
_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class VerifyTreePackMountError(RuntimeError):
    """Typed fail-closed error raised when a mounted pack fails verification."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PackResolution:
    """Typed resolution outcome for an optional external VerifyTree pack."""

    pack_id: str
    repository: str
    tier: str
    status: str
    mounted: bool
    passed: bool
    pinned_revision: str | None = None
    manifest_sha256: str | None = None
    resolved_revision: str | None = None
    resolved_manifest_sha256: str | None = None
    suite_count: int | None = None


def _load_bindings(bindings_path: Path = BINDINGS_PATH) -> dict[str, Any]:
    data = json.loads(bindings_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise VerifyTreePackMountError("invalid_bindings", "bindings root must be a JSON object")
    if data.get("schema_version") != EXPECTED_SCHEMA_VERSION:
        raise VerifyTreePackMountError(
            "invalid_schema_version",
            f"expected {EXPECTED_SCHEMA_VERSION!r}, got {data.get('schema_version')!r}",
        )
    packs = data.get("packs")
    if not isinstance(packs, list) or not packs:
        raise VerifyTreePackMountError("invalid_packs", "bindings must declare at least one pack")
    return data


def _git_head_revision(repo_dir: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or f"exit={proc.returncode}"
        raise VerifyTreePackMountError("not_a_git_checkout", f"git rev-parse HEAD failed: {detail}")
    head_sha = proc.stdout.strip().lower()
    if not _SHA1_RE.match(head_sha):
        raise VerifyTreePackMountError("invalid_git_head", f"unexpected git HEAD output: {head_sha!r}")
    return head_sha


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


_V2_SCHEMA_VERSION = "domain_verify_tree_pack_manifest_v2"
_DISCOVERY_PATTERN_RE = re.compile(r"^[A-Za-z0-9_.*-]+$")


def _is_safe_rel_subpath(raw_path: object) -> str | None:
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    norm = raw_path.strip().replace("\\", "/")
    if norm.startswith("./"):
        norm = norm[2:]
    if not norm or norm.startswith("/"):
        return None
    if any(part in {"", ".", ".."} for part in norm.split("/")):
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


def _validate_v2_manifest_payload(
    manifest_path: Path,
    parsed: dict[str, Any],
    *,
    raw_manifest_sha256: str,
) -> tuple[int, str]:
    if "suites" in parsed:
        raise VerifyTreePackMountError(
            "manifest_suites_invalid",
            "v2 manifest must not declare a suites list",
        )
    discovery = parsed.get("suite_discovery")
    if not isinstance(discovery, dict):
        raise VerifyTreePackMountError(
            "manifest_suites_invalid",
            "v2 manifest must declare a suite_discovery object",
        )
    dir_rel = _is_safe_rel_subpath(discovery.get("dir"))
    if dir_rel is None:
        raise VerifyTreePackMountError(
            "manifest_suite_invalid",
            f"invalid suite_discovery.dir: {discovery.get('dir')!r}",
        )
    allow_empty_raw = discovery.get("allow_empty", False)
    if not isinstance(allow_empty_raw, bool):
        raise VerifyTreePackMountError(
            "manifest_suites_invalid",
            "suite_discovery.allow_empty must be a boolean",
        )
    pattern_re = _compile_discovery_pattern(discovery.get("pattern"))
    if pattern_re is None:
        raise VerifyTreePackMountError(
            "manifest_suite_invalid",
            f"invalid suite_discovery.pattern: {discovery.get('pattern')!r}",
        )

    pack_dir = manifest_path.parent
    pack_dir_real = pack_dir.resolve()
    discovery_abs = pack_dir / dir_rel
    try:
        discovery_real = discovery_abs.resolve(strict=True)
    except OSError as exc:
        raise VerifyTreePackMountError(
            "manifest_suite_missing",
            f"discovery directory unreadable or missing: {dir_rel!r}",
        ) from exc
    if not discovery_abs.is_dir() or not _is_strictly_inside(discovery_real, pack_dir_real):
        raise VerifyTreePackMountError(
            "manifest_suite_invalid",
            f"discovery directory missing or escapes pack boundary: {dir_rel!r}",
        )

    suites: list[tuple[str, str]] = []
    helpers: list[tuple[str, str]] = []
    artifacts: list[tuple[str, str]] = []
    visited_dirs: set[Path] = set()
    stack: list[Path] = [discovery_abs]

    while stack:
        cur_dir = stack.pop()
        try:
            cur_real = cur_dir.resolve(strict=True)
        except OSError as exc:
            raise VerifyTreePackMountError(
                "manifest_suite_invalid",
                f"unreadable directory in v2 discovery: {exc}",
            ) from exc
        if not _is_strictly_inside(cur_real, pack_dir_real):
            raise VerifyTreePackMountError(
                "manifest_suite_invalid",
                "v2 discovery directory escapes pack boundary",
            )
        if cur_real in visited_dirs:
            continue
        visited_dirs.add(cur_real)

        for entry in sorted(cur_dir.iterdir(), key=lambda p: p.name):
            name = entry.name
            is_sym = entry.is_symlink()
            if not is_sym and entry.is_dir() and (name == "__pycache__" or name.startswith(".")):
                continue
            try:
                entry_real = entry.resolve(strict=True)
            except OSError as exc:
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"broken or unreadable entry in discovery dir: {entry.relative_to(pack_dir).as_posix()!r}",
                ) from exc
            if not _is_strictly_inside(entry_real, pack_dir_real):
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"entry escapes pack directory: {entry.relative_to(pack_dir).as_posix()!r}",
                )
            if entry.is_dir():
                if name == "__pycache__" or name.startswith("."):
                    continue
                stack.append(entry)
                continue
            if not entry.is_file():
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"non-regular file in discovery dir: {entry.relative_to(pack_dir).as_posix()!r}",
                )
            if name.endswith(".py"):
                rel_posix = entry.relative_to(pack_dir).as_posix()
                file_sha = _sha256_file(entry)
                if name.startswith("_"):
                    helpers.append((rel_posix, file_sha))
                elif pattern_re.fullmatch(name) is not None:
                    suites.append((rel_posix, file_sha))
                else:
                    raise VerifyTreePackMountError(
                        "manifest_suite_invalid",
                        f"unmatched python file in v2 discovery dir: {rel_posix!r}",
                    )

    if not suites and not allow_empty_raw:
        raise VerifyTreePackMountError(
            "manifest_suites_invalid",
            f"v2 discovery dir {dir_rel!r} discovered zero suites",
        )

    raw_artifacts = parsed.get("artifacts")
    if raw_artifacts is not None:
        if not isinstance(raw_artifacts, list):
            raise VerifyTreePackMountError(
                "manifest_suite_invalid",
                "v2 manifest artifacts must be a list when present",
            )
        seen_artifacts: set[str] = set()
        for raw_art in raw_artifacts:
            if not isinstance(raw_art, dict):
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    "v2 manifest artifact entry must be a JSON object",
                )
            art_rel = _is_safe_rel_subpath(raw_art.get("path"))
            art_sha = raw_art.get("sha256")
            if art_rel is None or art_rel in seen_artifacts:
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"invalid or duplicate artifact path: {raw_art.get('path')!r}",
                )
            seen_artifacts.add(art_rel)
            if not isinstance(art_sha, str) or not _SHA256_RE.match(art_sha):
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"invalid artifact sha256 for {art_rel!r}",
                )
            art_abs = pack_dir / art_rel
            try:
                art_real = art_abs.resolve(strict=True)
            except OSError as exc:
                raise VerifyTreePackMountError(
                    "manifest_suite_missing",
                    f"declared artifact missing or unreadable: {art_rel!r}",
                ) from exc
            if not art_abs.is_file() or not _is_strictly_inside(art_real, pack_dir_real):
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"artifact escapes pack directory or is not a file: {art_rel!r}",
                )
            actual_art_sha = _sha256_file(art_abs)
            if actual_art_sha != art_sha:
                raise VerifyTreePackMountError(
                    "manifest_suite_sha256_mismatch",
                    f"artifact {art_rel!r} sha256 {actual_art_sha} != {art_sha}",
                )
            artifacts.append((art_rel, actual_art_sha))

    canonical_lines = [
        _V2_SCHEMA_VERSION,
        f"manifest\t{raw_manifest_sha256}",
        *[f"suite\t{rel}\t{sha}" for rel, sha in sorted(suites, key=lambda item: item[0])],
        *[f"helper\t{rel}\t{sha}" for rel, sha in sorted(helpers, key=lambda item: item[0])],
        *[f"artifact\t{rel}\t{sha}" for rel, sha in sorted(artifacts, key=lambda item: item[0])],
    ]
    canonical_digest = hashlib.sha256(
        ("\n".join(canonical_lines) + "\n").encode("utf-8")
    ).hexdigest()
    return len(suites), canonical_digest


def _validate_manifest_payload(
    manifest_path: Path,
    *,
    expected_pack_id: str,
    expected_tier: str,
) -> tuple[int, str]:
    try:
        parsed = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise VerifyTreePackMountError(
            "invalid_manifest_json",
            f"manifest is not valid JSON: {exc}",
        ) from exc

    if not isinstance(parsed, dict):
        raise VerifyTreePackMountError(
            "invalid_manifest_json",
            "manifest root must be a JSON object",
        )
    if parsed.get("pack_id") != expected_pack_id or parsed.get("tier") != expected_tier:
        raise VerifyTreePackMountError(
            "manifest_metadata_mismatch",
            f"manifest metadata ({parsed.get('pack_id')!r}/{parsed.get('tier')!r}) "
            f"!= binding ({expected_pack_id!r}/{expected_tier!r})",
        )
    raw_manifest_sha256 = _sha256_file(manifest_path)
    if parsed.get("schema_version") == _V2_SCHEMA_VERSION:
        return _validate_v2_manifest_payload(
            manifest_path,
            parsed,
            raw_manifest_sha256=raw_manifest_sha256,
        )
    suites = parsed.get("suites")
    if not isinstance(suites, list) or not suites:
        raise VerifyTreePackMountError(
            "manifest_suites_invalid",
            "manifest must declare a non-empty suites list",
        )

    pack_dir_resolved = manifest_path.parent.resolve()
    for raw_suite in suites:
        if not isinstance(raw_suite, dict):
            raise VerifyTreePackMountError(
                "manifest_suite_invalid",
                "manifest suite entry must be a JSON object",
            )
        suite_relpath = raw_suite.get("path")
        if not isinstance(suite_relpath, str) or not suite_relpath.strip():
            raise VerifyTreePackMountError(
                "manifest_suite_invalid",
                f"invalid suite path: {suite_relpath!r}",
            )
        suite_path = (pack_dir_resolved / suite_relpath).resolve()
        if pack_dir_resolved not in suite_path.parents:
            raise VerifyTreePackMountError(
                "manifest_suite_invalid",
                f"suite path escapes pack directory: {suite_relpath!r}",
            )
        if not suite_path.is_file():
            raise VerifyTreePackMountError(
                "manifest_suite_missing",
                f"declared suite file missing: {suite_relpath!r}",
            )
        declared_sha = raw_suite.get("sha256")
        if declared_sha is not None:
            if not isinstance(declared_sha, str) or not _SHA256_RE.match(declared_sha):
                raise VerifyTreePackMountError(
                    "manifest_suite_invalid",
                    f"invalid suite sha256 for {suite_relpath!r}",
                )
            actual_suite_sha = _sha256_file(suite_path)
            if actual_suite_sha != declared_sha:
                raise VerifyTreePackMountError(
                    "manifest_suite_sha256_mismatch",
                    f"suite {suite_relpath!r} sha256 {actual_suite_sha} != {declared_sha}",
                )
    return len(suites), raw_manifest_sha256


def resolve_pack_binding(
    pack_entry: dict[str, Any],
    *,
    env: dict[str, str] | os._Environ[str] | None = None,
) -> PackResolution:
    """Resolve and verify an external VerifyTree pack binding from environment."""
    source_env = os.environ if env is None else env
    mount_env_var = str(pack_entry.get("mount_env_var") or EXPECTED_MOUNT_ENV_VAR)
    pack_id = str(pack_entry["pack_id"])
    repository = str(pack_entry["repository"])
    tier = str(pack_entry["tier"])
    manifest_relpath = str(pack_entry["manifest_relpath"])

    raw_pinned_revision = pack_entry.get("pinned_revision")
    pinned_revision = None if raw_pinned_revision is None else str(raw_pinned_revision).lower()
    raw_manifest_sha256 = pack_entry.get("manifest_sha256")
    expected_manifest_sha256 = (
        None if raw_manifest_sha256 is None else str(raw_manifest_sha256).lower()
    )

    if pinned_revision is not None and not _SHA1_RE.match(pinned_revision):
        raise VerifyTreePackMountError(
            "invalid_pinned_revision",
            f"invalid pinned_revision: {pinned_revision!r}",
        )
    if expected_manifest_sha256 is not None and not _SHA256_RE.match(expected_manifest_sha256):
        raise VerifyTreePackMountError(
            "invalid_manifest_sha256",
            f"invalid manifest_sha256: {expected_manifest_sha256!r}",
        )

    mount_raw = source_env.get(mount_env_var, "").strip()
    if not mount_raw:
        return PackResolution(
            pack_id=pack_id,
            repository=repository,
            tier=tier,
            status="skipped_unmounted_public_contributor",
            mounted=False,
            passed=False,
            pinned_revision=pinned_revision,
            manifest_sha256=expected_manifest_sha256,
        )

    mount_dir = Path(mount_raw)
    if not mount_dir.is_dir():
        raise VerifyTreePackMountError(
            "mount_dir_missing",
            f"{mount_env_var} does not point to an existing directory",
        )

    head_sha = _git_head_revision(mount_dir)
    if pinned_revision is not None and head_sha != pinned_revision:
        raise VerifyTreePackMountError(
            "pinned_revision_mismatch",
            f"HEAD {head_sha} != pinned_revision {pinned_revision}",
        )

    manifest_path = (mount_dir / manifest_relpath).resolve()
    mount_root_resolved = mount_dir.resolve()
    if mount_root_resolved not in manifest_path.parents:
        raise VerifyTreePackMountError(
            "manifest_path_escapes_mount",
            f"manifest_relpath escapes mount root: {manifest_relpath!r}",
        )
    if not manifest_path.is_file():
        raise VerifyTreePackMountError(
            "manifest_missing",
            f"missing pack manifest at {manifest_relpath!r}",
        )

    suite_count, actual_manifest_sha256 = _validate_manifest_payload(
        manifest_path,
        expected_pack_id=pack_id,
        expected_tier=tier,
    )
    if expected_manifest_sha256 is not None and actual_manifest_sha256 != expected_manifest_sha256:
        raise VerifyTreePackMountError(
            "manifest_sha256_mismatch",
            f"manifest sha256 {actual_manifest_sha256} != expected {expected_manifest_sha256}",
        )

    return PackResolution(
        pack_id=pack_id,
        repository=repository,
        tier=tier,
        status="mounted_verified",
        mounted=True,
        passed=True,
        pinned_revision=pinned_revision,
        manifest_sha256=expected_manifest_sha256,
        resolved_revision=head_sha,
        resolved_manifest_sha256=actual_manifest_sha256,
        suite_count=suite_count,
    )


def _create_synthetic_pack_repo(
    repo_dir: Path,
    *,
    manifest_relpath: str = "packs/loopx-core-deep/manifest.json",
    manifest_payload: dict[str, Any] | None = None,
    raw_manifest_text: str | None = None,
    create_default_suite: bool = True,
) -> tuple[str, str]:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo_dir), "init"], check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.name", "Test Bot"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "-C", str(repo_dir), "config", "user.email", "test@example.invalid"],
        check=True,
        capture_output=True,
        text=True,
    )
    manifest_file = repo_dir / manifest_relpath
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    suite_rel = "suites/test_synthetic_l2_suite.py"
    suites_list: list[dict[str, Any]] = []
    if create_default_suite:
        suite_file = manifest_file.parent / suite_rel
        suite_file.parent.mkdir(parents=True, exist_ok=True)
        suite_file.write_text("# synthetic L2 suite\n", encoding="utf-8")
        suites_list.append(
            {
                "id": "synthetic_l2",
                "path": suite_rel,
                "sha256": _sha256_file(suite_file),
            }
        )
    if raw_manifest_text is not None:
        manifest_file.write_text(raw_manifest_text, encoding="utf-8")
    else:
        payload = manifest_payload if manifest_payload is not None else {
            "schema_version": "domain_verify_tree_pack_manifest_v1",
            "pack_id": "loopx-core-deep",
            "tier": "L2_private_deep",
            "suites": suites_list,
        }
        manifest_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", "."], check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "synthetic pack manifest"],
        check=True,
        capture_output=True,
        text=True,
    )
    head_sha = _git_head_revision(repo_dir)
    manifest_sha256 = _sha256_file(manifest_file)
    return head_sha, manifest_sha256


def test_bindings_manifest_declares_unpinned_public_safe_l2_core_deep_pack() -> None:
    bindings = _load_bindings()
    assert bindings["schema_version"] == EXPECTED_SCHEMA_VERSION
    assert bindings["mount_env_var"] == EXPECTED_MOUNT_ENV_VAR

    packs = {entry["pack_id"]: entry for entry in bindings["packs"]}
    assert "loopx-core-deep" in packs
    core_deep = packs["loopx-core-deep"]
    assert core_deep["repository"] == "loopx-project/loopx-verify-trees"
    assert core_deep["tier"] == "L2_private_deep"
    assert core_deep["mount_env_var"] == EXPECTED_MOUNT_ENV_VAR
    assert core_deep["manifest_relpath"] == "packs/loopx-core-deep/manifest.json"
    assert "pinned_revision" not in core_deep
    assert "manifest_sha256" not in core_deep


def test_unmounted_public_contributor_returns_skipped_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(EXPECTED_MOUNT_ENV_VAR, raising=False)
    bindings = _load_bindings()
    resolution = resolve_pack_binding(bindings["packs"][0])

    assert resolution.status == "skipped_unmounted_public_contributor"
    assert resolution.mounted is False
    assert resolution.passed is False
    assert resolution.pinned_revision is None
    assert resolution.manifest_sha256 is None
    assert resolution.resolved_revision is None
    assert resolution.resolved_manifest_sha256 is None


def test_mounted_unpinned_validates_manifest_and_suites_and_fails_closed_on_corruption(
    tmp_path: Path,
) -> None:
    manifest_relpath = "packs/loopx-core-deep/manifest.json"
    unpinned_binding = {
        "pack_id": "loopx-core-deep",
        "repository": "loopx-project/loopx-verify-trees",
        "tier": "L2_private_deep",
        "mount_env_var": EXPECTED_MOUNT_ENV_VAR,
        "manifest_relpath": manifest_relpath,
    }

    valid_dir = tmp_path / "valid-unpinned"
    head_sha, manifest_sha256 = _create_synthetic_pack_repo(
        valid_dir,
        manifest_relpath=manifest_relpath,
    )
    verified = resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(valid_dir)})
    assert verified.status == "mounted_verified"
    assert verified.mounted is True
    assert verified.passed is True
    assert verified.pinned_revision is None
    assert verified.manifest_sha256 is None
    assert verified.resolved_revision == head_sha
    assert verified.resolved_manifest_sha256 == manifest_sha256
    assert verified.suite_count == 1

    corrupt_dir = tmp_path / "corrupt-unpinned"
    _create_synthetic_pack_repo(
        corrupt_dir,
        manifest_relpath=manifest_relpath,
        raw_manifest_text="{ not valid json",
    )
    with pytest.raises(VerifyTreePackMountError) as corrupt_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(corrupt_dir)})
    assert corrupt_exc.value.code == "invalid_manifest_json"

    empty_suites_dir = tmp_path / "empty-suites-unpinned"
    _create_synthetic_pack_repo(
        empty_suites_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload={
            "schema_version": "domain_verify_tree_pack_manifest_v1",
            "pack_id": "loopx-core-deep",
            "tier": "L2_private_deep",
            "suites": [],
        },
        create_default_suite=False,
    )
    with pytest.raises(VerifyTreePackMountError) as empty_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(empty_suites_dir)})
    assert empty_exc.value.code == "manifest_suites_invalid"

    missing_suite_dir = tmp_path / "missing-suite-unpinned"
    _create_synthetic_pack_repo(
        missing_suite_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload={
            "schema_version": "domain_verify_tree_pack_manifest_v1",
            "pack_id": "loopx-core-deep",
            "tier": "L2_private_deep",
            "suites": [{"id": "missing", "path": "suites/does_not_exist.py"}],
        },
        create_default_suite=False,
    )
    with pytest.raises(VerifyTreePackMountError) as missing_suite_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(missing_suite_dir)})
    assert missing_suite_exc.value.code == "manifest_suite_missing"


def test_synthetic_mount_verifies_explicit_pin_and_fails_closed_on_mismatch(tmp_path: Path) -> None:
    repo_dir = tmp_path / "synthetic-verify-trees"
    manifest_relpath = "packs/loopx-core-deep/manifest.json"
    head_sha, manifest_sha256 = _create_synthetic_pack_repo(
        repo_dir,
        manifest_relpath=manifest_relpath,
    )
    binding = {
        "pack_id": "loopx-core-deep",
        "repository": "loopx-project/loopx-verify-trees",
        "tier": "L2_private_deep",
        "mount_env_var": EXPECTED_MOUNT_ENV_VAR,
        "pinned_revision": head_sha,
        "manifest_relpath": manifest_relpath,
        "manifest_sha256": manifest_sha256,
    }

    verified = resolve_pack_binding(binding, env={EXPECTED_MOUNT_ENV_VAR: str(repo_dir)})
    assert verified.status == "mounted_verified"
    assert verified.mounted is True
    assert verified.passed is True
    assert verified.pinned_revision == head_sha
    assert verified.manifest_sha256 == manifest_sha256
    assert verified.resolved_revision == head_sha
    assert verified.resolved_manifest_sha256 == manifest_sha256
    assert verified.suite_count == 1

    bad_digest_binding = {**binding, "manifest_sha256": "0" * 64}
    with pytest.raises(VerifyTreePackMountError) as digest_exc:
        resolve_pack_binding(bad_digest_binding, env={EXPECTED_MOUNT_ENV_VAR: str(repo_dir)})
    assert digest_exc.value.code == "manifest_sha256_mismatch"

    bad_rev_binding = {**binding, "pinned_revision": "f" * 40}
    with pytest.raises(VerifyTreePackMountError) as rev_exc:
        resolve_pack_binding(bad_rev_binding, env={EXPECTED_MOUNT_ENV_VAR: str(repo_dir)})
    assert rev_exc.value.code == "pinned_revision_mismatch"

    with pytest.raises(VerifyTreePackMountError) as missing_exc:
        resolve_pack_binding(binding, env={EXPECTED_MOUNT_ENV_VAR: str(tmp_path / "does-not-exist")})
    assert missing_exc.value.code == "mount_dir_missing"


def test_suite_sha256_null_omitted_and_invalid_values_contract(tmp_path: Path) -> None:
    manifest_relpath = "packs/loopx-core-deep/manifest.json"
    suite_rel = "suites/test_synthetic_l2_suite.py"

    # 1. Both unpinned and pinned manifests accept suite.sha256: null as omitted optional checksum.
    null_sha_dir = tmp_path / "null-sha-pack"
    head_sha, manifest_sha256 = _create_synthetic_pack_repo(
        null_sha_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload={
            "schema_version": "domain_verify_tree_pack_manifest_v1",
            "pack_id": "loopx-core-deep",
            "tier": "L2_private_deep",
            "suites": [{"id": "synthetic_l2", "path": suite_rel, "sha256": None}],
        },
        create_default_suite=True,
    )
    unpinned_binding = {
        "pack_id": "loopx-core-deep",
        "repository": "loopx-project/loopx-verify-trees",
        "tier": "L2_private_deep",
        "mount_env_var": EXPECTED_MOUNT_ENV_VAR,
        "manifest_relpath": manifest_relpath,
    }
    unpinned_res = resolve_pack_binding(
        unpinned_binding,
        env={EXPECTED_MOUNT_ENV_VAR: str(null_sha_dir)},
    )
    assert unpinned_res.status == "mounted_verified"
    assert unpinned_res.passed is True
    assert unpinned_res.suite_count == 1

    pinned_binding = {
        **unpinned_binding,
        "pinned_revision": head_sha,
        "manifest_sha256": manifest_sha256,
    }
    pinned_res = resolve_pack_binding(
        pinned_binding,
        env={EXPECTED_MOUNT_ENV_VAR: str(null_sha_dir)},
    )
    assert pinned_res.status == "mounted_verified"
    assert pinned_res.passed is True
    assert pinned_res.suite_count == 1

    # 2. Invalid non-null suite.sha256 values (including uppercase hex) fail closed.
    suite_file = null_sha_dir / "packs/loopx-core-deep" / suite_rel
    actual_suite_sha = _sha256_file(suite_file)
    invalid_cases: list[tuple[str, Any, str]] = [
        ("empty", "", "manifest_suite_invalid"),
        ("int", 123, "manifest_suite_invalid"),
        ("obj", {}, "manifest_suite_invalid"),
        ("non-hex", "not-hex", "manifest_suite_invalid"),
        ("uppercase-hex", actual_suite_sha.upper(), "manifest_suite_invalid"),
        ("wrong-hash", "0" * 64, "manifest_suite_sha256_mismatch"),
    ]
    for label, bad_sha, expected_code in invalid_cases:
        bad_dir = tmp_path / f"bad-sha-{label}"
        _create_synthetic_pack_repo(
            bad_dir,
            manifest_relpath=manifest_relpath,
            manifest_payload={
                "schema_version": "domain_verify_tree_pack_manifest_v1",
                "pack_id": "loopx-core-deep",
                "tier": "L2_private_deep",
                "suites": [{"id": "synthetic_l2", "path": suite_rel, "sha256": bad_sha}],
            },
            create_default_suite=True,
        )
        with pytest.raises(VerifyTreePackMountError) as exc:
            resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(bad_dir)})
        assert exc.value.code == expected_code, f"case={label}: got {exc.value.code}"


def test_v2_directory_discovery_unpinned_pinned_and_negative_cases(tmp_path: Path) -> None:
    manifest_relpath = "packs/loopx-core-deep/manifest.json"
    v2_manifest = {
        "schema_version": "domain_verify_tree_pack_manifest_v2",
        "pack_id": "loopx-core-deep",
        "tier": "L2_private_deep",
        "suite_discovery": {"dir": "suites", "pattern": "test_*.py"},
    }
    unpinned_binding = {
        "pack_id": "loopx-core-deep",
        "repository": "loopx-project/loopx-verify-trees",
        "tier": "L2_private_deep",
        "mount_env_var": EXPECTED_MOUNT_ENV_VAR,
        "manifest_relpath": manifest_relpath,
    }

    # 1. Valid v2 discovery (suites + _helper) unpinned and pinned
    valid_dir = tmp_path / "valid-v2"
    head_sha, raw_manifest_sha = _create_synthetic_pack_repo(
        valid_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload=v2_manifest,
        create_default_suite=True,
    )
    pack_dir = valid_dir / "packs" / "loopx-core-deep"
    helper_file = pack_dir / "suites" / "_helpers.py"
    helper_file.write_text("VALUE = 1\n", encoding="utf-8")
    unpinned = resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(valid_dir)})
    assert unpinned.status == "mounted_verified"
    assert unpinned.suite_count == 1
    assert unpinned.resolved_manifest_sha256 is not None
    assert unpinned.resolved_manifest_sha256 != raw_manifest_sha

    pinned = resolve_pack_binding(
        {
            **unpinned_binding,
            "pinned_revision": head_sha,
            "manifest_sha256": unpinned.resolved_manifest_sha256,
        },
        env={EXPECTED_MOUNT_ENV_VAR: str(valid_dir)},
    )
    assert pinned.status == "mounted_verified"

    # Mutating a discovered suite invalidates the v2 canonical digest pin
    suite_file = pack_dir / "suites" / "test_synthetic_l2_suite.py"
    suite_file.write_text("# modified suite\n", encoding="utf-8")
    with pytest.raises(VerifyTreePackMountError) as changed_exc:
        resolve_pack_binding(
            {
                **unpinned_binding,
                "pinned_revision": head_sha,
                "manifest_sha256": unpinned.resolved_manifest_sha256,
            },
            env={EXPECTED_MOUNT_ENV_VAR: str(valid_dir)},
        )
    assert changed_exc.value.code == "manifest_sha256_mismatch"

    # 2. v2 declaring suites array fails closed
    bad_suites_dir = tmp_path / "v2-with-suites"
    _create_synthetic_pack_repo(
        bad_suites_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload={**v2_manifest, "suites": []},
        create_default_suite=True,
    )
    with pytest.raises(VerifyTreePackMountError) as suites_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(bad_suites_dir)})
    assert suites_exc.value.code == "manifest_suites_invalid"

    # 3. Empty discovery dir fails closed unless allow_empty=True
    empty_dir = tmp_path / "v2-empty"
    _create_synthetic_pack_repo(
        empty_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload=v2_manifest,
        create_default_suite=False,
    )
    (empty_dir / "packs" / "loopx-core-deep" / "suites").mkdir(parents=True, exist_ok=True)
    with pytest.raises(VerifyTreePackMountError) as empty_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(empty_dir)})
    assert empty_exc.value.code == "manifest_suites_invalid"

    # 4. Unmatched .py file fails closed
    orphan_dir = tmp_path / "v2-unmatched-py"
    _create_synthetic_pack_repo(
        orphan_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload=v2_manifest,
        create_default_suite=True,
    )
    (orphan_dir / "packs" / "loopx-core-deep" / "suites" / "unmatched_case.py").write_text(
        "def test_x(): pass\n", encoding="utf-8"
    )
    with pytest.raises(VerifyTreePackMountError) as orphan_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(orphan_dir)})
    assert orphan_exc.value.code == "manifest_suite_invalid"

    # 5. Symlink escape inside discovery dir fails closed
    escape_dir = tmp_path / "v2-symlink-escape"
    _create_synthetic_pack_repo(
        escape_dir,
        manifest_relpath=manifest_relpath,
        manifest_payload=v2_manifest,
        create_default_suite=True,
    )
    outside = tmp_path / "outside_escape.py"
    outside.write_text("# escaped\n", encoding="utf-8")
    (escape_dir / "packs" / "loopx-core-deep" / "suites" / "test_escaped.py").symlink_to(outside)
    with pytest.raises(VerifyTreePackMountError) as escape_exc:
        resolve_pack_binding(unpinned_binding, env={EXPECTED_MOUNT_ENV_VAR: str(escape_dir)})
    assert escape_exc.value.code == "manifest_suite_invalid"


def test_live_environment_mount_contract() -> None:
    bindings = _load_bindings()
    mount_raw = os.environ.get(EXPECTED_MOUNT_ENV_VAR, "").strip()
    for pack in bindings["packs"]:
        resolution = resolve_pack_binding(pack)
        if mount_raw:
            assert resolution.status == "mounted_verified"
            assert resolution.mounted is True
            assert resolution.passed is True
            assert resolution.resolved_revision is not None
            assert resolution.resolved_manifest_sha256 is not None
            assert (resolution.suite_count or 0) >= 1
        else:
            assert resolution.status == "skipped_unmounted_public_contributor"
            assert resolution.mounted is False
            assert resolution.passed is False
