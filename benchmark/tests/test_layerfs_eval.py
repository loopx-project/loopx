"""Tests for LoopX x LayerFS offline M0-M3 evaluation harness (Issue #7406)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from benchmark.layerfs_eval import (
    AttemptRecord,
    ControlPolicy,
    ExplorationFinding,
    InMemorySnapshotProvider,
    LocalWorktreeProvider,
    OperationStatus,
    ReceiverAdoptionRecord,
    SpendCostBreakdown,
    WorkspaceSubstrate,
    baseline_fail_open_spend_accountant,
    evaluate_matrix,
    evaluate_spend_repair,
    reference_fail_closed_spend_accountant,
    render_markdown_report,
    run_conformance_suite,
    run_synthetic_matrix_demo,
)
from benchmark.layerfs_eval.cli import main as cli_main
from benchmark.layerfs_eval.matrix_eval import (
    compute_paired_dod,
    estimate_break_even_branches,
)
from benchmark.layerfs_eval.providers import FileEntry


def test_m0_oracle_rejects_fail_open_baseline_and_accepts_fail_closed() -> None:
    bad = evaluate_spend_repair(baseline_fail_open_spend_accountant)
    good = evaluate_spend_repair(reference_fail_closed_spend_accountant)

    assert bad.all_passed is False
    bad_ids = {c.case_id for c in bad.cases if not c.passed}
    assert {
        "missing_artifact_fail_closed",
        "malformed_line_fail_closed",
        "truncated_tail_fail_closed",
    }.issubset(bad_ids)
    assert good.all_passed is True
    assert good.passed_count == good.total_count == 6


def test_conformance_a1_to_a4_pass_on_in_memory_snapshot_provider() -> None:
    provider = InMemorySnapshotProvider()
    results = run_conformance_suite(provider)

    assert [r.claim_id for r in results] == ["A1", "A2", "A3", "A4"]
    assert all(r.passed for r in results), results


def test_conformance_a1_to_a4_pass_on_local_worktree_provider(tmp_path: Path) -> None:
    provider = LocalWorktreeProvider(tmp_path / "wt")
    results = run_conformance_suite(provider)

    assert [r.claim_id for r in results] == ["A1", "A2", "A3", "A4"]
    assert all(r.passed for r in results), results


def test_a4_rejects_unchanged_baseline_and_empty_patch(tmp_path: Path) -> None:
    class UnchangedBaselineProvider(InMemorySnapshotProvider):
        def export_patch(self, base, head):  # type: ignore[override]
            return {"src/ledger.py": FileEntry(content=b"def account(raw):\n    return 0\n", mode=0o644)}

    class EmptyPatchProvider(InMemorySnapshotProvider):
        def export_patch(self, base, head):  # type: ignore[override]
            return {}

    unchanged = {r.claim_id: r for r in run_conformance_suite(UnchangedBaselineProvider())}["A4"]
    assert unchanged.passed is False
    assert unchanged.evidence["oracle_passed"] == "0/6"

    empty = {r.claim_id: r for r in run_conformance_suite(EmptyPatchProvider())}["A4"]
    assert empty.passed is False
    assert empty.evidence["oracle_passed"] == "0/6"

    fixed = {r.claim_id: r for r in run_conformance_suite(LocalWorktreeProvider(tmp_path / "wt-ok"))}["A4"]
    assert fixed.passed is True
    assert fixed.evidence["oracle_passed"] == "6/6"


def test_dod_rejects_duplicate_keys_regardless_of_order_and_reports_missing_cells() -> None:
    def make_rec(seed: int, pol: ControlPolicy, sub: WorkspaceSubstrate, ok: bool, status: str) -> AttemptRecord:
        return AttemptRecord(
            task_id="t1",
            seed=seed,
            policy=pol,
            substrate=sub,
            accepted_repair=ok,
            status=status,
            branch_count=2,
            budget_limit_usd=2.0,
            costs=SpendCostBreakdown(billed_model_cost_usd=1.0, cost_complete=True),
        )

    base: list[AttemptRecord] = []
    for s in range(6):
        base.extend(
            [
                make_rec(s, ControlPolicy.GOVERNED, WorkspaceSubstrate.LAYERFS, True, "accepted"),
                make_rec(s, ControlPolicy.GOVERNED, WorkspaceSubstrate.WORKTREE, False, "rejected"),
                make_rec(s, ControlPolicy.NATIVE, WorkspaceSubstrate.LAYERFS, False, "rejected"),
                make_rec(s, ControlPolicy.NATIVE, WorkspaceSubstrate.WORKTREE, False, "rejected"),
            ]
        )
    dups = [
        make_rec(s, ControlPolicy.GOVERNED, WorkspaceSubstrate.LAYERFS, False, "setup_failed")
        for s in range(6)
    ]

    with pytest.raises(ValueError, match="duplicate attempt record"):
        compute_paired_dod(base + dups)
    with pytest.raises(ValueError, match="duplicate attempt record"):
        compute_paired_dod(dups + base)

    # Removing one cell from seed 0 leaves 5 complete pairs and explicitly reports the missing arm.
    missing_one = [
        r for r in base if not (r.seed == 0 and r.policy is ControlPolicy.GOVERNED and r.substrate is WorkspaceSubstrate.LAYERFS)
    ]
    res = compute_paired_dod(missing_one, bootstrap_samples=400, seed=1)
    assert res.paired_count == 5
    assert res.incomplete_pair_count == 1
    assert res.missing_cells == ("t1#0:governed:layerfs",)
    assert res.failed_pair_cell_count == 15


def test_workspace_discard_does_not_gc_committed_history() -> None:
    provider = InMemorySnapshotProvider()
    base = provider.init_base({"a.txt": FileEntry(content=b"hello" * 100)})
    provider.fork(base, "w1")
    provider.write_file("w1", "a.txt", FileEntry(content=b"world" * 100))
    c1 = provider.commit("w1")
    assert c1.status is OperationStatus.OK and c1.commit is not None
    before_bytes = provider.physical_store_bytes()

    provider.discard("w1")
    # RFC Section 4/8: Workspace discard never reclaims append-only history.
    assert provider.physical_store_bytes() == before_bytes
    assert provider.fork(c1.commit, "w2").status is OperationStatus.OK
    assert provider.read_file("w2", "a.txt") == FileEntry(content=b"world" * 100)


def test_workspace_reuse_refuses_dirty_or_unknown_and_prevents_patch_leak_across_providers(tmp_path: Path) -> None:
    mem = InMemorySnapshotProvider()
    wt = LocalWorktreeProvider(tmp_path / "wt")

    for provider in (mem, wt):
        base = provider.init_base({"a.txt": FileEntry(content=b"base")})
        assert provider.fork(base, "w").status is OperationStatus.OK
        assert provider.write_file("w", "a.txt", FileEntry(content=b"dirty")).status is OperationStatus.OK

        # 1) Reusing a dirty workspace ID without discard() is refused BEFORE touching disk or cache.
        refused_dirty = provider.fork(base, "w")
        assert refused_dirty.status is OperationStatus.REFUSED
        assert provider.read_file("w", "a.txt") == FileEntry(content=b"dirty")
        if isinstance(provider, LocalWorktreeProvider):
            assert (tmp_path / "wt" / "_workspaces" / "w" / "a.txt").read_bytes() == b"dirty"

        # 2) Reusing an UNKNOWN (lost-reply) workspace ID without discard() is also refused.
        lost = provider.commit("w", simulate_lost_reply=True)
        assert lost.status is OperationStatus.UNKNOWN
        assert provider.fork(base, "w").status is OperationStatus.REFUSED

        # 3) Explicit discard("w") + fork(base, "w") resets disk, read_file, list_entries, and export_patch cleanly.
        provider.discard("w")
        refork = provider.fork(base, "w")
        assert refork.status is OperationStatus.OK
        assert provider.read_file("w", "a.txt") == FileEntry(content=b"base")
        if isinstance(provider, LocalWorktreeProvider):
            assert (tmp_path / "wt" / "_workspaces" / "w" / "a.txt").read_bytes() == b"base"

        assert provider.write_file("w", "b.txt", FileEntry(content=b"new")).status is OperationStatus.OK
        c_b = provider.commit("w")
        assert c_b.status is OperationStatus.OK and c_b.commit is not None
        patch_b = provider.export_patch(base, c_b.commit)
        # Old uncommitted edit to a.txt must NEVER leak into the new b.txt patch.
        assert patch_b == {"b.txt": FileEntry(content=b"new")}

        # 4) Reusing a clean (already committed, non-dirty) workspace ID resets working tree & cache consistently.
        clean_refork = provider.fork(base, "w")
        assert clean_refork.status is OperationStatus.OK
        assert provider.read_file("w", "a.txt") == FileEntry(content=b"base")
        assert provider.read_file("w", "b.txt") is None
        if isinstance(provider, LocalWorktreeProvider):
            assert (tmp_path / "wt" / "_workspaces" / "w" / "a.txt").read_bytes() == b"base"
            assert not (tmp_path / "wt" / "_workspaces" / "w" / "b.txt").exists()
        assert provider.write_file("w", "c.txt", FileEntry(content=b"only-c")).status is OperationStatus.OK
        c_c = provider.commit("w")
        assert c_c.status is OperationStatus.OK and c_c.commit is not None
        assert provider.export_patch(base, c_c.commit) == {"c.txt": FileEntry(content=b"only-c")}


def test_a2_and_a3_reject_interrupted_commits_and_reverted_empty_commits_while_keeping_mode_and_symlink_changes(
    tmp_path: Path,
) -> None:
    mem = InMemorySnapshotProvider()
    wt = LocalWorktreeProvider(tmp_path / "wt-a2a3")

    for provider in (mem, wt):
        base = provider.init_base(
            {
                "a": FileEntry(content=b"base", mode=0o644),
                "link": FileEntry(content=b"", mode=0o755, symlink_target="target-v1"),
            }
        )

        # 1) A3: partial write + mark_interrupted -> commit MUST fail before saving; history stays unchanged.
        logical_before = provider.logical_history_bytes()
        physical_before = provider.physical_store_bytes()
        assert provider.fork(base, "w-int").status is OperationStatus.OK
        assert provider.write_file("w-int", "a", FileEntry(content=b"partial")).status is OperationStatus.OK
        provider.mark_interrupted("w-int")
        res_int = provider.commit("w-int")
        assert res_int.status is OperationStatus.REFUSED
        assert res_int.commit is None
        assert provider.logical_history_bytes() == logical_before
        assert provider.physical_store_bytes() == physical_before
        # Unchanged workspace marked interrupted must also reject commit BEFORE no-op fast path.
        assert provider.fork(base, "w-int-clean").status is OperationStatus.OK
        provider.mark_interrupted("w-int-clean")
        res_int_clean = provider.commit("w-int-clean")
        assert res_int_clean.status is OperationStatus.REFUSED
        assert res_int_clean.commit is None
        # Cannot refork over interrupted workspace without explicit discard().
        assert provider.fork(base, "w-int").status is OperationStatus.REFUSED
        provider.discard("w-int")
        assert provider.fork(base, "w-int").status is OperationStatus.OK
        assert provider.write_file("w-int", "a", FileEntry(content=b"clean-after-discard")).status is OperationStatus.OK
        c_recovered = provider.commit("w-int")
        assert c_recovered.status is OperationStatus.OK and c_recovered.commit is not None
        assert provider.export_patch(base, c_recovered.commit) == {"a": FileEntry(content=b"clean-after-discard")}

        # 2) A2: base -> partial -> base reverted edit MUST return original base CommitRef without empty commit.
        logical_before_rev = provider.logical_history_bytes()
        assert provider.fork(base, "w-rev").status is OperationStatus.OK
        assert provider.write_file("w-rev", "a", FileEntry(content=b"partial")).status is OperationStatus.OK
        assert provider.write_file("w-rev", "a", FileEntry(content=b"base")).status is OperationStatus.OK
        c_rev = provider.commit("w-rev")
        assert c_rev.status is OperationStatus.OK
        assert c_rev.commit == base
        assert provider.export_patch(base, c_rev.commit) == {}
        assert provider.logical_history_bytes() == logical_before_rev

        # 3) A2: permission-only (0o644 -> 0o755) and symlink-target-only edits DO create real commits.
        assert provider.fork(base, "w-mode").status is OperationStatus.OK
        assert provider.write_file("w-mode", "a", FileEntry(content=b"base", mode=0o755)).status is OperationStatus.OK
        c_mode = provider.commit("w-mode")
        assert c_mode.status is OperationStatus.OK and c_mode.commit is not None and c_mode.commit != base
        assert provider.export_patch(base, c_mode.commit) == {"a": FileEntry(content=b"base", mode=0o755)}

        assert provider.fork(base, "w-link").status is OperationStatus.OK
        assert (
            provider.write_file("w-link", "link", FileEntry(content=b"", mode=0o755, symlink_target="target-v2")).status
            is OperationStatus.OK
        )
        c_link = provider.commit("w-link")
        assert c_link.status is OperationStatus.OK and c_link.commit is not None and c_link.commit != base
        assert provider.export_patch(base, c_link.commit) == {
            "link": FileEntry(content=b"", mode=0o755, symlink_target="target-v2")
        }

    # 4) Verify run_conformance_suite directly surfaces A2 and A3 failure reasons on buggy providers.
    class LeakyConformanceProvider(InMemorySnapshotProvider):
        def commit(self, workspace_id: str, *, simulate_lost_reply: bool = False):  # type: ignore[override]
            ws = self._workspaces[workspace_id]
            if ws.unknown_pending:
                return super().commit(workspace_id, simulate_lost_reply=simulate_lost_reply)
            if simulate_lost_reply:
                return super().commit(workspace_id, simulate_lost_reply=True)
            # Simulate pre-fix bug: ignore ws.interrupted and fabricate empty commit whenever write_file ran.
            new_ref = self._store_tree(ws.working, ws.base_commit.commit_id)
            ws.base_commit = new_ref
            return type(super().commit(workspace_id))(OperationStatus.OK, commit=new_ref, detail="buggy")

    by_id = {r.claim_id: r for r in run_conformance_suite(LeakyConformanceProvider())}
    assert by_id["A2"].passed is False
    assert "empty_commit_on_reverted_edit" in by_id["A2"].detail
    assert by_id["A3"].passed is False
    assert "interrupted_workspace_commit_not_rejected" in by_id["A3"].detail


def test_foreign_and_tampered_commit_refs_rejected_across_providers(tmp_path: Path) -> None:
    pairs = [
        (
            InMemorySnapshotProvider(store_id="store-a"),
            InMemorySnapshotProvider(store_id="store-b"),
            None,
        ),
        (
            LocalWorktreeProvider(tmp_path / "wt-store-a", store_id="store-a"),
            LocalWorktreeProvider(tmp_path / "wt-store-b", store_id="store-b"),
            tmp_path / "wt-store-a",
        ),
    ]

    for prov_a, prov_b, root_a in pairs:
        ref_a = prov_a.init_base({"f": FileEntry(content=b"a")})
        ref_b = prov_b.init_base({"f": FileEntry(content=b"b")})
        assert ref_a.commit_id == ref_b.commit_id
        assert ref_a.root_digest != ref_b.root_digest

        # 1) Foreign store CommitRef with colliding commit_id must be rejected without creating workspace.
        foreign_res = prov_a.fork(ref_b, "foreign")
        assert foreign_res.status is OperationStatus.FAILED
        assert foreign_res.commit is None
        assert prov_a.read_file("foreign", "f") is None

        # 2) Valid local CommitRef forks cleanly and reads expected local tree content.
        local_res = prov_a.fork(ref_a, "existing")
        assert local_res.status is OperationStatus.OK
        assert local_res.commit == ref_a
        assert prov_a.read_file("existing", "f") == FileEntry(content=b"a")
        assert prov_a.write_file("existing", "f", FileEntry(content=b"local-edit")).status is OperationStatus.OK
        c_local = prov_a.commit("existing")
        assert c_local.status is OperationStatus.OK and c_local.commit is not None

        # 3) Mismatched refs (foreign, store_id-only, root_digest-only, parent_commit_id-only)
        # must be rejected BEFORE replacing an existing clean workspace, leaving it untouched.
        tampered_refs = [
            ref_b,
            replace(ref_a, store_id="other-store"),
            replace(ref_a, root_digest="0" * 64),
            replace(ref_a, parent_commit_id="c9999"),
        ]
        for bad_ref in tampered_refs:
            res_new = prov_a.fork(bad_ref, "never-created")
            assert res_new.status is OperationStatus.FAILED
            assert res_new.commit is None
            assert prov_a.read_file("never-created", "f") is None

            res_existing = prov_a.fork(bad_ref, "existing")
            assert res_existing.status is OperationStatus.FAILED
            assert res_existing.commit is None
            assert prov_a.read_file("existing", "f") == FileEntry(content=b"local-edit")
            if root_a is not None:
                assert (root_a / "_workspaces" / "existing" / "f").read_bytes() == b"local-edit"

            merge_bad = prov_a.merge(bad_ref, c_local.commit, ref_a, "existing")
            assert merge_bad.status is OperationStatus.FAILED
            assert prov_a.read_file("existing", "f") == FileEntry(content=b"local-edit")

            with pytest.raises(ValueError, match="unknown or mismatched commit ref"):
                prov_a.export_patch(bad_ref, c_local.commit)
            with pytest.raises(ValueError, match="unknown or mismatched commit ref"):
                prov_a.export_patch(ref_a, bad_ref)

        # 4) Local control: valid ref_a still forks cleanly onto a new workspace and replaces clean "existing".
        ok_refork = prov_a.fork(ref_a, "existing")
        assert ok_refork.status is OperationStatus.OK
        assert ok_refork.commit == ref_a
        assert prov_a.read_file("existing", "f") == FileEntry(content=b"a")


def test_dod_attribution_distinguishes_positive_and_inconclusive() -> None:
    def make_set(gf_ok: bool, gw_ok: bool, nf_ok: bool, nw_ok: bool, seed: int) -> list[AttemptRecord]:
        mapping = [
            (ControlPolicy.GOVERNED, WorkspaceSubstrate.LAYERFS, gf_ok),
            (ControlPolicy.GOVERNED, WorkspaceSubstrate.WORKTREE, gw_ok),
            (ControlPolicy.NATIVE, WorkspaceSubstrate.LAYERFS, nf_ok),
            (ControlPolicy.NATIVE, WorkspaceSubstrate.WORKTREE, nw_ok),
        ]
        return [
            AttemptRecord(
                task_id="t1",
                seed=seed,
                policy=pol,
                substrate=sub,
                accepted_repair=ok,
                status="accepted" if ok else "rejected",
                branch_count=3,
                budget_limit_usd=2.0,
                costs=SpendCostBreakdown(billed_model_cost_usd=1.0, cost_complete=True),
            )
            for pol, sub, ok in mapping
        ]

    # Strong consistent synergy across 6 pairs -> joint_positive
    pos_records: list[AttemptRecord] = []
    for s in range(6):
        pos_records.extend(make_set(True, False, False, False, s))
    pos = compute_paired_dod(pos_records, bootstrap_samples=400, seed=1)
    assert pos.point_estimate == pytest.approx(1.0)
    assert pos.conclusion == "joint_positive"

    # Mixed noise -> inconclusive (95% CI spans 0)
    mixed: list[AttemptRecord] = []
    for s in range(6):
        mixed.extend(make_set(s % 2 == 0, s % 2 == 1, False, False, s))
    inc = compute_paired_dod(mixed, bootstrap_samples=400, seed=1)
    assert inc.conclusion == "inconclusive"


def test_incomplete_cost_and_over_budget_emit_explicit_warnings() -> None:
    f = ExplorationFinding("f1", "w1", "c1", "hyp", "negative", "failed", "sha256:abc")
    a = ReceiverAdoptionRecord("w2", "f1", "c1", "c2", "sha256:def", True, True)
    record = AttemptRecord(
        task_id="t1",
        seed=0,
        policy=ControlPolicy.GOVERNED,
        substrate=WorkspaceSubstrate.LAYERFS,
        accepted_repair=True,
        status="accepted",
        branch_count=4,
        budget_limit_usd=1.0,
        costs=SpendCostBreakdown(billed_model_cost_usd=1.5, cost_complete=False),
        findings=(f,),
        adoptions=(a,),
    )
    report = evaluate_matrix([record], study_label="warn-check", budget_limit_usd=1.0, bootstrap_samples=200)
    assert report.rsi_lineage_summary["oracle_passed_after_adoption"] == 1
    assert any("incomplete cost" in w for w in report.warnings)
    assert any("exceeded declared aggregate budget" in w for w in report.warnings)


def test_missing_cost_telemetry_reports_unknown_instead_of_depressing_mean() -> None:
    def pair(timeout_costs: SpendCostBreakdown, label: str) -> tuple[dict, str]:
        records = [
            AttemptRecord(
                task_id="t1",
                seed=0,
                policy=ControlPolicy.NATIVE,
                substrate=WorkspaceSubstrate.WORKTREE,
                accepted_repair=True,
                status="accepted",
                branch_count=1,
                budget_limit_usd=5.0,
                costs=SpendCostBreakdown(billed_model_cost_usd=2.0, cost_complete=True),
            ),
            AttemptRecord(
                task_id="t1",
                seed=1,
                policy=ControlPolicy.NATIVE,
                substrate=WorkspaceSubstrate.WORKTREE,
                accepted_repair=False,
                status="timeout",
                branch_count=1,
                budget_limit_usd=5.0,
                costs=timeout_costs,
            ),
        ]
        rep = evaluate_matrix(records, study_label=label, budget_limit_usd=5.0, bootstrap_samples=100)
        return rep.cells["native:worktree"], render_markdown_report(rep)

    # Case 1: missing timeout bill -> unknown full-sample mean, known mean=2.0 (1/2)
    cell_miss, md_miss = pair(SpendCostBreakdown(cost_complete=False), "missing-bill")
    assert cell_miss["attempts"] == 2
    assert cell_miss["accepted_rate"] == pytest.approx(0.5)
    assert cell_miss["cost_complete_count"] == 1
    assert cell_miss["mean_billed_usd"] is None
    assert cell_miss["known_mean_billed_usd"] == pytest.approx(2.0)
    assert "unknown (1/2; known=2.000)" in md_miss

    # Case 2: explicit zero bill marked complete -> mean 1.000 (2/2)
    cell_zero, md_zero = pair(SpendCostBreakdown(billed_model_cost_usd=0.0, cost_complete=True), "explicit-zero")
    assert cell_zero["attempts"] == 2
    assert cell_zero["accepted_rate"] == pytest.approx(0.5)
    assert cell_zero["cost_complete_count"] == 2
    assert cell_zero["mean_billed_usd"] == pytest.approx(1.0)
    assert "1.000" in md_zero

    # Case 3: default constructor (explicit 0.0, complete=True) remains distinguishable from missing bill
    cell_default, md_default = pair(SpendCostBreakdown(), "default-complete")
    assert cell_default["cost_complete_count"] == 2
    assert cell_default["mean_billed_usd"] == pytest.approx(1.0)
    assert "1.000" in md_default


def test_evaluate_matrix_rejects_mismatched_record_budget_limit() -> None:
    def make_rec(seed: int, cost: float, limit: float) -> AttemptRecord:
        return AttemptRecord(
            task_id="t1",
            seed=seed,
            policy=ControlPolicy.GOVERNED,
            substrate=WorkspaceSubstrate.LAYERFS,
            accepted_repair=True,
            status="accepted",
            branch_count=2,
            budget_limit_usd=limit,
            costs=SpendCostBreakdown(billed_model_cost_usd=cost, cost_complete=True),
        )

    # Matching fixed budget -> consistent cell count, warning, and Markdown header
    matching = [make_rec(0, 1.5, 2.0), make_rec(1, 2.5, 2.0)]
    report = evaluate_matrix(matching, study_label="matched-budget", budget_limit_usd=2.0, bootstrap_samples=100)
    assert report.cells["governed:layerfs"]["over_budget_count"] == 1
    assert any("1 attempt(s) exceeded declared aggregate budget 2.0000 USD" in w for w in report.warnings)
    assert "Budget limit: `$2.00`" in render_markdown_report(report)

    # Mismatched record budget_limit_usd -> rejected deterministically before aggregation
    mismatched = [make_rec(0, 1.5, 2.0), make_rec(1, 2.5, 5.0)]
    with pytest.raises(ValueError, match="mismatched budget_limit_usd"):
        evaluate_matrix(mismatched, study_label="mismatched-budget", budget_limit_usd=2.0, bootstrap_samples=100)


def test_rsi_lineage_requires_matching_finding_id_and_commit_id() -> None:
    def eval_adoption(adopted_id: str, source_commit: str, next_work: bool, oracle_ok: bool) -> tuple[dict, str]:
        f = ExplorationFinding("f1", "w1", "c1", "hyp", "negative", "failed", "sha256:abc")
        a = ReceiverAdoptionRecord("w2", adopted_id, source_commit, "c2", "sha256:def", next_work, oracle_ok)
        records = [
            AttemptRecord(
                task_id="t1",
                seed=0,
                policy=pol,
                substrate=sub,
                accepted_repair=(pol is ControlPolicy.GOVERNED and sub is WorkspaceSubstrate.LAYERFS),
                status="accepted" if (pol is ControlPolicy.GOVERNED and sub is WorkspaceSubstrate.LAYERFS) else "rejected",
                branch_count=2,
                budget_limit_usd=2.0,
                costs=SpendCostBreakdown(billed_model_cost_usd=1.0, cost_complete=True),
                findings=(f,) if (pol is ControlPolicy.GOVERNED and sub is WorkspaceSubstrate.LAYERFS) else (),
                adoptions=(a,) if (pol is ControlPolicy.GOVERNED and sub is WorkspaceSubstrate.LAYERFS) else (),
            )
            for pol in ControlPolicy
            for sub in WorkspaceSubstrate
        ]
        rep = evaluate_matrix(records, study_label="rsi-match", budget_limit_usd=2.0, bootstrap_samples=100)
        return rep.rsi_lineage_summary, render_markdown_report(rep)

    # 1) Matching (f1, c1) with next_work=True, oracle=True -> 1/1/1
    s1, md1 = eval_adoption("f1", "c1", True, True)
    assert (s1["findings_adopted_by_receiver"], s1["receiver_adoptions_with_new_work"], s1["oracle_passed_after_adoption"], s1["unmatched_adoptions"]) == (1, 1, 1, 0)
    assert "'oracle_passed_after_adoption': 1" in md1

    # 2) Missing finding ID -> 0/0/0, unmatched=1
    s2, md2 = eval_adoption("absent", "c1", True, True)
    assert (s2["findings_adopted_by_receiver"], s2["receiver_adoptions_with_new_work"], s2["oracle_passed_after_adoption"], s2["unmatched_adoptions"]) == (0, 0, 0, 1)
    assert "'oracle_passed_after_adoption': 0" in md2
    assert "'unmatched_adoptions': 1" in md2

    # 3) Mismatched source_commit_id -> 0/0/0, unmatched=1
    s3, md3 = eval_adoption("f1", "c0", True, True)
    assert (s3["findings_adopted_by_receiver"], s3["receiver_adoptions_with_new_work"], s3["oracle_passed_after_adoption"], s3["unmatched_adoptions"]) == (0, 0, 0, 1)
    assert "'unmatched_adoptions': 1" in md3

    # 4) Matching (f1, c1) with next_work=False -> 1/0/0
    s4, md4 = eval_adoption("f1", "c1", False, True)
    assert (s4["findings_adopted_by_receiver"], s4["receiver_adoptions_with_new_work"], s4["oracle_passed_after_adoption"], s4["unmatched_adoptions"]) == (1, 0, 0, 0)
    assert "'receiver_adoptions_with_new_work': 0" in md4


def test_break_even_branches_calculation() -> None:
    assert estimate_break_even_branches(
        worktree_cold_setup_s=3.0,
        worktree_marginal_fork_s=2.0,
        layerfs_cold_setup_s=9.0,
        layerfs_marginal_fork_s=0.5,
    ) == pytest.approx(4.0)
    assert estimate_break_even_branches(
        worktree_cold_setup_s=3.0,
        worktree_marginal_fork_s=0.5,
        layerfs_cold_setup_s=9.0,
        layerfs_marginal_fork_s=1.0,
    ) is None


def test_cli_entrypoints_and_markdown_render(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_main(["m0"]) == 0
    m0 = json.loads(capsys.readouterr().out)
    assert m0["reference_fail_closed"]["all_passed"] is True
    assert m0["baseline_fail_open"]["all_passed"] is False

    assert cli_main(["conformance", "--provider", "layerfs-sim"]) == 0
    conf = json.loads(capsys.readouterr().out)
    assert conf["all_passed"] is True

    assert cli_main(["matrix", "--format", "markdown"]) == 0
    md = capsys.readouterr().out
    assert "DoD Attribution" in md
    assert "RSI Lineage" in md

    report = run_synthetic_matrix_demo()
    assert len(report.cells) == 6
    assert "governed:layerfs" in render_markdown_report(report)
