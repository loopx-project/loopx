"""Adversarial fail-closed regular-file I/O tests for change_quality capability."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

from loopx.capabilities.change_quality.change_quality_regular_file_io import (
    atomic_write_regular_bytes,
    path_exists_or_symlink,
    read_regular_bytes,
    read_regular_json,
    read_regular_text,
)
from loopx.capabilities.change_quality.context import (
    build_change_quality_repository_context,
)
from loopx.capabilities.change_quality.oracles import (
    build_change_quality_validation_plan,
)
from loopx.capabilities.change_quality.receipt import (
    _receipt_path,
    _write_receipt,
    build_change_quality_prepare_packet,
    record_change_quality_receipt,
    verify_change_quality_receipt,
)
from loopx.capabilities.change_quality.result import (
    CHANGE_QUALITY_RESULT_SCHEMA_VERSION,
)
from loopx.capabilities.change_quality.scope import _hash_untracked_file
from loopx.capabilities.change_quality.shadow import load_change_quality_shadow_matrix
from loopx.configure_goal import configure_goal

GOAL_ID = "change-quality-io-fixture"


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return completed.stdout.strip()


def _fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "cqr-io@example.invalid")
    _git(repo, "config", "user.name", "CQR IO Fixture")
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "fixture")
    runtime_root = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime_root),
                "goals": [{"id": GOAL_ID, "repo": str(repo), "control_plane": {}}],
            }
        ),
        encoding="utf-8",
    )
    configure_goal(
        registry_path=registry,
        goal_id=GOAL_ID,
        change_quality_enabled=True,
        change_quality_safe_fix=True,
        change_quality_strict_receipt=True,
        execute=True,
    )
    return repo, registry, runtime_root


def _write_result(path: Path, fingerprint: str) -> Path:
    payload = {
        "schema_version": CHANGE_QUALITY_RESULT_SCHEMA_VERSION,
        "scope_fingerprint": fingerprint,
        "reviewed_final_scope": True,
        "reuse": {
            "outcome": "retained",
            "summary": "Direct owner reused.",
            "evidence_refs": ["path:app.py"],
        },
        "simplification": {
            "outcome": "retained",
            "summary": "Minimal cohesive diff.",
            "evidence_refs": ["path:app.py"],
            "safe_fix_applied": False,
        },
        "risks": [],
        "validation": [
            {
                "validator": "fixture",
                "status": "passed",
                "scope": "app.py",
                "required": True,
            }
        ],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_regular_file_io_helpers_reject_symlinks_fifos_hardlinks_and_oversize(
    tmp_path: Path,
) -> None:
    regular = tmp_path / "regular.json"
    regular.write_text('{"ok": true}\n', encoding="utf-8")
    assert read_regular_json(regular) == {"ok": True}
    assert read_regular_text(regular) == '{"ok": true}\n'
    assert path_exists_or_symlink(regular) is True
    assert path_exists_or_symlink(tmp_path / "missing.json") is False

    # Oversize bound enforced
    with pytest.raises(ValueError, match="maximum allowed size"):
        read_regular_bytes(regular, max_bytes=4)

    # Live and dangling symlinks rejected
    live_link = tmp_path / "live.json"
    live_link.symlink_to(regular)
    dangling_link = tmp_path / "dangling.json"
    dangling_link.symlink_to(tmp_path / "nonexistent.json")
    assert path_exists_or_symlink(dangling_link) is True

    for candidate in (live_link, dangling_link):
        with pytest.raises(ValueError, match="symlink"):
            read_regular_bytes(candidate)
        with pytest.raises(ValueError, match="symlink"):
            atomic_write_regular_bytes(candidate, b"blocked")

    # Hardlink rejected when requested
    hardlink = tmp_path / "hardlink.json"
    os.link(regular, hardlink)
    with pytest.raises(ValueError, match="hardlinked"):
        read_regular_bytes(hardlink, reject_hardlinks=True)
    with pytest.raises(ValueError, match="hardlinked"):
        atomic_write_regular_bytes(hardlink, b"blocked", reject_existing_hardlinks=True)

    # FIFO rejected without hanging
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "pipe.json"
        os.mkfifo(fifo)
        with pytest.raises(ValueError, match="non-regular"):
            read_regular_bytes(fifo)
        with pytest.raises(ValueError, match="non-regular"):
            atomic_write_regular_bytes(fifo, b"blocked")


def test_receipt_write_enforces_0600_and_rejects_symlink_fifo_hardlink_targets(
    tmp_path: Path,
) -> None:
    receipt_path = tmp_path / "receipts" / "scope.json"
    _write_receipt(receipt_path, {"decision": "pass", "step": 1})
    assert receipt_path.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(receipt_path.lstat().st_mode) == 0o600

    # Second write archives history with 0o600
    history = _write_receipt(receipt_path, {"decision": "pass", "step": 2})
    assert history is not None and history.is_file()
    if os.name == "posix":
        assert stat.S_IMODE(history.lstat().st_mode) == 0o600

    # Symlink at target refuses to overwrite or archive target bytes
    secret = tmp_path / "secret.txt"
    secret.write_text("do-not-leak", encoding="utf-8")
    symlink_receipt = tmp_path / "receipts" / "symlink.json"
    symlink_receipt.symlink_to(secret)
    with pytest.raises(ValueError, match="symlink"):
        _write_receipt(symlink_receipt, {"decision": "pass"})
    assert secret.read_text(encoding="utf-8") == "do-not-leak"

    # Dangling symlink at target fails closed instead of overwriting
    dangling_receipt = tmp_path / "receipts" / "dangling.json"
    dangling_receipt.symlink_to(tmp_path / "missing-target.json")
    with pytest.raises(ValueError, match="symlink"):
        _write_receipt(dangling_receipt, {"decision": "pass"})
    assert dangling_receipt.is_symlink()

    # Hardlinked receipt fails closed
    linked_receipt = tmp_path / "receipts" / "linked.json"
    os.link(receipt_path, linked_receipt)
    with pytest.raises(ValueError, match="hardlinked"):
        _write_receipt(linked_receipt, {"decision": "pass"})

    # Symlink at archived history path fails closed
    standalone = tmp_path / "receipts" / "standalone.json"
    _write_receipt(standalone, {"decision": "pass", "v": 1})
    raw_prev = standalone.read_bytes()
    history_dir = standalone.parent / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    expected_history = history_dir / (
        f"{standalone.stem}-{hashlib.sha256(raw_prev).hexdigest()}.json"
    )
    expected_history.symlink_to(tmp_path / "missing-history.json")
    with pytest.raises(ValueError, match="symlink"):
        _write_receipt(standalone, {"decision": "pass", "v": 2})


def test_record_and_verify_fail_closed_on_symlinks_fifos_hardlinks_and_dangling_peers(
    tmp_path: Path,
) -> None:
    repo, registry, runtime_root = _fixture(tmp_path)
    (repo / "app.py").write_text("value = 2\n", encoding="utf-8")
    packet = build_change_quality_prepare_packet(
        registry_path=registry,
        goal_id=GOAL_ID,
        repo_path=repo,
        base_ref="HEAD",
        runtime_root=runtime_root,
    )
    fingerprint = str(packet["scope"]["scope_fingerprint"])
    valid_result = _write_result(tmp_path / "result.json", fingerprint)

    # record rejects symlinked --result-json
    symlink_result = tmp_path / "result-link.json"
    symlink_result.symlink_to(valid_result)
    with pytest.raises(ValueError, match="symlink"):
        record_change_quality_receipt(
            registry_path=registry,
            runtime_root=runtime_root,
            goal_id=GOAL_ID,
            repo_path=repo,
            base_ref="HEAD",
            result_path=symlink_result,
            execute=True,
        )

    # Record a real valid receipt first
    recorded = record_change_quality_receipt(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        repo_path=repo,
        base_ref="HEAD",
        result_path=valid_result,
        execute=True,
    )
    assert recorded["ok"] is True
    receipt_file = Path(recorded["receipt_path"])
    saved_copy = tmp_path / "saved-valid-receipt.json"
    saved_copy.write_bytes(receipt_file.read_bytes())

    # 1) Live symlink pointing to valid receipt must report invalid_receipt (not valid!)
    receipt_file.unlink()
    receipt_file.symlink_to(saved_copy)
    verified = verify_change_quality_receipt(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        repo_path=repo,
        base_ref="HEAD",
    )
    assert verified["ok"] is False
    assert verified["status"] == "invalid_receipt"

    # 2) Dangling symlink at exact receipt path must report invalid_receipt (not receipt_missing!)
    receipt_file.unlink()
    receipt_file.symlink_to(tmp_path / "does-not-exist.json")
    verified_dangling = verify_change_quality_receipt(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        repo_path=repo,
        base_ref="HEAD",
    )
    assert verified_dangling["ok"] is False
    assert verified_dangling["status"] == "invalid_receipt"

    # 3) Hardlinked receipt must report invalid_receipt
    receipt_file.unlink()
    os.link(saved_copy, receipt_file)
    verified_hardlink = verify_change_quality_receipt(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        repo_path=repo,
        base_ref="HEAD",
    )
    assert verified_hardlink["ok"] is False
    assert verified_hardlink["status"] == "invalid_receipt"

    # 4) FIFO at exact receipt path must report invalid_receipt without hanging
    if hasattr(os, "mkfifo"):
        receipt_file.unlink()
        os.mkfifo(receipt_file)
        verified_fifo = verify_change_quality_receipt(
            registry_path=registry,
            runtime_root=runtime_root,
            goal_id=GOAL_ID,
            repo_path=repo,
            base_ref="HEAD",
        )
        assert verified_fifo["ok"] is False
        assert verified_fifo["status"] == "invalid_receipt"

    # 5) Dangling symlink peer in receipts/ dir must NOT crash verify on stale lookup
    receipt_file.unlink()
    stale_dangling = _receipt_path(
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        repo_path=repo,
        scope_fingerprint="0" * 64,
    )
    stale_dangling.symlink_to(tmp_path / "missing-stale.json")
    verified_missing = verify_change_quality_receipt(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id=GOAL_ID,
        repo_path=repo,
        base_ref="HEAD",
    )
    assert verified_missing["ok"] is False
    assert verified_missing["status"] == "receipt_missing"


def test_scope_oracles_context_and_shadow_fail_closed_on_symlinks_and_fifos(
    tmp_path: Path,
) -> None:
    repo, _, _ = _fixture(tmp_path)

    # Symlinked AGENTS.md and package.json are excluded from repository context
    external_agents = tmp_path / "external-AGENTS.md"
    external_agents.write_text("# external\n", encoding="utf-8")
    (repo / "AGENTS.md").symlink_to(external_agents)

    external_pkg = tmp_path / "external-package.json"
    external_pkg.write_text('{"scripts": {"test": "pytest"}}\n', encoding="utf-8")
    (repo / "package.json").symlink_to(external_pkg)

    ctx = build_change_quality_repository_context(
        repo_path=repo,
        changed_files=["app.py"],
    )
    assert "AGENTS.md" not in ctx["instruction_refs"]
    assert "package.json" not in ctx["build_manifest_refs"]

    # Direct oracle validation plan on symlinked package.json reports manifest_unreadable
    plan = build_change_quality_validation_plan(
        repo_root=repo,
        instruction_refs=[],
        manifest_refs=["package.json"],
    )
    assert plan["candidates"] == []
    assert {"source_ref": "package.json", "code": "manifest_unreadable"} in plan[
        "discovery_warnings"
    ]

    # Scope untracked hashing: symlink preserves symlink target hashing; FIFO fails closed
    untracked_link = repo / "link.txt"
    untracked_link.symlink_to("app.py")
    digest_link = hashlib.sha256()
    _hash_untracked_file(digest_link, repo, "link.txt")
    assert digest_link.hexdigest()

    if hasattr(os, "mkfifo"):
        fifo_untracked = repo / "pipe.txt"
        os.mkfifo(fifo_untracked)
        with pytest.raises(ValueError, match="not a regular file or symlink"):
            _hash_untracked_file(hashlib.sha256(), repo, "pipe.txt")

        # Oracle manifest FIFO reports manifest_unreadable without hanging
        (repo / "pyproject.toml").unlink(missing_ok=True)
        os.mkfifo(repo / "pyproject.toml")
        fifo_plan = build_change_quality_validation_plan(
            repo_root=repo,
            instruction_refs=[],
            manifest_refs=["pyproject.toml"],
        )
        assert {"source_ref": "pyproject.toml", "code": "manifest_unreadable"} in (
            fifo_plan["discovery_warnings"]
        )

    # Shadow matrix rejects symlink and FIFO
    shadow_target = tmp_path / "matrix.json"
    shadow_target.write_text('{"schema_version": "change_quality_shadow_matrix_v0"}\n', encoding="utf-8")
    shadow_link = tmp_path / "matrix-link.json"
    shadow_link.symlink_to(shadow_target)
    with pytest.raises(ValueError, match="symlink"):
        load_change_quality_shadow_matrix(shadow_link)
    if hasattr(os, "mkfifo"):
        shadow_fifo = tmp_path / "matrix-fifo.json"
        os.mkfifo(shadow_fifo)
        with pytest.raises(ValueError, match="non-regular"):
            load_change_quality_shadow_matrix(shadow_fifo)
