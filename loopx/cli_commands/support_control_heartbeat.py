from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..agent_registry import (
    agent_profile_from_registry,
    load_goal_from_registry,
    registered_agent_ids_from_registry,
    require_registered_agent_id,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]


def handle_heartbeat_prequota_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    registry_was_supplied: bool,
    print_payload: PrintPayload,
    output_format: FormatSelector,
    runner: Callable[..., dict[str, object]] | None = None,
    markdown_renderer: Callable[[dict[str, object]], str] | None = None,
    global_registry_resolver: Callable[[str | None], Path] | None = None,
) -> int:
    # The complete facade passes its released patch points. The selected
    # entry loads these same owners only when this command executes.
    if runner is None:
        from ..heartbeat_prequota import run_heartbeat_pre_quota

        runner = run_heartbeat_pre_quota
    if markdown_renderer is None:
        from ..heartbeat_prequota import render_heartbeat_pre_quota_markdown

        markdown_renderer = render_heartbeat_pre_quota_markdown
    if global_registry_resolver is None:
        from .support_control_registry import explicit_global_registry

        global_registry_resolver = explicit_global_registry
    prequota_registry = (
        registry_path
        if registry_was_supplied
        else global_registry_resolver(args.runtime_root)
    )
    payload = runner(
        registry_path=prequota_registry,
        runtime_root_arg=args.runtime_root,
        goal_id=args.goal_id,
        agent_id=args.agent_id,
        fetch_timeout_seconds=args.fetch_timeout_seconds,
    )
    print_payload(payload, output_format(args), markdown_renderer)
    # Reconciliation is best effort: a returned degraded payload still
    # continues to quota. Exceptions retain the complete facade's path.
    return 0


def _generator_json(payload: dict[str, object]) -> dict[str, object]:
    """Encode redundant diagnostics on the ordinary CLI wire only."""
    budget = payload.get("interface_budget")
    mode = budget.get("mode") if isinstance(budget, dict) else None
    if (payload.get("ok") is not True or payload.get("bootstrap") or payload.get("schema_version")
            or mode not in ("brief", "compact", "full")):
        return payload

    result = payload.copy()
    if (payload.get("active_state_source") == "explicit" and payload.get("active_state")
            and payload["active_state"] == payload.get("resolved_active_state")):
        result.pop("resolved_active_state")
    if mode == "brief":
        return result  # The builder already supplies just the brief command.

    # Compare the actual emitted bytes. Never infer a route from a flag in
    # quoted user text, or collapse capture options and explicit opt-outs.
    keys = {"full": "expanded_prompt_command", "compact": "compact_prompt_command",
            "brief": "brief_prompt_command", "thin": "thin_prompt_command"}
    selected = payload.get(keys[mode])
    marker = f"heartbeat-prompt --{mode}"
    if (not isinstance(selected, str) or selected.count("heartbeat-prompt") != 1
            or f" {marker} --goal-id " not in selected):
        return result
    variants = {}
    for target, key in keys.items():
        if target == mode:
            continue
        expected = selected.replace(marker, f"heartbeat-prompt --{target}", 1)
        command = payload.get(key)
        if command == expected:
            variants[target] = ""
        elif target == "thin" and command == expected + " --context-delivery auto":
            variants[target] = " --context-delivery auto"
        else:
            continue
        del result[key]
    if variants:
        result["prompt_variants"] = variants
        for key in ("runtime_profile", "scheduler_execution_context", "pr_review_pre_quota_command"):
            if result.get(key) is None:
                result.pop(key, None)
    return result


