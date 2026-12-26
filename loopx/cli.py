from __future__ import annotations

# Source-tree invocations must use the same bounded entrypoint as the console
# script. Keep the full parser below importable for compatibility callers; the
# entrypoint can still import this module by name when a full-parser fallback is
# required, without executing this module-entry branch a second time.
if __name__ == "__main__":
    from .entrypoint import main as _entrypoint_main

    raise SystemExit(_entrypoint_main())

from .cli_commands.spend_ceiling import (
    register_spend_ceiling_command, handle_spend_ceiling_command,
)
from .cli_commands.automation_cadence import (
    register_automation_cadence_command, handle_automation_cadence_command,
)

import argparse
import os
from pathlib import Path
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import argparse

from .cli_commands.agent_capabilities import register_agent_capabilities
from .cli_commands.agent_directory import register_agent_directory
from .cli_commands.agent_context import register_agent_context
from .cli_commands.remote_authority import register_remote_authority_command, handle_remote_authority_command
from .capabilities.multi_subagent.cli import (
    register_native_child_commands, handle_native_child_command,
)
from .cli_commands.todo_continuation import register_todo_continuation
from .cli_commands.manager_inbox import register_manager_inbox
from .cli_commands.delegation import register_delegation
from .capabilities.content_ops.cli import (
    handle_content_ops_command,
    register_content_ops_commands,
)
from .capabilities.agent_turn_recall.cli import (
    handle_agent_turn_recall_command,
    register_agent_turn_recall_commands,
)
from .capabilities.change_quality.cli import (
    handle_change_quality_command,
    register_change_quality_commands,
)
from .capabilities.integration_branch.cli import (
    handle_integration_branch_command,
    register_integration_branch_commands,
)
from .capabilities.repository_change_window.cli import (
    register_repository_change_window_commands,
)
from .capabilities.decision_context.cli import (
    handle_decision_context_command,
    register_decision_context_commands,
)
from .capabilities.material_lifecycle.cli import (
    handle_material_lifecycle_command,
    register_material_lifecycle_commands,
)
from .capabilities.issue_fix.cli import (
    handle_issue_fix_command,
    register_issue_fix_commands,
)
from .capabilities.reward_memory.cli import (
    handle_reward_memory_command,
    register_reward_memory_commands,
)
from .capabilities.periodic_report.cli import (
    handle_periodic_report_command,
    register_periodic_report_commands,
)
from .capabilities.machine_configuration.cli import (
    handle_machine_configuration_command,
    register_machine_configuration_commands,
)
from .paths import (
    effective_runtime_root,
)
from .capabilities.semantic_preference.cli import (
    handle_semantic_preference_command,
    register_semantic_preference_commands,
)
from .capabilities.value_connectors.cli import (
    handle_value_connector_command,
    register_value_connector_commands,
)
from .capabilities.connector_registry.cli import (
    handle_connector_command,
    register_connector_commands,
)
from .capabilities.external_research.cli import (
    handle_external_evidence_command,
    register_external_evidence_commands,
)
from .capabilities.performance_diagnosis.cli import (
    register_performance_diagnosis_commands,
)
from .cli_commands import (
    handle_benchmark_command,
    handle_canary_command,
    handle_capability_command,
    handle_domain_pack_command,
    handle_dreaming_command,
    handle_explore_command,
    handle_first_run_report_command,
    handle_goal_channel_command,
    handle_history_command,
    handle_lark_inbox_command,
    handle_lark_kanban_command,
    handle_ml_experiment_command,
    handle_preset_command,
    handle_presentation_command,
    handle_dash_command,
    handle_project_command,
    handle_pr_review_command,
    handle_deepresearch_command,
    handle_ready_score_command,
    handle_review_batch_command,
    handle_registry_admin_command,
    handle_starter_command,
    handle_support_control_command,
    handle_authority_shadow_command,
    handle_version_command,
    handle_usage_ping_command,
    handle_worker_bridge_command,
    handle_workflow_skills_command,
    register_benchmark_command_group,
    register_turn_commands,
    register_bootstrap_connect_command,
    register_canary_commands,
    register_coordination_shadow_command,
    register_authority_archive_command,
    register_capability_commands,
    register_doctor_command,
    register_domain_pack_commands,
    register_dreaming_commands,
    register_extension_commands,
    register_explore_commands,
    register_goal_channel_commands,
    register_first_run_report_command,
    register_history_command,
    register_lark_inbox_commands,
    build_lark_issue_fix_reviewer_provider_hooks,
    register_lark_kanban_commands,
    register_ml_experiment_commands,
    register_preset_commands,
    register_presentation_commands,
    register_dash_commands,
    register_project_commands,
    register_project_lifecycle_commands,
    register_pr_review_command,
    register_deepresearch_command,
    register_quota_command,
    register_ready_score_command,
    register_review_batch_commands,
    register_registry_admin_commands,
    register_slash_commands_command,
    register_starter_commands,
    register_status_commands,
    register_summary_all_command,
    register_support_control_commands,
    register_handoff_mode_command,
    register_task_lease_command,
    register_authority_shadow_command,
    register_todo_command,
    register_version_command,
    register_usage_ping_command,
    register_host_mode_plan_command,
    register_worker_bridge_commands,
    register_workflow_skills_command,
)
from .cli_commands.zcode_goal import handle_zcode_goal_command, register_zcode_goal_command
from .cli_commands.opencode2_goal_worker import (
    handle_opencode2_goal_worker_command,
    register_opencode2_goal_worker_command,
)
from .cli_commands.shared_goal_alignment import (
    handle_shared_goal_alignment_command,
    register_shared_goal_alignment_command,
)
from .cli_commands.goal_acceptance import register_goal_acceptance_command
from .cli_commands.goal_direction import register_goal_direction, handle_goal_direction
from .cli_commands.goal_amendment_proposal import (
    handle_goal_amendment_proposal_command,
    register_goal_amendment_proposal_command,
)
from .cli_commands.anti_entropy import (
    handle_anti_entropy_command,
    register_anti_entropy_commands,
)
from .cli_commands.reliability_diagnostics import (
    handle_reliability_diagnostics_command,
    register_reliability_diagnostics_commands,
)
from .capabilities.project_skill_delivery.cli import (
    handle_project_skill_command,
    register_project_skill_commands,
)
from .extensions.lark.periodic_report_cli import (
    handle_lark_periodic_report_command,
    register_lark_periodic_report_commands,
)
from .help_surface import (
    register_command_reference,
    render_concise_help,
    top_level_help_requested,
)
from .cli_runtime import (
    LoopXArgumentParser,
    add_subcommand_format,
    build_cli_parser,
    cli_invocation_route,
    dispatch_common_command,
    enforce_native_controller_guard,
    output_format,
    parse_cli_args,
    print_payload,
    resolve_cli_registry,
    resolve_global_output_format,
    user_supplied_registry,
)


