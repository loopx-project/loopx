"""Tests for mandatory TypeScript typecheck and diff volume budget in canary premerge."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from loopx.canary.planner import DEFAULT_CATALOG_PATH
from loopx.canary.premerge import (
    build_premerge_validation_gate,
    compute_premerge_volume_budget,
)


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _init_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    catalog = repo / "docs" / "concepts" / "interaction-pattern-catalog.md"
    catalog.parent.mkdir(parents=True)
    catalog.write_bytes(DEFAULT_CATALOG_PATH.read_bytes())
    (repo / "README.md").write_text("# Demo\n", encoding="utf-8")
    _git(repo, "init")
    _git(repo, "config", "user.name", "Premerge Test")
    _git(repo, "config", "user.email", "premerge@example.invalid")
    _git(repo, "add", "README.md", "docs")
    _git(repo, "commit", "-m", "base")
    _git(repo, "branch", "-M", "base")
    _git(repo, "checkout", "-b", "feature")
    return repo


def test_control_plane_and_workbench_typecheck_fail_closed_on_compile_error(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    (repo / "tsconfig.control-plane.json").write_text("{}\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps(
            {
                "name": "fixture",
                "private": True,
                "scripts": {
                    "typecheck:control-plane": (
                        "node -e \"console.error('TS2769: No overload matches this call'); process.exit(2)\""
                    )
                },
            }
        ),
        encoding="utf-8",
    )
    ts_test = repo / "tests" / "control_plane_ts" / "broken.test.ts"
    ts_test.parent.mkdir(parents=True)
    ts_test.write_text("const broken: number = 'oops';\n", encoding="utf-8")
    _git(repo, "add", "tsconfig.control-plane.json", "package.json", "tests/control_plane_ts/broken.test.ts")
    _git(repo, "commit", "-m", "broken ts")

    gate = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["tests/control_plane_ts/broken.test.ts"],
        base_ref="base",
        tier="quick",
        execute=True,
    )
    assert gate["ok"] is False
    assert gate["gate"]["status"] == "failed"
    assert gate["gate"]["merge_gate_passed"] is False
    ts_checks = [c for c in gate["direct_checks"] if c["id"] == "control_plane_typecheck"]
    assert len(ts_checks) == 1
    assert ts_checks[0]["ok"] is False
    assert "TS2769" in ts_checks[0]["stderr_tail"]

    wb_pkg = repo / "apps" / "workbench" / "packages" / "daemon"
    wb_pkg.mkdir(parents=True)
    (wb_pkg / "package.json").write_text(
        json.dumps({"name": "@loopx/workbench-daemon", "scripts": {"typecheck": "node -e \"process.exit(0)\""}}),
        encoding="utf-8",
    )
    (wb_pkg / "src.ts").write_text("export const ok = 1;\n", encoding="utf-8")
    (repo / "package.json").write_text(
        json.dumps({"name": "fixture", "private": True, "scripts": {"typecheck:control-plane": "node -e \"process.exit(0)\""}}),
        encoding="utf-8",
    )
    _git(repo, "add", "package.json", "apps/workbench/packages/daemon/package.json", "apps/workbench/packages/daemon/src.ts")
    _git(repo, "commit", "-m", "fix ts and add workbench pkg")

    fixed_gate = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["tests/control_plane_ts/broken.test.ts", "apps/workbench/packages/daemon/src.ts"],
        base_ref="base",
        tier="quick",
        execute=True,
    )
    check_ids = {c["id"]: c["ok"] for c in fixed_gate["direct_checks"]}
    assert check_ids["control_plane_typecheck"] is True
    assert check_ids["workbench_daemon_typecheck"] is True


def test_volume_budget_classifies_fast_slow_lanes_and_holds_pure_additive_bloat(tmp_path: Path) -> None:
    repo = _init_git_repo(tmp_path)
    small_mod = repo / "packages" / "demo" / "helper.ts"
    small_mod.parent.mkdir(parents=True)
    small_mod.write_text("\n".join(f"export const v{i} = {i};" for i in range(40)) + "\n", encoding="utf-8")
    _git(repo, "add", "packages/demo/helper.ts")
    _git(repo, "commit", "-m", "small fast lane slice")

    fast_budget = compute_premerge_volume_budget(
        ["packages/demo/helper.ts"], base_ref="base", repo_root=repo
    )
    assert fast_budget["measured"] is True
    assert fast_budget["fast_lane_eligible"] is True
    assert fast_budget["review_lane"] == "fast_lane"
    assert fast_budget["architecture_bloat_detected"] is False
    assert fast_budget["added_production_files"] == ["packages/demo/helper.ts"]

    bloat_mod = repo / "packages" / "demo" / "parallel_controller.ts"
    bloat_mod.write_text("\n".join(f"export const line{i} = {i};" for i in range(1600)) + "\n", encoding="utf-8")
    _git(repo, "add", "packages/demo/parallel_controller.ts")
    _git(repo, "commit", "-m", "pure additive bloat")

    bloat_gate = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=["packages/demo/helper.ts", "packages/demo/parallel_controller.ts"],
        base_ref="base",
        tier="quick",
        execute=True,
    )
    assert bloat_gate["volume_budget"]["architecture_bloat_detected"] is True
    assert bloat_gate["volume_budget"]["review_lane"] == "slow_lane"
    assert "architecture_bloat_pure_additive" in bloat_gate["volume_budget"]["reasons"]
    assert bloat_gate["gate"]["status"] == "manual_review_required"
    assert bloat_gate["gate"]["merge_gate_passed"] is False
    assert any(
        hold.get("kind") == "architecture_volume_budget"
        for hold in bloat_gate["classification"]["manual_holds"]
    )


def test_delegation_assigns_benchmark_review_only_on_a_clean_validated_head(tmp_path: Path) -> None:
    import pytest

    from loopx.canary.premerge import apply_change_quality_verification

    repo = _init_git_repo(tmp_path)
    # The miniature checkout supplies its own executable catalog checks.
    for script in ("control_plane/control-plane-maintainability-ratchet-smoke.py",
                   "semantic-vocabulary-drift-smoke.py", "benchmark-run-permission-policy-smoke.py"):
        smoke = repo / "examples" / script
        smoke.parent.mkdir(parents=True, exist_ok=True)
        smoke.write_text("from pathlib import Path\nassert Path('benchmark/input.txt').read_text() == 'valid'\n")
        _git(repo, "add", str(smoke))
    _git(repo, "commit", "-m", "fixture checks")
    _git(repo, "branch", "-f", "base", "HEAD")
    path = "benchmark/input.txt"
    (repo / path).parent.mkdir()
    (repo / path).write_text("valid")
    _git(repo, "add", path)
    _git(repo, "commit", "-m", "change")
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()

    def check(auth="yes", *, execute=True, paths=None):
        return build_premerge_validation_gate(
            repo_root=repo, changed_files=paths or [path], base_ref="base", execute=execute,
            self_merge_authorization=auth, tier="quick",
        )

    for other in (check("no"), check("unknown"), check(execute=False)):
        assert other["gate"]["status"] == "manual_review_required"
        assert "self_review_head" not in other["gate"]
    payload = check()
    gate = payload["gate"]
    assert gate["status"] == "self_review_required" and gate["self_review_head"] == head
    assert gate["automated_checks_passed"] and gate["manual_hold_count"] == 1
    assert not gate["merge_gate_passed"] and not gate["self_merge_allowed"]
    apply_change_quality_verification(payload, {"ok": False, "enforcement_applied": True})
    assert "self_review_head" not in gate and not gate["automated_checks_passed"]
    with pytest.raises(ValueError, match="complete committed diff"):
        check(paths=["README.md"])
    (repo / path).write_text("invalid")
    with pytest.raises(ValueError, match="clean checkout"):
        check()
    _git(repo, "commit", "-am", "broken")
    failed = check()["gate"]
    assert failed["status"] == "failed" and "self_review_head" not in failed
