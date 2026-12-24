"""Consolidated cold-start lazy-import boundary and exact export-identity tests.

Replaces eight copy-pasted per-PR lazy-import test files (24 separate Python
subprocesses, brittle internal module-count caps, and shallow callable() checks)
with one data-driven suite:
- Preserves true cold-start process isolation by running mutually non-interfering
  module waves in fresh isolated Python subprocesses (5 waves instead of 24).
- Guards concrete forbidden heavy dependencies without brittle module-count pins.
- Verifies exact lazy ``__getattr__`` identity bindings (``is``) against real
  owning modules plus unknown-attribute ``AttributeError`` handling so miswired
  exports cannot silently pass a shallow ``callable()`` check.
"""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]

# Each wave groups modules whose legitimate cold imports do not touch any
# forbidden dependency of any other member in the same wave. Checking
# ``forbidden & set(sys.modules)`` after each import in a fresh subprocess has
# zero false negatives: any regression that eagerly loads a forbidden module
# puts it in ``sys.modules`` and fails immediately.
COLD_IMPORT_WAVES: tuple[tuple[str, tuple[tuple[str, tuple[str, ...], str], ...]], ...] = (
    (
        "leaf_modules",
        (
            (
                "loopx.capabilities.native_chat.managed_handoff",
                (
                    "loopx.attached_session",
                    "loopx.chat.oar_chat_adapter",
                    "loopx.chat.endpoint_catalog",
                    "loopx.chat.session_open",
                    "loopx.chat.store",
                    "loopx.capabilities.native_chat.codex_adapter",
                    "loopx.capabilities.native_chat.steward_managed_mode",
                ),
                "handoff_managed_executor",
            ),
            (
                "loopx.extensions.lark.steward_reports",
                (
                    "loopx.file_lock",
                    "loopx.registry",
                    "loopx.capabilities.native_chat.steward_monitor",
                    "loopx.capabilities.native_chat.steward_reports",
                    "loopx.capabilities.native_chat.steward_turn",
                    "loopx.capabilities.periodic_report.cadence_journal",
                ),
                "LarkStewardReports",
            ),
            (
                "loopx.extensions.lark.private_answer_images",
                (
                    "loopx.file_lock",
                    "loopx.chat.attachments",
                    "loopx.extensions.lark.goal_channel_transport",
                    "loopx.extensions.lark.inbox_reactions",
                    "loopx.extensions.lark.private_delivery_discovery",
                    "loopx.extensions.lark.private_source_verification",
                    "loopx.extensions.lark.return_files",
                ),
                "PrivateAnswerImageMixin",
            ),
            (
                "loopx.extensions.lark.private_steward_triage",
                (
                    "loopx.capabilities.native_chat.steward_triage",
                    "loopx.chat.store",
                    "loopx.file_lock",
                    "loopx.extensions.lark.card_callback",
                    "loopx.extensions.lark.goal_channel_transport",
                    "loopx.extensions.lark.ts_bridge",
                    "loopx.extensions.lark.private_ingress",
                ),
                "capture_callback",
            ),
            (
                "loopx.capabilities.native_chat.managed_route",
                (
                    "loopx.control_plane.effect_program",
                    "loopx.control_plane.turn_driver.journal_store",
                    "loopx.control_plane.turn_driver.loop_controller",
                    "loopx.control_plane.turn_driver.replan_successor",
                    "loopx.capabilities.native_chat.managed_history",
                    "loopx.capabilities.native_chat.managed_retry",
                    "loopx.capabilities.native_chat.steward_commands",
                ),
                "persisted_revisions",
            ),
            (
                "loopx.cli_commands.support_control_supervisor",
                (
                    "loopx.agent_registry",
                    "loopx.history",
                    "loopx.paths",
                    "loopx.rollout_event_log",
                    "loopx.status",
                    "loopx.control_plane.agents.execution_facts",
                    "loopx.control_plane.agents.supervisor",
                ),
                "handle_supervisor_control_command",
            ),
            (
                "loopx.presentation.request_control_api",
                (
                    "loopx.chat",
                    "loopx.feedback",
                    "loopx.control_plane.effect_runtime",
                    "loopx.control_plane.collaboration.goal_instance_scope",
                    "loopx.control_plane.collaboration.request_amendment",
                    "loopx.control_plane.projects.registry_codec",
                    "loopx.capabilities.manager_context",
                ),
                "RequestControlMixin",
            ),
            (
                "loopx.extensions.lark.periodic_report_request",
                (
                    "loopx.agent_registry",
                    "loopx.control_plane.runtime.goal_project_route",
                    "loopx.extensions.ts_runtime",
                    "loopx.extensions.lark.event_collector",
                    "loopx.extensions.lark.event_inbox",
                    "loopx.extensions.lark.goal_channel_contracts",
                    "loopx.extensions.lark.goal_channel_targets",
                ),
                "bind_lark_periodic_report_source",
            ),
            (
                "loopx.cli_commands.benchmark_dispatch",
                (
                    "loopx.history",
                    "loopx.registry",
                    "loopx.control_plane.runtime.goal_project_route",
                    "loopx.cli_commands.benchmark_boundary",
                    "loopx.cli_commands.benchmark_concurrency",
                    "loopx.cli_commands.benchmark_experiment_board",
                    "loopx.cli_commands.benchmark_golden_cases",
                ),
                "handle_benchmark_command",
            ),
            (
                "loopx.extensions.lark.owner_attention",
                (
                    "loopx.chat.store",
                    "loopx.file_lock",
                    "loopx.control_plane.coordination.local_authority",
                    "loopx.control_plane.effect_runtime",
                    "loopx.control_plane.todos.list_readback",
                    "loopx.extensions.lark.goal_channel_transport",
                    "loopx.extensions.lark.outbound",
                ),
                "LarkOwnerAttention",
            ),
            (
                "loopx.cli_commands.quota_action_selection",
                (
                    "loopx.cli_commands.quota_context",
                    "loopx.control_plane.quota.effective_action",
                    "loopx.control_plane.quota.heartbeat_receipt",
                    "loopx.control_plane.scheduler.execution_context",
                    "loopx.control_plane.todos.contract",
                    "loopx.control_plane.work_items.action_selection_contract",
                ),
                "reconcile_requested_quota_action_selection",
            ),
            (
                "loopx.extensions.lark.goal_topic_edit",
                (
                    "loopx.agent_registry",
                    "loopx.global_registry",
                    "loopx.history",
                    "loopx.registry",
                    "loopx.control_plane.goals.configure_goal_service",
                    "loopx.extensions.lark.goal_channel_contracts",
                    "loopx.extensions.lark.goal_channel_targets",
                ),
                "resolve_existing_goal_topic",
            ),
            (
                "loopx.extensions.lark.periodic_report_cli",
                (
                    "loopx.history",
                    "loopx.paths",
                    "loopx.extensions.runtime",
                    "loopx.capabilities.periodic_report.cli",
                    "loopx.extensions.lark.cli_resolution",
                    "loopx.extensions.lark.miaoda_report",
                    "loopx.extensions.lark.periodic_report_delivery",
                ),
                "handle_lark_periodic_report_command",
            ),
            (
                "loopx.capabilities.periodic_report.cadence_runtime",
                (
                    "loopx.agent_registry",
                    "loopx.history",
                    "loopx.registry",
                    "loopx.control_plane.capability_hooks",
                    "loopx.capabilities.periodic_report.cadence_journal",
                    "loopx.capabilities.periodic_report.machine_defaults",
                    "loopx.capabilities.periodic_report.runtime_hooks",
                ),
                "build_periodic_report_cadence_hooks",
            ),
            (
                "loopx.control_plane.status.registry_health_projection",
                (
                    "loopx.history",
                    "loopx.paths",
                    "loopx.registry",
                    "loopx.control_plane.goals.global_registry_health",
                    "loopx.control_plane.work_items.attention_item",
                    "loopx.control_plane.work_items.attention_queue",
                ),
                "collect_global_registry_health",
            ),
            (
                "loopx.capabilities.issue_fix.pr_monitor_materialization",
                (
                    "loopx.control_plane.effect_runtime",
                    "loopx.control_plane.coordination.local_authority",
                    "loopx.control_plane.todos.mutation_api",
                    "loopx.control_plane.todos.list_readback",
                    "loopx.control_plane.work_items.task_lease",
                ),
                "materialize_issue_fix_grouped_monitors",
            ),
            (
                "loopx.capabilities.turn_context",
                (
                    "loopx.control_plane.capability_hooks",
                    "loopx.control_plane.turn_driver.post_settlement",
                    "loopx.control_plane.runtime.status_projection_cache",
                    "loopx.capabilities.anti_entropy.turn_context",
                    "loopx.capabilities.context_strategy",
                    "loopx.capabilities.reward_memory.turn_hooks",
                ),
                "attach_turn_context",
            ),
        ),
    ),
    (
        "return_files_and_runtime_hooks",
        (
            (
                "loopx.extensions.lark.return_files",
                (
                    "loopx.file_lock",
                    "loopx.chat.attachments",
                    "loopx.extensions.ts_runtime",
                    "loopx.extensions.lark.cli_resolution",
                    "loopx.extensions.lark.inbox_reply",
                    "loopx.extensions.lark.post_delivery",
                    "loopx.control_plane.collaboration.inbox",
                ),
                "uploaded_result_files",
            ),
            (
                "loopx.capabilities.periodic_report.runtime_hooks",
                (
                    "loopx.history",
                    "loopx.paths",
                    "loopx.registry",
                    "loopx.control_plane.capability_hooks",
                    "loopx.capabilities.periodic_report.goal_configuration",
                    "loopx.capabilities.periodic_report.machine_defaults",
                ),
                "periodic_report_cadence_hooks",
            ),
        ),
    ),
    (
        "dsh_todo_and_manager_execution",
        (
            (
                "loopx.hosts.dsh.native_operation",
                (
                    "loopx.hosts.dsh.operation_connection",
                    "loopx.control_plane.goals.first_party_host_admission",
                    "loopx.control_plane.turn_driver.managed_operation_host",
                    "loopx.control_plane.turn_driver.codex_sessions",
                    "loopx.control_plane.turn_driver.operation_requests",
                ),
                "NativeDshOperationHost",
            ),
            (
                "loopx.chat.todo_creation",
                (
                    "loopx.control_plane.collaboration.action_store",
                    "loopx.chat.todo_action_create",
                    "loopx.chat.todo_source",
                ),
                "ChatTodoCreationMixin",
            ),
            (
                "loopx.capabilities.manager_context.execution",
                ("loopx.collaboration_mcp",),
                "handoff_response",
            ),
        ),
    ),
    (
        "chat_dsh",
        (
            (
                "loopx.chat.dsh",
                (
                    "loopx.hosts.dsh.turn_host_adapter",
                    "loopx.hosts.oar_client",
                    "loopx.hosts.oar_deadline",
                    "loopx.chat.oar_turn",
                ),
                "DshChatAdapter",
            ),
        ),
    ),
    (
        "manager_presentation",
        (
            (
                "loopx.capabilities.manager_context.presentation",
                ("loopx.chat",),
                "project_collaboration",
            ),
        ),
    ),
)

