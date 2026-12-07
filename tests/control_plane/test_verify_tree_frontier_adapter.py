"""End-to-end tests for the Python VerifyTreeFrontier thin adapter over Effect Runtime."""
from __future__ import annotations

import pytest

from loopx.control_plane.effect_runtime import restart_effect_runtime
from loopx.control_plane.verify_tree_frontier import project_verify_tree_frontier


@pytest.fixture(autouse=True)
def _cleanup_effect_runtime():
    yield
    restart_effect_runtime(wait_for_exit=True)


def test_project_verify_tree_frontier_roundtrip_and_m3_defaults():
    result = project_verify_tree_frontier(
        trigger="workspace_guard_stall",
        max_items=5,
        touched_contracts=["loopx/control_plane/quota/run_decision.ts"],
    )
    assert result["schema_version"] == "loopx_verify_tree_frontier_v0"
    assert result["pack_id"] == "loopx-self-host"
    assert result["authority_mode"] == "adjudicated_consumer"
    assert result["returned_gap_count"] <= 5
    obligation = result["incident_obligation"]
    assert obligation["schema_version"] == "loopx_incident_verify_tree_obligation_v0"
    assert obligation["diagnose_layer_first"] == "control_plane_before_agent_prose"
    assert obligation["can_mutate_adjudicating_packs"] is False


def test_project_verify_tree_frontier_maintainer_mode_and_invalid_inputs():
    maintainer = project_verify_tree_frontier(
        trigger="self_repair",
        authority_mode="pack_maintainer",
        max_items=3,
    )
    assert maintainer["authority_mode"] == "pack_maintainer"
    assert maintainer["incident_obligation"]["can_mutate_adjudicating_packs"] is True

    with pytest.raises(Exception, match="invalid_verify_tree_authority_mode|authority_mode"):
        project_verify_tree_frontier(authority_mode="forged_mode")
