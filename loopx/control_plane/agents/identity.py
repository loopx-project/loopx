from __future__ import annotations

from typing import Any

from ...agent_registry import agent_profile_for_goal, registered_agent_ids_for_goal
from ..quota.error_codes import (
    QuotaIdentityPrecondition,
    QuotaIdentityPreconditionError,
)
from ..todos.contract import normalize_todo_claimed_by
from .legacy_migration import (
    legacy_agent_hierarchy_present,
    peer_agent_runtime_migration_completed,
    peer_agent_runtime_migration_id,
)
from .profile import normalize_agent_profile
from .runtime_model import PEER_AGENT_IDENTITY_SCHEMA_VERSION, agent_runtime_model_for_goal
from .work_mode import agent_work_mode_for_goal

# Typed discriminator for the automation-prompt-upgrade guard payload: the
# registry-migration side keeps the installed-heartbeat rebuild guidance, while
# an unscoped query (no --agent-id on a clean peer_v1 registry) closes with an
# identity-aware retry instead.
UNSCOPED_QUERY_UPGRADE_KIND = "unscoped_query"
REGISTRY_MIGRATION_UPGRADE_KIND = "registry_migration"


def quota_registered_agents(goal: dict[str, Any]) -> list[str]:
    return registered_agent_ids_for_goal(goal)


def build_quota_agent_identity(
    goal: dict[str, Any],
    *,
    agent_id: str | None,
) -> dict[str, Any] | None:
    normalized_agent_id = normalize_todo_claimed_by(agent_id) if agent_id else None
    if agent_id and not normalized_agent_id:
        raise QuotaIdentityPreconditionError(
            QuotaIdentityPrecondition.PUBLIC_SAFE_AGENT_ID
        )
    registered_agents = quota_registered_agents(goal)
    if not normalized_agent_id:
        return None
    if not registered_agents:
        raise QuotaIdentityPreconditionError(
            QuotaIdentityPrecondition.REGISTERED_AGENT_ROSTER_PRESENT,
            agent_id=normalized_agent_id,
        )
    if normalized_agent_id not in registered_agents:
        raise QuotaIdentityPreconditionError(
            QuotaIdentityPrecondition.REQUESTED_AGENT_REGISTERED,
            agent_id=normalized_agent_id,
        )
    runtime_model = agent_runtime_model_for_goal(goal)
    identity = {
        "schema_version": PEER_AGENT_IDENTITY_SCHEMA_VERSION,
        "agent_model": runtime_model.value,
        "agent_id": normalized_agent_id,
        "registered": True,
        "registered_agents": registered_agents,
    }
    work_mode = agent_work_mode_for_goal(goal, normalized_agent_id)
    if work_mode:
        identity["work_mode"] = work_mode
    raw_profile = agent_profile_for_goal(goal, normalized_agent_id)
    if raw_profile:
        try:
            identity["agent_profile"] = normalize_agent_profile(
                raw_profile,
                registered_agents=registered_agents,
                expected_agent_id=normalized_agent_id,
                reject_unknown_fields=False,
            )
        except ValueError:
            # Advisory metadata must not block an otherwise valid peer identity.
            pass
    return identity


def build_identity_aware_prompt_upgrade(
    goal: dict[str, Any],
    *,
    goal_id: str,
    agent_identity: dict[str, Any] | None,
) -> dict[str, Any] | None:
    registered_agents = quota_registered_agents(goal)
    if not registered_agents:
        return None
    if peer_agent_runtime_migration_completed(goal):
        return None
    migration_required = legacy_agent_hierarchy_present(goal)
    runtime_model = agent_runtime_model_for_goal(goal)
    migration_id = (
        peer_agent_runtime_migration_id(goal_id, goal)
        if migration_required
        else None
    )
    migration_command = (
        "loopx configure-goal "
        f"--goal-id {goal_id} "
        f"--ack-automation-prompt-migration {migration_id} --execute"
        if migration_required
        else None
    )
    payload: dict[str, Any] = {
        "contract": "peer_agent_heartbeat_prompt_v1",
        "required": True,
        "blocks_should_run": True,
        "upgrade_kind": (
            REGISTRY_MIGRATION_UPGRADE_KIND
            if migration_required
            else UNSCOPED_QUERY_UPGRADE_KIND
        ),
        "agent_model": runtime_model.value,
        "registered_agents": registered_agents,
        "registry_migration_required": migration_required,
        "migration_id": migration_id,
        "host_update_idempotency_key": migration_id,
        "delivery_semantics": (
            "stable_idempotent_until_ack" if migration_required else None
        ),
        "registry_migration_command": migration_command,
        "completion_command": migration_command,
    }
    if migration_required:
        payload["reason"] = (
            "v0.1 hierarchy fields are still present, so an installed automation may "
            "still carry main/side instructions"
        )
        payload["recommended_action"] = (
            "Regenerate each installed heartbeat with its registered --agent-id; "
            "update each host automation once using migration_id as its idempotency "
            "key; then run completion_command and rerun quota."
        )
        payload["agent_example_commands"] = [
            {
                "agent_id": agent,
                "command": (
                    f"loopx heartbeat-prompt --thin --goal-id {goal_id} "
                    f"--agent-id {agent} --agent-scope 'peer task claims and leases'"
                ),
            }
            for agent in registered_agents
        ]
        return payload
    if agent_identity:
        return None
    # Clean peer_v1 registry with no caller identity: the guard fired only
    # because the query itself lacks --agent-id. That alone is not evidence
    # that an installed automation is stale, so project an identity-aware
    # retry instead of a heartbeat rebuild.
    payload["query_has_agent_id"] = False
    payload["reason"] = (
        "coordination.registered_agents is configured for peer_v1, but quota "
        "should-run was called without --agent-id; the query itself is unscoped "
        "and this alone is not evidence that an installed automation is stale"
    )
    payload["recommended_action"] = (
        "Rerun quota should-run or diagnose with an explicitly selected "
        "registered --agent-id from registered_agents; do not regenerate "
        "installed heartbeats on this evidence alone."
    )
    payload["identity_retry_commands"] = [
        {
            "agent_id": agent,
            "command": (
                f"loopx --format json quota should-run --goal-id {goal_id} "
                f"--agent-id {agent}"
            ),
        }
        for agent in registered_agents
    ]
    return payload