def handle_heartbeat_prompt_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    registry_was_supplied: bool,
    print_payload: PrintPayload,
    output_format: FormatSelector,
) -> int:
    from ..control_plane.scheduler.execution_context import SchedulerRuntimeProfile
    from ..execution_profile import execution_profile_turn_granularity
    from ..heartbeat_prompt import (
        build_heartbeat_prompt,
        build_heartbeat_prompt_error_payload,
        project_heartbeat_agent_input,
        render_heartbeat_prompt_markdown,
    )
    from .support_control_registry import resolve_heartbeat_active_state

    active_state = None
    resolved_active_state = None
    active_state_source = None
    registered_agents = None
    effective_agent_id = args.agent_id
    agent_registry_path = registry_path
    requested_runtime_profile = (
        SchedulerRuntimeProfile.CODEX_APP_HEARTBEAT.value
        if args.codex_app
        else SchedulerRuntimeProfile.TRAE_APP.value
        if getattr(args, "trae_app", False)
        else SchedulerRuntimeProfile.ANTIGRAVITY_APP.value
        if getattr(args, "antigravity_app", False)
        else args.runtime_profile
    )
    try:
        active_state, resolved_active_state, active_state_source = (
            resolve_heartbeat_active_state(
                goal_id=args.goal_id,
                active_state_arg=args.active_state,
                registry_path=registry_path,
                runtime_root_arg=args.runtime_root,
                allow_global_goal_lookup_fallback=not registry_was_supplied,
            )
        )
        agent_registry_path = registry_path
        if active_state_source.startswith("registry:"):
            agent_registry_path = Path(
                active_state_source.removeprefix("registry:")
            )
        registered_agents = registered_agent_ids_from_registry(
            agent_registry_path, args.goal_id
        )
        registry_goal = load_goal_from_registry(
            agent_registry_path,
            args.goal_id,
        )
        turn_granularity = execution_profile_turn_granularity(
            registry_goal.get("execution_profile")
            if isinstance(registry_goal, dict)
            else None
        )
        agent_profile = None
        if args.agent_id:
            effective_agent_id = require_registered_agent_id(
                registry_path=agent_registry_path,
                goal_id=args.goal_id,
                agent_id=args.agent_id,
                field="agent_id",
            )
            agent_profile = agent_profile_from_registry(
                agent_registry_path, args.goal_id, effective_agent_id
            )
        reward_memory_enabled = False
        effective_available_capabilities: list[str] | None = None
        if effective_agent_id is not None:
            from ..capabilities.reward_memory import reward_memory_automatic_ingest_for_agent
            from ..control_plane.agents.capability_memory import (
                heartbeat_evidence_poll_possible,
                resolve_agent_capabilities,
            )
            from ..history import load_registry
            from ..paths import resolve_runtime_root

            reward_memory_enabled = reward_memory_automatic_ingest_for_agent(
                registry_goal if isinstance(registry_goal, dict) else {},
                effective_agent_id,
            )
            if isinstance(registry_goal, dict):
                try:
                    resolved_runtime = resolve_runtime_root(
                        load_registry(agent_registry_path),
                        args.runtime_root,
                        registry_path=agent_registry_path,
                    )
                    effective_available_capabilities = []
                    if heartbeat_evidence_poll_possible(
                        resolved_runtime, goal=registry_goal, available=args.available_capabilities,
                    ):
                        effective_available_capabilities = list(
                            resolve_agent_capabilities(
                                {
                                    "registry": str(agent_registry_path.resolve()),
                                    "runtime_root": str(resolved_runtime.resolve()),
                                },
                                goal_id=args.goal_id,
                                agent_identity={"agent_id": effective_agent_id},
                                item=registry_goal,
                                project_asset={},
                                available=args.available_capabilities,
                            ).get("effective")
                            or []
                        )
                except Exception:  # noqa: BLE001 - prompt rendering stays fail-open
                    effective_available_capabilities = None
        explicit_scheduler_fields = (
            args.host_surface,
            args.scheduler_owner,
            args.execution_mode,
        )
        app_alias_count = (
            int(bool(args.codex_app))
            + int(bool(getattr(args, "trae_app", False)))
            + int(bool(getattr(args, "antigravity_app", False)))
        )
        if app_alias_count > 1:
            raise ValueError(
                "--codex-app, --trae_app, and --antigravity_app are mutually exclusive"
            )
        if app_alias_count and (
            args.runtime_profile or any(explicit_scheduler_fields)
        ):
            raise ValueError(
                "app runtime aliases cannot be combined with --runtime-profile, "
                "--host-surface, --scheduler-owner, or --execution-mode"
            )
        if args.runtime_profile and any(explicit_scheduler_fields):
            raise ValueError(
                "--runtime-profile cannot be combined with --host-surface, "
                "--scheduler-owner, or --execution-mode"
            )
        runtime_profile = requested_runtime_profile
        from copy import copy
        from .context_machine import apply_context_machine_options

        # Persist caller choices only. Machine defaults and private paths
        # must resolve again on the next wake, including after rollback.
        bootstrap_args = copy(args)
        apply_context_machine_options(args, registry_path=agent_registry_path,
            runtime_root_arg=args.runtime_root, heartbeat=True)
        resumed_codex_session = _verified_codex_resume(args, agent_registry_path, effective_agent_id)
        payload = build_heartbeat_prompt(
            goal_id=args.goal_id,
            active_state=active_state,
            active_state_source=active_state_source,
            resolved_active_state=resolved_active_state,
            material_queue_rule=args.material_rule,
            permission_rule=args.permission_rule,
            full=bool(args.full),
            compact=bool(args.compact),
            brief=bool(args.brief),
            thin=bool(args.thin),
            cli_bin=args.cli_bin,
            runtime_root=args.runtime_root,
            registry_path=agent_registry_path.resolve(),
            agent_id=effective_agent_id,
            agent_scopes=args.agent_scopes,
            agent_profile=agent_profile,
            registered_agents=registered_agents,
            available_capabilities=args.available_capabilities,
            effective_available_capabilities=effective_available_capabilities,
            runtime_profile=runtime_profile,
            scheduler_execution_context=(
                {
                    "host_surface": args.host_surface,
                    "scheduler_owner": args.scheduler_owner,
                    "execution_mode": args.execution_mode,
                }
                if any(explicit_scheduler_fields)
                else None
            ),
            visible_goal_host=args.visible_goal_host,
            turn_granularity=turn_granularity,
            turn_instance_id=args.turn_instance_id,
            decision_output_root=args.decision_output_root,
            resumed_codex_session=resumed_codex_session,
            decision_handoff_socket=args.decision_handoff_socket,
            codex_context_dir=args.codex_context_dir,
            codex_context_root=args.codex_context_root,
            context_delivery=args.context_delivery,
            delta_delivery=args.delta_delivery,
            reward_memory_enabled=reward_memory_enabled,
        )
        if (
            payload.get("ok")
            and not args.bootstrap
            and runtime_profile == SchedulerRuntimeProfile.ANTIGRAVITY_APP.value
            and effective_agent_id
            and isinstance(registry_goal, dict)
        ):
            import os
            from ..control_plane.heartbeat.budget import build_interface_budget
            from ..hosts.agy import ANTIGRAVITY_CONVERSATION_ID_ENV
            from ..hosts.agy.thread_activity import (
                inspect_goal_antigravity_watchdog_health,
            )

            wd_health = inspect_goal_antigravity_watchdog_health(
                registry_goal,
                goal_id=args.goal_id,
                agent_id=effective_agent_id,
                preferred_thread_id=os.environ.get(ANTIGRAVITY_CONVERSATION_ID_ENV),
                cli_bin=args.cli_bin,
                runtime_root=args.runtime_root,
            )
            missing_wds = wd_health["missing"]
            unknown_wds = wd_health["unknown"]
            if missing_wds:
                wd = missing_wds[0]
                prefix_label = (
                    "Unloaded macOS LaunchAgent watchdog"
                    if wd.get("written")
                    else "Missing macOS LaunchAgent watchdog"
                )
                repair_line = (
                    f"{prefix_label} (`{wd['expected_label']}`): "
                    f"run `{wd['repair_command']}` before ending this turn."
                )
                candidate_body = f"{payload['task_body']}\n\n{repair_line}"
                candidate_budget = build_interface_budget(
                    task_body=candidate_body,
                    goal_id=args.goal_id,
                    active_state=str(payload.get("active_state") or ""),
                    registry_path=str(agent_registry_path.resolve()),
                    runtime_root=(
                        str(Path(args.runtime_root).expanduser().resolve())
                        if args.runtime_root
                        else None
                    ),
                    full=bool(args.full),
                    compact=bool(args.compact),
                    brief=bool(args.brief),
                    thin=bool(args.thin),
                )
                if candidate_budget["within_budget"]:
                    payload["task_body"] = candidate_body
                    payload["interface_budget"] = candidate_budget
                payload["antigravity_watchdog"] = {
                    "status": "missing_launchd_watchdog",
                    "missing": missing_wds,
                }
            elif unknown_wds:
                payload["antigravity_watchdog"] = {
                    "status": "readback_unknown",
                    "unknown": unknown_wds,
                }
        if args.bootstrap and payload.get("ok"):
            from ..control_plane.heartbeat.bootstrap_prompt import goal_bootstrap
            from ..control_plane.heartbeat.budget import build_interface_budget
            body = goal_bootstrap(bootstrap_args, registry=agent_registry_path)
            payload["task_body"] = body
            payload["bootstrap"] = True
            payload["interface_budget"] = build_interface_budget(
                task_body=body, goal_id=args.goal_id,
                active_state=str(payload.get("active_state") or ""), thin=True,
                registry_path=str(agent_registry_path.resolve()),
                runtime_root=(str(Path(args.runtime_root).expanduser().resolve())
                              if args.runtime_root else None),
            )
            if not payload["interface_budget"]["within_budget"]:
                raise ValueError("bootstrap exceeds the thin budget; move lengthy policy into registered state")
    except Exception as exc:
        fallback_active_state = active_state
        fallback_resolved_active_state = resolved_active_state
        fallback_active_state_source = active_state_source
        if fallback_active_state is None and args.active_state:
            fallback_active_state = Path(args.active_state).expanduser()
            fallback_resolved_active_state = (
                fallback_resolved_active_state or fallback_active_state
            )
            fallback_active_state_source = (
                fallback_active_state_source or "explicit"
            )
        elif fallback_active_state_source is None:
            fallback_active_state_source = "registry"
        payload = build_heartbeat_prompt_error_payload(
            goal_id=args.goal_id,
            error=str(exc),
            active_state=fallback_active_state,
            active_state_source=fallback_active_state_source,
            resolved_active_state=fallback_resolved_active_state,
            material_queue_rule=args.material_rule,
            permission_rule=args.permission_rule,
            full=bool(args.full),
            compact=bool(args.compact),
            brief=bool(args.brief),
            thin=bool(args.thin),
            cli_bin=args.cli_bin,
            runtime_root=args.runtime_root,
            registry_path=agent_registry_path.resolve(),
            agent_id=effective_agent_id or args.agent_id,
            agent_scopes=args.agent_scopes,
            registered_agents=registered_agents,
            available_capabilities=args.available_capabilities,
        )
    selected_output_format = output_format(args)
    recurring_runtime_profile = requested_runtime_profile in {
        None,
        SchedulerRuntimeProfile.CODEX_APP_HEARTBEAT.value,
        SchedulerRuntimeProfile.TRAE_APP.value,
        SchedulerRuntimeProfile.ANTIGRAVITY_APP.value,
        SchedulerRuntimeProfile.GENERIC_CLI_AGENT_LOOP.value,
        # Kiro CLI moved off generic_cli onto its own profile; its facade
        # still reads the thin Agent input, so keep that output shape.
        SchedulerRuntimeProfile.KIRO_CLI_VISIBLE.value,
    }
    recurring_surface = bool(
        recurring_runtime_profile and args.visible_goal_host is None
    )
    output_payload = (
        project_heartbeat_agent_input(payload)
        if selected_output_format == "json"
        and payload.get("thin") is True
        and recurring_surface
        else payload
    )
    if (output_payload is not payload and output_payload.get("ok") and args.codex_app
            and effective_agent_id and not args.bootstrap and not args.turn_instance_id
            and args.context_delivery in {"on", "auto"} and args.delta_delivery != "off"):
        from ..control_plane.turn_driver.native_heartbeat_wake import project_observed_app_wake

        project_observed_app_wake(output_payload, payload, registry=agent_registry_path,
            runtime_root=args.runtime_root, directory=args.codex_context_dir,
            context_root=args.codex_context_root, generation=getattr(args, "_context_delivery_generation", None))
    if selected_output_format == "json" and payload.get("thin") is False and recurring_surface:
        output_payload = _generator_json(payload)
    print_payload(
        output_payload,
        selected_output_format,
        render_heartbeat_prompt_markdown,
    )
    return 0 if payload.get("ok") else 1


