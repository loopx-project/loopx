"""Regression tests for bounded capture-read routing and KV-cache prefix stability."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.codex_cli import (
    _codex_command,
    _render_prompt,
    codex_cli_result_schema,
    serialize_codex_cli_result_schema,
)
from loopx.control_plane.turn_driver.host_candidate import (
    render_prompt,
    replan_prompt_instruction,
)
from loopx.control_plane.turn_driver.prefix_stability import (
    measure_codex_turn_prefix_stability,
    measure_host_prompt_prefix_stability,
)


def _sample_codex_request(*, turn_key: str) -> dict[str, object]:
    return {
        "schema_version": "loopx_turn_host_request_v0",
        "turn_key": turn_key,
        "goal_ref": {
            "goal_id": "fixture-goal",
            "goal_instance_id": "ginst_" + "a" * 32,
        },
        "session": {
            "action": "resume",
            "context_policy": {"mode": "resume", "binding_scope": "agent"},
        },
        "turn_envelope": {
            "schema_version": "loopx_turn_envelope_v0",
            "goal_id": "fixture-goal",
            "agent_id": "agent-alpha",
            "action": {
                "primary_action": "Implement the bounded check and run tests.",
                "selected_todo": {
                    "todo_id": "todo_fixture0001",
                    "text": "Implement the bounded check and run tests.",
                },
            },
            "boundary": {
                "write_scope": "loopx/control_plane/**",
                "workspace_guard": "worktree_only",
            },
            "required_reads": [],
        },
    }


def test_unstaged_replan_uses_bounded_context_read_instead_of_full_decision() -> None:
    """When detail_ref.context_read is bound, unstaged replan must not prompt full_decision."""

    detail_with_reader = {
        "context_read": "loopx quota context-read --capture-file capture.json --capture-sha256 "
        + "a" * 64,
        "full_decision": "cat -- capture.json",
        "captured_decision": {
            "path": "capture.json",
            "sha256": "a" * 64,
            "turn_key": "sha256:" + "1" * 64,
        },
        "replan_action_packet": {
            "schema_version": "replan_action_packet_v0",
            "obligation_id": "replan-0001",
            "required": True,
        },
    }

    instruction = replan_prompt_instruction(
        detail_with_reader, packet_path="detail_ref.replan_action_packet"
    )
    assert "detail_ref.context_read" in instruction
    assert "--select '/autonomous_replan_obligation/replan_context'" in instruction
    assert "detail_ref.full_decision" not in instruction

    # Full render_prompt on v1 model_input emits NO contradictory full_decision cold reread.
    authority_t1 = {
        "_model_input": {
            "schema_version": "loopx_turn_host_model_context_v1",
            "turn_key": "sha256:" + "1" * 64,
            "detail_ref": detail_with_reader,
            "task_context": {
                "selected_todo": {"todo_id": "todo_001", "text": "Review replan"}
            },
        }
    }
    authority_t2 = {
        "_model_input": {
            **authority_t1["_model_input"],
            "turn_key": "sha256:" + "2" * 64,
        }
    }
    prompt_t1 = render_prompt(authority_t1)
    prompt_t2 = render_prompt(authority_t2)
    report = measure_host_prompt_prefix_stability(prompt_t1, prompt_t2)
    assert report["instruction_prefix_identical"] is True
    assert report["context_read_prompted"] is True
    assert report["full_decision_cold_reread_prompted"] is False
    assert report["request_top_level_diff_keys"] == ["turn_key"]
    assert report["gate_passed"] is True

    # Legacy/Windows fallback without context_read preserves detail_ref.full_decision.
    detail_legacy = {
        key: value
        for key, value in detail_with_reader.items()
        if key != "context_read"
    }
    legacy_instruction = replan_prompt_instruction(
        detail_legacy, packet_path="detail_ref.replan_action_packet"
    )
    assert "detail_ref.full_decision" in legacy_instruction
    assert "detail_ref.context_read" not in legacy_instruction


def test_legacy_authority_render_prompt_prefers_bounded_context_read_when_present() -> None:
    """agent_context and vision_continuation_audit branches avoid full_decision when context_read exists."""

    base_authority = {
        "primary_action": "Review capability and acceptance evidence.",
        "required_reads": [],
        "agent_context": {"detail_ref": "agent_context_ref"},
        "vision_continuation_audit": {"required": True},
        "replan_action_packet": {"obligation_id": "replan-0002", "required": True},
        "detail_ref": {
            "captured_decision": {"path": "capture.json", "sha256": "b" * 64},
            "full_decision": "cat -- capture.json",
        },
    }

    with_reader = {
        **base_authority,
        "detail_ref": {
            **base_authority["detail_ref"],
            "context_read": "loopx quota context-read --capture-file capture.json --capture-sha256 "
            + "b" * 64,
        },
    }
    prompt_with_reader = render_prompt(with_reader)
    prefix_with_reader = prompt_with_reader.split("\nTurn request:\n", 1)[0]
    assert "detail_ref.context_read" in prefix_with_reader
    assert "detail_ref.full_decision" not in prefix_with_reader

    prompt_legacy = render_prompt(base_authority)
    prefix_legacy = prompt_legacy.split("\nTurn request:\n", 1)[0]
    assert "detail_ref.full_decision" in prefix_legacy
    assert "detail_ref.context_read" not in prefix_legacy


def test_consecutive_codex_turns_keep_byte_identical_prefix_schema_and_isolate_argv_profile(
    tmp_path: Path,
) -> None:
    """Consecutive turns share byte-identical prefix/schema; random loopx_<hex> stays in argv only."""

    req1 = _sample_codex_request(turn_key="sha256:" + "1" * 64)
    req2 = _sample_codex_request(turn_key="sha256:" + "2" * 64)

    report = measure_codex_turn_prefix_stability(req1, req2)
    assert report["instruction_prefix_identical"] is True
    assert report["schema_identical"] is True
    assert report["request_top_level_diff_keys"] == ["turn_key"]
    assert report["gate_passed"] is True
    assert int(report["instruction_prefix_bytes_first"]) > 0
    assert int(report["schema_bytes_first"]) > 0

    # Random permissions profile minted in _codex_command() only appears in CLI argv.
    write_dir = tmp_path / "src"
    write_dir.mkdir()
    cmd1 = _codex_command(
        codex_bin="codex",
        project=tmp_path,
        schema_path=tmp_path / "schema.json",
        output_path=tmp_path / "out.json",
        sandbox="read-only",
        model=None,
        reasoning_effort=None,
        session_id="sess_1",
        mcp_server=None,
        mcp_turn_environment={},
        write_directory=write_dir,
    )
    cmd2 = _codex_command(
        codex_bin="codex",
        project=tmp_path,
        schema_path=tmp_path / "schema.json",
        output_path=tmp_path / "out.json",
        sandbox="read-only",
        model=None,
        reasoning_effort=None,
        session_id="sess_1",
        mcp_server=None,
        mcp_turn_environment={},
        write_directory=write_dir,
    )
    profiles1 = [m.group(0) for arg in cmd1 for m in re.finditer(r"loopx_[0-9a-f]{32}", arg)]
    profiles2 = [m.group(0) for arg in cmd2 for m in re.finditer(r"loopx_[0-9a-f]{32}", arg)]
    assert len(profiles1) >= 1 and len(profiles2) >= 1
    assert profiles1[0] != profiles2[0]

    prompt1 = _render_prompt(req1, checked=None)
    schema_text = serialize_codex_cli_result_schema(codex_cli_result_schema(req1))
    assert profiles1[0] not in prompt1
    assert profiles1[0] not in schema_text


def test_schema_and_keep_raw_serialization_are_key_order_deterministic() -> None:
    """Canonical sort_keys=True keeps --output-schema and KeepRaw prompts byte-identical."""

    schema_a = {
        "type": "object",
        "properties": {
            "z_field": {"type": "string", "maxLength": 100},
            "a_field": {"maxLength": 50, "type": "string"},
        },
        "required": ["z_field", "a_field"],
        "additionalProperties": False,
    }
    schema_b = {
        "additionalProperties": False,
        "required": ["z_field", "a_field"],
        "properties": {
            "a_field": {"type": "string", "maxLength": 50},
            "z_field": {"maxLength": 100, "type": "string"},
        },
        "type": "object",
    }
    assert serialize_codex_cli_result_schema(schema_a) == serialize_codex_cli_result_schema(
        schema_b
    )

    fold_a = {
        "operator": "KeepRaw",
        "fallback_reason": "unverified_receipt",
        "preserved_failure_facts": [{"b": 2, "a": 1}],
        "preserved_open_obligations": [{"y": "keep", "x": "open"}],
    }
    fold_b = {
        "operator": "KeepRaw",
        "fallback_reason": "unverified_receipt",
        "preserved_failure_facts": [{"a": 1, "b": 2}],
        "preserved_open_obligations": [{"x": "open", "y": "keep"}],
    }
    codex_a = _render_prompt(
        {**_sample_codex_request(turn_key="sha256:" + "a" * 64), "semantic_unit_fold": fold_a},
        checked=None,
    )
    codex_b = _render_prompt(
        {**_sample_codex_request(turn_key="sha256:" + "a" * 64), "semantic_unit_fold": fold_b},
        checked=None,
    )
    assert codex_a == codex_b

    host_a = render_prompt(
        {
            "_model_input": {
                "schema_version": "loopx_turn_host_model_context_v1",
                "turn_key": "sha256:" + "a" * 64,
                "semantic_unit_fold": fold_a,
            }
        }
    )
    host_b = render_prompt(
        {
            "_model_input": {
                "schema_version": "loopx_turn_host_model_context_v1",
                "turn_key": "sha256:" + "a" * 64,
                "semantic_unit_fold": fold_b,
            }
        }
    )
    assert host_a == host_b


def test_prefix_stability_probe_catches_prefix_schema_and_cold_reread_regressions() -> None:
    """Gate fails closed on prefix drift, schema drift, or contradictory cold-reread instructions."""

    body_1 = json.dumps({"turn_key": "t1"}, sort_keys=True)
    body_2 = json.dumps({"turn_key": "t2"}, sort_keys=True)

    prefix_drift = measure_host_prompt_prefix_stability(
        f"Static instruction v1\nTurn request:\n{body_1}",
        f"Static instruction v2\nTurn request:\n{body_2}",
    )
    assert prefix_drift["instruction_prefix_identical"] is False
    assert prefix_drift["gate_passed"] is False

    schema_drift = measure_host_prompt_prefix_stability(
        f"Static instruction\nTurn request:\n{body_1}",
        f"Static instruction\nTurn request:\n{body_2}",
        first_schema={"type": "object", "properties": {"a": {"type": "string"}}},
        second_schema={"type": "object", "properties": {"a": {"type": "integer"}}},
    )
    assert schema_drift["schema_identical"] is False
    assert schema_drift["gate_passed"] is False

    cold_reread_contradiction = measure_host_prompt_prefix_stability(
        f"Use detail_ref.context_read and also detail_ref.full_decision\nTurn request:\n{body_1}",
        f"Use detail_ref.context_read and also detail_ref.full_decision\nTurn request:\n{body_2}",
    )
    assert cold_reread_contradiction["context_read_prompted"] is True
    assert cold_reread_contradiction["full_decision_cold_reread_prompted"] is True
    assert cold_reread_contradiction["gate_passed"] is False

    with pytest.raises(ValueError, match="Turn request separator"):
        measure_host_prompt_prefix_stability("no separator", "also no separator")
