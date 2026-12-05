"""Zero-cost KV-cache prefix-stability and bounded-reread probe for Turn prompts.

Provides deterministic byte-level measurements across two consecutive Turn
prompts and ``--output-schema`` payloads so future prompt or context-delivery
changes are gated on measured prefix stability and bounded capture-read routing
rather than static assumptions.
"""

from __future__ import annotations

import json
from collections.abc import Mapping

from .codex_cli import prepare_codex_cli_input, serialize_codex_cli_result_schema

TURN_REQUEST_MARKER = "\nTurn request:\n"


def _split_turn_prompt(prompt: str) -> tuple[str, str]:
    if TURN_REQUEST_MARKER not in prompt:
        raise ValueError("Turn prompt is missing the canonical Turn request separator")
    prefix, tail = prompt.split(TURN_REQUEST_MARKER, 1)
    return prefix, tail


def _decode_leading_json_object(payload: str) -> dict[str, object]:
    decoded, _ = json.JSONDecoder().raw_decode(payload.lstrip())
    if not isinstance(decoded, dict):
        raise TypeError("Turn request payload must decode to a JSON object")
    return decoded


def _common_prefix_bytes(first: bytes, second: bytes) -> int:
    limit = min(len(first), len(second))
    for index in range(limit):
        if first[index] != second[index]:
            return index
    return limit


def measure_host_prompt_prefix_stability(
    first_prompt: str,
    second_prompt: str,
    *,
    first_schema: Mapping[str, object] | None = None,
    second_schema: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Measure byte-level prefix stability and cold-reread routing across two prompts."""

    first_prefix, first_tail = _split_turn_prompt(first_prompt)
    second_prefix, second_tail = _split_turn_prompt(second_prompt)

    first_prefix_bytes = first_prefix.encode()
    second_prefix_bytes = second_prefix.encode()
    first_prompt_bytes = first_prompt.encode()
    second_prompt_bytes = second_prompt.encode()

    first_request = _decode_leading_json_object(first_tail)
    second_request = _decode_leading_json_object(second_tail)
    diff_keys = sorted(
        key
        for key in (set(first_request) | set(second_request))
        if first_request.get(key) != second_request.get(key)
    )

    instruction_prefix_identical = first_prefix_bytes == second_prefix_bytes
    schema_identical: bool | None = None
    schema_bytes_first: int | None = None
    schema_bytes_second: int | None = None
    if first_schema is not None or second_schema is not None:
        if first_schema is None or second_schema is None:
            raise ValueError("both first_schema and second_schema must be supplied together")
        first_schema_bytes = serialize_codex_cli_result_schema(first_schema).encode()
        second_schema_bytes = serialize_codex_cli_result_schema(second_schema).encode()
        schema_identical = first_schema_bytes == second_schema_bytes
        schema_bytes_first = len(first_schema_bytes)
        schema_bytes_second = len(second_schema_bytes)

    context_read_prompted = (
        "detail_ref.context_read" in first_prefix
        and "detail_ref.context_read" in second_prefix
    )
    full_decision_cold_reread_prompted = (
        "detail_ref.full_decision" in first_prefix
        or "detail_ref.full_decision" in second_prefix
    )
    contradictory_cold_reread = any(
        "detail_ref.context_read" in prefix and "detail_ref.full_decision" in prefix
        for prefix in (first_prefix, second_prefix)
    )

    return {
        "instruction_prefix_identical": instruction_prefix_identical,
        "instruction_prefix_bytes_first": len(first_prefix_bytes),
        "instruction_prefix_bytes_second": len(second_prefix_bytes),
        "common_prefix_bytes": _common_prefix_bytes(
            first_prefix_bytes, second_prefix_bytes
        ),
        "prompt_bytes_first": len(first_prompt_bytes),
        "prompt_bytes_second": len(second_prompt_bytes),
        "instruction_prefix_share_first": (
            round(len(first_prefix_bytes) / len(first_prompt_bytes), 4)
            if first_prompt_bytes
            else 0.0
        ),
        "schema_identical": schema_identical,
        "schema_bytes_first": schema_bytes_first,
        "schema_bytes_second": schema_bytes_second,
        "request_top_level_diff_keys": diff_keys,
        "context_read_prompted": context_read_prompted,
        "full_decision_cold_reread_prompted": full_decision_cold_reread_prompted,
        "gate_passed": (
            instruction_prefix_identical
            and (schema_identical is not False)
            and not contradictory_cold_reread
        ),
    }


def measure_codex_turn_prefix_stability(
    first_request: Mapping[str, object],
    second_request: Mapping[str, object],
    *,
    required_write_scope: str | None = None,
) -> dict[str, object]:
    """Compare two consecutive Codex CLI Turn requests without model calls."""

    first_prompt, first_schema = prepare_codex_cli_input(
        first_request, required_write_scope=required_write_scope
    )
    second_prompt, second_schema = prepare_codex_cli_input(
        second_request, required_write_scope=required_write_scope
    )
    return measure_host_prompt_prefix_stability(
        first_prompt,
        second_prompt,
        first_schema=first_schema,
        second_schema=second_schema,
    )
