from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .contract import (
    ANTI_ENTROPY_CAPABILITY_ID,
    RetirementBasis,
)
from .duplicate_kernel import (
    KernelSpec,
    evaluate_duplicate_kernels_shadow,
    iter_added_python_paths,
)
from .loopx_duplicate_kernel_config import LOOPX_CANONICAL_KERNELS
from .oracles import evaluate_diff_hygiene

_MAX_SHADOW_SOURCE_BYTES = 2_000_000


def _load_workspace_source_files(
    diff_text: str, workspace: str | Path | None
) -> dict[str, str]:
    """Read post-image Python sources for diff-touched files from the bound workspace."""
    if workspace is None:
        return {}
    root = Path(workspace).resolve()
    if not root.is_dir():
        return {}
    sources: dict[str, str] = {}
    for rel_path in iter_added_python_paths(diff_text):
        candidate = (root / rel_path).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            continue
        if not candidate.is_file():
            continue
        try:
            if candidate.stat().st_size > _MAX_SHADOW_SOURCE_BYTES:
                continue
            sources[rel_path] = candidate.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return sources


def run_anti_entropy_verify(
    *,
    diff_text: str,
    basis_data: Any = None,
    goal_id: str | None = None,
    workspace: str | Path | None = None,
    shadow_duplicate_kernels: bool = False,
    canonical_kernels: Sequence[KernelSpec] = LOOPX_CANONICAL_KERNELS,
) -> dict[str, Any]:
    """Verify exact diff hygiene and delete-first compliance, returning structured payload.

    ``workspace`` explicitly binds the post-change sources used to verify symbol
    retirement. Without it, verdicts can reject but never certify retirement
    (AE004 insufficient source evidence).
    """
    basis = (
        basis_data
        if isinstance(basis_data, RetirementBasis)
        else (RetirementBasis.from_dict(basis_data) if basis_data is not None else None)
    )
    receipt = evaluate_diff_hygiene(diff_text, basis, workspace=workspace)

    blocking_count = sum(1 for f in receipt.findings if f.severity == "blocking")
    advisory_count = sum(1 for f in receipt.findings if f.severity == "advisory")

    payload: dict[str, Any] = {
        "ok": receipt.verdict == "passed",
        "command": "verify",
        "capability_id": ANTI_ENTROPY_CAPABILITY_ID,
        "goal_id": goal_id,
        "verdict": receipt.verdict,
        "receipt": receipt.to_dict(),
        "finding_count": len(receipt.findings),
        "blocking_finding_count": blocking_count,
        "advisory_finding_count": advisory_count,
        "retired_symbols": list(receipt.retired_symbols),
    }
    if shadow_duplicate_kernels:
        payload["shadow_duplicate_kernels"] = evaluate_duplicate_kernels_shadow(
            diff_text,
            source_files=_load_workspace_source_files(diff_text, workspace),
            canonical_kernels=canonical_kernels,
        )
    return payload
