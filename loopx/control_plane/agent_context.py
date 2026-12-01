"""Transport lifecycle inputs to the typed capability context owner."""

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .effect_runtime import effect_runtime_request_scope, effect_runtime_result
from ..orchestration import compact_orchestration_policy


@effect_runtime_request_scope()
def project_agent_context(
    *,
    phase: str,
    scope: Mapping[str, Any],
    orchestration: Mapping[str, Any],
    observations: Mapping[str, Any] | None = None,
    capability_improvement: object = None,
    delegation_facts: Mapping[str, Any] | None = None,
):
    return effect_runtime_result(
        "capability_hook.agent_context.project",
        {
            "phase": phase,
            "scope": dict(scope),
            "orchestration": dict(orchestration),
            "observations": dict(observations or {}),
            **({"capability_improvement": capability_improvement} if capability_improvement is not None else {}),
            **({"delegation_facts": dict(delegation_facts)} if delegation_facts is not None else {}),
        },
    )


@effect_runtime_request_scope()
def project_goal_agent_context(
    *,
    phase: str,
    scope: Mapping[str, Any],
    goal: Mapping[str, Any],
    registry_path: Path,
    runtime_root: Path,
    observations: Mapping[str, Any] | None = None,
):
    """Project the Goal policy plus the host facts behind its delegated routes."""

    orchestration = compact_orchestration_policy(goal.get("spawn_policy"))
    execution_config = str(orchestration.get("execution_config") or "") or None
    facts = None
    # Host I/O guard only: a retained configuration of a disabled capability is
    # never read. The TypeScript owner decides whether the capability is enabled.
    if (
        execution_config
        and "delegation_context" not in (observations or {})
        and orchestration.get("mode") == "multi_subagent"
        and orchestration.get("spawn_allowed") is True
        and int(orchestration.get("max_children") or 0) > 0
    ):
        # Import lazily: the facts reader reuses the Turn host owner, whose
        # package also imports envelope_agent_context for later lifecycle phases.
        from .collaboration.delegation_context import read_delegation_facts

        facts = read_delegation_facts(
            runtime_root=runtime_root,
            registry_path=registry_path,
            goal_id=str(scope.get("goal_id") or ""),
            agent_id=str(scope.get("agent_id") or ""),
            project=Path(str(goal.get("repo") or ".")).expanduser(),
            execution_config=execution_config,
            include_operation_inventory=phase == "after_delegate_result",
        )
    control_plane = goal.get("control_plane")
    return project_agent_context(
        phase=phase,
        scope=scope,
        orchestration=orchestration,
        observations=observations,
        capability_improvement=(control_plane.get("capability_improvement") if isinstance(control_plane, Mapping) else None),
        delegation_facts=facts,
    )

def _signed_delegation_observation(context: Mapping[str, Any]) -> Mapping[str, Any] | None:
    contributions = context.get("contributions")
    if not isinstance(contributions, list):
        return None
    for contribution in contributions:
        if not isinstance(contribution, Mapping):
            continue
        if contribution.get("capability_id") != "multi_subagent":
            continue
        facts = contribution.get("facts")
        if not isinstance(facts, Mapping):
            continue
        value = facts.get("delegation_context")
        if isinstance(value, Mapping):
            return value
    return None


@effect_runtime_request_scope()
def envelope_agent_context(
    envelope: Mapping[str, Any],
    *,
    phase: str,
    observations: Mapping[str, Any] | None = None,
):
    """The signed planning contribution binds later phases to the coordinator."""
    context = envelope.get("agent_context")
    if not isinstance(context, Mapping):
        return None
    boundary = envelope.get("boundary") or {}
    projected_observations = dict(observations or {})
    signed_delegation = _signed_delegation_observation(context)
    if signed_delegation is not None and phase != "after_delegate_result":
        projected_observations.setdefault("delegation_context", signed_delegation)
    return project_agent_context(
        phase=phase,
        scope=context["scope"],
        orchestration=boundary.get("orchestration") or {},
        observations=projected_observations,
    )


@effect_runtime_request_scope()
def agent_context_descriptor():
    return effect_runtime_result("capability_hook.agent_context.describe", {})
