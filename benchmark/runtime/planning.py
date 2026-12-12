"""Consume the product task-planning checkpoint and verify its state readback."""

from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

from loopx.control_plane.goals.task_planning import (
    TASK_PLAN_RESULT_SCHEMA,
    validate_task_plan_readback as validate_plan_readback,
)

_TASK_PLAN_RESULT_KEYS = frozenset(TASK_PLAN_RESULT_SCHEMA["required"])


def parse_planning_result_payload(raw_text: str) -> dict:
    """Decode `codex exec --output-last-message` planning JSON fail-closed.

    OpenAI enforces `--output-schema` server-side so `raw_text` is bare JSON on
    the fast path. Non-OpenAI `/responses`-compatible gateways can prepend a
    short summary line or wrap the schema-valid JSON object in a ```json fence
    after tool calls; recover that object only when a unique JSON dict matching
    the exact `TASK_PLAN_RESULT_SCHEMA` keyset spans to the end of `raw_text`
    (after optional closing ```).
    """
    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as initial_err:
        if '"input_digest"' not in raw_text or '"todo_ids"' not in raw_text:
            raise
        candidate = raw_text.rstrip()
        if candidate.endswith("```"):
            candidate = candidate[:-3].rstrip()
        if not candidate.endswith("}"):
            raise
        search_end = min(
            candidate.rfind('"input_digest"'),
            candidate.rfind('"todo_ids"'),
        )
        while search_end >= 0:
            brace_pos = candidate.rfind("{", 0, search_end + 1)
            if brace_pos < 0:
                break
            try:
                recovered = json.loads(candidate[brace_pos:])
            except json.JSONDecodeError:
                search_end = brace_pos - 1
                continue
            if (
                isinstance(recovered, dict)
                and frozenset(recovered) == _TASK_PLAN_RESULT_KEYS
            ):
                return recovered
            search_end = brace_pos - 1
        raise initial_err
    if not isinstance(parsed, dict):
        raise ValueError("expected a JSON object")
    return parsed


def render_planning_prompt(packet: dict, env: dict[str, str]) -> str:
    """Deliver the Core packet and explicitly selected observation tool context.

    The worker calls this only for its explicit loopx-planned task entry. Core
    Goal/CLI planning and plain native benchmark workers do not use this wrapper.
    """
    if "LOOPX_PLANNING_TIMEOUT_SEC" in env:
        raise ValueError(
            "Remove LOOPX_PLANNING_TIMEOUT_SEC; planning uses LOOPX_PHASE_DEADLINE_EPOCH"
        )
    key = "LOOPX_PHASE_DEADLINE_EPOCH"
    if key in env:
        value = float(env[key])
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f"{key} must be finite and positive")
    from .research_probe import runtime_execution_guidance

    batch = ""
    if env.get("LOOPX_TASK_STAGE") == "plan":
        from .planning_batch import planning_batch_guidance

        batch = planning_batch_guidance()
    return ("$loopx\n\n"
            + runtime_execution_guidance(env)
            + batch
            + "Host-supplied planning checkpoint:\n" + json.dumps(packet, ensure_ascii=False))


def task_plan_packet(env: dict[str, str], cli: list[str]) -> dict:
    command = cli + [
        "todo",
        "plan",
        "--goal-id",
        env["LOOPX_GOAL_ID"],
        "--agent-id",
        env["LOOPX_AGENT_ID"],
        "--project",
        env["LOOPX_PROJECT"],
        "--text",
        Path(env["LOOPX_TASK_DOC"]).read_text(encoding="utf-8"),
    ]
    response = subprocess.run(
        command,
        cwd=env["LOOPX_PROJECT"],
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
        timeout=120,
    )
    packet = json.loads(response.stdout)
    if (
        packet.get("ok") is not True
        or packet.get("schema_version") != "loopx_task_planning_v0"
        or packet.get("goal_id") != env["LOOPX_GOAL_ID"]
        or packet.get("agent_id") != env["LOOPX_AGENT_ID"]
        or packet.get("execution_handoff", {}).get("owner") != "caller"
    ):
        raise ValueError("product planning packet does not match the caller binding")
    return packet


__all__ = [
    "parse_planning_result_payload",
    "render_planning_prompt",
    "task_plan_packet",
    "validate_plan_readback",
]
