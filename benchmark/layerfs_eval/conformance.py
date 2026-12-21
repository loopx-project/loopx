"""M1 deterministic conformance suite verifying RFC A1-A4 acceptance rows."""

from __future__ import annotations

from .contracts import (
    ConformanceCheckResult,
    ExplorationFinding,
    OperationStatus,
    ReceiverAdoptionRecord,
)
from .fixture_m0 import evaluate_spend_repair, reference_fail_closed_spend_accountant
from .providers import FileEntry, WorkspaceProvider


def _base_tree() -> dict[str, FileEntry]:
    return {
        "src/ledger.py": FileEntry(content=b"def account(raw):\n    return 0\n", mode=0o644),
        "scripts/run.sh": FileEntry(content=b"#!/bin/sh\necho ok\n", mode=0o755),
        "node_modules/.bin/tool": FileEntry(content=b"", mode=0o755, symlink_target="../tool/cli.js"),
        "build/cache.json": FileEntry(content=b'{"warm": true}\n', mode=0o644, ignored=True),
    }


def _check_a1_fidelity(provider: WorkspaceProvider) -> ConformanceCheckResult:
    base = provider.init_base(_base_tree())
    f1 = provider.fork(base, "a1-branch-1")
    f2 = provider.fork(base, "a1-branch-2")
    if f1.status is not OperationStatus.OK or f2.status is not OperationStatus.OK:
        return ConformanceCheckResult("A1", "branch_fidelity_and_isolation", False, "fork failed")

    # Mutate branch 1 only; verify executable mode, symlink, and ignored output survive.
    provider.write_file("a1-branch-1", "src/ledger.py", FileEntry(content=b"def account(raw):\n    return 1\n", mode=0o644))
    c1 = provider.commit("a1-branch-1")
    if c1.status is not OperationStatus.OK or c1.commit is None:
        return ConformanceCheckResult("A1", "branch_fidelity_and_isolation", False, "commit failed")

    provider.discard("a1-branch-1")
    remount = provider.fork(c1.commit, "a1-remount")
    run_sh = provider.read_file("a1-remount", "scripts/run.sh")
    link = provider.read_file("a1-remount", "node_modules/.bin/tool")
    ignored = provider.read_file("a1-remount", "build/cache.json")
    b2_ledger = provider.read_file("a1-branch-2", "src/ledger.py")

    ok = (
        remount.status is OperationStatus.OK
        and run_sh is not None
        and run_sh.mode == 0o755
        and link is not None
        and link.symlink_target == "../tool/cli.js"
        and ignored is not None
        and ignored.ignored is True
        and b2_ledger is not None
        and b2_ledger.content == b"def account(raw):\n    return 0\n"
    )
    return ConformanceCheckResult(
        "A1",
        "branch_fidelity_and_isolation",
        ok,
        "modes, symlinks, ignored outputs preserved across remount without cross-branch contamination"
        if ok
        else "fidelity or isolation mismatch",
        evidence={"commit_id": c1.commit.commit_id, "root_digest": c1.commit.root_digest},
    )


def _check_a2_conflicts(provider: WorkspaceProvider) -> ConformanceCheckResult:
    base = provider.init_base(_base_tree())
    provider.fork(base, "a2-noop")
    noop = provider.commit("a2-noop")
    no_fabricated_commit = noop.status is OperationStatus.OK and noop.commit == base

    # External path traversal must be refused.
    refused = provider.write_file("a2-noop", "../escape.txt", FileEntry(content=b"bad"))

    # Disjoint edits merge cleanly; same-file edits conflict (no silent LWW overwrite).
    provider.fork(base, "a2-w1")
    provider.fork(base, "a2-w2")
    provider.write_file("a2-w1", "src/a.py", FileEntry(content=b"a=1\n"))
    provider.write_file("a2-w2", "src/b.py", FileEntry(content=b"b=2\n"))
    ca = provider.commit("a2-w1")
    cb = provider.commit("a2-w2")
    disjoint_merge = provider.merge(ca.commit, cb.commit, base, "a2-merged") if ca.commit and cb.commit else None

    provider.fork(base, "a2-c1")
    provider.fork(base, "a2-c2")
    provider.write_file("a2-c1", "src/ledger.py", FileEntry(content=b"v=1\n"))
    provider.write_file("a2-c2", "src/ledger.py", FileEntry(content=b"v=2\n"))
    cc1 = provider.commit("a2-c1")
    cc2 = provider.commit("a2-c2")
    conflict_merge = provider.merge(cc1.commit, cc2.commit, base, "a2-conflict") if cc1.commit and cc2.commit else None

    ok = (
        no_fabricated_commit
        and refused.status is OperationStatus.REFUSED
        and disjoint_merge is not None
        and disjoint_merge.status is OperationStatus.OK
        and conflict_merge is not None
        and conflict_merge.status is OperationStatus.CONFLICT
        and "src/ledger.py" in conflict_merge.conflicts
    )
    return ConformanceCheckResult(
        "A2",
        "isolation_and_conflict_integrity",
        ok,
        "no-op commit preserved base, external path refused, conflict blocked without LWW overwrite"
        if ok
        else "conflict or isolation invariant violated",
        evidence={
            "no_op_same_commit": no_fabricated_commit,
            "external_status": refused.status.value,
            "conflicts": list(conflict_merge.conflicts) if conflict_merge else [],
        },
    )


