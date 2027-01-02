from __future__ import annotations

import re
from typing import Any

from ..effect_runtime import effect_runtime_projection_result


CROSS_RUNTIME_IMPL_REVIEW_DEMO_SCHEMA_VERSION = "cross_runtime_impl_review_demo_packet_v0"
DEFAULT_REQUIREMENT = "Implement a bounded user-visible change and produce verifier evidence."
DEFAULT_VERIFIER = "project-specific smoke or test command"
DEFAULT_GOAL_ID = "cross-runtime-impl-review-demo"
DEFAULT_IMPLEMENTER_AGENT_ID = "claude-code-impl"
DEFAULT_REVIEWER_AGENT_ID = "codex-review"

PRIVATE_PATTERNS = (
    re.compile(r"/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"/home/[A-Za-z0-9._-]+/"),
    re.compile(r"/private/"),
    re.compile(r"[A-Za-z]:\\\\Users\\\\"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]+"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:OPENAI|ANTHROPIC|AWS|GITHUB)_[A-Z0-9_]*KEY\b"),
)

_CROSS_RUNTIME_IMPL_REVIEW_METHOD = "handoff.cross_runtime_impl_review.project"
_CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA = (
    "handoff_cross_runtime_impl_review_request_v0"
)
_MARKDOWN_WIRE_FIELDS = (
    "ok",
    "schema_version",
    "preset",
    "dry_run",
    "writes_state",
    "launches_runtime",
    "error",
    "goal_id",
    "verifier",
    "planned_todos",
    "commands",
    "review_verdict_contract",
    "evidence_boundary",
)


def build_cross_runtime_impl_review_demo_packet(
    *,
    preset: str = "claude-codex",
    dry_run: bool = True,
    goal_id: str = DEFAULT_GOAL_ID,
    requirement: str = DEFAULT_REQUIREMENT,
    implementer_agent_id: str = DEFAULT_IMPLEMENTER_AGENT_ID,
    reviewer_agent_id: str = DEFAULT_REVIEWER_AGENT_ID,
    verifier: str = DEFAULT_VERIFIER,
    generated_at: str = "2026-06-30T00:00:00Z",
) -> dict[str, Any]:
    """Build a public-safe dry-run packet for a Claude Code + Codex review demo."""

    response = effect_runtime_projection_result(
        _CROSS_RUNTIME_IMPL_REVIEW_METHOD,
        {
            "schema_version": _CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
            "operation": "build_packet",
            "preset": preset,
            "dry_run": dry_run,
            "goal_id": goal_id,
            "requirement": requirement,
            "implementer_agent_id": implementer_agent_id,
            "reviewer_agent_id": reviewer_agent_id,
            "verifier": verifier,
            "generated_at": generated_at,
        },
    )
    packet = response.get("packet")
    if not isinstance(packet, dict):
        raise RuntimeError(
            "handoff.cross_runtime_impl_review.project(build_packet) returned non-object packet"
        )
    return packet


def render_cross_runtime_impl_review_demo_markdown(payload: dict[str, Any]) -> str:
    wire_payload = {
        field: payload[field] for field in _MARKDOWN_WIRE_FIELDS if field in payload
    }
    response = effect_runtime_projection_result(
        _CROSS_RUNTIME_IMPL_REVIEW_METHOD,
        {
            "schema_version": _CROSS_RUNTIME_IMPL_REVIEW_REQUEST_SCHEMA,
            "operation": "render_markdown",
            "payload": wire_payload,
        },
    )
    markdown = response.get("markdown")
    if not isinstance(markdown, str):
        raise RuntimeError(
            "handoff.cross_runtime_impl_review.project(render_markdown) returned non-string markdown"
        )
    return markdown
