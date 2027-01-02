"""M2/M3 6-cell controlled matrix evaluation, complete cost accounting, and RSI lineage.

Implements the exact attribution design from RFC Section 9:
- Control policies: native / passive / governed
- Substrates: worktree / layerfs
- Single aggregate budget charging coordinator + all workers + failed branches
- Paired difference-of-differences with bootstrap 95% confidence interval
- Explicit inconclusive guard when CI spans zero (no premature uplift claim)
- RSI evidence-to-adoption lineage summary (positive/negative findings reused)
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from .contracts import (
    AttemptRecord,
    ControlPolicy,
    ExplorationFinding,
    MatrixReport,
    ReceiverAdoptionRecord,
    SpendCostBreakdown,
    WorkspaceSubstrate,
)


SCHEMA_VERSION = "loopx_layerfs_matrix_report_v0"


@dataclass(frozen=True)
class CellSummary:
    cell_key: str
    policy: str
    substrate: str
    attempts: int
    accepted: int
    accepted_rate: float
    mean_compute_s: float | None
    mean_billed_usd: float | None
    known_mean_billed_usd: float | None
    mean_tokens: float | None
    mean_physical_bytes: float
    mean_logical_bytes: float
    cost_complete_count: int
    cost_coverage_ratio: float
    over_budget_count: int
    status_counts: dict[str, int]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cell_key": self.cell_key,
            "policy": self.policy,
            "substrate": self.substrate,
            "attempts": self.attempts,
            "accepted": self.accepted,
            "accepted_rate": round(self.accepted_rate, 4),
            "mean_compute_s": None if self.mean_compute_s is None else round(self.mean_compute_s, 4),
            "mean_billed_usd": None if self.mean_billed_usd is None else round(self.mean_billed_usd, 6),
            "known_mean_billed_usd": None if self.known_mean_billed_usd is None else round(self.known_mean_billed_usd, 6),
            "mean_tokens": None if self.mean_tokens is None else round(self.mean_tokens, 2),
            "mean_physical_bytes": round(self.mean_physical_bytes, 1),
            "mean_logical_bytes": round(self.mean_logical_bytes, 1),
            "cost_complete_count": self.cost_complete_count,
            "cost_coverage_ratio": round(self.cost_coverage_ratio, 4),
            "over_budget_count": self.over_budget_count,
            "status_counts": self.status_counts,
        }


@dataclass(frozen=True)
class DifferenceInDifferencesResult:
    contrast: str
    paired_count: int
    point_estimate: float | None
    ci_95_low: float | None
    ci_95_high: float | None
    conclusion: str  # "joint_positive" | "joint_negative" | "inconclusive" | "insufficient_pairs"
    incomplete_pair_count: int = 0
    missing_cells: tuple[str, ...] = ()
    failed_pair_cell_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "contrast": self.contrast,
            "paired_count": self.paired_count,
            "point_estimate": None if self.point_estimate is None else round(self.point_estimate, 4),
            "ci_95_low": None if self.ci_95_low is None else round(self.ci_95_low, 4),
            "ci_95_high": None if self.ci_95_high is None else round(self.ci_95_high, 4),
            "conclusion": self.conclusion,
            "incomplete_pair_count": self.incomplete_pair_count,
            "missing_cells": list(self.missing_cells),
            "failed_pair_cell_count": self.failed_pair_cell_count,
        }


def _cell_key(policy: ControlPolicy, substrate: WorkspaceSubstrate) -> str:
    return f"{policy.value}:{substrate.value}"


def _summarize_cell(key: str, records: list[AttemptRecord]) -> CellSummary:
    n = len(records)
    policy, substrate = key.split(":", 1)
    accepted = sum(1 for r in records if r.accepted_repair)
    complete = [r for r in records if r.costs.cost_complete]
    complete_count = len(complete)
    all_cost_complete = n > 0 and complete_count == n
    status_counts: dict[str, int] = {}
    for r in records:
        status_counts[r.status] = status_counts.get(r.status, 0) + 1
    return CellSummary(
        cell_key=key,
        policy=policy,
        substrate=substrate,
        attempts=n,
        accepted=accepted,
        accepted_rate=(accepted / n) if n else 0.0,
        # Keep full-sample means as unknown (None) whenever cost telemetry is incomplete
        # so missing timeout bills never depress the reported cell average.
        mean_compute_s=(sum(r.costs.total_compute_s for r in complete) / n) if all_cost_complete else None,
        mean_billed_usd=(sum(r.costs.billed_model_cost_usd for r in complete) / n) if all_cost_complete else None,
        known_mean_billed_usd=(sum(r.costs.billed_model_cost_usd for r in complete) / complete_count) if complete_count else None,
        mean_tokens=(sum(r.costs.total_tokens for r in complete) / n) if all_cost_complete else None,
        mean_physical_bytes=sum(r.costs.physical_store_bytes for r in records) / n if n else 0.0,
        mean_logical_bytes=sum(r.costs.logical_history_bytes for r in records) / n if n else 0.0,
        cost_complete_count=complete_count,
        cost_coverage_ratio=(complete_count / n) if n else 0.0,
        over_budget_count=sum(1 for r in records if not r.within_budget()),
        status_counts=status_counts,
    )


def compute_paired_dod(
    records: list[AttemptRecord],
    *,
    bootstrap_samples: int = 1000,
    seed: int = 42,
) -> DifferenceInDifferencesResult:
    """Compute paired DoD: (G-F - G-W) - (N-F - N-W) on accepted_repair outcome.

    Rejects duplicate ``(task_id, seed, cell_key)`` keys deterministically so input
    ordering can never alter the attribution conclusion, and reports missing arms
    plus non-accepted/failed attempt denominators explicitly.
    """
    required_cells = (
        "governed:layerfs",
        "governed:worktree",
        "native:layerfs",
        "native:worktree",
    )
    index: dict[tuple[str, int, str], float] = {}
    status_by_key: dict[tuple[str, int, str], str] = {}
    for r in records:
        key = (r.task_id, r.seed, _cell_key(r.policy, r.substrate))
        if key in index:
            raise ValueError(f"duplicate attempt record for paired key {key!r}")
        index[key] = 1.0 if r.accepted_repair else 0.0
        status_by_key[key] = r.status

    pair_keys = sorted({(r.task_id, r.seed) for r in records})
    diffs: list[float] = []
    incomplete_pair_count = 0
    missing_cells: list[str] = []
    failed_pair_cell_count = 0
    for task_id, s in pair_keys:
        needed = tuple((task_id, s, cell) for cell in required_cells)
        missing = [f"{task_id}#{s}:{cell}" for task, sd, cell in needed if (task, sd, cell) not in index]
        if missing:
            incomplete_pair_count += 1
            missing_cells.extend(missing)
            continue
        gf, gw, nf, nw = (index[k] for k in needed)
        failed_pair_cell_count += sum(
            1 for k in needed if status_by_key[k] != "accepted"
        )
        diffs.append((gf - gw) - (nf - nw))

    if not diffs:
        return DifferenceInDifferencesResult(
            contrast="(governed:layerfs - governed:worktree) - (native:layerfs - native:worktree)",
            paired_count=0,
            point_estimate=None,
            ci_95_low=None,
            ci_95_high=None,
            conclusion="insufficient_pairs",
            incomplete_pair_count=incomplete_pair_count,
            missing_cells=tuple(missing_cells),
            failed_pair_cell_count=failed_pair_cell_count,
        )

    mean_est = sum(diffs) / len(diffs)
    rng = random.Random(seed)
    n = len(diffs)
    boot_means = sorted(
        sum(diffs[rng.randrange(n)] for _ in range(n)) / n
        for _ in range(bootstrap_samples)
    )
    lo = boot_means[int(0.025 * (bootstrap_samples - 1))]
    hi = boot_means[int(0.975 * (bootstrap_samples - 1))]
    if lo > 0:
        conclusion = "joint_positive"
    elif hi < 0:
        conclusion = "joint_negative"
    else:
        conclusion = "inconclusive"
    return DifferenceInDifferencesResult(
        contrast="(governed:layerfs - governed:worktree) - (native:layerfs - native:worktree)",
        paired_count=n,
        point_estimate=mean_est,
        ci_95_low=lo,
        ci_95_high=hi,
        conclusion=conclusion,
        incomplete_pair_count=incomplete_pair_count,
        missing_cells=tuple(missing_cells),
        failed_pair_cell_count=failed_pair_cell_count,
    )


def estimate_break_even_branches(
    *,
    worktree_cold_setup_s: float,
    worktree_marginal_fork_s: float,
    layerfs_cold_setup_s: float,
    layerfs_marginal_fork_s: float,
) -> float | None:
    """Return branch count where LayerFS setup overhead breaks even against worktrees."""
    delta_marginal = worktree_marginal_fork_s - layerfs_marginal_fork_s
    if delta_marginal <= 0:
        return None
    delta_cold = layerfs_cold_setup_s - worktree_cold_setup_s
    if delta_cold <= 0:
        return 1.0
    return delta_cold / delta_marginal


def _summarize_rsi_lineage(records: list[AttemptRecord]) -> dict[str, Any]:
    total_findings = 0
    negative_findings = 0
    adopted_findings = 0
    verified_adoptions = 0
    oracle_passed_after_adoption = 0
    unmatched_adoptions = 0
    for r in records:
        total_findings += len(r.findings)
        negative_findings += sum(1 for f in r.findings if f.outcome == "negative")
        finding_keys = {(f.finding_id, f.commit_id) for f in r.findings}
        for a in r.adoptions:
            if (a.adopted_finding_id, a.source_commit_id) not in finding_keys:
                unmatched_adoptions += 1
                continue
            adopted_findings += 1
            if a.next_work_performed:
                verified_adoptions += 1
                if a.oracle_passed:
                    oracle_passed_after_adoption += 1
    return {
        "total_findings": total_findings,
        "negative_findings_retained": negative_findings,
        "findings_adopted_by_receiver": adopted_findings,
        "receiver_adoptions_with_new_work": verified_adoptions,
        "oracle_passed_after_adoption": oracle_passed_after_adoption,
        "unmatched_adoptions": unmatched_adoptions,
    }


def evaluate_matrix(
    records: list[AttemptRecord],
    *,
    study_label: str,
    budget_limit_usd: float,
    bootstrap_samples: int = 1000,
    seed: int = 42,
) -> MatrixReport:
    """Aggregate paired records into an RFC-compliant M2/M3 MatrixReport.

    Enforces a single fixed aggregate budget across all records so cell over-budget
    counts, warnings, and Markdown headers always share one denominator and threshold.
    """
    mismatched = [
        (r.task_id, r.seed, _cell_key(r.policy, r.substrate), r.budget_limit_usd)
        for r in records
        if abs(r.budget_limit_usd - budget_limit_usd) > 1e-9
    ]
    if mismatched:
        sample_task, sample_seed, sample_cell, sample_limit = mismatched[0]
        raise ValueError(
            f"mismatched budget_limit_usd: study limit {budget_limit_usd:.4f} USD != "
            f"record limit {sample_limit:.4f} USD at ({sample_task}, seed={sample_seed}, cell={sample_cell})"
        )

    grouped: dict[str, list[AttemptRecord]] = {}
    for r in records:
        key = _cell_key(r.policy, r.substrate)
        grouped.setdefault(key, []).append(r)

    cells = {k: _summarize_cell(k, grouped[k]).to_dict() for k in sorted(grouped)}
    dod = compute_paired_dod(records, bootstrap_samples=bootstrap_samples, seed=seed)
    rsi = _summarize_rsi_lineage(records)

    warnings: list[str] = []
    incomplete = sum(1 for r in records if not r.costs.cost_complete)
    if incomplete:
        warnings.append(f"{incomplete} attempt(s) have incomplete cost telemetry; complete-cost claim withheld.")
    over_budget = sum(1 for r in records if not r.within_budget())
    if over_budget:
        warnings.append(f"{over_budget} attempt(s) exceeded declared aggregate budget {budget_limit_usd:.4f} USD.")
    if dod.conclusion == "inconclusive":
        warnings.append("Paired 95% CI spans zero; interaction effect remains inconclusive.")

    return MatrixReport(
        schema_version=SCHEMA_VERSION,
        study_label=study_label,
        budget_limit_usd=budget_limit_usd,
        cells=cells,
        difference_in_differences=dod.to_dict(),
        rsi_lineage_summary=rsi,
        warnings=tuple(warnings),
    )


def run_synthetic_matrix_demo(seed: int = 7) -> MatrixReport:
    """Deterministic synthetic 6-cell smoke run (schema/pipeline demo only, NOT a real uplift claim)."""
    rng = random.Random(seed)
    budget = 2.0
    tasks = ("#6869-spend-ledger", "ts-monorepo-synth-1", "rust-workspace-synth-1")
    records: list[AttemptRecord] = []
    for task_id in tasks:
        for rep in range(5):
            for policy in ControlPolicy:
                for substrate in WorkspaceSubstrate:
                    is_layerfs = substrate is WorkspaceSubstrate.LAYERFS
                    is_gov = policy is ControlPolicy.GOVERNED
                    # Synthetic placeholder outcomes strictly for pipeline verification.
                    p_accept = 0.45 + (0.15 if is_gov else 0.0) + (0.05 if is_layerfs else 0.0)
                    accepted = rng.random() < p_accept
                    findings: tuple[ExplorationFinding, ...] = ()
                    adoptions: tuple[ReceiverAdoptionRecord, ...] = ()
                    if is_gov:
                        fid = f"{task_id}-{rep}-{substrate.value}-f1"
                        findings = (
                            ExplorationFinding(
                                finding_id=fid,
                                worker_id="w1",
                                commit_id="c0002",
                                hypothesis="skip malformed lines",
                                outcome="negative",
                                summary="violates fail-closed oracle",
                                evidence_ref="sha256:synthetic",
                            ),
                        )
                        adoptions = (
                            ReceiverAdoptionRecord(
                                receiver_id="w2",
                                adopted_finding_id=fid,
                                source_commit_id="c0002",
                                result_commit_id="c0003",
                                verified_manifest_digest="sha256:synthetic",
                                next_work_performed=True,
                                oracle_passed=accepted,
                            ),
                        )
                    records.append(
                        AttemptRecord(
                            task_id=task_id,
                            seed=rep,
                            policy=policy,
                            substrate=substrate,
                            accepted_repair=accepted,
                            status="accepted" if accepted else "rejected",
                            branch_count=4 if is_layerfs else 2,
                            budget_limit_usd=budget,
                            costs=SpendCostBreakdown(
                                cold_setup_s=8.0 if is_layerfs else 3.0,
                                dependency_prep_s=2.0,
                                mount_fork_s=0.4 if is_layerfs else 1.8,
                                tool_exec_s=12.0,
                                commit_capture_s=0.6 if is_layerfs else 0.9,
                                validation_s=3.5,
                                cleanup_s=0.4,
                                coordinator_tokens=1200 if is_gov else 0,
                                worker_tokens=6500,
                                billed_model_cost_usd=1.42 if is_gov else 1.25,
                                physical_store_bytes=18_000_000 if is_layerfs else 92_000_000,
                                logical_history_bytes=92_000_000,
                                cost_complete=True,
                            ),
                            findings=findings,
                            adoptions=adoptions,
                        )
                    )
    return evaluate_matrix(
        records,
        study_label="synthetic-pipeline-smoke-not-real-uplift",
        budget_limit_usd=budget,
        bootstrap_samples=500,
        seed=seed,
    )


def render_markdown_report(report: MatrixReport) -> str:
    """Render a concise Markdown summary table matching RFC Section 9."""
    lines = [
        f"# LoopX x LayerFS Matrix Report (`{report.study_label}`)",
        "",
        f"- Schema: `{report.schema_version}` | Budget limit: `${report.budget_limit_usd:.2f}`",
        "",
        "| Cell | Attempts | Accepted | Rate | Mean Compute (s) | Mean Cost (USD) | Physical Bytes |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key, cell in report.cells.items():
        compute_col = "unknown" if cell["mean_compute_s"] is None else f"{cell['mean_compute_s']:.2f}"
        if cell["mean_billed_usd"] is None:
            known = cell.get("known_mean_billed_usd")
            known_note = f"; known={known:.3f}" if known is not None else ""
            cost_col = f"unknown ({cell['cost_complete_count']}/{cell['attempts']}{known_note})"
        else:
            cost_col = f"{cell['mean_billed_usd']:.3f}"
        lines.append(
            f"| `{key}` | {cell['attempts']} | {cell['accepted']} | "
            f"{cell['accepted_rate']*100:.1f}% | {compute_col} | "
            f"{cost_col} | {int(cell['mean_physical_bytes']):,} |"
        )
    dod = report.difference_in_differences
    lines.extend(
        [
            "",
            f"**DoD Attribution (`{dod['contrast']}`):** "
            f"estimate={dod['point_estimate']}, 95% CI=[{dod['ci_95_low']}, {dod['ci_95_high']}], "
            f"conclusion=`{dod['conclusion']}` (pairs={dod['paired_count']}).",
            "",
            f"**RSI Lineage:** {report.rsi_lineage_summary}",
        ]
    )
    if report.warnings:
        lines.append("")
        lines.append("## Warnings")
        for w in report.warnings:
            lines.append(f"- {w}")
    return "\n".join(lines) + "\n"
