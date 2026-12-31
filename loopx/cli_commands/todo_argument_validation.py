from __future__ import annotations

import argparse
import shlex
from collections.abc import Iterable
from pathlib import Path

from ..command_invocation import cli_option_args, loopx_cli_argv
from ..control_plane.todos.cli_constants import TODO_CONTINUATION_POLICY_VALUES

TODO_OPTION_FIELDS = (
    ("--role", "role"),
    ("--text", "text"),
    ("--priority", "priority"),
    ("--clear-priority", "clear_priority"),
    ("--todo-id", "todo_id"),
    ("--operation-id", "operation_id"),
    ("--claim-operation-id", "claim_operation_id"),
    ("--recover-execution", "recover_execution"),
    ("--update-operation-id", "update_operation_id"),
    ("--update-expected-provider-revision", "update_expected_provider_revision"),
    ("--turn-instance-id", "turn_instance_id"),
    ("--goal-instance-id", "goal_instance_id"),
    ("--completion-identity-key", "completion_identity_key"),
    ("--replan-obligation-id", "replan_obligation_id"),
    ("--status", "status"),
    ("--note", "note"),
    ("--evidence", "evidence"),
    ("--reason", "reason"),
    ("--authority-reason", "authority_reason"),
    ("--task-class", "task_class"),
    ("--action-kind", "action_kind"),
    ("--task-domain", "task_domain"),
    ("--capability-binding-ref", "capability_binding_ref"),
    ("--task-repository", "task_repository"),
    ("--continuation-policy", "continuation_policy"),
    ("--required-write-scope", "required_write_scopes"),
    ("--required-capability", "required_capabilities"),
    ("--target-capability", "target_capabilities"),
    ("--capability-gap-status", "capability_gap_status"),
    ("--explore-result-node-ref", "explore_result_node_refs"),
    ("--clear-explore-result-node-refs", "clear_explore_result_node_refs"),
    ("--decision-scope", "decision_scope"),
    ("--required-decision-scope", "required_decision_scopes"),
    ("--decision-outcome", "decision_outcome"),
    ("--claimed-by", "claimed_by"),
    ("--task-lease-idempotency-key", "task_lease_idempotency_key"),
    ("--task-lease-expected-version", "task_lease_expected_version"),
    ("--require-lease-idempotency-key", "require_lease_idempotency_key"),
    ("--require-lease-expected-version", "require_lease_expected_version"),
    ("--ttl-seconds", "ttl_seconds"),
    ("--bound-agent", "bound_agent"),
    ("--goal-bound", "goal_bound"),
    ("--blocks-agent", "blocks_agent"),
    ("--clear-blocks-agent", "clear_blocks_agent"),
    ("--excluded-agent", "excluded_agents"),
    ("--clear-excluded-agents", "clear_excluded_agents"),
    ("--global-gate", "global_gate"),
    ("--clear-global-gate", "clear_global_gate"),
    ("--unblocks-todo-id", "unblocks_todo_id"),
    ("--successor-todo-id", "successor_todo_ids"),
    ("--resume-when", "resume_when"),
    ("--validation-command", "validation_command"),
    ("--validation-command-json", "validation_command_json"),
    ("--validation-label", "validation_label"),
    ("--validation-timeout-seconds", "validation_timeout_seconds"),
    ("--clear-resume-when", "clear_resume_when"),
    ("--target-key", "monitor_target_key"),
    ("--cadence", "cadence"),
    ("--next-due-at", "next_due_at"),
    ("--expires-at", "expires_at"),
    ("--watch-only", "watch_only"),
    ("--clear-claim", "clear_claim"),
    ("--no-follow-up", "no_follow_up"),
    ("--next-agent-todo", "next_agent_todo"),
    ("--next-user-todo", "next_user_todo"),
    ("--next-user-task-class", "next_user_task_class"),
    ("--next-claimed-by", "next_claimed_by"),
    ("--next-task-class", "next_task_class"),
    ("--next-action-kind", "next_action_kind"),
    ("--next-task-repository", "next_task_repository"),
    ("--next-required-capability", "next_required_capabilities"),
    ("--next-continuation-policy", "next_continuation_policy"),
    ("--next-excluded-agent", "next_excluded_agents"),
    ("--self-merged", "self_merged"),
    ("--agent-id", "agent_id"),
    ("--limit", "todo_limit"),
    ("--thin", "todo_thin"),
    ("--summary", "todo_summary"),
    ("--include-archived", "include_archived"),
    ("--state-file", "state_file"),
    ("--execute", "execute"),
    ("--provider-revision", "provider_revision"),
    ("--document", "document"),
    ("--schema", "schema"),
)

_TODO_UPDATE_MUTABLE_FIELDS = (
    "text", "priority", "clear_priority", "status", "note", "evidence", "reason", "task_class",
    "action_kind", "task_domain", "task_repository", "continuation_policy", "required_write_scopes",
    "required_capabilities", "target_capabilities", "capability_gap_status",
    "explore_result_node_refs", "clear_explore_result_node_refs", "decision_scope",
    "required_decision_scopes", "claimed_by", "bound_agent", "goal_bound",
    "blocks_agent", "clear_blocks_agent", "excluded_agents", "clear_excluded_agents",
    "global_gate", "clear_global_gate", "unblocks_todo_id", "successor_todo_ids",
    "resume_when", "clear_resume_when", "no_follow_up", "monitor_target_key",
    "cadence", "next_due_at", "expires_at", "watch_only", "clear_claim",
    "validation_command", "validation_command_json", "validation_label",
    "validation_timeout_seconds",
)