# Exact owner bindings: (module_name, exported_attr, owner_module, owner_attr_or_None_for_module)
LAZY_EXPORT_IDENTITY_BINDINGS: tuple[tuple[str, str, str, str | None], ...] = (
    ("loopx.capabilities.native_chat.managed_handoff", "admitted_executor", "loopx.chat.session_open", "admitted_executor"),
    ("loopx.capabilities.native_chat.managed_handoff", "managed_subscription", "loopx.capabilities.native_chat.managed_subscription", None),
    ("loopx.extensions.lark.steward_reports", "read_cadence_journal", "loopx.capabilities.periodic_report.cadence_journal", "read_cadence_journal"),
    ("loopx.extensions.lark.private_answer_images", "read_answer_images", "loopx.extensions.lark.return_files", "read_answer_images"),
    ("loopx.hosts.dsh.native_operation", "build_sdk_config", "loopx.hosts.dsh.turn_host_adapter", "build_sdk_config"),
    ("loopx.hosts.dsh.native_operation", "operations", "loopx.control_plane.turn_driver.managed_operation_host", None),
    ("loopx.chat.todo_creation", "add_goal_todo", "loopx.control_plane.todos.mutation_api", "add_goal_todo"),
    ("loopx.extensions.lark.private_steward_triage", "verify_callback_card", "loopx.extensions.lark.card_callback", "verify_callback_card"),
    ("loopx.capabilities.native_chat.managed_route", "managed_history", "loopx.capabilities.native_chat.managed_history", "managed_history"),
    ("loopx.extensions.lark.return_files", "attachment_reply", "loopx.extensions.lark.post_delivery", "attachment_reply"),
    ("loopx.cli_commands.support_control_supervisor", "collect_status", "loopx.status", "collect_status"),
    ("loopx.presentation.request_control_api", "control_request", "loopx.control_plane.collaboration.request_amendment", "control_request"),
    ("loopx.extensions.lark.periodic_report_request", "acknowledge_lark_event_inbox", "loopx.extensions.lark.event_inbox", "acknowledge_lark_event_inbox"),
    ("loopx.cli_commands.benchmark_dispatch", "register_benchmark_study_commands", "loopx.cli_commands.benchmark_study", "register_benchmark_study_commands"),
    ("loopx.extensions.lark.owner_attention", "list_goal_todos", "loopx.control_plane.todos.list_readback", "list_goal_todos"),
    ("loopx.cli_commands.quota_action_selection", "find_heartbeat_receipt", "loopx.control_plane.quota.heartbeat_receipt", "find_heartbeat_receipt"),
    ("loopx.extensions.lark.goal_topic_edit", "binding_for_goal", "loopx.extensions.lark.goal_channel_contracts", "binding_for_goal"),
    ("loopx.extensions.lark.periodic_report_cli", "deliver_periodic_report_to_miaoda", "loopx.extensions.lark.miaoda_report", "deliver_periodic_report_to_miaoda"),
    ("loopx.capabilities.manager_context.execution", "source_execution_bindings", "loopx.control_plane.collaboration.source_grant_observation", "source_execution_bindings"),
    ("loopx.capabilities.periodic_report.cadence_runtime", "periodic_report_cadence_hooks", "loopx.capabilities.periodic_report.runtime_hooks", "periodic_report_cadence_hooks"),
    ("loopx.chat.dsh", "resolve_dsh_home", "loopx.hosts.dsh.turn_host_adapter", "resolve_dsh_home"),
    ("loopx.capabilities.manager_context.presentation", "redact_local_paths", "loopx.presentation.local_path_redaction", "redact_local_paths"),
    ("loopx.control_plane.status.registry_health_projection", "load_registry", "loopx.control_plane.projects.registry_codec", "load_registry"),
    ("loopx.capabilities.issue_fix.pr_monitor_materialization", "add_goal_todo", "loopx.control_plane.todos.mutation_api", "add_goal_todo"),
    ("loopx.capabilities.periodic_report.runtime_hooks", "read_periodic_report_machine_defaults", "loopx.capabilities.periodic_report.machine_store", "read_periodic_report_machine_defaults"),
    ("loopx.capabilities.turn_context", "dispatch_turn_context_hooks", "loopx.control_plane.capability_hooks", "dispatch_turn_context_hooks"),
)

