"""Production-grade GC tests: HoL unsettled cache, 30s checkpoint catch-up, session subdirs, CLI & Doctor."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import time
from typing import Any

import pytest

from loopx.cli_commands import context_delivery_retention as retention_mod
from loopx.cli_commands.context_delivery_retention import (
    RETENTION_REFSCAN_CHECKPOINT_NAME,
    maybe_prune_context_delivery_root,
)
from loopx.cli_commands.context_delivery_session_retention import (
    RETENTION_PROTECTED_CACHE_NAME,
)
from loopx.cli_commands.quota_context_prune import (
    collect_context_delivery_storage_diagnostics,
)
from loopx.cli_commands.context_machine import capture_context_recovery
from loopx.doctor import collect_doctor, render_doctor_markdown
from tests.source_cli import run_source_cli


def _write_json(path: Path, payload: dict[str, object], *, mtime: float) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    path.write_bytes(raw)
    os.chmod(path, 0o600)
    os.utime(path, (mtime, mtime))
    return sha256(raw).hexdigest()


def _make_unsettled_large_decision(
    root: Path,
    name: str,
    *,
    runtime_root: Path,
    turn_id: str,
    mtime: float,
    pad_bytes: int = 1_650_000,
) -> Path:
    d = root / name
    d.mkdir(mode=0o700)
    target = d / "decision.json"
    digest = _write_json(
        target,
        {
            "ok": True,
            "decision": "run",
            "goal_id": "goal-prod",
            "runtime_root": str(runtime_root),
            "heartbeat_receipt": {"turn_instance_id": turn_id, "event_id": f"evt-{turn_id}"},
            "pad": "u" * pad_bytes,
        },
        mtime=mtime,
    )
    _write_json(
        d / "decision.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(target),
            "sha256": digest,
        },
        mtime=mtime,
    )
    os.utime(d, (mtime, mtime))
    return d


def _make_small_settled_capture(root: Path, name: str, *, mtime: float) -> Path:
    d = root / name
    d.mkdir(mode=0o700)
    if name.startswith("recovery-"):
        _write_json(d / "required-context.json", {"ok": True, "summary": name}, mtime=mtime)
    elif name.startswith("settlement-"):
        target = d / "result.json"
        digest = _write_json(target, {"ok": True, "summary": name}, mtime=mtime)
        _write_json(
            d / "result.reader.json",
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(target),
                "sha256": digest,
            },
            mtime=mtime,
        )
    elif name.startswith("manager-context-"):
        target = d / "projection.json"
        digest = _write_json(target, {"ok": True, "goals": []}, mtime=mtime)
        _write_json(
            d / "projection.reader.json",
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(target),
                "sha256": digest,
            },
            mtime=mtime,
        )
    else:
        target = d / "projection.json"
        digest = _write_json(target, {"ok": True, "summary": name}, mtime=mtime)
        _write_json(
            d / "projection.reader.json",
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(target),
                "sha256": digest,
            },
            mtime=mtime,
        )
    os.utime(d, (mtime, mtime))
    return d


def test_unsettled_large_decisions_do_not_head_of_line_starve_settled_backlog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six 1.65 MiB unsettled decision-* dirs (> 8 MiB total) never block settled captures behind them."""
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700)
    now = 30_000_000.0
    very_old = now - 250_000.0

    # 6 oldest captures are 1.65 MiB unsettled decision-* dirs (total ~9.9 MiB > 8 MiB inspect budget).
    unsettled_dirs: list[Path] = []
    for idx in range(6):
        unsettled_dirs.append(
            _make_unsettled_large_decision(
                root,
                f"decision-unsettled-{idx:02d}",
                runtime_root=runtime_root,
                turn_id=f"turn-crashed-{idx}",
                mtime=very_old + idx,
            )
        )

    # Behind them sit 20 settled recovery-* and settlement-* dirs plus 2 large settled decision-* dirs.
    settled_small: list[Path] = []
    for idx in range(10):
        settled_small.append(
            _make_small_settled_capture(root, f"recovery-settled-{idx:02d}", mtime=very_old + 100 + idx)
        )
        settled_small.append(
            _make_small_settled_capture(root, f"settlement-settled-{idx:02d}", mtime=very_old + 200 + idx)
        )
    settled_large = _make_small_settled_capture(root, "decision-settled-after", mtime=very_old + 300)
    _write_json(
        settled_large / "decision.json",
        {"ok": True, "decision": "wait", "pad": "s" * 1_500_000},
        mtime=very_old + 300,
    )
    os.utime(settled_large, (very_old + 300, very_old + 300))

    # Sweep 1 inspects first 4 unsettled dirs, packs the 20 small settled dirs via lookahead,
    # and writes .retention-protected.json (0600).
    res1 = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=0,
        min_sweep_interval_seconds=0.0,
        now=now,
    )
    assert res1.swept is True
    assert res1.deleted >= 20
    for udir in unsettled_dirs:
        assert udir.is_dir()
    for sdir in settled_small:
        assert not sdir.exists()
    prot_cache = root / RETENTION_PROTECTED_CACHE_NAME
    assert prot_cache.is_file()
    assert (prot_cache.lstat().st_mode & 0o077) == 0

    # Sweep 2 skips the cached unsettled dirs WITHOUT re-reading their 1.65 MiB JSON payloads
    # and reclaims `decision-settled-after` that previously couldn't fit in the 8 MiB budget.
    opened_paths: list[Path] = []
    real_reader = retention_mod._read_regular_json_object

    def spy_reader(
        path: Path, *, uid: int | None, max_bytes: int = retention_mod._MAX_CAPTURE_JSON_BYTES
    ) -> tuple[dict[str, object], bytes] | None:
        opened_paths.append(path)
        return real_reader(path, uid=uid, max_bytes=max_bytes)

    monkeypatch.setattr(retention_mod, "_read_regular_json_object", spy_reader)
    res2 = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=0,
        min_sweep_interval_seconds=0.0,
        now=now + 1.0,
    )
    assert res2.swept is True
    assert not settled_large.exists()
    # Cached unsettled dirs from Sweep 1 were NOT re-parsed in Sweep 2!
    for idx in range(4):
        assert not any(f"decision-unsettled-{idx:02d}" in str(p) for p in opened_paths)
    for udir in unsettled_dirs:
        assert udir.is_dir()