_TODO_UPDATE_UNSUPPORTED_FIELDS = (
    (
        "decision_outcome",
        "todo update does not accept --decision-outcome; use todo complete",
    ),
    ("next_claimed_by", "todo update does not support --next-claimed-by"),
    (
        "next_task_repository",
        "todo update does not support --next-task-repository",
    ),
    (
        "next_required_capabilities",
        "todo update does not support --next-required-capability",
    ),
    (
        "next_continuation_policy",
        "todo update does not support --next-continuation-policy",
    ),
    ("next_excluded_agents", "todo update does not support --next-excluded-agent"),
    ("self_merged", "todo update does not support --self-merged"),
)

_TODO_ADD_INITIAL_RULES = (
    ("decision_outcome", True, "does not accept --decision-outcome; record it on completion"),
    ("role", False, "requires --role"),
    ("text", False, "requires --text"),
    ("clear_claim", True, "accepts --claimed-by but not --clear-claim"),
    (
        "clear_explore_result_node_refs",
        True,
        "accepts --explore-result-node-ref but not --clear-explore-result-node-refs",
    ),
)
_TODO_ADD_UNSUPPORTED_FIELDS = (
    "next_claimed_by", "next_task_repository", "next_required_capabilities",
    "next_continuation_policy", "next_excluded_agents", "clear_excluded_agents",
    "clear_blocks_agent", "self_merged", "no_follow_up", "clear_priority",
)
_TODO_OPTION_FLAGS = {field: flag for flag, field in TODO_OPTION_FIELDS}

# Read/claim subsets share validation and help. Update help reuses the mutable
# field owner. Lifecycle help lists the options consumed by each action,
# including conditional options; the existing lifecycle validators remain
# authoritative for accepted combinations and their diagnostics.
_TODO_SUCCESSOR_FIELDS = frozenset({
    "successor_todo_ids", "next_agent_todo", "next_user_todo", "next_user_task_class",
    "next_claimed_by", "next_task_class", "next_action_kind", "next_task_repository",
    "next_required_capabilities", "next_continuation_policy", "next_excluded_agents",
})
_TODO_LIFECYCLE_PATH_FIELDS = frozenset({"role", "project", "state_file", "dry_run"})
_TODO_SETTLEMENT_FIELDS = frozenset({
    "todo_id", "agent_id", "authority_reason", "claim_operation_id",
    "task_lease_idempotency_key", "task_lease_expected_version", "turn_instance_id",
    "goal_instance_id",
})
TODO_ACTION_FIELDS = {
    "supervise": frozenset({"project", "state_file", "agent_id", "execute"}),
    "list": frozenset({"role", "todo_id", "status", "agent_id", "todo_limit", "todo_thin", "todo_summary", "include_archived", "state_file", "project", "dry_run"}),
    "receipt": frozenset({"operation_id"}),
    "result-read": frozenset({"todo_id"}),
    "plan": frozenset({"text", "agent_id", "project"}),
    "plan-batch": frozenset({"agent_id", "project", "text", "document", "operation_id", "execute", "dry_run", "schema"}),
    "project-markdown": frozenset({"state_file", "execute", "provider_revision", "project"}),
    "claim": frozenset({"role", "todo_id", "claimed_by", "agent_id", "state_file",
                        "claim_operation_id", "ttl_seconds", "task_lease_idempotency_key",
                        "task_lease_expected_version", "require_lease_idempotency_key",
                        "require_lease_expected_version", "project", "dry_run", "todo_thin"}),
    "add": _TODO_LIFECYCLE_PATH_FIELDS | frozenset({
        "text", "priority", "operation_id", "replan_obligation_id",
        "turn_instance_id", "goal_instance_id", "status", "note",
        "task_class", "action_kind", "task_domain", "capability_binding_ref",
        "task_repository", "continuation_policy", "required_write_scopes",
        "required_capabilities", "target_capabilities", "capability_gap_status",
        "explore_result_node_refs", "decision_scope", "required_decision_scopes",
        "claimed_by", "bound_agent", "goal_bound", "blocks_agent", "excluded_agents",
        "global_gate", "agent_id", "unblocks_todo_id", "resume_when",
        "validation_command", "validation_command_json", "validation_label",
        "validation_timeout_seconds", "monitor_target_key", "cadence",
        "next_due_at", "expires_at", "watch_only",
    }),
    "complete": (
        _TODO_LIFECYCLE_PATH_FIELDS | _TODO_SETTLEMENT_FIELDS |
        _TODO_SUCCESSOR_FIELDS | frozenset({
            "decision_outcome", "evidence", "result_file", "note", "no_follow_up",
            "completion_identity_key", "claimed_by", "clear_claim", "recover_execution",
            "self_merged", "target_capabilities", "capability_gap_status",
        })
    ),
    "supersede": (
        _TODO_LIFECYCLE_PATH_FIELDS | _TODO_SETTLEMENT_FIELDS |
        _TODO_SUCCESSOR_FIELDS | frozenset({"reason"})
    ),
    "archive-completed": (_TODO_LIFECYCLE_PATH_FIELDS - {"dry_run"}) | frozenset({
        "max_active_done", "execute",
    }),
    "update": frozenset(_TODO_UPDATE_MUTABLE_FIELDS) | frozenset({
        "role", "todo_id", "agent_id", "state_file", "project", "dry_run", "authority_reason",
        "claim_operation_id", "update_operation_id", "update_expected_provider_revision",
        "recover_execution",
    }),
}