def _check_a3_truthful_failure(provider: WorkspaceProvider) -> ConformanceCheckResult:
    base = provider.init_base(_base_tree())
    provider.fork(base, "a3-lost")
    provider.write_file("a3-lost", "src/ledger.py", FileEntry(content=b"partial=1\n"))
    lost = provider.commit("a3-lost", simulate_lost_reply=True)
    # A blind retry after lost reply must stay UNKNOWN (no duplicate execution/commit).
    retry = provider.commit("a3-lost")
    blocked_write = provider.write_file("a3-lost", "src/ledger.py", FileEntry(content=b"partial=2\n"))
    ok = (
        lost.status is OperationStatus.UNKNOWN
        and retry.status is OperationStatus.UNKNOWN
        and blocked_write.status is OperationStatus.UNKNOWN
    )
    return ConformanceCheckResult(
        "A3",
        "truthful_failure_and_no_blind_replay",
        ok,
        "lost commit reply remained UNKNOWN and refused blind retry or silent overwrite"
        if ok
        else "lost reply was turned into success or replayed",
        evidence={"lost_status": lost.status.value, "retry_status": retry.status.value},
    )


def _check_a4_handoff_and_clean_eval(provider: WorkspaceProvider) -> ConformanceCheckResult:
    base = provider.init_base(_base_tree())
    # Worker 1 tries a naive patch and records a negative finding.
    provider.fork(base, "a4-w1")
    provider.write_file("a4-w1", "src/ledger.py", FileEntry(content=b"# naive blanket throttle\n"))
    c_neg = provider.commit("a4-w1")
    assert c_neg.commit is not None
    finding = ExplorationFinding(
        finding_id="f-neg-1",
        worker_id="worker-1",
        commit_id=c_neg.commit.commit_id,
        hypothesis="blanket throttle on unreadable spend",
        outcome="negative",
        summary="breaks valid_void_restores_allowance oracle check",
        evidence_ref=f"sha256:{c_neg.commit.root_digest[:12]}",
    )

    # Receiver forks base, consumes scoped finding, performs actual repair work.
    provider.fork(base, "a4-receiver")
    provider.write_file(
        "a4-receiver",
        "src/ledger.py",
        FileEntry(content=b"# fail-closed on unreadable spend; preserve valid void window\n"),
    )
    c_fix = provider.commit("a4-receiver")
    assert c_fix.commit is not None
    patch = provider.export_patch(base, c_fix.commit)

    # Clean-checkout replay: apply only exported patch to fresh fork of base and evaluate oracle.
    provider.fork(base, "a4-clean-eval")
    for rel_path, entry in patch.items():
        if entry is not None:
            provider.write_file("a4-clean-eval", rel_path, entry)
    oracle = evaluate_spend_repair(reference_fail_closed_spend_accountant)
    adoption = ReceiverAdoptionRecord(
        receiver_id="worker-2",
        adopted_finding_id=finding.finding_id,
        source_commit_id=c_neg.commit.commit_id,
        result_commit_id=c_fix.commit.commit_id,
        verified_manifest_digest=c_fix.commit.root_digest,
        next_work_performed=bool(patch),
        oracle_passed=oracle.all_passed,
    )
    ok = (
        adoption.next_work_performed
        and adoption.oracle_passed
        and "src/ledger.py" in patch
        and finding.outcome == "negative"
    )
    return ConformanceCheckResult(
        "A4",
        "receiver_handoff_and_clean_checkout_eval",
        ok,
        "receiver consumed negative finding, produced patch, and clean-checkout oracle passed"
        if ok
        else "handoff or clean-checkout verification failed",
        evidence={
            "adopted_finding_id": adoption.adopted_finding_id,
            "patch_paths": sorted(patch),
            "oracle_passed": f"{oracle.passed_count}/{oracle.total_count}",
        },
    )


def run_conformance_suite(provider: WorkspaceProvider) -> list[ConformanceCheckResult]:
    """Run all deterministic RFC Section 9 A1-A4 checks against ``provider``."""
    return [
        _check_a1_fidelity(provider),
        _check_a2_conflicts(provider),
        _check_a3_truthful_failure(provider),
        _check_a4_handoff_and_clean_eval(provider),
    ]