def test_active_refscan_checkpoint_shortens_sweep_interval_to_30s(tmp_path: Path) -> None:
    """When .retention-refscan.json is active, sweep interval drops from 300s to 30s while <30s stays throttled."""
    root = tmp_path / "context-delivery"
    root.mkdir(mode=0o700)
    now = 40_000_000.0
    old_mtime = now - 200_000.0

    # Create 6 aged captures (2 KiB each) and force a paused checkpoint via max_ref_scan_bytes_per_sweep=3000.
    for idx in range(6):
        d = _make_small_settled_capture(root, f"context-ckpt-{idx:02d}", mtime=old_mtime + idx)
        target = d / "projection.json"
        digest = _write_json(target, {"ok": True, "pad": "p" * 2048}, mtime=old_mtime + idx)
        _write_json(
            d / "projection.reader.json",
            {
                "schema_version": "context_capture_read_reference_v1",
                "path": str(target),
                "sha256": digest,
            },
            mtime=old_mtime + idx,
        )
        os.utime(d, (old_mtime + idx, old_mtime + idx))

    s1 = maybe_prune_context_delivery_root(
        root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=2,
        max_delete_per_sweep=2,
        max_inspect_per_sweep=2,
        max_ref_scan_bytes_per_sweep=3000,
        min_sweep_interval_seconds=300.0,
        now=now,
    )
    assert s1.swept is True
    assert s1.deleted == 0
    assert (root / RETENTION_REFSCAN_CHECKPOINT_NAME).is_file()

    # At +15s (< 30s): still throttled even with active checkpoint.
    s_fast = maybe_prune_context_delivery_root(
        root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=2,
        min_sweep_interval_seconds=300.0,
        now=now + 15.0,
    )
    assert s_fast.swept is False
    assert s_fast.skipped_reason == "throttled"

    # At +35s (>= 30s, < 300s): adaptive checkpoint interval allows sweep to resume and finish!
    s_resume = maybe_prune_context_delivery_root(
        root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=2,
        max_delete_per_sweep=2,
        max_inspect_per_sweep=2,
        min_sweep_interval_seconds=300.0,
        now=now + 35.0,
    )
    assert s_resume.swept is True
    assert s_resume.deleted == 2
    assert not (root / RETENTION_REFSCAN_CHECKPOINT_NAME).exists()