def register_todo_linkage_arguments(
    todo_parser: argparse.ArgumentParser,
) -> None:
    todo_parser.add_argument(
        "--unblocks-todo-id",
        help=(
            "For todo add/update, link this todo to the blocked todo it unblocks, "
            "for example todo_ab12cd34ef56. Completing an exactly linked user_gate "
            "also consumes the target required decision scopes covered by that gate."
        ),
    )
    todo_parser.add_argument(
        "--successor-todo-id",
        dest="successor_todo_ids",
        action="append",
        help=(
            "For todo update/complete, or canonical supersede, link an existing "
            "successor todo to the current todo. Supersede links and retires "
            "atomically. Repeat for multiple successors. Eligible replacements "
            "also link to the acting Agent's single source outcome without inheriting check results."
        ),
    )
    todo_parser.add_argument(
        "--resume-when",
        help=(
            "For deferred todo add/update, or for an open advancement todo update "
            "paired with --successor-todo-id, declare a machine-readable resume "
            "condition such as todo_done:todo_ab12cd34ef56, "
            "monitor_changed:todo_monitor123, "
            "monitor_changed:todo_monitor123@case-a/run-1, pr_merged:#532, or "
            "capacity_available:short_pool; use "
            "resume_at:2026-09-14T09:30:00+08:00 for an exact dated wakeup. "
            "resume_at requires an RFC3339 timezone and is normalized to UTC. "
            "monitor_changed binds the monitor's current material-change generation; "
            "an optional @scope binds that scope's generation and ignores unrelated changes. "
            "The Todo resumes only after its bound generation advances; "
            "the waiting advancement todo must remain status=open and pair with an "
            "independent runnable --successor-todo-id."
        ),
    )
    todo_parser.add_argument(
        "--clear-resume-when",
        action="store_true",
        help=(
            "For todo update, remove the existing resume condition. Combine with the "
            "same satisfied monitor_changed condition and a runnable successor to "
            "re-arm that wait in one update."
        ),
    )


def register_todo_successor_creation_arguments(
    todo_parser: argparse.ArgumentParser,
) -> None:
    todo_parser.add_argument(
        "--next-agent-todo",
        help="For complete/supersede, atomically add or update the next agent todo.",
    )
    todo_parser.add_argument(
        "--next-user-todo",
        help="For complete/supersede, atomically add or update the next user todo.",
    )
    todo_parser.add_argument(
        "--next-user-task-class",
        choices=["user_gate", "user_action"],
        help=(
            "Required with --next-user-todo: user_gate for a blocking owner "
            "decision or user_action for a visible reminder that must not block "
            "the bound agent lane."
        ),
    )
    todo_parser.add_argument(
        "--next-claimed-by",
        help=(
            "For complete/supersede with --next-agent-todo, soft-claim the successor "
            "todo for a registered agent. Independent handoffs remain unclaimed unless "
            "explicitly assigned, while same-agent non-delivery continuations keep the "
            "current owner. Use --self-merged with --evidence for an eligible same-agent "
            "delivery."
        ),
    )
    todo_parser.add_argument(
        "--self-merged",
        action="store_true",
        help=(
            "For todo complete, record that a small validated change was self-merged; "
            "requires --evidence."
        ),
    )
    todo_parser.add_argument(
        "--next-task-class",
        choices=["advancement_task", "continuous_monitor", "blocker"],
        help="Task class for --next-agent-todo. Defaults to advancement_task.",
    )
    todo_parser.add_argument(
        "--next-action-kind",
        help="Action kind for --next-agent-todo.",
    )
    todo_parser.add_argument(
        "--next-task-repository",
        help=(
            "Credential-free Git repository identity for --next-agent-todo, such as "
            "git:github.com/owner/repo."
        ),
    )
    todo_parser.add_argument(
        "--next-required-capability",
        dest="next_required_capabilities",
        action="append",
        help=(
            "Execution capability required by --next-agent-todo. Repeat for multiple "
            "capabilities."
        ),
    )
    todo_parser.add_argument(
        "--next-continuation-policy",
        choices=sorted(TODO_CONTINUATION_POLICY_VALUES),
        help="Continuation policy for --next-agent-todo.",
    )
    todo_parser.add_argument(
        "--next-excluded-agent",
        dest="next_excluded_agents",
        action="append",
        help=(
            "For complete/supersede with --next-agent-todo, exclude one registered "
            "peer from claiming or executing the successor. Repeat for multiple peers."
        ),
    )


