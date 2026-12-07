"""Black-box contract tests for optional private VerifyTree pack bindings.

Verifies that:
1. Ordinary contributors without ``LOOPX_PRIVATE_VERIFY_TREES_DIR`` resolve
   ``external_pack_bindings.json`` cleanly with typed status
   ``skipped_unmounted_public_contributor`` (neither erroring nor faking
   ``passed``).
2. Mounting a checkout matching ``pinned_revision`` and ``manifest_sha256``
   verifies as ``mounted_verified``, while any missing path, git revision
   mismatch, or manifest digest mismatch fails closed with a typed error.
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
    pinned_revision: str
    manifest_sha256: str
    resolved_revision: str | None = None
    resolved_manifest_sha256: str | None = None


def _load_bindings(bindings_path: Path = BINDINGS_PATH) -> dict[str, Any]:
    data = json.loads(bindings_path.read_text(encoding="utf-8"))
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
    pinned_revision = str(pack_entry["pinned_revision"]).lower()
    manifest_relpath = str(pack_entry["manifest_relpath"])
    expected_manifest_sha256 = str(pack_entry["manifest_sha256"]).lower()

    if not _SHA1_RE.match(pinned_revision):
        raise VerifyTreePackMountError("invalid_pinned_revision", f"invalid pinned_revision: {pinned_revision!r}")
    if not _SHA256_RE.match(expected_manifest_sha256):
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
    if head_sha != pinned_revision:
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

    actual_manifest_sha256 = _sha256_file(manifest_path)
    if actual_manifest_sha256 != expected_manifest_sha256:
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
    )


def _create_synthetic_pack_repo(
    repo_dir: Path,
    *,
    manifest_relpath: str = "packs/loopx-core-deep/manifest.json",
    manifest_payload: dict[str, Any] | None = None,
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
    payload = manifest_payload or {
        "schema_version": "domain_verify_tree_pack_manifest_v1",
        "pack_id": "loopx-core-deep",
        "tier": "L2_private_deep",
        "suites": [],
    }
    manifest_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo_dir), "add", manifest_relpath], check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "-C", str(repo_dir), "commit", "-m", "synthetic pack manifest"],
        check=True,
        capture_output=True,
        text=True,
    )
    head_sha = _git_head_revision(repo_dir)
    manifest_sha256 = _sha256_file(manifest_file)
    return head_sha, manifest_sha256


def test_bindings_manifest_pins_public_safe_l2_core_deep_pack() -> None:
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
    assert _SHA1_RE.match(core_deep["pinned_revision"])
    assert _SHA256_RE.match(core_deep["manifest_sha256"])


def test_unmounted_public_contributor_returns_skipped_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(EXPECTED_MOUNT_ENV_VAR, raising=False)
    bindings = _load_bindings()
    resolution = resolve_pack_binding(bindings["packs"][0])

    assert resolution.status == "skipped_unmounted_public_contributor"
    assert resolution.mounted is False
    assert resolution.passed is False
    assert resolution.resolved_revision is None
    assert resolution.resolved_manifest_sha256 is None


def test_synthetic_mount_verifies_pin_and_fails_closed_on_mismatch(tmp_path: Path) -> None:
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
    assert verified.resolved_revision == head_sha
    assert verified.resolved_manifest_sha256 == manifest_sha256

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


def test_live_environment_mount_contract() -> None:
    bindings = _load_bindings()
    mount_raw = os.environ.get(EXPECTED_MOUNT_ENV_VAR, "").strip()
    for pack in bindings["packs"]:
        resolution = resolve_pack_binding(pack)
        if mount_raw:
            assert resolution.status == "mounted_verified"
            assert resolution.mounted is True
            assert resolution.passed is True
        else:
            assert resolution.status == "skipped_unmounted_public_contributor"
            assert resolution.mounted is False
            assert resolution.passed is False