def test_native_session_subdirs_and_manager_context_pruned_safely(tmp_path: Path) -> None:
    """Prunes expired prepared-*, context-*, readiness-* inside 64-hex session dirs and manager-context-*."""
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700)
    now = 50_000_000.0
    very_old = now - 200_000.0

    session_name = sha256(b"session-prod-1").hexdigest()
    sdir = root / session_name
    sdir.mkdir(mode=0o700)
    (sdir / "lock").write_bytes(b"")

    # Protected prepared-* referenced by sha256 in session.json
    prot_prep = sdir / "prepared-protected"
    (prot_prep / "ready").mkdir(parents=True, mode=0o700)
    prot_dec = prot_prep / "ready" / "decision.json"
    prot_sha = _write_json(prot_dec, {"ok": True, "decision": "run"}, mtime=very_old)
    os.utime(prot_prep / "ready", (very_old, very_old))
    os.utime(prot_prep, (very_old, very_old))

    # Protected context-* referenced by path in session.json
    prot_ctx = _make_small_settled_capture(sdir, "context-protected", mtime=very_old)

    # Unsettled readiness-* inside session dir (must stay protected!)
    unsettled_rdy = sdir / "readiness-unsettled"
    unsettled_rdy.mkdir(mode=0o700)
    _write_json(
        unsettled_rdy / "decision.json",
        {
            "ok": True,
            "decision": "run",
            "goal_id": "goal-s",
            "runtime_root": str(runtime_root),
            "heartbeat_receipt": {"turn_instance_id": "turn-live-rdy", "event_id": "evt-rdy"},
        },
        mtime=very_old,
    )
    os.utime(unsettled_rdy, (very_old, very_old))

    # Unowned prepared-* containing an unexpected notes.txt (must fail closed!)
    unowned_prep = sdir / "prepared-foreign"
    (unowned_prep / "ready").mkdir(parents=True, mode=0o700)
    (unowned_prep / "ready" / "notes.txt").write_text("keep\n", encoding="utf-8")
    os.utime(unowned_prep, (very_old, very_old))

    _write_json(
        sdir / "session.json",
        {
            "session_id": "sess-1",
            "host_execution_preparation": {"claim_source_sha256": prot_sha},
            "recovery": {"path": str(prot_ctx / "projection.json")},
        },
        mtime=now,
    )

    # 20 expired settled prepared-* (mix of empty aborted `ready/` and `ready/decision.json`),
    # 20 expired settled context-*, and 20 expired settled readiness-*.
    for idx in range(20):
        p = sdir / f"prepared-old-{idx:02d}"
        (p / "ready").mkdir(parents=True, mode=0o700)
        if idx % 2 == 0:
            dec = p / "ready" / "decision.json"
            dig = _write_json(dec, {"ok": True, "decision": "wait"}, mtime=very_old + idx)
            _write_json(
                p / "ready" / "decision.reader.json",
                {
                    "schema_version": "context_capture_read_reference_v1",
                    "path": str(dec),
                    "sha256": dig,
                },
                mtime=very_old + idx,
            )
        os.utime(p / "ready", (very_old + idx, very_old + idx))
        os.utime(p, (very_old + idx, very_old + idx))

        _make_small_settled_capture(sdir, f"context-old-{idx:02d}", mtime=very_old + idx)

        r = sdir / f"readiness-old-{idx:02d}"
        r.mkdir(mode=0o700)
        if idx % 2 == 0:
            _write_json(r / "decision.json", {"ok": True, "decision": "wait"}, mtime=very_old + idx)
        os.utime(r, (very_old + idx, very_old + idx))

    # Also seed 5 aged manager-context-* captures at top-level.
    for idx in range(5):
        _make_small_settled_capture(root, f"manager-context-old-{idx:02d}", mtime=very_old + idx)

    res = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=2,
        max_delete_per_sweep=128,
        min_sweep_interval_seconds=0.0,
        now=now,
    )
    assert res.swept is True
    # 18 prepared + 18 context + 18 readiness + 3 manager-context = 57 deleted!
    assert res.deleted == 57
    assert sdir.is_dir()
    assert (sdir / "session.json").is_file()
    assert (sdir / "lock").is_file()
    assert prot_prep.is_dir()
    assert prot_ctx.is_dir()
    assert unsettled_rdy.is_dir()
    assert unowned_prep.is_dir()
    for idx in range(18):
        assert not (sdir / f"prepared-old-{idx:02d}").exists()
        assert not (sdir / f"context-old-{idx:02d}").exists()
        assert not (sdir / f"readiness-old-{idx:02d}").exists()
    for idx in (18, 19):
        assert (sdir / f"prepared-old-{idx:02d}").is_dir()
        assert (sdir / f"context-old-{idx:02d}").is_dir()
        assert (sdir / f"readiness-old-{idx:02d}").is_dir()
    for idx in range(3):
        assert not (root / f"manager-context-old-{idx:02d}").exists()
    for idx in (3, 4):
        assert (root / f"manager-context-old-{idx:02d}").is_dir()


