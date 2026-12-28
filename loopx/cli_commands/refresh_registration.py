"""Progress and vision arguments shared by the refresh-state writeback path."""

import argparse

from ..control_plane.goals.goal_vision_policy import GOAL_VISION_ADVANCEMENT_POLICY_CHOICES
from ..control_plane.work_items.progress_result import ProgressResultClass
from ..control_plane.work_items.refresh_cli_constants import REPAIR_DELTA_KIND_CHOICES


def register_progress_arguments(refresh_state_parser: argparse.ArgumentParser) -> None:
    refresh_state_parser.add_argument(
        "--progress-result-class",
        choices=[item.value for item in ProgressResultClass],
        help=(
            "Typed result for this bounded work slice. Semantics come only from "
            "this enum and stable identifiers, never from classification prose."
        ),
    )
    refresh_state_parser.add_argument("--progress-surface-id")
    refresh_state_parser.add_argument("--progress-work-item-id", help="Explicit typed observation source; settlement keeps its own Todo or obligation binding.")
    refresh_state_parser.add_argument("--progress-hypothesis-id")
    refresh_state_parser.add_argument("--progress-probe-kind")
    refresh_state_parser.add_argument("--progress-blocker-id")
    refresh_state_parser.add_argument("--progress-coverage-scope-id")
    refresh_state_parser.add_argument(
        "--progress-evidence-id",
        dest="progress_evidence_ids",
        action="append",
        help=(
            "Opaque public-safe evidence identifier, 1-128 characters; start with an "
            "ASCII letter or digit, then use letters, digits, '.', '_', ':', '/', '-'. "
            "For example evidence:validation-1, not a leading-dot file path. "
            "Repeat for additional evidence; this identifier does not upload a file."
        ),
    )
    refresh_state_parser.add_argument(
        "--progress-coverage-complete",
        action="store_true",
        default=None,
    )
    refresh_state_parser.add_argument(
        "--explore-result-json",
        help="Inline JSON object or file path (@path supported) for an explicit explore_result_attachment_v0; ingest and link after committed work writeback.",
    )
    refresh_state_parser.add_argument(
        "--reward-memory-reflection-json",
        help=(
            "Optional compact turn_reward_memory_reflection_v1 JSON for a "
            "Todo-bound accountable Codex App refresh. LoopX stages it privately, "
            "requires the Todo's caller-declared validator to attest the exact "
            "reflection and evidence, and performs no provider write until the "
            "matching quota spend is read back."
        ),
    )
    refresh_state_parser.add_argument(
        "--repair-delta-kind",
        dest="repair_delta_kinds",
        choices=REPAIR_DELTA_KIND_CHOICES,
        action="append",
        help=(
            "Machine-visible frontier changed by this repair/replan ACK. Repeat for "
            "multiple deltas. Without a delta, --autonomous-replan-recorded is stored "
            "as replan_noop/repair_noop and does not clear the obligation."
        ),
    )


def register_vision_arguments(refresh_state_parser: argparse.ArgumentParser) -> None:
    refresh_state_parser.add_argument(
        "--agent-vision-json",
        help=(
            "Inline JSON object or file path (@path supported) for a complete generated "
            "goal_vision_replan_contract_v0 update. The CLI enforces budgets; any "
            "autonomous replan that changes durable mainline fields requires goal_path_delta_v0."
        ),
    )
    refresh_state_parser.add_argument(
        "--vision-state",
        help=(
            "Optional lower snake_case lifecycle state for an inline "
            "goal_vision_replan_contract_v0 patch. Closure aliases such as "
            "satisfied and vision_satisfied normalize to vision_closed; "
            "custom states remain open until explicitly closed."
        ),
    )
    refresh_state_parser.add_argument(
        "--vision-summary",
        help=(
            "Inline bounded vision_summary for a field-level patch merged into the "
            "current agent's latest active vision."
        ),
    )
    refresh_state_parser.add_argument(
        "--vision-role-scope",
        help="Inline bounded role_scope for the current agent's vision patch.",
    )
    refresh_state_parser.add_argument(
        "--vision-acceptance",
        help="Inline bounded acceptance_summary for the current agent's vision patch.",
    )
    refresh_state_parser.add_argument(
        "--vision-advancement-policy",
        choices=GOAL_VISION_ADVANCEMENT_POLICY_CHOICES,
        help=(
            "Whether open acceptance needs advancement only as needed or must "
            "keep a runnable advancement frontier until the vision closes."
        ),
    )
    refresh_state_parser.add_argument(
        "--vision-replan-trigger",
        help="Inline bounded replan_trigger_summary that quota can project as an acceptance gap.",
    )
    refresh_state_parser.add_argument(
        "--vision-dreaming-policy",
        help="Inline bounded dreaming_policy for the current agent's vision patch.",
    )
    refresh_state_parser.add_argument(
        "--vision-last-patch",
        help="Inline bounded last_patch_summary for the current agent's vision patch.",
    )
    refresh_state_parser.add_argument(
        "--vision-todo-delta",
        action="append",
        help=(
            "Compact todo delta for an inline vision patch, at most 80 characters "
            "per item. Repeat for multiple deltas; only the first 8 are retained. "
            "The whole vision packet must also fit its shared text budget."
        ),
    )
    refresh_state_parser.add_argument(
        "--vision-unchanged-reason",
        help=(
            "Compact reason why a required vision checkpoint is intentionally unchanged."
        ),
    )
