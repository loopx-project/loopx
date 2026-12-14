from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from ..domain_state import (
    validate_domain_state_directory,
    validate_domain_state_file_path,
)
from ..domain_packs.ml_experiment import (
    GUARDRAIL_STATUSES,
    HYPOTHESIS_STATUSES,
    VOLC_MLP_TASK_STATES,
    build_ml_experiment_advisory_packet,
    build_volc_mlp_result_ledger,
    build_volc_mlp_task_packet,
    default_ml_experiment_domain_state_ledger_path,
    render_ml_experiment_advisory_markdown,
    render_volc_mlp_result_ledger_markdown,
    render_volc_mlp_task_packet_markdown,
    upsert_ml_experiment_ledger_jsonl,
)


PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
FormatSelector = Callable[..., str]
AddFormat = Callable[[argparse.ArgumentParser], None]


def register_ml_experiment_commands(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
    add_subcommand_format: AddFormat,
) -> None:
    ml_experiment_parser = subparsers.add_parser(
        "ml-experiment",
        help="Render default-off ML experiment advisory packets.",
    )
    ml_experiment_sub = ml_experiment_parser.add_subparsers(dest="ml_experiment_command", required=True)
    preview_parser = ml_experiment_sub.add_parser(
        "preview",
        help="Preview a public-safe ML experiment result, hypothesis ledger, and replan packet.",
    )
    add_subcommand_format(preview_parser)
    preview_parser.add_argument("--experiment-id", required=True, help="Public experiment id.")
    preview_parser.add_argument("--primary-metric", required=True, help="Primary metric label.")
    preview_parser.add_argument("--baseline-value", type=float, required=True)
    preview_parser.add_argument("--candidate-value", type=float, required=True)
    metric_direction = preview_parser.add_mutually_exclusive_group()
    metric_direction.add_argument(
        "--higher-is-better",
        dest="higher_is_better",
        action="store_true",
        default=True,
        help="Classify positive metric deltas as improvements. This is the default.",
    )
    metric_direction.add_argument(
        "--lower-is-better",
        dest="higher_is_better",
        action="store_false",
        help="Classify negative metric deltas as improvements.",
    )
    preview_parser.add_argument(
        "--guardrail-status",
        choices=GUARDRAIL_STATUSES,
        default="unknown",
        help="Compact guardrail classification.",
    )
    preview_parser.add_argument("--train-window", required=True)
    preview_parser.add_argument("--eval-window", required=True)
    preview_parser.add_argument("--granularity", default="daily")
    preview_parser.add_argument("--hypothesis-id", required=True)
    preview_parser.add_argument("--mechanism-family", required=True)
    preview_parser.add_argument("--route", required=True)
    preview_parser.add_argument(
        "--hypothesis-status",
        choices=HYPOTHESIS_STATUSES,
        default="active",
    )
    preview_parser.add_argument(
        "--positive-evidence",
        action="append",
        default=[],
        help="Compact public-safe evidence label. Repeatable.",
    )
    preview_parser.add_argument(
        "--negative-evidence",
        action="append",
        default=[],
        help="Compact public-safe evidence label. Repeatable.",
    )
    preview_parser.add_argument(
        "--next-candidate",
        action="append",
        default=[],
        help="Compact public-safe follow-up candidate label. Repeatable.",
    )

    volc_parser = ml_experiment_sub.add_parser(
        "volc-task-packet",
        help="Render a public-safe Volc/MLP external task packet.",
    )
    add_subcommand_format(volc_parser)
    volc_parser.add_argument("--task-id", required=True, help="Volc task id, for example t-... .")
    volc_parser.add_argument("--task-name", required=True, help="Compact public task label.")
    volc_parser.add_argument("--state", choices=VOLC_MLP_TASK_STATES, default="Unknown")
    volc_parser.add_argument("--priority", type=int)
    volc_parser.add_argument("--retried-times", type=int)
    volc_parser.add_argument("--train-window", required=True)
    volc_parser.add_argument("--eval-window", required=True)
    volc_parser.add_argument("--code-ref", required=True, help="Branch, commit, or other public code alias.")
    volc_parser.add_argument("--model-name", required=True)
    volc_parser.add_argument("--mechanism-family", default="unknown")
    volc_parser.add_argument("--source-task-id")
    volc_parser.add_argument(
        "--workspace-ref",
        help="Optional workspace handle. Raw paths or URLs are redacted in output.",
    )
    volc_parser.add_argument(
        "--metric-ref",
        action="append",
        default=[],
        help="Optional metric artifact handle. Raw paths or URLs are redacted in output. Repeatable.",
    )
    volc_parser.add_argument(
        "--ledger-path",
        help="Optional local JSONL ledger path. Overrides the default project-local domain-state path.",
    )
    volc_parser.add_argument(
        "--goal-id",
        help="Goal id used for the default .loopx/domain-state/<goal-id>/ml_experiment/ledger.jsonl path.",
    )
    volc_parser.add_argument("--project", default=".", help="Project root for the default domain-state ledger path.")
    volc_parser.add_argument("--primary-metric", default="offline_auc")
    volc_parser.add_argument(
        "--guardrail-metric",
        action="append",
        default=[],
        help="Compact guardrail metric label. Repeatable.",
    )
    volc_parser.add_argument("--next-action", default="monitor_task_until_terminal_metrics")

    volc_result_parser = ml_experiment_sub.add_parser(
        "volc-result-ledger",
        help="Render a public-safe Volc/MLP benchmark result ledger row.",
    )
    add_subcommand_format(volc_result_parser)
    volc_result_parser.add_argument("--experiment-id", required=True)
    volc_result_parser.add_argument("--task-id", required=True, help="Volc task id, for example t-... .")
    volc_result_parser.add_argument("--task-name", required=True, help="Compact public task label.")
    volc_result_parser.add_argument("--state", choices=VOLC_MLP_TASK_STATES, default="Unknown")
    volc_result_parser.add_argument("--priority", type=int)
    volc_result_parser.add_argument("--retried-times", type=int)
    volc_result_parser.add_argument("--train-window", required=True)
    volc_result_parser.add_argument("--eval-window", required=True)
    volc_result_parser.add_argument("--code-ref", required=True, help="Branch, commit, or other public code alias.")
    volc_result_parser.add_argument("--model-name", required=True)
    volc_result_parser.add_argument("--mechanism-family", default="unknown")
    volc_result_parser.add_argument("--primary-metric", default="offline_auc")
    volc_result_parser.add_argument("--baseline-value", type=float)
    volc_result_parser.add_argument("--candidate-value", type=float)
    result_metric_direction = volc_result_parser.add_mutually_exclusive_group()
    result_metric_direction.add_argument(
        "--higher-is-better",
        dest="higher_is_better",
        action="store_true",
        default=True,
        help="Classify positive metric deltas as improvements. This is the default.",
    )
    result_metric_direction.add_argument(
        "--lower-is-better",
        dest="higher_is_better",
        action="store_false",
        help="Classify negative metric deltas as improvements.",
    )
    volc_result_parser.add_argument(
        "--guardrail-status",
        choices=GUARDRAIL_STATUSES,
        default="unknown",
    )
    volc_result_parser.add_argument("--baseline-task-id")
    volc_result_parser.add_argument("--source-task-id")
    volc_result_parser.add_argument(
        "--workspace-ref",
        help="Optional workspace handle. Raw paths or URLs are redacted in output.",
    )
    volc_result_parser.add_argument(
        "--metric-ref",
        action="append",
        default=[],
        help="Optional metric artifact handle. Raw paths or URLs are redacted in output. Repeatable.",
    )
    volc_result_parser.add_argument(
        "--ledger-path",
        help="Optional local JSONL ledger path. Overrides the default project-local domain-state path.",
    )
    volc_result_parser.add_argument(
        "--goal-id",
        help="Goal id used for the default .loopx/domain-state/<goal-id>/ml_experiment/ledger.jsonl path.",
    )
    volc_result_parser.add_argument("--project", default=".", help="Project root for the default domain-state ledger path.")
    volc_result_parser.add_argument(
        "--guardrail-metric",
        action="append",
        default=[],
        help="Compact guardrail metric label. Repeatable.",
    )
    volc_result_parser.add_argument(
        "--positive-evidence",
        action="append",
        default=[],
        help="Compact public-safe evidence label. Repeatable.",
    )
    volc_result_parser.add_argument(
        "--negative-evidence",
        action="append",
        default=[],
        help="Compact public-safe evidence label. Repeatable.",
    )
    volc_result_parser.add_argument(
        "--failure-label",
        action="append",
        default=[],
        help="Compact public-safe failure attribution label. Repeatable.",
    )
    volc_result_parser.add_argument("--next-action")