def unsupported_todo_options(
    args: argparse.Namespace,
    *,
    allowed_fields: Iterable[str],
) -> list[str]:
    allowed = set(allowed_fields)
    return [
        flag
        for flag, field in TODO_OPTION_FIELDS
        # argparse defaults to None or the False singleton. Explicit empty
        # strings and numeric zero are supplied values, even if falsey.
        if field not in allowed
        and (value := getattr(args, field, None)) is not None
        and value is not False
    ]


def _validate_todo_option_subset(args: argparse.Namespace, allowed_fields: Iterable[str], error_prefix: str) -> None:
    unsupported = unsupported_todo_options(args, allowed_fields=allowed_fields)
    if unsupported:
        raise ValueError(error_prefix + ", ".join(unsupported))


def validate_todo_list_options(args: argparse.Namespace) -> None:
    _validate_todo_option_subset(
        args,
        TODO_ACTION_FIELDS["list"],
        "todo list only accepts --goal-id, optional --role, --status, --todo-id, "
        "--agent-id, --limit, --thin, --summary, --include-archived, --project, "
        "--state-file, --dry-run, and --format; "
        "unsupported: ",
    )


def validate_todo_receipt_options(args: argparse.Namespace) -> None:
    _validate_todo_option_subset(
        args, TODO_ACTION_FIELDS["receipt"],
        "todo receipt only accepts --goal-id, --operation-id, and --format; unsupported: ",
    )
    if not args.operation_id:
        raise ValueError("todo receipt requires --operation-id")


def validate_todo_result_read_options(args: argparse.Namespace) -> None:
    if not args.todo_id:
        raise ValueError("todo result-read requires --todo-id")
    _validate_todo_option_subset(
        args, TODO_ACTION_FIELDS["result-read"],
        "todo result-read only accepts --goal-id, --todo-id, and --format; unsupported: ",
    )


def validate_todo_plan_options(args: argparse.Namespace) -> None:
    _validate_todo_option_subset(
        args, TODO_ACTION_FIELDS["plan"],
        "todo plan only accepts --goal-id, --agent-id, --text, --project and --format; unsupported: ",
    )
    if not args.text or not args.agent_id:
        raise ValueError("todo plan requires --text and a registered --agent-id")


def validate_todo_plan_batch_options(args: argparse.Namespace) -> None:
    _validate_todo_option_subset(
        args,
        TODO_ACTION_FIELDS["plan-batch"],
        "todo plan-batch only accepts --goal-id, --agent-id, --document, --text, --project, --operation-id, --dry-run, --execute, --schema and --format; unsupported: ",
    )
    if getattr(args, "schema", False):
        if any(getattr(args, field, None) for field in ("document", "operation_id", "execute", "dry_run")):
            raise ValueError("todo plan-batch --schema is read-only and cannot be combined with proposal execution flags")
        if getattr(args, "text", None) is not None:
            if not str(args.text).strip():
                raise ValueError("todo plan-batch --schema requires non-empty --text when supplied")
            if not getattr(args, "goal_id", None) or not getattr(args, "agent_id", None):
                raise ValueError("todo plan-batch --schema with --text requires --goal-id and --agent-id")
        return
    if not getattr(args, "goal_id", None):
        raise ValueError("todo plan-batch requires --goal-id (or pass --schema)")
    if not args.agent_id or getattr(args, "document", None) is None:
        raise ValueError("todo plan-batch requires --document and a registered --agent-id (or pass --schema)")


def validate_todo_project_markdown_options(args: argparse.Namespace) -> None:
    if not getattr(args, "provider_revision", None):
        raise ValueError("todo project-markdown requires --provider-revision")
    _validate_todo_option_subset(
        args,
        TODO_ACTION_FIELDS["project-markdown"],
        "todo project-markdown only accepts --goal-id, --provider-revision, "
        "--project, --state-file, --execute, and "
        "--format; unsupported: ",
    )


def validate_todo_add_options(args: argparse.Namespace) -> None:
    for field, reject_when_present, message in _TODO_ADD_INITIAL_RULES:
        if bool(getattr(args, field)) is reject_when_present:
            raise ValueError(f"todo add {message}")
    for field in _TODO_ADD_UNSUPPORTED_FIELDS:
        if getattr(args, field):
            raise ValueError(f"todo add does not support {_TODO_OPTION_FLAGS[field]}")
    if args.successor_todo_ids:
        raise ValueError("todo add does not support --successor-todo-id; use todo update/complete to link existing successor work")


_TODO_CLAIM_FIELDS = TODO_ACTION_FIELDS["claim"]


