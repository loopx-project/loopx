"""Thin Python transport adapter for the TypeScript VerifyTreeFrontier owner.

All frontier ranking (M1 Behavior-Before-Efficiency), M3 write-boundary authority
mode gating (`adjudicated_consumer` vs `pack_maintainer`), incident obligations,
and public-safe external pack summaries stay owned by
`loopx/control_plane/verify_tree/frontier.ts`.
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from .effect_runtime import effect_runtime_result


def project_verify_tree_frontier(
    *,
    trigger: str = "explicit_query",
    authority_mode: str = "adjudicated_consumer",
    max_items: int | None = None,
    inspect_external_packs: bool = False,
    repo_root: str | Path | None = None,
    touched_contracts: Sequence[str] | None = None,
    candidate_node_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Query the single TypeScript VerifyTreeFrontier owner via Effect Runtime."""
    params: dict[str, Any] = {
        "trigger": trigger,
        "authority_mode": authority_mode,
        "inspect_external_packs": bool(inspect_external_packs),
    }
    if max_items is not None:
        params["max_items"] = max_items
    if repo_root is not None:
        params["repo_root"] = str(repo_root)
    if touched_contracts is not None:
        params["touched_contracts"] = list(touched_contracts)
    if candidate_node_ids is not None:
        params["candidate_node_ids"] = list(candidate_node_ids)
    return dict(effect_runtime_result("verify_tree.frontier.project", params))