def _verified_codex_resume(args: argparse.Namespace, registry: Path, agent_id: str | None) -> bool:
    """Select the short wake only for the Host's existing scoped conversation."""
    session_id = getattr(args, "resume_codex_session_id", None)
    if not (session_id and args.thin and not args.bootstrap and args.turn_instance_id
            and agent_id and args.runtime_root and args.visible_goal_host is None):
        return False
    from ..control_plane.scheduler.execution_context import SchedulerRuntimeProfile

    if args.runtime_profile != SchedulerRuntimeProfile.GENERIC_CLI_AGENT_LOOP.value:
        return False
    from ..control_plane.goals.first_party_host_admission import (
        FirstPartyHostGoalAdmission, capture_first_party_host_goal_ref,
    )
    from ..control_plane.turn_driver.codex_sessions import select_codex_cli_session

    goal_ref = capture_first_party_host_goal_ref(registry_path=registry, goal_id=args.goal_id)
    admission = FirstPartyHostGoalAdmission.for_plan(
        registry_path=registry, goal_id=args.goal_id, planned_goal_ref=goal_ref,
    )
    binding = select_codex_cli_session(
        Path(args.runtime_root).expanduser().resolve(),
        lineage={"goal_id": args.goal_id, "agent_id": agent_id},
        session_scope="agent", goal_admission=admission,
    )
    return bool(binding and binding["session_id"] == session_id and not binding.get("operation_transport"))
