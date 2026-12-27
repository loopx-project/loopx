"""Load Goal policy and resolve Turn execution configuration through the Core TS owner."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..control_plane.projects.registry_codec import ProjectRegistryProtocolError, load_registry


def read_turn_goal_policy(registry_path: Path | None, goal_id: str | None) -> dict[str, Any] | None:
    """An unavailable optional policy allows fallback. None denotes protocol rejection."""
    if registry_path is None or not goal_id or not registry_path.is_file():
        return {}
    try:
        registry = load_registry(registry_path)
        goal = next(
            (g for g in registry.get("goals", []) if isinstance(g, Mapping) and g.get("id") == goal_id),
            None,
        )
    except ProjectRegistryProtocolError:
        return None
    except (OSError, TypeError, ValueError):
        return {}
    policy = goal.get("policy") if goal is not None else None
    return dict(policy) if isinstance(policy, Mapping) else {}


def resolve_turn_execution_config_for_goal(
    *,
    managed_goal_continuation: bool = False,
    cli_fold_mode: str | None = None,
    cli_semantic_unit_fold: Mapping[str, Any] | None = None,
    epoch_prefetch: Mapping[str, Any] | None = None,
    cli_research_mode: bool | None = None,
    cli_research_mode_json: Mapping[str, Any] | None = None,
    managed_operators: Mapping[str, Any] | None = None,
    ratchet_allowed: bool | None = None,
    registry_path: Path | None = None,
    goal_id: str | None = None,
    goal_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve unified Turn fold + H2 research-mode config via TS single authority."""
    effective_policy = (
        dict(goal_policy)
        if isinstance(goal_policy, Mapping)
        else read_turn_goal_policy(registry_path, goal_id)
    )
    has_policy_config = bool(
        effective_policy
        and any(
            key in effective_policy
            for key in (
                "turn_execution",
                "fold_mode",
                "semantic_unit_fold",
                "research_mode",
                "managed_operators",
            )
        )
    )
    if (
        cli_fold_mode is None
        and cli_semantic_unit_fold is None
        and epoch_prefetch is None
        and cli_research_mode is None
        and cli_research_mode_json is None
        and managed_operators is None
        and not has_policy_config
    ):
        return {
            "schema_version": "loopx_turn_execution_config_v0",
            "active": False,
            "fold_mode": "off",
            "fold_source": "default",
            "semantic_unit_fold": None,
            "research_mode_enabled": False,
            "research_mode_source": "default",
            "research_mode": None,
            "projection": {
                "schema_version": "loopx_turn_execution_config_v0",
                "active": False,
                "fold": {
                    "enabled": False,
                    "mode": "off",
                    "source": "default",
                    "high_watermark_ratio": None,
                    "high_watermark_tokens": None,
                },
                "research_mode": {
                    "enabled": False,
                    "source": "default",
                    "node_id": None,
                    "settle_trigger": None,
                    "has_profiles_path": False,
                    "has_inline_authoritative": False,
                    "has_eval_cmd": False,
                    "eval_cmd_argc": 0,
                    "eval_timeout_seconds": None,
                    "fork_on_verification_failure": None,
                    "fork_on_incumbent_regression": None,
                },
            },
        }
    params: dict[str, Any] = {}
    if managed_goal_continuation is True:
        params["managed_goal_continuation"] = True
    if cli_fold_mode is not None:
        params["cli_fold_mode"] = cli_fold_mode
    if cli_semantic_unit_fold is not None:
        params["cli_semantic_unit_fold"] = dict(cli_semantic_unit_fold)
    if epoch_prefetch is not None:
        # Keep the command, source and raw receipt facts out of the policy round trip.
        params["epoch_prefetch"] = {
            key: epoch_prefetch[key] for key in (
                "enabled", "workload_class", "min_net_savings_tokens",
                "cold_prefill_amortization_tokens", "debug_allow_early_fold",
            ) if key in epoch_prefetch
        }
    if cli_research_mode is not None:
        params["cli_research_mode"] = bool(cli_research_mode)
    if cli_research_mode_json is not None:
        params["cli_research_mode_json"] = dict(cli_research_mode_json)
    if managed_operators is not None:
        params["managed_operators"] = dict(managed_operators)
    explicit_research_requested = bool(
        cli_research_mode is True
        or (isinstance(cli_research_mode_json, Mapping) and len(cli_research_mode_json) > 0)
        or (
            effective_policy
            and (
                effective_policy.get("research_mode")
                or (
                    isinstance(effective_policy.get("turn_execution"), Mapping)
                    and effective_policy["turn_execution"].get("research_mode")
                )
            )
        )
    )
    if ratchet_allowed is not None:
        params["ratchet_allowed"] = bool(ratchet_allowed)
    elif not explicit_research_requested:
        from .deep_research.catalog_entry import research_workflows_installed

        params["ratchet_allowed"] = bool(research_workflows_installed())
    if effective_policy:
        params["goal_policy"] = effective_policy
    try:
        result = effect_runtime_result("turn_driver.execution_config.resolve", params)
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from exc
    config = dict(result) if isinstance(result, Mapping) else {}
    if epoch_prefetch is not None:
        config["epoch_prefetch"] = {**epoch_prefetch, **config["epoch_prefetch"]}
    if config.get("research_mode_enabled") is True:
        from .deep_research.catalog_entry import RESEARCH_INSTALL_HINT, research_workflows_installed

        if not research_workflows_installed():
            raise ValueError(f"Turn Research mode is unavailable. {RESEARCH_INSTALL_HINT}")
    return config