def _require_optional_non_blank_text(
    raw: str | None,
    *,
    flag: str,
) -> str | None:
    if raw is None:
        return None
    text = str(raw)
    if not text.strip():
        raise ValueError(f"{flag} must not be blank")
    return text


def _require_non_blank_text_list(
    values: list[str] | None,
    *,
    flag: str,
) -> list[str]:
    result: list[str] = []
    for raw in values or []:
        text = str(raw)
        if not text.strip():
            raise ValueError(f"{flag} must not be blank")
        result.append(text)
    return result


def _resolve_ml_experiment_ledger_path(args: argparse.Namespace) -> Path | None:
    raw_project = getattr(args, "project", None)
    project_dir = (
        validate_domain_state_directory(raw_project, field="--project")
        if raw_project is not None
        else Path(".")
    )
    raw_goal_id = getattr(args, "goal_id", None)
    default_ledger_path: Path | None = None
    if raw_goal_id is not None:
        if not str(raw_goal_id).strip():
            raise ValueError("--goal-id must not be blank")
        default_ledger_path = default_ml_experiment_domain_state_ledger_path(
            project=project_dir,
            goal_id=str(raw_goal_id),
        )
    raw_ledger_path = getattr(args, "ledger_path", None)
    if raw_ledger_path is not None:
        return validate_domain_state_file_path(
            raw_ledger_path,
            field="--ledger-path",
        )
    return default_ledger_path