class TodoClaimArgumentError(ValueError):
    """CLI grammar rejection; does not decide whether a claim is authorized."""

    def recovery(
        self, args: argparse.Namespace, *, registry_path: Path,
        runtime_root_arg: str | None,
    ) -> dict[str, object]:
        missing = [
            flag for flag, field in (("--todo-id", "todo_id"), ("--claimed-by", "claimed_by"))
            if not getattr(args, field, None)
        ]
        if args.task_lease_expected_version is not None and not args.task_lease_idempotency_key:
            missing.append("--task-lease-idempotency-key")
        route = loopx_cli_argv()
        cli_args = [*route[1:], *cli_option_args("--registry", registry_path), "--format", "json"]
        if runtime_root_arg is not None:
            cli_args.extend(cli_option_args("--runtime-root", runtime_root_arg))
        cli_args.extend(["todo", "claim", *cli_option_args("--goal-id", args.goal_id)])
        # Omit inputs the caller must supply. Preserve other explicit values for
        # the authority owner to validate, including an empty operation ID.
        for flag, field in TODO_OPTION_FIELDS:
            if field not in _TODO_CLAIM_FIELDS or flag in missing:
                continue
            value = getattr(args, field, None)
            if value is None or value is False:
                continue
            if value is True:
                cli_args.append(flag)
            else:
                cli_args.extend(cli_option_args(flag, value))
        if args.project is not None:
            cli_args.extend(cli_option_args("--project", args.project))
        if args.dry_run:
            cli_args.append("--dry-run")
        return {
            "command": shlex.join([*route, "todo", "claim"]),
            "cli_args": cli_args,
            "requires_flags": missing,
            "remove_flags": unsupported_todo_options(args, allowed_fields=_TODO_CLAIM_FIELDS),
            "reason": (
                "Review removed flags, append missing flags with explicit values, then retry. "
                "Claim authority and canonical lease checks still apply; this is not an admission."
            ),
        }


def validate_todo_claim_options(args: argparse.Namespace) -> None:
    if getattr(args, "turn_instance_id", None):
        raise TodoClaimArgumentError(
            "--turn-instance-id is supported only by todo complete/supersede settlement"
        )
    if not args.todo_id:
        raise TodoClaimArgumentError("todo claim requires --todo-id")
    if not args.claimed_by:
        raise TodoClaimArgumentError("todo claim requires --claimed-by")
    if args.clear_claim:
        raise TodoClaimArgumentError(
            "todo claim requires --claimed-by and does not support --clear-claim"
        )
    unsupported = unsupported_todo_options(args, allowed_fields=_TODO_CLAIM_FIELDS)
    if unsupported:
        raise TodoClaimArgumentError(
            "todo claim only accepts --todo-id, --claimed-by, --agent-id, optional --role, "
            "--claim-operation-id, --ttl-seconds, --task-lease-idempotency-key, "
            "--task-lease-expected-version, --project, --state-file, --dry-run, and --thin; unsupported: "
            + ", ".join(unsupported)
        )
    if args.task_lease_expected_version is not None and not args.task_lease_idempotency_key:
        raise TodoClaimArgumentError(
            "--task-lease-expected-version requires --task-lease-idempotency-key"
        )
    if args.require_lease_expected_version is not None and not args.require_lease_idempotency_key:
        raise TodoClaimArgumentError(
            "--require-lease-expected-version requires --require-lease-idempotency-key"
        )
    if args.require_lease_idempotency_key is not None:
        if args.task_lease_idempotency_key is not None or args.task_lease_expected_version is not None:
            raise TodoClaimArgumentError(
                "a bound recovery claim verifies the observed lease and cannot "
                "combine --require-lease-* with --task-lease-* acquire flags"
            )
        if args.ttl_seconds is not None:
            raise TodoClaimArgumentError(
                "a bound recovery claim allocates no lease and does not accept --ttl-seconds"
            )
        if args.agent_id is None or args.agent_id != args.claimed_by:
            raise TodoClaimArgumentError(
                "a bound recovery claim requires --agent-id matching --claimed-by"
            )
    if args.ttl_seconds is not None:
        if args.ttl_seconds <= 0 or args.ttl_seconds > 86400:
            raise ValueError("ttl seconds must be between 1 and 86400")
        if args.task_lease_idempotency_key is None and (
            args.agent_id is None or args.agent_id != args.claimed_by
        ):
            raise ValueError(
                "--ttl-seconds requires managed execution (--agent-id matching --claimed-by) "
                "or --task-lease-idempotency-key"
            )


def validate_todo_update_options(args: argparse.Namespace) -> None:
    if not args.todo_id:
        raise ValueError("todo update requires --todo-id")
    if args.claimed_by and args.clear_claim:
        raise ValueError(
            "todo update accepts either --claimed-by or --clear-claim, not both"
        )
    if args.explore_result_node_refs and args.clear_explore_result_node_refs:
        raise ValueError(
            "todo update accepts either --explore-result-node-ref or "
            "--clear-explore-result-node-refs, not both"
        )
    if not any(getattr(args, field) for field in _TODO_UPDATE_MUTABLE_FIELDS):
        raise ValueError("todo update requires at least one mutable todo field")
    if args.status == "deferred" and args.recover_execution:
        missing = [
            flag
            for flag, value in (
                ("--reason", args.reason),
                ("--resume-when", args.resume_when),
            )
            if not str(value or "").strip()
        ]
        if missing:
            raise ValueError(
                "todo update --status deferred requires --reason and "
                "--resume-when; missing: " + ", ".join(missing)
            )
    validation_fields = (
        args.validation_command,
        args.validation_command_json,
        args.validation_label,
        args.validation_timeout_seconds,
    )
    if any(value is not None for value in validation_fields):
        if bool(args.validation_command) == bool(args.validation_command_json):
            raise ValueError(
                "todo update validation revision requires exactly one of "
                "--validation-command or --validation-command-json"
            )
        if not args.update_operation_id or not args.update_expected_provider_revision:
            raise ValueError(
                "todo update validation revision requires --update-operation-id "
                "and --update-expected-provider-revision"
            )
        if not args.agent_id:
            raise ValueError(
                "todo update validation revision requires a registered --agent-id"
            )
        other_fields = tuple(
            field for field in _TODO_UPDATE_MUTABLE_FIELDS
            if field not in {
                "validation_command", "validation_command_json",
                "validation_label", "validation_timeout_seconds",
            }
        )
        if any(getattr(args, field) for field in other_fields):
            raise ValueError(
                "todo update validation revision cannot be combined with another Todo edit"
            )
    if args.no_follow_up and not (args.note or args.reason or args.evidence):
        raise ValueError("--no-follow-up requires --note, --reason, or --evidence")
    for field, message in _TODO_UPDATE_UNSUPPORTED_FIELDS:
        if getattr(args, field):
            raise ValueError(message)


