from __future__ import annotations

import argparse
from pathlib import Path


def render_register_agent_markdown(payload: dict[str, object]) -> str:
    lines = [
        "# LoopX Agent Registration",
        "",
        f"- ok: `{payload.get('ok')}`",
        f"- dry_run: `{payload.get('dry_run')}`",
        f"- goal_id: `{payload.get('goal_id')}`",
        f"- global_registry: `{payload.get('global_registry')}`",
        f"- source_registry: `{payload.get('source_registry')}`",
        f"- changed: `{payload.get('changed')}`",
        f"- written: `{payload.get('written')}`",
    ]
    if payload.get("error_kind"):
        lines.append(f"- error_kind: `{payload.get('error_kind')}`")
    if payload.get("error"):
        lines.append(f"- error: {payload.get('error')}")
    lines.append(f"- existing_agents: `{', '.join(payload.get('existing_agents') or [])}`")
    lines.append(f"- registered_agents: `{', '.join(payload.get('registered_agents') or [])}`")
    readback = payload.get("registration_readback")
    if isinstance(readback, dict) and readback.get("performed"):
        lines.append(f"- registration_readback_verified: `{readback.get('verified')}`")
    sync_payload = payload.get("global_sync")
    if isinstance(sync_payload, dict):
        lines.append(f"- global_sync_wrote: `{sync_payload.get('wrote')}`")
        if sync_payload.get("write_denied"):
            lines.append(f"- global_sync_error_kind: `{sync_payload.get('error_kind')}`")
    if payload.get("recommended_action"):
        lines.append(f"- recommended_action: {payload.get('recommended_action')}")
    activation = payload.get("host_loop_activation")
    if isinstance(activation, dict):
        lines.append(
            f"- host_loop_activation: `{activation.get('host_surface')}` "
            f"status=`{activation.get('status')}` activated=`{activation.get('activated')}`"
        )
        if activation.get("activated") is not True:
            lines.append(f"- host_loop_action: {activation.get('recommended_action')}")
    return "\n".join(lines)


def register_peer_runtime_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--agent-model",
        choices=("peer_v1",),
        help=(
            "Agent runtime model. peer_v1 removes identity rank and routes work through "
            "claims, leases, deterministic task assignment, and task-scoped coordination."
        ),
    )
    parser.add_argument(
        "--ack-automation-prompt-migration",
        metavar="MIGRATION_ID",
        help=(
            "Acknowledge that the installed host automation was updated for this stable "
            "migration id, then atomically remove legacy hierarchy fields. Repeating the "
            "same completed id is a no-op."
        ),
    )


def register_peer_supervisor_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--supervisor-agent",
        help=(
            "Opt in one registered peer as a proposal-only supervisor. The peer keeps "
            "equal identity authority and gains no implicit session-control rights."
        ),
    )
    parser.add_argument(
        "--supervised-agent",
        dest="supervised_agents",
        action="append",
        default=None,
        help=(
            "Registered peer observed by the supervisor. Repeatable; defaults to every "
            "registered peer except the supervisor."
        ),
    )
    parser.add_argument(
        "--clear-supervisor",
        action="store_true",
        help="Remove the optional coordination.supervisor configuration.",
    )


def _unchanged_roster(
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
    requested_agents: list[str],
    rejected_agents: list[str] | None = None,
) -> dict[str, object]:
    return {
        "ok": False,
        "dry_run": not execute,
        "execute": execute,
        "goal_id": goal_id,
        "global_registry": str(global_path),
        "source_registry": str(source_registry_path),
        "existing_agents": existing_agents,
        "requested_agents": requested_agents,
        **({"rejected_agents": rejected_agents} if rejected_agents is not None else {}),
        "registered_agents": existing_agents,
        "changed": False,
        "written": False,
    }


def fresh_agent_collision_payload(
    *,
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
    requested_agents: list[str],
    collisions: list[str],
) -> dict[str, object]:
    return {
        **_unchanged_roster(
            execute, goal_id, global_path, source_registry_path, existing_agents, requested_agents,
        ),
        "error_kind": "agent_identity_already_registered",
        "error": (
            "fresh agent registration requires an unused agent id; already "
            f"registered: {', '.join(collisions)}"
        ),
        "recommended_action": (
            "choose a different public-safe agent id and rerun the preview; continue "
            "only after the execute result reports ok=true, changed=true, and written=true"
        ),
    }


_AGENT_REGISTRATION_CONTINUATION = (
    "continue when the execute result reports ok=true and every requested id "
    "appears in registered_agents; an already-registered id is an idempotent "
    "success with changed=false and written=false, while a newly added id also "
    "requires changed=true, written=true and registration_readback.verified=true"
)


def empty_agent_request_payload(
    *,
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
) -> dict[str, object]:
    return {
        **_unchanged_roster(
            execute, goal_id, global_path, source_registry_path, existing_agents, [], [],
        ),
        "error_kind": "agent_identity_empty",
        "error": (
            "register-agent requires at least one agent id; --agent-id contained "
            "only empty or delimiter-only values"
        ),
        "recommended_action": (
            "rerun with at least one lowercase public-safe agent id per token "
            "(letters, digits, dot, underscore, colon, at-sign or hyphen); use "
            "configure-goal --registered-agent to replace or clear an existing roster; "
            "drop --require-new when the corrected id is already registered; "
            f"{_AGENT_REGISTRATION_CONTINUATION}"
        ),
    }


def _rejected_agent_preview(value: str, limit: int = 80) -> str:
    """Keep one rejected token readable on one CLI line."""
    return value[:limit].replace("\r", "\\r").replace("\n", "\\n")


def invalid_agent_identity_payload(
    *,
    execute: bool,
    goal_id: str,
    global_path: Path,
    source_registry_path: Path,
    existing_agents: list[str],
    requested_agents: list[str],
    rejected_agents: list[str],
) -> dict[str, object]:
    previews = ", ".join(repr(_rejected_agent_preview(value)) for value in rejected_agents)
    return {
        **_unchanged_roster(
            execute, goal_id, global_path, source_registry_path, existing_agents, requested_agents, rejected_agents,
        ),
        "error_kind": "agent_identity_invalid",
        "error": (
            "registered agents must be public-safe tokens such as "
            f"codex-main-control; rejected: {previews}"
        ),
        "recommended_action": (
            "rerun with one lowercase public-safe agent id per token (letters, "
            "digits, dot, underscore, colon, at-sign or hyphen) and inspect "
            "rejected_agents; drop --require-new when the corrected id is already "
            f"registered; {_AGENT_REGISTRATION_CONTINUATION}"
        ),
    }
