from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import shared_runtime_refresh_projection as mod


def test_build_shared_runtime_projection_sha256_parity_and_single_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real_call = effect_runtime.effect_runtime_projection_result

    def spy_call(method: str, params: dict[str, Any]) -> Any:
        calls.append(method)
        return real_call(method, params)

    monkeypatch.setattr(mod, "effect_runtime_projection_result", spy_call)

    record = {
        "generated_at": "2026-12-25T10:30:00+08:00",
        "goal_id": "goal-refresh-parity",
        "classification": "progress",
        "state": {
            "sha256_16": "abcdef0123456789",
            "frontmatter": {"updated_at": " 2026-12-25T10:29:00+08:00 "},
        },
        "runtime_projection_route": {"route_id": "route-shared-1"},
        "agent_id": "agent-zh",
        "agent_lane": "main",
        "delivery_batch_scale": "medium",
        "delivery_outcome": "delivered",
        "progress_scope": "goal",
        "vision_checkpoint": {"status": "aligned"},
        "agent_vision": {
            "schema_version": "goal_vision_packet_v0",
            "goal_id": "goal-refresh-parity",
            "vision_patch": {
                "vision_summary": "中文摘要   含emoji 🚀\t与空白",
            },
            "ignored_private": "drop-me",
        },
        "autonomous_replan_ack": {
            "schema_version": "ack_v0",
            "recorded": True,
            "source": "refresh",
            "requested": False,
            "extra_secret": "drop-me",
            "delta_contract": {
                "schema_version": "delta_v0",
                "required": True,
                "delta_present": True,
                "delta_kinds": ["todo", "vision"],
                "accepted_without_delta": False,
                "extra_delta": "drop-me",
            },
        },
        "raw_private_notes": "never-projected",
    }

    projection, projected_index = mod.build_shared_runtime_projection(record=record)

    # Single O(1) TS projection RPC with in-process goal_vision_packet compaction
    assert calls == ["runtime.shared_refresh_projection.project"]
    assert "raw_private_notes" not in projection
    assert projection["agent_vision"] == {
        "schema_version": "goal_vision_packet_v0",
        "goal_id": "goal-refresh-parity",
        "vision_patch": {
            "vision_summary": "中文摘要 含emoji 🚀 与空白",
        },
    }
    assert projection["autonomous_replan_ack"] == {
        "schema_version": "ack_v0",
        "recorded": True,
        "source": "refresh",
        "requested": False,
        "delta_contract": {
            "schema_version": "delta_v0",
            "required": True,
            "delta_present": True,
            "delta_kinds": ["todo", "vision"],
            "accepted_without_delta": False,
        },
    }
    assert projected_index == projection

    # Exact byte-for-byte SHA-256 parity with Python json.dumps(..., ensure_ascii=False, sort_keys=True)
    for_hash = copy.deepcopy(projection)
    actual_hash = for_hash["shared_runtime_projection"].pop(
        "source_projection_sha256_16"
    )
    expected_hash = hashlib.sha256(
        json.dumps(for_hash, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    assert actual_hash == expected_hash


def test_render_markdown_and_write_shared_runtime_projection_idempotent(
    tmp_path: Path,
) -> None:
    record = {
        "generated_at": "2026-12-25T11:00:00Z",
        "goal_id": "goal-write-test",
        "classification": "steady",
        "state": {"sha256_16": "1111222233334444", "frontmatter": {"updated_at": "bad"}},
    }
    projection, index_record = mod.build_shared_runtime_projection(record=record)
    assert projection["state"]["frontmatter"]["updated_at"] is None

    markdown = mod._render_projection_markdown(projection)
    assert markdown == "\n".join(
        [
            "# LoopX Shared Runtime Refresh Projection",
            "",
            "- goal_id: `goal-write-test`",
            "- classification: `steady`",
            "- generated_at: `2026-12-25T11:00:00Z`",
            "- agent_id: `None`",
            "- raw_artifacts_copied: `False`",
            "- recommended_action_copied: `False`",
            "- runtime_projection_route_id: `None`",
        ]
    )

    dry = mod.write_shared_runtime_projection(
        shared_runtime_root=tmp_path,
        goal_id="goal-write-test",
        record=projection,
        index_record=copy.deepcopy(index_record),
        dry_run=True,
    )
    assert dry["status"] == "would_project"
    assert dry["readback_verified"] is False

    first = mod.write_shared_runtime_projection(
        shared_runtime_root=tmp_path,
        goal_id="goal-write-test",
        record=projection,
        index_record=copy.deepcopy(index_record),
        dry_run=False,
    )
    assert first["status"] == "projected"
    assert first["readback_verified"] is True
    assert Path(first["markdown_path"]).read_text(encoding="utf-8") == markdown + "\n"

    second = mod.write_shared_runtime_projection(
        shared_runtime_root=tmp_path,
        goal_id="goal-write-test",
        record=projection,
        index_record=copy.deepcopy(index_record),
        dry_run=False,
    )
    assert second["status"] == "already_current"
    assert second["readback_verified"] is True


def test_excluded_oversized_next_action_does_not_block_projection() -> None:
    base_record: dict[str, Any] = {
        "generated_at": "2026-12-26T00:00:00Z",
        "goal_id": "goal-large-next-action",
        "classification": "progress",
        "state": {
            "sha256_16": "0123456789abcdef",
            "frontmatter": {"updated_at": "2026-12-26T00:00:00Z"},
        },
        "agent_id": "agent-1",
    }
    oversized_record: dict[str, Any] = {
        **base_record,
        "state": {
            **base_record["state"],
            "next_action": "A" * (65 * 1024 * 1024),
        },
        "raw_ignored_blob": "B" * (8 * 1024 * 1024),
    }

    proj_without, idx_without = mod.build_shared_runtime_projection(record=base_record)
    proj_with, idx_with = mod.build_shared_runtime_projection(record=oversized_record)

    assert proj_with == proj_without
    assert idx_with == idx_without
    assert (
        proj_with["shared_runtime_projection"]["source_projection_sha256_16"]
        == proj_without["shared_runtime_projection"]["source_projection_sha256_16"]
    )