def validate_todo_complete_options(args: argparse.Namespace) -> None:
    if not args.todo_id:
        raise ValueError("todo complete requires --todo-id")
    if args.result_file and args.role == "user":
        raise ValueError("--result-file requires an Agent Todo")
    if args.explore_result_node_refs or args.clear_explore_result_node_refs:
        raise ValueError("todo complete does not update --explore-result-node-ref; use todo update first")
    if args.claimed_by and args.clear_claim:
        raise ValueError("todo complete accepts either --claimed-by or --clear-claim, not both")
    if args.task_lease_expected_version is not None and not args.task_lease_idempotency_key:
        raise ValueError(
            "--task-lease-expected-version requires --task-lease-idempotency-key"
        )
    if args.turn_instance_id and args.completion_identity_key:
        raise ValueError(
            "todo complete accepts either --turn-instance-id or "
            "--completion-identity-key, not both"
        )
    if args.completion_identity_key and not args.no_follow_up:
        raise ValueError("--completion-identity-key is only valid with --no-follow-up")
    if args.completion_identity_key and (args.note or args.evidence):
        raise ValueError(
            "--completion-identity-key reentry preserves the original note and evidence"
        )
    if any(getattr(args, field) for field in ("task_repository", "bound_agent", "goal_bound", "blocks_agent", "clear_blocks_agent", "excluded_agents", "clear_excluded_agents", "global_gate", "clear_global_gate", "unblocks_todo_id", "resume_when")):
        raise ValueError("todo complete does not update current todo routing metadata; use todo update first")
    if any(getattr(args, field) for field in ("monitor_target_key", "cadence", "next_due_at", "expires_at")):
        raise ValueError("todo complete does not update target or monitor schedule metadata; use todo update before completion")
    if args.no_follow_up and (args.next_agent_todo or args.next_user_todo):
        raise ValueError("--no-follow-up cannot be combined with successor todos")
    if args.no_follow_up and args.successor_todo_ids:
        raise ValueError("--no-follow-up cannot be combined with successor todos")
    if args.successor_todo_ids and (args.next_agent_todo or args.next_user_todo):
        raise ValueError("--successor-todo-id links existing work and cannot be combined with --next-agent-todo or --next-user-todo")
    if (
        args.no_follow_up
        and not args.completion_identity_key
        and not (args.note or args.evidence)
    ):
        raise ValueError("--no-follow-up requires --note or --evidence")
    if args.continuation_policy:
        raise ValueError("todo complete does not update --continuation-policy; use todo update first")
    validate_successor_routing_options(args)
    _validate_todo_option_subset(
        args, TODO_ACTION_FIELDS["complete"],
        "See loopx todo complete --help. Unsupported options: ",
    )


def validate_todo_execution_recovery_options(args: argparse.Namespace) -> None:
    """Keep the one-command helper narrower than the typed recovery owner."""
    if not getattr(args, "recover_execution", False):
        return
    if args.todo_command not in {"update", "complete"}:
        raise ValueError(
            "--recover-execution is supported only by todo update/complete"
        )
    if not args.agent_id:
        raise ValueError("--recover-execution requires a registered --agent-id")
    if args.dry_run:
        raise ValueError(
            "--recover-execution cannot be combined with --dry-run because the "
            "retry requires a committed claim reference"
        )
    supplied_proof = [
        flag
        for flag, present in (
            ("--claim-operation-id", args.claim_operation_id is not None),
            (
                "--task-lease-idempotency-key",
                args.task_lease_idempotency_key is not None,
            ),
            (
                "--task-lease-expected-version",
                args.task_lease_expected_version is not None,
            ),
        )
        if present
    ]
    if supplied_proof:
        raise ValueError(
            "--recover-execution accepts only omitted execution proof; inspect "
            "and retry explicit stale proof unchanged instead of replacing: "
            + ", ".join(supplied_proof)
        )
    if args.todo_command == "update" and args.update_expected_provider_revision:
        raise ValueError(
            "--recover-execution cannot silently rebase "
            "--update-expected-provider-revision; claim, inspect the same Todo, "
            "then retry with the reconciled provider revision"
        )


