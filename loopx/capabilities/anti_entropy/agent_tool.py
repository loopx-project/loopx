from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .cli import run_anti_entropy_verify
from .contract import RetirementBasis
from .duplicate_kernel import KernelSpec
from .loopx_duplicate_kernel_config import LOOPX_CANONICAL_KERNELS


def anti_entropy_inspect(
    *,
    diff_text: str,
    retirement_basis: Mapping[str, Any] | RetirementBasis | None = None,
    goal_id: str | None = None,
    workspace: str | Path | None = None,
    shadow_duplicate_kernels: bool = False,
    canonical_kernels: Sequence[KernelSpec] = LOOPX_CANONICAL_KERNELS,
) -> dict[str, Any]:
    """Inspect unified diff against a declared retirement basis and diff hygiene rules.

    This tool allows autonomous agents to verify that deprecated symbols and files
    are genuinely decommissioned (delete-first) and that no ghost code or zombie
    wrappers are reintroduced, returning an immutable structured receipt. Symbol
    retirement certification requires an explicitly bound ``workspace`` holding
    the complete post-change sources.
    """
    return run_anti_entropy_verify(
        diff_text=diff_text,
        basis_data=retirement_basis,
        goal_id=goal_id,
        workspace=workspace,
        shadow_duplicate_kernels=shadow_duplicate_kernels,
        canonical_kernels=canonical_kernels,
    )