def test_quota_context_prune_cli_and_doctor_storage_check(tmp_path: Path) -> None:
    """End-to-end verification of `loopx quota context-prune` (--dry-run / --execute --drain) and Doctor."""
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"version": 1, "runtime_root": str(runtime_root), "goals": {}}),
        encoding="utf-8",
    )
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700)
    old_mtime = time.time() - 200_000.0

    for idx in range(180):
        _make_small_settled_capture(root, f"recovery-cli-{idx:03d}", mtime=old_mtime + idx)

    # Doctor threshold diagnostic flags backlog when warn_ephemeral_dirs=100, then clears after prune.
    diag_unhealthy = collect_context_delivery_storage_diagnostics(
        runtime_root, warn_ephemeral_dirs=100
    )
    assert diag_unhealthy["healthy"] is False
    assert diag_unhealthy["total_ephemeral_count"] == 180
    assert "context-prune --execute --drain" in str(diag_unhealthy["recommended_action"])

    # Real collect_doctor includes `context_delivery_storage` and `context_delivery_storage_healthy`.
    doc = collect_doctor(registry_path=registry_path, runtime_root_override=str(runtime_root))
    assert "context_delivery_storage" in doc
    check_ids = {c["id"]: c for c in doc["checks"]}
    assert "context_delivery_storage_healthy" in check_ids
    assert check_ids["context_delivery_storage_healthy"]["required"] is False
    assert "context_delivery_storage_healthy" in render_doctor_markdown(doc)

    # 1. Dry-run preview deletes nothing.
    dry = run_source_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "quota",
            "context-prune",
            "--prune-keep-recent",
            "10",
        ]
    )
    assert dry.returncode == 0, dry.stderr
    dry_payload = json.loads(dry.stdout)
    assert dry_payload["ok"] is True
    assert dry_payload["mode"] == "dry_run"
    assert dry_payload["deleted"] == 0
    assert dry_payload["before"]["total_ephemeral_count"] == 180

    # 2. Conflicting --dry-run and --execute rejects with exit status 1.
    conflict = run_source_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "quota",
            "context-prune",
            "--dry-run",
            "--execute",
        ],
        check=False,
    )
    assert conflict.returncode == 1

    # 3. `--execute --drain` runs multiple 128-delete sweeps until only keep_recent=10 remain!
    drained = run_source_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "quota",
            "context-prune",
            "--execute",
            "--drain",
            "--prune-keep-recent",
            "10",
        ]
    )
    assert drained.returncode == 0, drained.stderr
    drained_payload = json.loads(drained.stdout)
    assert drained_payload["ok"] is True
    assert drained_payload["sweeps_executed"] >= 2
    assert drained_payload["deleted"] == 170
    assert drained_payload["after"]["total_ephemeral_count"] == 10
    assert drained_payload["after"]["healthy"] is True


def test_capture_context_recovery_triggers_opportunistic_prune(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_KEEP_RECENT", "1")
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_SWEEP_INTERVAL_SECONDS", "0")
    runtime_root = tmp_path / "runtime"
    root = runtime_root / "context-delivery"
    root.mkdir(parents=True, mode=0o700)
    old_mtime = time.time() - 200_000.0
    expired = _make_small_settled_capture(root, "recovery-expired-00", mtime=old_mtime)
    kept = _make_small_settled_capture(root, "recovery-kept-01", mtime=old_mtime + 10)

    out = capture_context_recovery({"ok": True, "detail": "x" * 512}, runtime_root=runtime_root)
    assert Path(str(out["path"])).is_file()
    assert not expired.exists()
    assert kept.is_dir()


def test_session_level_hol_starvation_cured_via_witness_cache(tmp_path: Path) -> None:
    """Session-scoped `.retention-protected.json` entries prevent unsettled session children from starving later sessions."""
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700)
    now = 60_000_000.0
    very_old = now - 300_000.0

    # Session A has 6 large (~300 KiB each = ~1.8 MiB) unsettled `prepared-*` children
    # exceeding the 1 MiB auxiliary byte budget (`2 MiB // 2 = 1 MiB`).
    s_alpha = root / ("0" * 64)
    s_alpha.mkdir(mode=0o700)
    _write_json(s_alpha / "session.json", {"session_id": "alpha"}, mtime=now)
    unsettled_alpha: list[Path] = []
    for idx in range(6):
        pdir = s_alpha / f"prepared-unsettled-{idx:02d}"
        (pdir / "ready").mkdir(parents=True, mode=0o700)
        _write_json(
            pdir / "ready" / "decision.json",
            {
                "ok": True,
                "decision": "run",
                "goal_id": "goal-a",
                "runtime_root": str(runtime_root),
                "heartbeat_receipt": {"turn_instance_id": f"turn-alpha-{idx}", "event_id": f"ev-{idx}"},
                "padding": "p" * (300 * 1024),
            },
            mtime=very_old + idx,
        )
        os.utime(pdir / "ready", (very_old + idx, very_old + idx))
        os.utime(pdir, (very_old + idx, very_old + idx))
        unsettled_alpha.append(pdir)
    kept_alpha = s_alpha / "prepared-kept"
    (kept_alpha / "ready").mkdir(parents=True, mode=0o700)
    _write_json(kept_alpha / "ready" / "decision.json", {"ok": True, "decision": "skip"}, mtime=now - 10.0)

    # Session B sits behind Session A and has expired settled readiness-* (with lock file) + context-*.
    s_beta = root / ("f" * 64)
    s_beta.mkdir(mode=0o700)
    _write_json(s_beta / "session.json", {"session_id": "beta"}, mtime=now)
    expired_rdy: list[Path] = []
    for idx in range(4):
        rdir = s_beta / f"readiness-exp-{idx:02d}"
        rdir.mkdir(mode=0o700)
        (rdir / "lock").write_bytes(b"")
        _write_json(rdir / "decision.json", {"ok": True, "decision": "skip"}, mtime=very_old + idx)
        os.utime(rdir, (very_old + idx, very_old + idx))
        expired_rdy.append(rdir)
    kept_rdy = s_beta / "readiness-kept"
    kept_rdy.mkdir(mode=0o700)
    _write_json(kept_rdy / "decision.json", {"ok": True, "decision": "skip"}, mtime=now - 5.0)

    # Sweep 1: caches unsettled children in s_alpha; Sweep 2 skips s_alpha in O(1) and reclaims s_beta!
    for step in range(3):
        maybe_prune_context_delivery_root(
            root,
            runtime_root=runtime_root,
            min_age_seconds=86400.0,
            keep_recent_per_prefix=1,
            max_inspect_bytes_per_sweep=2 * 1024 * 1024,
            min_sweep_interval_seconds=0.0,
            now=now + step,
        )

    for pdir in unsettled_alpha:
        assert pdir.is_dir()
    for rdir in expired_rdy:
        assert not rdir.exists()
    assert kept_rdy.is_dir()