def build_parser() -> LoopXArgumentParser:
    parser, sub = build_cli_parser()

    register_version_command(sub, add_subcommand_format)

    register_command_reference(sub)

    register_bootstrap_connect_command(sub)

    register_starter_commands(sub)

    register_doctor_command(sub, add_subcommand_format)

    register_first_run_report_command(sub)

    register_usage_ping_command(sub, add_subcommand_format)

    register_opencode2_goal_worker_command(sub)
    register_zcode_goal_command(sub, add_subcommand_format)

    register_worker_bridge_commands(sub, add_subcommand_format)

    register_support_control_commands(sub, add_subcommand_format)

    register_canary_commands(sub, add_subcommand_format)

    register_capability_commands(sub, add_subcommand_format)

    register_anti_entropy_commands(sub, add_subcommand_format)

    register_reliability_diagnostics_commands(sub, add_subcommand_format)

    register_domain_pack_commands(sub, add_subcommand_format)

    register_extension_commands(sub, add_subcommand_format)

    register_change_quality_commands(sub, add_subcommand_format)

    register_integration_branch_commands(sub, add_subcommand_format)

    register_repository_change_window_commands(sub, add_subcommand_format)

    register_content_ops_commands(sub, add_subcommand_format)

    register_decision_context_commands(sub, add_subcommand_format)

    register_material_lifecycle_commands(sub, add_subcommand_format)

    register_project_skill_commands(sub, add_subcommand_format)

    register_issue_fix_commands(sub, add_subcommand_format)

    register_reward_memory_commands(sub, add_subcommand_format)

    register_agent_turn_recall_commands(sub, add_subcommand_format)

    register_review_batch_commands(sub, add_subcommand_format)

    register_periodic_report_commands(
        sub,
        add_subcommand_format,
        provider_command_registrars=(register_lark_periodic_report_commands,),
    )

    register_machine_configuration_commands(sub, add_subcommand_format)

    register_semantic_preference_commands(sub, add_subcommand_format)

    register_value_connector_commands(sub, add_subcommand_format)

    register_connector_commands(sub, add_subcommand_format)

    register_external_evidence_commands(sub, add_subcommand_format)
    register_performance_diagnosis_commands(sub, add_subcommand_format)

    register_ml_experiment_commands(sub, add_subcommand_format)

    register_turn_commands(sub, add_subcommand_format)
    register_host_mode_plan_command(sub, add_subcommand_format)
    register_preset_commands(sub, add_subcommand_format)
    register_presentation_commands(sub, add_subcommand_format)
    register_dash_commands(sub, add_subcommand_format)
    register_project_commands(sub, add_subcommand_format)
    register_ready_score_command(sub, add_subcommand_format)

    register_registry_admin_commands(sub)

    register_history_command(sub)

    register_benchmark_command_group(sub, add_subcommand_format)

    register_project_lifecycle_commands(sub, add_subcommand_format)
    register_goal_channel_commands(sub, add_subcommand_format)
    register_manager_inbox(sub, add_subcommand_format)
    register_delegation(sub, add_subcommand_format)
    register_agent_capabilities(sub, add_subcommand_format)
    register_agent_context(sub, add_subcommand_format)
    register_native_child_commands(sub, add_subcommand_format)
    register_agent_directory(sub, add_subcommand_format)
    register_lark_inbox_commands(sub, add_subcommand_format)
    register_lark_kanban_commands(sub, add_subcommand_format)

    register_status_commands(sub, add_subcommand_format)
    register_summary_all_command(sub, add_subcommand_format)
    register_pr_review_command(sub, add_subcommand_format)
    register_deepresearch_command(sub, add_subcommand_format)
    register_slash_commands_command(sub, add_subcommand_format)
    register_workflow_skills_command(sub, add_subcommand_format)
    register_dreaming_commands(sub, add_subcommand_format)
    register_explore_commands(sub, add_subcommand_format)
    register_todo_command(sub, add_subcommand_format)
    register_coordination_shadow_command(sub, add_subcommand_format)
    register_automation_cadence_command(sub, add_subcommand_format)
    register_spend_ceiling_command(sub, add_subcommand_format)
    register_authority_archive_command(sub, add_subcommand_format)
    register_remote_authority_command(sub, add_subcommand_format)
    register_task_lease_command(sub, add_subcommand_format)
    register_authority_shadow_command(sub, add_subcommand_format)
    register_todo_continuation(sub, add_subcommand_format)
    register_handoff_mode_command(sub, add_subcommand_format)
    register_shared_goal_alignment_command(sub, add_subcommand_format)
    register_goal_acceptance_command(sub, add_subcommand_format)
    register_goal_amendment_proposal_command(sub, add_subcommand_format)
    register_goal_direction(sub, add_subcommand_format)
    register_quota_command(sub)

    return parser


