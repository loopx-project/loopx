"""LoopX x LayerFS multi-agent exploration evaluation harness (RFC #7405 / Issue #7406).

Pure-stdlib, offline-verifiable M0-M3 evaluation building blocks:
- M0: frozen fail-closed spend-ledger fixture (#6869-shaped) and independent oracle
- M1: provider protocol and A1-A4 deterministic conformance checks
- M2/M3: 6-cell controlled matrix, complete cost accounting, paired DoD attribution,
  and RSI evidence-to-adoption lineage reporting
"""

from .conformance import run_conformance_suite
from .contracts import (
    AttemptRecord,
    CommitRef,
    ConformanceCheckResult,
    ControlPolicy,
    ExplorationFinding,
    MatrixReport,
    OperationStatus,
    ReceiverAdoptionRecord,
    SpendCostBreakdown,
    WorkspaceManifest,
    WorkspaceSubstrate,
)
from .fixture_m0 import (
    baseline_fail_open_spend_accountant,
    evaluate_spend_repair,
    reference_fail_closed_spend_accountant,
)
from .matrix_eval import (
    CellSummary,
    DifferenceInDifferencesResult,
    evaluate_matrix,
    render_markdown_report,
    run_synthetic_matrix_demo,
)
from .providers import InMemorySnapshotProvider, LocalWorktreeProvider, WorkspaceProvider

__all__ = [
    "AttemptRecord",
    "CellSummary",
    "CommitRef",
    "ConformanceCheckResult",
    "ControlPolicy",
    "DifferenceInDifferencesResult",
    "ExplorationFinding",
    "InMemorySnapshotProvider",
    "LocalWorktreeProvider",
    "MatrixReport",
    "OperationStatus",
    "ReceiverAdoptionRecord",
    "SpendCostBreakdown",
    "WorkspaceManifest",
    "WorkspaceProvider",
    "WorkspaceSubstrate",
    "baseline_fail_open_spend_accountant",
    "evaluate_matrix",
    "evaluate_spend_repair",
    "reference_fail_closed_spend_accountant",
    "render_markdown_report",
    "run_conformance_suite",
    "run_synthetic_matrix_demo",
]