def test_session_sibling_refscan_respects_budget_and_streams_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Automatic sweeps charge sibling scans to the shared refscan budget without Path.read_bytes()."""
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700)
    now = 70_000_000.0
    very_old = now - 300_000.0

    session_name = sha256(b"session-budget-1").hexdigest()
    sdir = root / session_name
    sdir.mkdir(mode=0o700)
    _write_json(sdir / "session.json", {"session_id": "sess-budget"}, mtime=now)

    exp_unref = _make_small_settled_capture(sdir, "context-exp-unref", mtime=very_old)
    exp_boundary = _make_small_settled_capture(sdir, "context-exp-bndry", mtime=very_old + 1)

    # Retained >2 MiB (~2,097,166B) payload whose reference to `context-exp-bndry` straddles byte 65,536.
    kept_huge = sdir / "context-kept-huge"
    kept_huge.mkdir(mode=0o700)
    huge_target = kept_huge / "projection.json"
    prefix_json = '{"ok":true,"lead":"'
    lead_fill = "a" * (65_536 - len(prefix_json) - 7)  # needle straddles the 65,536-byte chunk split!
    needle_token = exp_boundary.name
    tail_fill = "z" * (2_097_166 - len(prefix_json) - len(lead_fill) - len(needle_token) - 2)
    huge_raw = (prefix_json + lead_fill + needle_token + tail_fill + '"}').encode("utf-8")
    assert len(huge_raw) >= 2_097_166
    # Confirm the needle actually crosses offset 65,536!
    needle_pos = huge_raw.find(needle_token.encode("utf-8"))
    assert needle_pos < 65_536 < needle_pos + len(needle_token)
    huge_target.write_bytes(huge_raw)
    os.utime(huge_target, (now - 5.0, now - 5.0))
    _write_json(
        kept_huge / "projection.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(huge_target),
            "sha256": sha256(huge_raw).hexdigest(),
        },
        mtime=now - 5.0,
    )
    os.utime(kept_huge, (now - 5.0, now - 5.0))

    # Block any Path.read_bytes() inside `root` and track actual fd read chunk sizes & totals.
    real_read_bytes = Path.read_bytes

    def forbid_root_read_bytes(self: Path) -> bytes:
        if str(self).startswith(str(root)):
            raise AssertionError(f"Unbounded Path.read_bytes() called on {self}")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", forbid_root_read_bytes)

    read_chunks: list[tuple[str, int]] = []
    real_fdopen = os.fdopen

    class _TrackingStream:
        def __init__(self, inner: Any, label: str) -> None:
            self._inner = inner
            self._label = label

        def read(self, size: int = -1) -> bytes:
            data: bytes = self._inner.read(size)
            if data:
                read_chunks.append((self._label, len(data)))
            return data

        def fileno(self) -> int:
            return int(self._inner.fileno())

        def __enter__(self) -> _TrackingStream:
            self._inner.__enter__()
            return self

        def __exit__(self, *exc: object) -> object:
            return self._inner.__exit__(*exc)

    real_os_open = os.open
    fd_labels: dict[int, str] = {}

    def tracking_open(
        path: str | os.PathLike[str],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        fd = real_os_open(path, flags, mode, dir_fd=dir_fd)
        if dir_fd is None:
            p_str = os.fspath(path)
            if p_str.startswith(str(root)):
                fd_labels[fd] = p_str
        return fd

    def tracking_fdopen(fd: int, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        stream = real_fdopen(fd, mode, *args, **kwargs)
        label = fd_labels.pop(fd, None)
        if label is not None and mode == "rb":
            return _TrackingStream(stream, label)
        return stream

    monkeypatch.setattr(os, "open", tracking_open)
    monkeypatch.setattr(os, "fdopen", tracking_fdopen)

    # 1. Under a 65,536-byte refscan budget, automatic prune reads 0 bytes of the 2 MiB payload
    # and preserves BOTH expired candidates (fail-closed).
    res_tight = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=1,
        max_ref_scan_bytes_per_sweep=65_536,
        min_sweep_interval_seconds=0.0,
        now=now,
    )
    assert res_tight.swept is True
    assert res_tight.deleted == 0
    assert exp_unref.is_dir()
    assert exp_boundary.is_dir()
    assert not any(str(huge_target) == lbl for lbl, _ in read_chunks)
    assert sum(sz for _, sz in read_chunks) <= 65_536

    # 2. Automatic production entrypoint (`capture_context_recovery`) with env budget=65,536
    # also obeys the 64 KiB refscan ceiling and preserves expired session candidates.
    read_chunks.clear()
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_MAX_REF_SCAN_BYTES", "65536")
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_KEEP_RECENT", "1")
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_SWEEP_INTERVAL_SECONDS", "0")
    out = capture_context_recovery({"ok": True, "probe": "auto"}, runtime_root=runtime_root)
    assert Path(str(out["path"])).is_file()
    assert exp_unref.is_dir()
    assert exp_boundary.is_dir()
    assert not any(str(huge_target) == lbl for lbl, _ in read_chunks)
    assert sum(sz for _, sz in read_chunks) <= 65_536
    monkeypatch.delenv("LOOPX_CONTEXT_DELIVERY_MAX_REF_SCAN_BYTES")

    # 3. Cumulative budget across top-level + session sweeps: top-level refscan spending ~50 KiB
    # of a 65,536-byte budget leaves <16 KiB for session siblings, failing closed on a 24 KiB sibling!
    top_exp = _make_small_settled_capture(root, "context-top-exp", mtime=very_old)
    top_kept = _make_small_settled_capture(root, "context-top-kept", mtime=now - 2.0)
    top_kept_proj = top_kept / "projection.json"
    top_kept_dig = _write_json(
        top_kept_proj,
        {"ok": True, "goals": [], "pad": "t" * 50_000},
        mtime=now - 2.0,
    )
    _write_json(
        top_kept / "projection.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(top_kept_proj),
            "sha256": top_kept_dig,
        },
        mtime=now - 2.0,
    )
    os.utime(top_kept, (now - 2.0, now - 2.0))

    sdir2 = root / sha256(b"session-budget-2").hexdigest()
    sdir2.mkdir(mode=0o700)
    _write_json(sdir2 / "session.json", {"session_id": "sess-budget-2"}, mtime=now)
    exp_s2 = _make_small_settled_capture(sdir2, "context-s2-exp", mtime=very_old)
    kept_s2 = _make_small_settled_capture(sdir2, "context-s2-kept", mtime=now - 2.0)
    s2_target = kept_s2 / "projection.json"
    s2_dig = _write_json(s2_target, {"ok": True, "pad": "m" * 24_000}, mtime=now - 2.0)
    _write_json(
        kept_s2 / "projection.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(s2_target),
            "sha256": s2_dig,
        },
        mtime=now - 2.0,
    )
    os.utime(kept_s2, (now - 2.0, now - 2.0))

    read_chunks.clear()
    res_shared = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=1,
        max_ref_scan_bytes_per_sweep=65_536,
        min_sweep_interval_seconds=0.0,
        now=time.time() + 10.0,
    )
    assert res_shared.swept is True
    assert not top_exp.exists()  # Top-level used ~50 KiB <= 64 KiB and deleted top_exp
    assert exp_s2.is_dir()  # Session 2 had <16 KiB remaining (< 24 KiB sibling), so preserved!

    # 4. With sufficient refscan budget (4 MiB), streaming scans the >2 MiB payload in <=64 KiB chunks,
    # protects the chunk-boundary-referenced sibling `exp_boundary`, and deletes `exp_unref` + `exp_s2`!
    read_chunks.clear()
    res_ample = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=1,
        max_ref_scan_bytes_per_sweep=4 * 1024 * 1024,
        min_sweep_interval_seconds=0.0,
        now=time.time() + 20.0,
    )
    assert res_ample.swept is True
    assert not exp_unref.exists()
    assert not exp_s2.exists()
    assert exp_boundary.is_dir()
    assert kept_huge.is_dir()
    huge_chunks = [sz for lbl, sz in read_chunks if lbl == str(huge_target)]
    assert len(huge_chunks) >= 32
    assert max(huge_chunks) <= 65_536
    assert sum(huge_chunks) == len(huge_raw)


def test_session_sibling_sha256_only_references_preserved_under_auto_and_drain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retained siblings referencing older captures by data/reader SHA-256 alone keep context-read working."""
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir(mode=0o700)
    registry_path = tmp_path / "registry.json"
    registry_path.write_text(
        json.dumps({"version": 1, "runtime_root": str(runtime_root), "goals": {}}),
        encoding="utf-8",
    )
    root = runtime_root / "context-delivery"
    root.mkdir(mode=0o700)
    now = time.time()
    very_old = now - 300_000.0

    session_name = sha256(b"session-digest-continuity").hexdigest()
    sdir = root / session_name
    sdir.mkdir(mode=0o700)
    _write_json(sdir / "session.json", {"session_id": "sess-digest"}, mtime=now)

    # 1. Expired prepared-* referenced ONLY by its decision.json SHA-256 (`claim_source_sha256`).
    prep_ref = sdir / "prepared-sha-only"
    (prep_ref / "ready").mkdir(parents=True, mode=0o700)
    prep_dec = prep_ref / "ready" / "decision.json"
    prep_data_sha = _write_json(
        prep_dec, {"ok": True, "decision": "wait", "tag": "prep-target"}, mtime=very_old
    )
    prep_rdr = prep_ref / "ready" / "decision.reader.json"
    _write_json(
        prep_rdr,
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(prep_dec),
            "sha256": prep_data_sha,
        },
        mtime=very_old,
    )
    os.utime(prep_ref / "ready", (very_old, very_old))
    os.utime(prep_ref, (very_old, very_old))

    # 2. Expired context-* referenced ONLY by its `.reader.json` file's own SHA-256 (in uppercase
    # across the 65,536-byte chunk split!).
    ctx_rdr_ref = sdir / "context-reader-sha"
    ctx_rdr_ref.mkdir(mode=0o700)
    ctx_proj = ctx_rdr_ref / "projection.json"
    ctx_proj_sha = _write_json(ctx_proj, {"ok": True, "tag": "reader-target"}, mtime=very_old + 1)
    ctx_rdr = ctx_rdr_ref / "projection.reader.json"
    ctx_rdr_file_sha = _write_json(
        ctx_rdr,
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(ctx_proj),
            "sha256": ctx_proj_sha,
        },
        mtime=very_old + 1,
    )
    os.utime(ctx_rdr_ref, (very_old + 1, very_old + 1))

    # 3. Two-hop SHA-256-only chain: kept sibling -> prepared-hop1 (data sha) -> context-hop2 (data sha).
    ctx_hop2 = sdir / "context-hop2-leaf"
    ctx_hop2.mkdir(mode=0o700)
    hop2_proj = ctx_hop2 / "projection.json"
    hop2_sha = _write_json(hop2_proj, {"ok": True, "tag": "hop2"}, mtime=very_old + 2)
    _write_json(
        ctx_hop2 / "projection.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(hop2_proj),
            "sha256": hop2_sha,
        },
        mtime=very_old + 2,
    )
    os.utime(ctx_hop2, (very_old + 2, very_old + 2))

    prep_hop1 = sdir / "prepared-hop1-mid"
    (prep_hop1 / "ready").mkdir(parents=True, mode=0o700)
    hop1_dec = prep_hop1 / "ready" / "decision.json"
    hop1_sha = _write_json(
        hop1_dec,
        {"ok": True, "decision": "wait", "opaque_nested": {"upstream": hop2_sha}},
        mtime=very_old + 3,
    )
    _write_json(
        prep_hop1 / "ready" / "decision.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(hop1_dec),
            "sha256": hop1_sha,
        },
        mtime=very_old + 3,
    )
    os.utime(prep_hop1 / "ready", (very_old + 3, very_old + 3))
    os.utime(prep_hop1, (very_old + 3, very_old + 3))

    # 4. Unreferenced expired siblings (must be reclaimed once budget suffices).
    prep_unref = sdir / "prepared-unref-del"
    (prep_unref / "ready").mkdir(parents=True, mode=0o700)
    unref_dec = prep_unref / "ready" / "decision.json"
    unref_sha = _write_json(unref_dec, {"ok": True, "decision": "wait", "tag": "drop"}, mtime=very_old + 4)
    _write_json(
        prep_unref / "ready" / "decision.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(unref_dec),
            "sha256": unref_sha,
        },
        mtime=very_old + 4,
    )
    os.utime(prep_unref / "ready", (very_old + 4, very_old + 4))
    os.utime(prep_unref, (very_old + 4, very_old + 4))
    ctx_unref = _make_small_settled_capture(sdir, "context-unref-del", mtime=very_old + 5)

    # 5. Retained sibling referencing prep_data_sha, hop1_sha, and uppercase ctx_rdr_file_sha across 64 KiB split,
    # with ZERO directory names in its payload!
    kept_prep = sdir / "prepared-kept-recent"
    (kept_prep / "ready").mkdir(parents=True, mode=0o700)
    _write_json(kept_prep / "ready" / "decision.json", {"ok": True, "decision": "wait"}, mtime=now - 1.0)
    os.utime(kept_prep / "ready", (now - 1.0, now - 1.0))
    os.utime(kept_prep, (now - 1.0, now - 1.0))

    kept_ctx = sdir / "context-kept-recent"
    kept_ctx.mkdir(mode=0o700)
    kept_proj = kept_ctx / "projection.json"
    lead = (
        f'{{"ok":true,"claim_source_sha256":"{prep_data_sha}",'
        f'"hop1":"{hop1_sha}","pad":"'
    )
    pad_a = "g" * (65_536 - len(lead) - 20)
    kept_raw = (lead + pad_a + ctx_rdr_file_sha.upper() + "g" * 4096 + '"}').encode("utf-8")
    for forbidden in (prep_ref.name, ctx_rdr_ref.name, prep_hop1.name, ctx_hop2.name):
        assert forbidden.encode("utf-8") not in kept_raw
    kept_proj.write_bytes(kept_raw)
    os.utime(kept_proj, (now - 1.0, now - 1.0))
    _write_json(
        kept_ctx / "projection.reader.json",
        {
            "schema_version": "context_capture_read_reference_v1",
            "path": str(kept_proj),
            "sha256": sha256(kept_raw).hexdigest(),
        },
        mtime=now - 1.0,
    )
    os.utime(kept_ctx, (now - 1.0, now - 1.0))

    # Baseline check: `loopx quota context-read` succeeds before pruning.
    pre_read = run_source_cli(
        [
            "--registry", str(registry_path), "--runtime-root", str(runtime_root),
            "--format", "json", "quota", "context-read",
            "--capture-file", str(prep_dec), "--capture-sha256", prep_data_sha,
        ]
    )
    assert pre_read.returncode == 0, pre_read.stderr

    # Subcase A: Tight refscan budget (1,024 bytes) fails closed and preserves even unreferenced candidates.
    res_tight = maybe_prune_context_delivery_root(
        root,
        runtime_root=runtime_root,
        min_age_seconds=86400.0,
        keep_recent_per_prefix=1,
        max_ref_scan_bytes_per_sweep=1024,
        min_sweep_interval_seconds=0.0,
        now=now,
    )
    assert res_tight.swept is True
    assert res_tight.deleted == 0
    assert prep_unref.is_dir() and ctx_unref.is_dir()

    # Subcase B: Automatic prune triggered by `capture_context_recovery` reclaims unreferenced siblings
    # while preserving all SHA-256-referenced siblings!
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_KEEP_RECENT", "1")
    monkeypatch.setenv("LOOPX_CONTEXT_DELIVERY_SWEEP_INTERVAL_SECONDS", "0")
    rec_out = capture_context_recovery({"ok": True, "trigger": "auto"}, runtime_root=runtime_root)
    assert Path(str(rec_out["path"])).is_file()
    assert not prep_unref.exists()
    assert not ctx_unref.exists()
    assert prep_ref.is_dir()
    assert ctx_rdr_ref.is_dir()
    assert prep_hop1.is_dir()
    assert ctx_hop2.is_dir()

    # Subcase C: Explicit `loopx quota context-prune --execute --drain` also preserves SHA-256-referenced
    # siblings while reclaiming a newly seeded unreferenced expired readiness-* sibling.
    rdy_unref = sdir / "readiness-unref-del"
    rdy_unref.mkdir(mode=0o700)
    _write_json(rdy_unref / "decision.json", {"ok": True, "decision": "wait"}, mtime=very_old + 6)
    os.utime(rdy_unref, (very_old + 6, very_old + 6))
    rdy_kept = sdir / "readiness-kept-recent"
    rdy_kept.mkdir(mode=0o700)
    _write_json(rdy_kept / "decision.json", {"ok": True, "decision": "wait"}, mtime=now - 1.0)
    os.utime(rdy_kept, (now - 1.0, now - 1.0))

    drained = run_source_cli(
        [
            "--registry", str(registry_path), "--runtime-root", str(runtime_root),
            "--format", "json", "quota", "context-prune",
            "--execute", "--drain", "--prune-keep-recent", "1",
        ]
    )
    assert drained.returncode == 0, drained.stderr
    assert json.loads(drained.stdout)["deleted"] >= 1
    assert not rdy_unref.exists()
    assert prep_ref.is_dir()
    assert ctx_rdr_ref.is_dir()
    assert prep_hop1.is_dir()
    assert ctx_hop2.is_dir()

    # Decisive check: `loopx quota context-read` STILL exits 0 on all SHA-256-referenced captures!
    for cfile, csha in ((prep_dec, prep_data_sha), (hop1_dec, hop1_sha), (hop2_proj, hop2_sha)):
        post = run_source_cli(
            [
                "--registry", str(registry_path), "--runtime-root", str(runtime_root),
                "--format", "json", "quota", "context-read",
                "--capture-file", str(cfile), "--capture-sha256", csha,
            ]
        )
        assert post.returncode == 0, post.stderr
    post_rdr = run_source_cli(
        [
            "--registry", str(registry_path), "--runtime-root", str(runtime_root),
            "--format", "json", "quota", "context-read",
            "--reference-file", str(ctx_rdr),
        ]
    )
    assert post_rdr.returncode == 0, post_rdr.stderr