_COLD_WAVE_PROBE = """
import importlib, json, sys
cases = json.loads(sys.argv[1])
results = []
for module_name, forbidden, attr_name in cases:
    mod = importlib.import_module(module_name)
    results.append({
        "module": module_name,
        "callable": callable(getattr(mod, attr_name)),
        "leaked": [item for item in forbidden if item in sys.modules],
    })
print(json.dumps(results))
"""


@pytest.mark.parametrize("wave_name,cases", COLD_IMPORT_WAVES, ids=[w[0] for w in COLD_IMPORT_WAVES])
def test_guarded_modules_defer_heavy_imports_in_cold_subprocess(
    wave_name: str,
    cases: tuple[tuple[str, tuple[str, ...], str], ...],
) -> None:
    payload = json.dumps([[mod, list(forb), attr] for mod, forb, attr in cases])
    env = {**os.environ, "LOOPX_USAGE_PING": "0"}
    proc = subprocess.run(
        [sys.executable, "-c", _COLD_WAVE_PROBE, payload],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    rows = json.loads(proc.stdout.strip().splitlines()[-1])
    assert len(rows) == len(cases), wave_name
    for row in rows:
        assert row["callable"] is True, row
        assert row["leaked"] == [], f"{row['module']} eagerly loaded {row['leaked']}"


def test_lazy_getattr_exports_resolve_to_exact_owning_targets() -> None:
    for module_name, exported_attr, owner_module, owner_attr in LAZY_EXPORT_IDENTITY_BINDINGS:
        mod = importlib.import_module(module_name)
        resolved = getattr(mod, exported_attr)
        owner = importlib.import_module(owner_module)
        expected = owner if owner_attr is None else getattr(owner, owner_attr)
        assert resolved is expected, (
            f"{module_name}.{exported_attr} resolved to {resolved!r}, expected {expected!r}"
        )

    # Computed lazy constants bind to their exact semantic definitions.
    from loopx.capabilities.native_chat import managed_retry, managed_route
    from loopx.cli_commands import benchmark_concurrency, benchmark_dispatch

    assert managed_route._LAST == f"{managed_retry.ADVANCEMENT_PROGRESS_STEP_PREFIX}7"
    assert benchmark_concurrency.BENCHMARK_CONCURRENCY_PROJECT_COMMANDS <= (
        benchmark_dispatch.BENCHMARK_PROJECT_COMMANDS
    )

    # Negative check: unknown attributes still raise AttributeError cleanly.
    with pytest.raises(AttributeError):
        getattr(managed_route, "nonexistent_lazy_symbol_for_boundary_check")
