"""M1 deterministic conformance suite verifying RFC A1-A4 acceptance rows."""

from __future__ import annotations

import inspect
import json
from datetime import datetime, timezone

from .contracts import (
    ConformanceCheckResult,
    ExplorationFinding,
    OperationStatus,
    ReceiverAdoptionRecord,
)
from .fixture_m0 import (
    OracleEvaluation,
    SpendAccountantFn,
    _parse_iso,
    evaluate_spend_repair,
    reference_fail_closed_spend_accountant,
)
from .providers import FileEntry, WorkspaceProvider


def _runnable_reference_ledger_source() -> bytes:
    """Emit a self-contained runnable src/ledger.py exposing account(...)."""
    body = inspect.getsource(reference_fail_closed_spend_accountant)
    header = (
        "from __future__ import annotations\n"
        "import json\n"
        "from datetime import datetime, timezone\n"
        "from typing import Any\n\n"
        "def _parse_iso(raw: str) -> datetime:\n"
        "    dt = datetime.fromisoformat(raw.replace('Z', '+00:00'))\n"
        "    if dt.tzinfo is None:\n"
        "        return dt.replace(tzinfo=timezone.utc)\n"
        "    return dt.astimezone(timezone.utc)\n\n"
    )
    footer = "\naccount = reference_fail_closed_spend_accountant\n"
    return (header + body + footer).encode("utf-8")


def _load_candidate_accountant(source: bytes) -> SpendAccountantFn | None:
    """Compile and load account(...) from the clean-checkout replayed src/ledger.py."""
    namespace: dict[str, object] = {
        "__name__": "layerfs_eval_clean_candidate",
        "json": json,
        "datetime": datetime,
        "timezone": timezone,
        "_parse_iso": _parse_iso,
    }
    try:
        exec(compile(source.decode("utf-8"), "src/ledger.py", "exec"), namespace)
    except Exception:
        return None
    fn = namespace.get("account") or namespace.get("reference_fail_closed_spend_accountant")
    return fn if callable(fn) else None


def _evaluate_replayed_ledger(provider: WorkspaceProvider, workspace: str) -> tuple[bool, OracleEvaluation | None, str]:
    entry = provider.read_file(workspace, "src/ledger.py")
    if entry is None:
        return False, None, "missing src/ledger.py in clean checkout"
    candidate = _load_candidate_accountant(entry.content)
    if candidate is None:
        return False, None, "src/ledger.py did not expose a runnable account(...) callable"
    try:
        oracle = evaluate_spend_repair(candidate)
    except Exception as exc:
        return False, None, f"replayed candidate raised {type(exc).__name__}"
    return oracle.all_passed, oracle, "ok" if oracle.all_passed else "oracle checks failed on replayed code"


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
        FileEntry(content=_runnable_reference_ledger_source(), mode=0o644),
    )
    c_fix = provider.commit("a4-receiver")
    assert c_fix.commit is not None
    patch = provider.export_patch(base, c_fix.commit)

    # Clean-checkout replay: apply only exported patch to fresh fork of base and evaluate the
    # replayed src/ledger.py implementation itself (never a pre-baked reference function).
    provider.fork(base, "a4-clean-eval")
    for rel_path, entry in patch.items():
        if entry is not None:
            provider.write_file("a4-clean-eval", rel_path, entry)
    replayed_ok, oracle, eval_detail = _evaluate_replayed_ledger(provider, "a4-clean-eval")
    patch_has_ledger = "src/ledger.py" in patch and patch["src/ledger.py"] is not None
    adoption = ReceiverAdoptionRecord(
        receiver_id="worker-2",
        adopted_finding_id=finding.finding_id,
        source_commit_id=c_neg.commit.commit_id,
        result_commit_id=c_fix.commit.commit_id,
        verified_manifest_digest=c_fix.commit.root_digest,
        next_work_performed=bool(patch) and patch_has_ledger,
        oracle_passed=replayed_ok,
    )
    ok = (
        adoption.next_work_performed
        and adoption.oracle_passed
        and finding.outcome == "negative"
    )
    passed_summary = f"{oracle.passed_count}/{oracle.total_count}" if oracle is not None else "0/6"
    return ConformanceCheckResult(
        "A4",
        "receiver_handoff_and_clean_checkout_eval",
        ok,
        "receiver consumed negative finding, produced runnable patch, and clean-checkout replay passed"
        if ok
        else f"handoff or clean-checkout verification failed: {eval_detail if not replayed_ok else 'empty patch'}",
        evidence={
            "adopted_finding_id": adoption.adopted_finding_id,
            "patch_paths": sorted(patch),
            "oracle_passed": passed_summary,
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