def validate_todo_supersede_options(args: argparse.Namespace) -> None:
    if not args.todo_id:
        raise ValueError("todo supersede requires --todo-id")
    if args.task_lease_expected_version is not None and not args.task_lease_idempotency_key:
        raise ValueError(
            "--task-lease-expected-version requires --task-lease-idempotency-key"
        )
    if args.explore_result_node_refs or args.clear_explore_result_node_refs:
        raise ValueError("todo supersede does not update --explore-result-node-ref; use todo update first")
    if args.decision_outcome:
        raise ValueError("todo supersede does not accept --decision-outcome; use todo complete")
    if args.claimed_by:
        raise ValueError("todo supersede does not support --claimed-by; use --next-claimed-by to assign the successor, or omit it to inherit the superseded todo owner when present")
    if args.clear_claim:
        raise ValueError("todo supersede does not support --clear-claim")
    if args.self_merged:
        raise ValueError("todo supersede does not support --self-merged")
    if args.no_follow_up:
        raise ValueError("todo supersede does not support --no-follow-up")
    if args.continuation_policy:
        raise ValueError("todo supersede does not update --continuation-policy; use todo update first")
    validate_successor_routing_options(args)
    if any(getattr(args, field) for field in ("blocks_agent", "clear_blocks_agent", "excluded_agents", "clear_excluded_agents", "global_gate", "clear_global_gate", "unblocks_todo_id", "resume_when")):
        raise ValueError("todo supersede does not update current todo routing metadata; use todo update first")
    if args.successor_todo_ids and (args.next_agent_todo or args.next_user_todo):
        raise ValueError("--successor-todo-id links existing work and cannot be combined with --next-agent-todo or --next-user-todo")
    if any(getattr(args, field) for field in ("monitor_target_key", "cadence", "next_due_at", "expires_at")):
        raise ValueError("todo supersede does not update target or monitor schedule metadata; use todo update before supersede")
    _validate_todo_option_subset(
        args, TODO_ACTION_FIELDS["supersede"],
        "See loopx todo supersede --help. Unsupported options: ",
    )


def validate_todo_archive_completed_options(args: argparse.Namespace) -> None:
    checks = (
        (args.decision_outcome, "todo archive-completed does not support --decision-outcome"),
        (args.claimed_by or args.clear_claim, "todo archive-completed does not support --claimed-by or --clear-claim"),
        (any(getattr(args, field) for field in ("clear_blocks_agent", "excluded_agents", "clear_excluded_agents", "next_excluded_agents")), "todo archive-completed does not support executor exclusions"),
        (args.next_claimed_by, "todo archive-completed does not support --next-claimed-by"),
        (args.next_task_repository or args.next_required_capabilities, "todo archive-completed does not support successor routing metadata"),
        (args.self_merged, "todo archive-completed does not support --self-merged"),
        (args.no_follow_up, "todo archive-completed does not support --no-follow-up"),
        (args.successor_todo_ids, "todo archive-completed does not support --successor-todo-id"),
    )
    for triggered, message in checks:
        if triggered:
            raise ValueError(message)