def handle_ml_experiment_command(
    args: argparse.Namespace,
    *,
    output_format: FormatSelector,
    print_payload: PrintPayload,
) -> int:
    try:
        ledger_path: Path | None = None
        if args.ml_experiment_command == "preview":
            payload = build_ml_experiment_advisory_packet(
                experiment_id=args.experiment_id,
                primary_metric=args.primary_metric,
                baseline_value=args.baseline_value,
                candidate_value=args.candidate_value,
                higher_is_better=bool(args.higher_is_better),
                guardrail_status=args.guardrail_status,
                train_window=args.train_window,
                eval_window=args.eval_window,
                granularity=args.granularity,
                hypothesis_id=args.hypothesis_id,
                mechanism_family=args.mechanism_family,
                route=args.route,
                hypothesis_status=args.hypothesis_status,
                positive_evidence=args.positive_evidence,
                negative_evidence=args.negative_evidence,
                next_candidates=args.next_candidate,
            )
            renderer = render_ml_experiment_advisory_markdown
        elif args.ml_experiment_command == "volc-task-packet":
            ledger_path = _resolve_ml_experiment_ledger_path(args)
            payload = build_volc_mlp_task_packet(
                task_id=args.task_id,
                task_name=args.task_name,
                state=args.state,
                priority=args.priority,
                retried_times=args.retried_times,
                train_window=args.train_window,
                eval_window=args.eval_window,
                code_ref=args.code_ref,
                model_name=args.model_name,
                mechanism_family=args.mechanism_family,
                source_task_id=_require_optional_non_blank_text(
                    args.source_task_id,
                    flag="--source-task-id",
                ),
                workspace_ref=_require_optional_non_blank_text(
                    args.workspace_ref,
                    flag="--workspace-ref",
                ),
                metric_refs=_require_non_blank_text_list(
                    args.metric_ref,
                    flag="--metric-ref",
                ),
                primary_metric=args.primary_metric,
                guardrail_metrics=args.guardrail_metric,
                next_action=_require_optional_non_blank_text(
                    args.next_action,
                    flag="--next-action",
                )
                or "monitor_task_until_terminal_metrics",
            )
            renderer = render_volc_mlp_task_packet_markdown
        elif args.ml_experiment_command == "volc-result-ledger":
            ledger_path = _resolve_ml_experiment_ledger_path(args)
            payload = build_volc_mlp_result_ledger(
                experiment_id=args.experiment_id,
                task_id=args.task_id,
                task_name=args.task_name,
                state=args.state,
                priority=args.priority,
                retried_times=args.retried_times,
                train_window=args.train_window,
                eval_window=args.eval_window,
                code_ref=args.code_ref,
                model_name=args.model_name,
                mechanism_family=args.mechanism_family,
                primary_metric=args.primary_metric,
                baseline_value=args.baseline_value,
                candidate_value=args.candidate_value,
                higher_is_better=bool(args.higher_is_better),
                guardrail_status=args.guardrail_status,
                baseline_task_id=_require_optional_non_blank_text(
                    args.baseline_task_id,
                    flag="--baseline-task-id",
                ),
                source_task_id=_require_optional_non_blank_text(
                    args.source_task_id,
                    flag="--source-task-id",
                ),
                workspace_ref=_require_optional_non_blank_text(
                    args.workspace_ref,
                    flag="--workspace-ref",
                ),
                metric_refs=_require_non_blank_text_list(
                    args.metric_ref,
                    flag="--metric-ref",
                ),
                guardrail_metrics=args.guardrail_metric,
                positive_evidence=args.positive_evidence,
                negative_evidence=args.negative_evidence,
                failure_labels=args.failure_label,
                next_action=_require_optional_non_blank_text(
                    args.next_action,
                    flag="--next-action",
                ),
            )
            renderer = render_volc_mlp_result_ledger_markdown
        else:
            raise ValueError("ml-experiment requires a supported subcommand")
        if ledger_path is not None:
            payload["ledger_write"] = upsert_ml_experiment_ledger_jsonl(ledger_path, payload)
    except OSError as exc:
        detail = exc.strerror or exc.__class__.__name__
        payload = {
            "ok": False,
            "mode": "ml-experiment",
            "error": f"ledger write failed: {detail}",
        }
        renderer = render_ml_experiment_advisory_markdown
    except Exception as exc:
        payload = {
            "ok": False,
            "mode": "ml-experiment",
            "error": str(exc),
        }
        renderer = render_ml_experiment_advisory_markdown
    print_payload(payload, output_format(args), renderer)
    return 0 if payload.get("ok") else 1
