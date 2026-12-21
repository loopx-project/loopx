"""Typed contracts for the LoopX x LayerFS exploration evaluation harness.

Follows docs/architecture/rfcs/layerfs-engineering-exploration-evaluation-v0.md:
- Separates Explore finding lineage from workspace filesystem ancestry.
- Enforces complete attempt cost accounting (including failed/discarded branches).
- Preserves unknown/unverified states without turning missing data into zero cost.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ControlPolicy(str, Enum):
    NATIVE = "native"
    PASSIVE = "passive"
    GOVERNED = "governed"


class WorkspaceSubstrate(str, Enum):
    WORKTREE = "worktree"
    LAYERFS = "layerfs"


class OperationStatus(str, Enum):
    OK = "ok"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"
    FAILED = "failed"
    REFUSED = "refused"


@dataclass(frozen=True)
class CommitRef:
    """Immutable workspace checkpoint identity (not a Git commit or Goal outcome)."""

    commit_id: str
    root_digest: str
    parent_commit_id: str | None
    store_id: str


@dataclass(frozen=True)
class WorkspaceManifest:
    """Binds a candidate experiment to exact source/environment/evaluator identities."""

    task_id: str
    experiment_id: str
    provider_name: str
    base_commit: str
    store_id: str
    commit: CommitRef
    evaluator_revision: str
    ignored_paths_preserved: tuple[str, ...] = ()
    symlinks_preserved: tuple[str, ...] = ()


@dataclass(frozen=True)
class SpendCostBreakdown:
    """Complete cost accounting for one attempt (RFC Section 9).

    Missing trace/billing measurements must set ``cost_complete=False`` rather than
    silently defaulting to zero.
    """

    cold_setup_s: float = 0.0
    dependency_prep_s: float = 0.0
    mount_fork_s: float = 0.0
    tool_exec_s: float = 0.0
    commit_capture_s: float = 0.0
    conflict_repair_s: float = 0.0
    handoff_s: float = 0.0
    validation_s: float = 0.0
    export_s: float = 0.0
    cleanup_s: float = 0.0
    coordinator_tokens: int = 0
    worker_tokens: int = 0
    billed_model_cost_usd: float = 0.0
    physical_store_bytes: int = 0
    logical_history_bytes: int = 0
    cost_complete: bool = True

    @property
    def total_compute_s(self) -> float:
        return (
            self.cold_setup_s
            + self.dependency_prep_s
            + self.mount_fork_s
            + self.tool_exec_s
            + self.commit_capture_s
            + self.conflict_repair_s
            + self.handoff_s
            + self.validation_s
            + self.export_s
            + self.cleanup_s
        )

    @property
    def total_tokens(self) -> int:
        return self.coordinator_tokens + self.worker_tokens

    def to_dict(self) -> dict[str, Any]:
        return {
            "cold_setup_s": round(self.cold_setup_s, 6),
            "dependency_prep_s": round(self.dependency_prep_s, 6),
            "mount_fork_s": round(self.mount_fork_s, 6),
            "tool_exec_s": round(self.tool_exec_s, 6),
            "commit_capture_s": round(self.commit_capture_s, 6),
            "conflict_repair_s": round(self.conflict_repair_s, 6),
            "handoff_s": round(self.handoff_s, 6),
            "validation_s": round(self.validation_s, 6),
            "export_s": round(self.export_s, 6),
            "cleanup_s": round(self.cleanup_s, 6),
            "total_compute_s": round(self.total_compute_s, 6),
            "coordinator_tokens": self.coordinator_tokens,
            "worker_tokens": self.worker_tokens,
            "total_tokens": self.total_tokens,
            "billed_model_cost_usd": round(self.billed_model_cost_usd, 6),
            "physical_store_bytes": self.physical_store_bytes,
            "logical_history_bytes": self.logical_history_bytes,
            "cost_complete": self.cost_complete,
        }


@dataclass(frozen=True)
class ExplorationFinding:
    """Scoped producer evidence attached to a workspace commit (Explore graph)."""

    finding_id: str
    worker_id: str
    commit_id: str
    hypothesis: str
    outcome: str  # "positive" | "negative" | "inconclusive"
    summary: str
    evidence_ref: str


@dataclass(frozen=True)
class ReceiverAdoptionRecord:
    """Evidence that a receiver consumed a scoped finding and performed new work."""

    receiver_id: str
    adopted_finding_id: str
    source_commit_id: str
    result_commit_id: str
    verified_manifest_digest: str
    next_work_performed: bool
    oracle_passed: bool


@dataclass(frozen=True)
class AttemptRecord:
    """Single paired experimental attempt (kept even on failure or timeout)."""

    task_id: str
    seed: int
    policy: ControlPolicy
    substrate: WorkspaceSubstrate
    accepted_repair: bool
    status: str  # "accepted" | "rejected" | "timeout" | "setup_failed" | "unknown"
    branch_count: int
    budget_limit_usd: float
    costs: SpendCostBreakdown
    findings: tuple[ExplorationFinding, ...] = ()
    adoptions: tuple[ReceiverAdoptionRecord, ...] = ()
    failure_reason: str = ""

    def within_budget(self) -> bool:
        return self.costs.billed_model_cost_usd <= self.budget_limit_usd + 1e-12


@dataclass(frozen=True)
class ConformanceCheckResult:
    """Result for one RFC A1-A4 deterministic conformance assertion."""

    claim_id: str  # "A1" | "A2" | "A3" | "A4"
    name: str
    passed: bool
    detail: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "name": self.name,
            "passed": self.passed,
            "detail": self.detail,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class MatrixReport:
    """Complete JSON-serializable report for an M2/M3 controlled evaluation."""

    schema_version: str
    study_label: str
    budget_limit_usd: float
    cells: dict[str, dict[str, Any]]
    difference_in_differences: dict[str, Any]
    rsi_lineage_summary: dict[str, Any]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "study_label": self.study_label,
            "budget_limit_usd": self.budget_limit_usd,
            "cells": self.cells,
            "difference_in_differences": self.difference_in_differences,
            "rsi_lineage_summary": self.rsi_lineage_summary,
            "warnings": list(self.warnings),
        }
