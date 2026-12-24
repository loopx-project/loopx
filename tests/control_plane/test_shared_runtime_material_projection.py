"""Tests for TypeScript-owned shared-runtime material projection parity and O(1) RPC."""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import run_compaction, shared_runtime_material_projection as mod


def test_build_shared_runtime_material_projection_digest_and_o1_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, str]] = []
    compaction_calls: list[str] = []
    real_rpc = effect_runtime.effect_runtime_projection_result
    real_compaction = effect_runtime.effect_runtime_result

    def spy_rpc(method: str, params: dict[str, Any]) -> Any:
        calls.append((method, str(params.get("operation"))))
        return real_rpc(method, params)

    def spy_compaction(method: str, params: dict[str, Any]) -> Any:
        compaction_calls.append(method)
        return real_compaction(method, params)

    monkeypatch.setattr(mod, "effect_runtime_projection_result", spy_rpc)
    monkeypatch.setattr(run_compaction, "effect_runtime_result", spy_compaction, raising=False)

    source_row = {
        "generated_at": "2026-12-25T00:00:00Z",
        "goal_id": "goal-op",
        "classification": "operator_gate_recorded",
        "recommended_action": "never_copy_this",
        "runtime_projection_route": {"route_id": "route-42"},
        "operator_gate": {
            "gate": "release",
            "decision": "approve",
            "reason_summary": "中文审批结论",
            "secret": "drop",
        },
        "operator_gate_resume_contract": {
            "version": "v1",
            "gate_id": "gate-42",
            "resulting_action": "strip_me",
            "interrupt_payload": {"question": "Proceed?", "choices": ["yes", "no"], "extra": "drop"},
        },
    }

    record, index_record = mod.build_shared_runtime_material_projection(
        source_row=source_row,
        projection_kind="operator_gate_decision",
    )
    assert calls == [("runtime.shared_material_projection.project", "build_material_projection")]
    assert compaction_calls == []
    assert record == index_record
    assert "recommended_action" not in record
    assert "resulting_action" not in record["operator_gate_resume_contract"]
    assert record["operator_gate"] == {
        "gate": "release",
        "decision": "approve",
        "reason_summary": "中文审批结论",
    }

    # Verify exact byte-for-byte SHA-256 parity with Python json.dumps(..., ensure_ascii=False, sort_keys=True).
    expected_without_hash = copy.deepcopy(record)
    observed_hash = expected_without_hash[mod.SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER].pop(
        "source_projection_sha256_16"
    )
    expected_hash = hashlib.sha256(
        json.dumps(expected_without_hash, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    assert observed_hash == expected_hash

    markdown = mod._render_projection_markdown(record)
    assert "- goal_id: `goal-op`" in markdown
    assert "- raw_artifacts_copied: `False`" in markdown
    assert "- runtime_projection_route_id: `route-42`" in markdown


def test_build_shared_runtime_material_projection_rejects_unknown_kind() -> None:
    with pytest.raises(ValueError, match="projection_kind must be one of"):
        mod.build_shared_runtime_material_projection(
            source_row={},
            projection_kind="unknown_kind",
        )


@pytest.mark.parametrize(
    ("coverage", "expected_type", "expected_digest"),
    [
        (1, int, "d5bc5461367e3cc5"),
        (1.0, float, "cd6044ef57abca34"),
        (1e-05, float, "e4e1ef57fd8072e3"),
        (0.25, float, "9a931a0231fbd2aa"),
    ],
)
def test_build_shared_runtime_material_projection_numeric_digest_parity(
    coverage: int | float,
    expected_type: type[int] | type[float],
    expected_digest: str,
) -> None:
    source_row = {
        "generated_at": "2026-12-25T00:00:00Z",
        "goal_id": "demo",
        "project_map": {"coverage": coverage},
    }
    record, index_record = mod.build_shared_runtime_material_projection(
        source_row=source_row,
        projection_kind="read_only_project_map",
    )
    assert type(record["project_map"]["coverage"]) is expected_type
    assert type(index_record["project_map"]["coverage"]) is expected_type
    assert (
        record[mod.SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER][
            "source_projection_sha256_16"
        ]
        == expected_digest
    )
    assert (
        index_record[mod.SHARED_RUNTIME_MATERIAL_PROJECTION_MARKER][
            "source_projection_sha256_16"
        ]
        == expected_digest
    )