_LONG_RUNNING_CLI_COMMANDS = frozenset({
    "serve-status", "chat", "dashboard", "dash", "workbench",
})


def main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    with cli_invocation_route(raw_argv):
        return _main(argv)


def _main(argv: list[str] | None = None) -> int:
    raw_argv = sys.argv[1:] if argv is None else list(argv)
    if top_level_help_requested(raw_argv):
        print(render_concise_help(sys.argv[0] if argv is None else "loopx"), end="")
        return 0
    parser = build_parser()
    args = parse_cli_args(parser, raw_argv)
    if args.command not in _LONG_RUNNING_CLI_COMMANDS:
        from .control_plane.effect_runtime import effect_runtime_request_scope

        with effect_runtime_request_scope():
            return _dispatch_parsed_cli(args, raw_argv)
    return _dispatch_parsed_cli(args, raw_argv)


def _dispatch_parsed_cli(args: argparse.Namespace, raw_argv: list[str]) -> int:
    from .usage_ping import select_operation
    select_operation(args)
    args.format = resolve_global_output_format(args)
    guard_result = enforce_native_controller_guard(args)
    if guard_result is not None:
        return guard_result
    registry_path, registry_was_configured = resolve_cli_registry(args, raw_argv)

    common_command_result = dispatch_common_command(
        args,
        registry_path=registry_path,
        allow_missing_registry=not user_supplied_registry(raw_argv),
        registry_was_configured=registry_was_configured,
    )
    if common_command_result is not None:
        return common_command_result

    version_result = handle_version_command(args, output_format=output_format, print_payload=print_payload)
    if version_result is not None:
        return version_result

    starter_result = handle_starter_command(args, print_payload)
    if starter_result is not None:
        return starter_result

    workflow_skills_result = handle_workflow_skills_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if workflow_skills_result is not None:
        return workflow_skills_result

    if args.command == "first-run-report":
        return handle_first_run_report_command(args, print_payload)

    if args.command == "usage-ping":
        return handle_usage_ping_command(args, print_payload)

    if args.command == "zcode-goal":
        return handle_zcode_goal_command(args, registry_path=registry_path, print_payload=print_payload, output_format=output_format)

    if args.command == "opencode2-goal-worker":
        return handle_opencode2_goal_worker_command(args, print_payload)

    worker_bridge_result = handle_worker_bridge_command(
        args,
        print_payload=print_payload,
        output_format=output_format,
        registry_path=registry_path,
    )
    if worker_bridge_result is not None:
        return worker_bridge_result

    remote_authority_result = handle_remote_authority_command(
        args, registry_path=registry_path, print_payload=print_payload, output_format=output_format,
    )
    if remote_authority_result is not None:
        return remote_authority_result

    support_control_result = handle_support_control_command(
        args,
        registry_path=registry_path,
        registry_was_supplied=user_supplied_registry(raw_argv),
        print_payload=print_payload,
        output_format=output_format,
    )
    if support_control_result is not None:
        return support_control_result

    canary_result = handle_canary_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if canary_result is not None:
        return canary_result

    capability_result = handle_capability_command(
        args,
        registry_path=registry_path,
        registry_was_configured=registry_was_configured,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if capability_result is not None:
        return capability_result

    anti_entropy_result = handle_anti_entropy_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if anti_entropy_result is not None:
        return anti_entropy_result

    reliability_diagnostics_result = handle_reliability_diagnostics_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if reliability_diagnostics_result is not None:
        return reliability_diagnostics_result

    change_quality_result = handle_change_quality_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if change_quality_result is not None:
        return change_quality_result

    integration_branch_result = handle_integration_branch_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if integration_branch_result is not None:
        return integration_branch_result

    if args.command == "ml-experiment":
        return handle_ml_experiment_command(args, output_format=output_format, print_payload=print_payload)

    preset_result = handle_preset_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if preset_result is not None:
        return preset_result

    domain_pack_result = handle_domain_pack_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if domain_pack_result is not None:
        return domain_pack_result

    presentation_result = handle_presentation_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if presentation_result is not None:
        return presentation_result

    dash_result = handle_dash_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        registry_was_supplied=user_supplied_registry(raw_argv),
        print_payload=print_payload,
        output_format=output_format,
    )
    if dash_result is not None:
        return dash_result

    project_result = handle_project_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if project_result is not None:
        return project_result

    ready_score_result = handle_ready_score_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if ready_score_result is not None:
        return ready_score_result

    if args.command == "content-ops":
        return handle_content_ops_command(args, output_format=output_format, print_payload=print_payload)

    if args.command == "issue-fix":
        return handle_issue_fix_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            reviewer_provider_hooks_factory=(
                lambda: build_lark_issue_fix_reviewer_provider_hooks(
                    runtime_root_arg=args.runtime_root
                )
            ),
            output_format=output_format,
            print_payload=print_payload,
        )

    reward_memory_result = handle_reward_memory_command(
        args,
        registry_path=registry_path,
        output_format=output_format,
        print_payload=print_payload,
    )
    if reward_memory_result is not None:
        return reward_memory_result

    agent_turn_recall_result = handle_agent_turn_recall_command(
        args,
        registry_path=registry_path,
        output_format=output_format,
        print_payload=print_payload,
    )
    if agent_turn_recall_result is not None:
        return agent_turn_recall_result

    def _decision_context_runtime_root() -> Path | None:
        if args.command != "decision-context":
            return None
        if args.decision_context_command in {
            "hook",
            "recall-context",
            "prepare-evidence",
            "prepare-review",
            "capture",
        }:
            return effective_runtime_root(registry_path, args.runtime_root)
        if args.decision_context_command in {
            "inspect-profile",
            "source-manifest",
            "capture-status",
        } and not str(getattr(args, "profile", None) or "").strip():
            try:
                return effective_runtime_root(registry_path, args.runtime_root)
            except (OSError, ValueError):
                return None
        return None

    decision_context_result = handle_decision_context_command(
        args,
        runtime_root=_decision_context_runtime_root(),
        registry_path=registry_path,
        output_format=output_format,
        print_payload=print_payload,
    )
    if decision_context_result is not None:
        return decision_context_result

    material_lifecycle_result = handle_material_lifecycle_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if material_lifecycle_result is not None:
        return material_lifecycle_result

    project_skill_result = handle_project_skill_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if project_skill_result is not None:
        return project_skill_result

    review_batch_result = handle_review_batch_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if review_batch_result is not None:
        return review_batch_result

    periodic_report_result = handle_periodic_report_command(
        args,
        runtime_root_arg=args.runtime_root,
        registry_path=registry_path,
        output_format=output_format,
        print_payload=print_payload,
        provider_command_handlers=(handle_lark_periodic_report_command,),
    )
    if periodic_report_result is not None:
        return periodic_report_result

    machine_configuration_result = handle_machine_configuration_command(
        args,
        runtime_root_arg=args.runtime_root,
        registry_path=registry_path,
        output_format=output_format,
        print_payload=print_payload,
    )
    if machine_configuration_result is not None:
        return machine_configuration_result

    semantic_preference_result = handle_semantic_preference_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if semantic_preference_result is not None:
        return semantic_preference_result

    if args.command == "value-connectors":
        return handle_value_connector_command(args, output_format=output_format, print_payload=print_payload)

    connector_result = handle_connector_command(
        args, output_format=output_format, print_payload=print_payload,
    )
    if connector_result is not None:
        return connector_result

    external_evidence_result = handle_external_evidence_command(
        args, output_format=output_format, print_payload=print_payload,
        registry_path=registry_path,
    )
    if external_evidence_result is not None:
        return external_evidence_result

    registry_admin_result = handle_registry_admin_command(
        args,
        registry_path=registry_path,
        print_payload=print_payload,
        registry_was_supplied=registry_was_configured,
    )
    if registry_admin_result is not None:
        return registry_admin_result

    benchmark_result = handle_benchmark_command(
        args,
        registry_path=registry_path,
        print_payload=print_payload,
        output_format=output_format,
    )
    if benchmark_result is not None:
        return benchmark_result
    if args.command == "history":
        return handle_history_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            print_payload=print_payload,
        )

    goal_channel_result = handle_goal_channel_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        print_payload=print_payload,
        output_format=output_format,
    )
    if goal_channel_result is not None:
        return goal_channel_result

    lark_kanban_result = handle_lark_kanban_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        print_payload=print_payload,
        output_format=output_format,
    )
    if lark_kanban_result is not None:
        return lark_kanban_result

    if args.command == "native-child":
        return handle_native_child_command(
            args, registry_path, effective_runtime_root(registry_path, args.runtime_root),
            print_payload, output_format,
        )

    lark_inbox_result = handle_lark_inbox_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if lark_inbox_result is not None:
        return lark_inbox_result

    from .cli_commands.pr_review import resolve_pr_review_runtime_root

    pr_review_result = handle_pr_review_command(
        args,
        registry_path=registry_path,
        output_format=output_format,
        print_payload=print_payload,
        runtime_root=(
            resolve_pr_review_runtime_root(args, registry_path)
            if args.command == "pr-review"
            else None
        ),
    )
    if pr_review_result is not None:
        return pr_review_result

    deepresearch_result = handle_deepresearch_command(
        args,
        output_format=output_format,
        print_payload=print_payload,
    )
    if deepresearch_result is not None:
        return deepresearch_result

    if args.command == "dreaming":
        return handle_dreaming_command(
            args,
            registry_path=registry_path,
            runtime_root_arg=args.runtime_root,
            output_format=output_format,
            print_payload=print_payload,
        )

    explore_result = handle_explore_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        print_payload=print_payload,
        output_format=output_format,
    )
    if explore_result is not None:
        return explore_result

    cadence_result = handle_automation_cadence_command(
        args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
        print_payload=print_payload, output_format=output_format,
    )
    if cadence_result is not None:
        return cadence_result

    spend_result = handle_spend_ceiling_command(
        args, registry_path=registry_path, runtime_root_arg=args.runtime_root,
        print_payload=print_payload, output_format=output_format,
    )
    if spend_result is not None:
        return spend_result

    authority_shadow_result = handle_authority_shadow_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if authority_shadow_result is not None:
        return authority_shadow_result

    shared_goal_alignment_result = handle_shared_goal_alignment_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if shared_goal_alignment_result is not None:
        return shared_goal_alignment_result

    direction_result = handle_goal_direction(args, registry_path=registry_path, output_format=output_format, print_payload=print_payload)
    if direction_result is not None:
        return direction_result
    goal_amendment_proposal_result = handle_goal_amendment_proposal_command(
        args,
        registry_path=registry_path,
        runtime_root_arg=args.runtime_root,
        output_format=output_format,
        print_payload=print_payload,
    )
    if goal_amendment_proposal_result is not None:
        return goal_amendment_proposal_result

    return 2