def validate_shared_todo_options(args: argparse.Namespace) -> None:
    if args.dry_run and args.execute:
        raise ValueError(f"todo {args.todo_command} accepts either --dry-run or --execute, not both")
    if getattr(args, "operation_id", None) and args.todo_command not in {"receipt", "add", "plan-batch"}:
        raise ValueError("--operation-id is supported only by todo receipt, canonical todo add, and todo plan-batch")
    if getattr(args, "document", None) is not None and args.todo_command != "plan-batch":
        raise ValueError("--document is supported only by todo plan-batch")
    if getattr(args, "schema", False) and args.todo_command != "plan-batch":
        raise ValueError("--schema is supported only by todo plan-batch")
    if args.result_file and args.todo_command != "complete":
        raise ValueError("--result-file is supported only by todo complete")
    agent_id_allowed_for_user_authoring = (
        args.todo_command == "add"
        and args.role == "user"
        and args.task_class in {"user_gate", "user_action"}
    )
    agent_id_allowed_for_read = args.todo_command == "list"
    agent_id_allowed_for_lifecycle = args.todo_command in {
        "claim",
        "update",
        "complete",
        "supersede",
    }
    global_gate_allowed = args.todo_command in {"add", "update"}
    clear_global_gate_allowed = args.todo_command == "update"
    authority_reason_allowed = args.todo_command in {
        "update",
        "complete",
        "supersede",
    }
    if (getattr(args, "turn_instance_id", None) and args.todo_command not in {"complete", "supersede"}
            and not (args.todo_command == "add" and getattr(args, "replan_obligation_id", None))):
        raise ValueError(
            "--turn-instance-id is supported only by todo complete/supersede settlement"
        )
    if getattr(args, "goal_instance_id", None) and (
        (args.todo_command not in {"complete", "supersede"}
         and not (args.todo_command == "add" and getattr(args, "replan_obligation_id", None)))
        or not getattr(args, "turn_instance_id", None)
    ):
        raise ValueError(
            "--goal-instance-id is supported only by turn-scoped todo "
            "complete/supersede settlement"
        )
    if getattr(args, "update_operation_id", None) is not None and args.todo_command != "update":
        raise ValueError("--update-operation-id is supported only by todo update")
    if getattr(args, "update_expected_provider_revision", None) is not None and args.todo_command != "update":
        raise ValueError("--update-expected-provider-revision is supported only by todo update")
    if getattr(args, "claim_operation_id", None) is not None and args.todo_command not in {"claim", "update", "complete", "supersede"}:
        raise ValueError("--claim-operation-id is supported only by todo claim/update/complete/supersede")
    if (
        getattr(args, "completion_identity_key", None)
        and args.todo_command != "complete"
    ):
        raise ValueError(
            "--completion-identity-key is supported only by todo complete reentry"
        )
    if (
        getattr(args, "replan_obligation_id", None)
        and args.todo_command != "add"
    ):
        raise ValueError(
            "--replan-obligation-id is supported only by todo add"
        )
    if (
        args.todo_command not in {"claim", "update", "complete", "supersede"}
        and (
            args.task_lease_idempotency_key
            or args.task_lease_expected_version is not None
        )
    ):
        raise ValueError(
            "--task-lease-idempotency-key and --task-lease-expected-version "
            "are supported only by todo claim, todo update, todo complete, and todo supersede"
        )
    if args.todo_command != "claim" and getattr(args, "ttl_seconds", None) is not None:
        raise ValueError("--ttl-seconds is supported only by todo claim")
    if args.capability_binding_ref and args.todo_command != "add":
        raise ValueError(
            "--capability-binding-ref is immutable and supported only by todo add"
        )
    if args.authority_reason and not authority_reason_allowed:
        raise ValueError(
            "--authority-reason is supported only by todo update/complete/supersede"
        )
    if (
        args.todo_command not in {"plan", "plan-batch"}
        and args.agent_id
        and not agent_id_allowed_for_user_authoring
        and not agent_id_allowed_for_read
        and not agent_id_allowed_for_lifecycle
    ):
        if args.todo_command == "add" and args.role == "agent":
            raise ValueError(
                "todo add does not support --agent-id for agent todos; omit "
                "--agent-id and use --claimed-by <registered-agent> only when "
                "assigning execution, or omit both options to leave the todo "
                "unclaimed."
            )
        raise ValueError(
            f"todo {args.todo_command} does not support --agent-id; --agent-id "
            "scopes todo list, user-todo authoring, and lifecycle actor "
            "attribution only."
        )
    if args.global_gate and not global_gate_allowed:
        raise ValueError(
            "--global-gate is supported only by todo add/update for user_gate items"
        )
    if args.clear_global_gate and not clear_global_gate_allowed:
        raise ValueError(
            "--clear-global-gate is supported only by todo update for user_gate items"
        )
    if args.clear_resume_when and args.todo_command != "update":
        raise ValueError("--clear-resume-when is supported only by todo update")
    if (
        args.todo_command != "list"
        and args.todo_limit is not None
    ):
        raise ValueError(
            "--limit is supported only by todo list"
        )
    if args.todo_thin and "todo_thin" not in TODO_ACTION_FIELDS.get(args.todo_command, ()):
        supported = ", ".join(
            f"todo {action}" for action, fields in TODO_ACTION_FIELDS.items() if "todo_thin" in fields
        )
        raise ValueError(f"--thin is supported only by {supported}")
    if getattr(args, "todo_summary", False):
        if args.todo_command != "list":
            raise ValueError("--summary is supported only by todo list")
        if args.todo_thin:
            raise ValueError("todo list accepts either --summary or --thin")
        if args.todo_id:
            raise ValueError("Exact Todo reads return full requirements; remove --summary or omit --todo-id for a queue overview")


def validate_capability_gap_options(args: argparse.Namespace) -> None:
    if not args.capability_gap_status:
        return
    if args.todo_command not in {"add", "update", "complete"}:
        raise ValueError(
            "--capability-gap-status is supported only by todo add/update/complete"
        )
    if args.role != "agent":
        raise ValueError("--capability-gap-status requires --role agent")
    if not args.target_capabilities:
        raise ValueError(
            "--capability-gap-status requires at least one --target-capability"
        )
    if (
        args.capability_gap_status in {"fixed", "real_callsite_verified"}
        and not args.evidence
    ):
        raise ValueError(
            "fixed and real_callsite_verified capability gaps require "
            "public-safe --evidence"
        )


def validate_successor_routing_options(args: argparse.Namespace) -> None:
    if args.next_user_task_class and not args.next_user_todo:
        raise ValueError("--next-user-task-class requires --next-user-todo")
    if args.next_user_todo and not args.next_user_task_class:
        raise ValueError(
            "--next-user-todo requires explicit --next-user-task-class "
            "user_action|user_gate"
        )
    if args.next_continuation_policy and not args.next_agent_todo:
        raise ValueError("--next-continuation-policy requires --next-agent-todo")
    if args.next_task_repository and not args.next_agent_todo:
        raise ValueError("--next-task-repository requires --next-agent-todo")
    if args.next_required_capabilities and not args.next_agent_todo:
        raise ValueError("--next-required-capability requires --next-agent-todo")
    if args.next_excluded_agents and not args.next_agent_todo:
        raise ValueError("--next-excluded-agent requires --next-agent-todo")
