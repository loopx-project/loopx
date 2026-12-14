"""Local owner configuration and real validation for a Goal acceptance basis."""

from __future__ import annotations

from ..control_plane.goals.acceptance_readback import configured_checks

import argparse
import json
import shlex
from pathlib import Path
from typing import Any

from ..control_plane.goals.acceptance import (
    GoalAcceptanceRejected,
    configure_goal_acceptance,
    handoff_goal_outcomes,
    mutate_goal_acceptance_tree,
    refine_goal_outcome,
    update_goal_objective,
    inspect_goal_acceptance,
    public_goal_acceptance,
    verify_goal_acceptance,
)
from ..paths import registry_project_root, validate_goal_id_path_segment


def register_goal_acceptance_command(subparsers: Any, add_format: Any) -> None:
    parser = subparsers.add_parser(
        "goal-acceptance",
        help="Read Goal intent, prepare revisions, adopt current intent, refine outcomes or run configured checks.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''Objective CLI workflow (no App required):
  1. inspect --agent-id AGENT
  2. prepare-objective --agent-id AGENT --document objective.json --operation-id ID --execute
     objective.json: {"objective":"Current direction", "reason":"Evidence of changed user direction", "source_ref":"message:owner"}
     Saves/reuses a proposal; does not change the Goal or block existing work.
  3. inspect-proposal --proposal-id PROPOSAL
  4. apply-proposal --proposal-id PROPOSAL --execute
     Local owner operation: use existing explicit authorization, or surface once
     for owner review and continue independently authorized work. Do not ask
     again for an already authorized unchanged proposal. Omit --execute to preview.
     Retry the same proposal ID after a lost response; no new operation ID.
  5. inspect --agent-id AGENT
     Review your own work, then adopt-objective --agent-id AGENT --document adoption.json
       --operation-id ID --expected-provider-revision REV --execute
     adoption.json: {"revision":1, "digest":"<goal_objective.digest>", "work_digest":"<objective_work_digest>", "review_summary":"How my current work fits"}
     Use exact values from inspect; each peer adopts only for itself.
     Own work review/adoption needs no human reply or unanimous peer vote.
All steps require --goal-id GOAL. Proposal preparation alone requires neither
owner input nor adoption; only an applied objective revision needs adoption.
Authority, budgets, stops and existing gated actions remain binding.

Outcome declaration (refine):
  --document schema: {"outcome_id":"<opaque-id>", "owner_agent_id":"AGENT", "objective":"...", "requirements":[{"id":"<opaque-id>", "description":"..."}], "source":{"ref":"<opaque-id>", "summary":"..."}}
  Optional refine fields: "todo_ids":["todo_..."], "review":[...], "review_patch":[...], "storage_format":"records".
  Opaque IDs (outcome_id, requirements[*].id, source.ref): <=128 UTF-16 code units matching ^[A-Za-z0-9][A-Za-z0-9_.:@-]*$ (no '/' paths or spaces).
  Limits (UTF-16 code units): objective <=1024, requirements <=32 items (description <=2000 each), source.summary <=512.

Owner correction (refine without --agent-id):
  Submit only outcome_id, source and withdraw_requirements (existing IDs). Keep at least one requirement.
  Preview against the inspected provider revision before applying. Earlier operation receipts retain history.

Long-horizon requirements (refine):
  Keep the same outcome_id. Add "storage_format":"records" to the document to
  preview/commit lossless record storage with the next authorized refinement.
  Retained requirements/origins no longer consume the per-operation/page budget.
  Use "review_patch":[{id,conclusion,note,evidence_refs}] for up to 32 named
  requirements; unreviewed or stale evidence stays unchanged. "review" still
  means a complete review. No new permission or independent check is granted.
  After a known rejection, inspect and prepare a new operation id; after an
  ambiguous result, recover the original operation before changing intent.
  See docs/reference/goal-acceptance-observations.md#long-horizon-record-storage

Retired Agent outcome handoff (local Goal owner):
  handoff --document selection.json --expected-provider-revision REV --operation-id ID
  selection.json: {"from_agent_id":"retired","to_agent_id":"receiver","outcomes":[{"id":"export","revision":2}]}
  Preview first, then repeat with --execute to apply. Retry the unchanged request
  after a lost response. Inspect to read current ownership and historical reviews.

Owner check-scope reconciliation (configure without --agent-id):
  --document is the full replacement: {"scope":{"kind":"selected_work","todo_ids":["todo_current"]},
    "objective":"Retained objective","non_goals":[],"criteria":[{"id":"result","description":"Real check", "validation_argv":["python3","check.py"]}],
    "bindings":[{"todo_id":"todo_current","criterion_ids":["result"]}]}
  Retain accepted/current/final work and checks; exclude obsolete work from scope
  AND bindings. Removing a binding alone leaves all_advancement work held.
  Use inspect's provider_revision and one stable --operation-id for preview/apply
  and unchanged retries. Configure changes checks, not additive outcome requirements.
  Full example, owner authority and lease-fenced supersession:
  docs/reference/goal-acceptance-observations.md#owner-check-scope-reconciliation''',
    )
    add_format(parser)
    parser.add_argument(
        "action",
        type=lambda value: "clear-checks" if value == "disable" else value,
        choices=(
            "inspect",
            "prepare",
            "configure",
            "verify",
            "clear-checks",
            "refine",
            "handoff",
            "prepare-objective",
            "inspect-proposal",
            "apply-proposal",
            "revise-objective",
            "adopt-objective",
            "bootstrap-tree",
            "evolve-tree",
            "evaluate-tree",
            "run-tree",
            "resolve-tree-gate",
        ),
    )
    parser.add_argument("--goal-id", required=True)
    parser.add_argument(
        "--proposal-id", help="Existing objective proposal ID for inspect-proposal/apply-proposal; reuses the original reviewed request and recovery identity.",
    )
    parser.add_argument(
        "--agent-id",
        help="Registered caller; Agents may prepare objective revisions, adopt only for themselves, refine outcomes or inspect/verify checks. Shared objective revision requires the owner.",
    )
    parser.add_argument(
        "--document",
        help="Objective revision/adoption, outcome refinement or check plan; see the selected action contract.",
    )
    parser.add_argument(
        "--expected-provider-revision",
        help="Exact revision from inspect; required by configure/clear-checks/refine/revise-objective/adopt-objective.",
    )
    parser.add_argument(
        "--operation-id", help="Stable identity for an unchanged operation retry."
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="With prepare or prepare-objective, save a reviewable proposal only. For other mutations, apply the named operation. Otherwise preview only.",
    )
    parser.add_argument(
        "--candidate-ref",
        help="For run-tree, explicit candidate revision/label (defaults to current Git HEAD).",
    )
    parser.add_argument(
        "--baseline-cwd",
        help="For run-tree, optional baseline worktree directory for paired_abba comparison.",
    )
    parser.add_argument(
        "--run-mounted-packs",
        action="store_true",
        help="For run-tree, also execute bound machine-mounted external L2/L3 VerifyTree packs.",
    )
    parser.add_argument(
        "--pack-id",
        action="append",
        dest="pack_ids",
        help="For run-tree, execute specific bound external VerifyTree pack id(s).",
    )
    parser.add_argument(
        "--suite",
        help="For run-tree with mounted packs, optional single suite filename filter.",
    )


def render_goal_acceptance(payload: dict[str, Any]) -> str:
    lines = ["# Goal acceptance", "", f"- ok: {payload.get('ok')}"]
    if payload.get("error"):
        lines.append(f"- error: {payload['error']}")
        if payload.get("error_detail"):
            lines.append(f"- detail: {payload['error_detail']}")
        return "\n".join(lines)
    if payload.get("provider_revision"):
        lines.append(f"- provider revision: {payload['provider_revision']}")
    proposal = payload.get("proposal")
    if proposal and proposal["action_kind"] == "goal.update":
        parameters = proposal["normalized_parameters"]
        lines.extend([f"- proposal: {proposal['proposal_id']} ({proposal['status']})",
            f"- proposed objective: {parameters['objective']}",
            f"- reason: {parameters['reason']}", f"- source: {parameters['source_ref']}"])
        lines.extend(f"- CLI: {command}" for command in payload.get("next_cli_actions", []))
        lines.append("- A pending proposal does not change intent or block independently authorized work. Owner apply needs existing explicit authorization; do not repeat an answered request.")
        if payload.get("current"):
            lines.append(render_goal_acceptance(payload["current"]))
        return "\n".join(lines)
    contract = payload.get("goal_acceptance_contract") or {}
    objective = contract.get("goal_objective")
    if objective:
        lines.extend([f"- current Goal objective (revision {objective['revision']}): {objective['objective']}",
            f"- revision reason: {objective['reason']}"])
        for peer in objective["peer_adoption"]:
            lines.append(f"- {peer['agent_id']}: " + ("current revision adopted" if peer["current"] else "own work review and adopt-objective required before new execution"))
    if payload.get("objective_work_digest"):
        lines.append(f"- own work digest: {payload['objective_work_digest']}")
    lines.append("- requirements and evidence review: available by default")
    if not configured_checks(contract):
        lines.append("- automated checks: not configured")
    if configured_checks(contract):
        lines.extend(
            [
                f"- coverage: {(contract.get('scope') or {}).get('kind', 'all_advancement')}",
                f"- acceptance revision: {contract.get('revision')}",
                f"- objective: {contract.get('objective')}",
            ]
        )
        for task in contract.get("tasks", []):
            lines.append(
                f"- {task.get('todo_id')}: {task.get('state')} ({', '.join(task.get('criterion_ids', []))})"
            )
        lines.append(
            f"- configured artifact checks: {contract.get('status', 'unverified')}"
        )
    for outcome in (contract.get("outcome_requirements") or {}).get("outcomes", []):
        owner = outcome["owner_agent_id"]
        if outcome.get("owner_registration_missing"):
            owner = f"{owner}, unregistered for this Goal at readback"
        lines.append(f"- outcome {outcome['id']}: {outcome['objective']} ({owner})")
        if original := outcome.get("declaration_owner_agent_id"):
            lines.append(f"  original declaration: {original}")
        for requirement in outcome["requirements"]:
            lines.append(f"  - {requirement['id']}: {requirement['description']} [{requirement['status']}]")
            review = requirement.get("agent_review")
            if review:
                current = "current basis" if review["basis_current"] else "basis changed; review again"
                lines.append(f"    Agent review: {review['conclusion']} ({current}; not independent verification). {review['note']}")
                if reviewed_for := review.get("recorded_for_agent_id"):
                    lines.append(f"    review recorded for: {reviewed_for}")
                lines.extend(f"    evidence: {ref}" for ref in review["evidence_refs"])
        lines.append("  work: " + (", ".join(f"{work['todo_id']} ({work['status']})" for work in outcome["work"]) or "not linked"))
    for gap in (contract.get("outcome_requirements") or {}).get("acceptance_gaps", []):
        lines.append(f"- next work for {gap['outcome_id']}: {', '.join(gap['requirement_ids'])} still needs evidence or linked work; use existing replan")
    tree = contract.get("acceptance_tree")
    if isinstance(tree, dict):
        profile = tree.get("capability_profile") or {}
        gates = tree.get("gates") or []
        metrics = tree.get("metrics") or []
        lines.append(
            f"- acceptance tree (revision {tree.get('revision')}): "
            f"{len(gates)} gate(s), {len(metrics)} metric(s), "
            f"view={profile.get('first_screen_mode')}, tier={profile.get('active_tier')}, "
            f"milestone={tree.get('milestone_status')}"
        )
        for gate in gates:
            lines.append(f"  - gate {gate.get('id')}: {gate.get('title')} [{gate.get('verdict')}]")
        for metric in metrics:
            ratchet = metric.get("ratchet") or {}
            lines.append(
                f"  - metric {metric.get('id')} ({metric.get('metric')}): "
                f"best={ratchet.get('best_value')} {metric.get('unit') or ''} "
                f"baseline={ratchet.get('baseline_value')} runner={metric.get('runner_strategy')}"
            )
        if pending_gate := tree.get("pending_owner_gate"):
            lines.append(
                f"  - owner gate required ({pending_gate.get('gate_id')}): "
                f"requested by {pending_gate.get('requested_by_agent_id')} — {pending_gate.get('reason')}"
            )
    if payload.get("tree_evolution_status") == "owner_gate_required":
        lines.append("- evolution held: relaxation or metric redefinition escalated to Owner Gate")
    return "\n".join(lines)


def _require_non_blank_text(value: str | None, flag: str) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    if not stripped:
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    return stripped


def _expand_non_blank_path(value: str | Path | None, flag: str) -> Path | None:
    if value is None:
        return None
    text = str(value)
    if not text.strip():
        raise ValueError(f"{flag} must not be empty or whitespace-only")
    try:
        return Path(text).expanduser()
    except RuntimeError as exc:
        raise ValueError(f"{flag} home directory expansion failed") from exc


def _resolve_runtime_root_override(
    runtime_root_arg: str | None, *, registry_path: Path
) -> str | None:
    expanded = _expand_non_blank_path(runtime_root_arg, "--runtime-root")
    if expanded is None:
        return None
    if expanded.is_symlink() and not expanded.exists():
        raise ValueError("--runtime-root must not be a broken symlink")
    if expanded.exists() and not expanded.is_dir():
        raise ValueError("--runtime-root must be a directory")
    resolved = (
        expanded if expanded.is_absolute() else registry_project_root(registry_path) / expanded
    )
    if resolved.is_symlink() and not resolved.exists():
        raise ValueError("--runtime-root must not be a broken symlink")
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("--runtime-root must be a directory")
    return str(resolved)


def _read_document_json(
    document_path: Path, *, require_object: bool = True, object_error: str = "acceptance document must be a JSON object"
) -> Any:
    if document_path.is_symlink() and not document_path.exists():
        raise ValueError("--document must not be a broken symlink")
    if document_path.is_dir():
        raise ValueError("--document must be a file, not a directory")
    parsed = json.loads(document_path.read_text(encoding="utf-8"))
    if require_object and not isinstance(parsed, dict):
        raise ValueError(object_error)
    return parsed


def _validated_inputs(
    args: argparse.Namespace, *, registry_path: Path, runtime_root_arg: str | None
) -> dict[str, Any]:
    goal_id = validate_goal_id_path_segment(
        _require_non_blank_text(getattr(args, "goal_id", None), "--goal-id") or ""
    )
    agent_id = _require_non_blank_text(getattr(args, "agent_id", None), "--agent-id")
    proposal_id = _require_non_blank_text(getattr(args, "proposal_id", None), "--proposal-id")
    operation_id = _require_non_blank_text(getattr(args, "operation_id", None), "--operation-id")
    expected_revision = _require_non_blank_text(
        getattr(args, "expected_provider_revision", None), "--expected-provider-revision"
    )
    document_path = _expand_non_blank_path(getattr(args, "document", None), "--document")
    candidate_ref = _require_non_blank_text(getattr(args, "candidate_ref", None), "--candidate-ref")
    baseline_cwd = _expand_non_blank_path(getattr(args, "baseline_cwd", None), "--baseline-cwd")
    suite = _require_non_blank_text(getattr(args, "suite", None), "--suite")
    raw_packs = getattr(args, "pack_ids", None)
    pack_ids = (
        [_require_non_blank_text(item, "--pack-id") or "" for item in raw_packs]
        if raw_packs
        else None
    )
    run_mounted_packs = bool(getattr(args, "run_mounted_packs", False))
    if args.action != "run-tree" and (
        candidate_ref is not None
        or baseline_cwd is not None
        or run_mounted_packs
        or pack_ids is not None
        or suite is not None
    ):
        raise ValueError(
            "--candidate-ref, --baseline-cwd, --run-mounted-packs, --pack-id, and --suite require action run-tree"
        )
    if baseline_cwd is not None:
        if baseline_cwd.is_symlink() and not baseline_cwd.exists():
            raise ValueError("--baseline-cwd must not be a broken symlink")
        if baseline_cwd.exists() and not baseline_cwd.is_dir():
            raise ValueError("--baseline-cwd must be a directory")
    resolved_runtime_root = _resolve_runtime_root_override(
        runtime_root_arg, registry_path=registry_path
    )
    return {
        "goal_id": goal_id,
        "agent_id": agent_id,
        "proposal_id": proposal_id,
        "operation_id": operation_id,
        "expected_provider_revision": expected_revision,
        "document": document_path,
        "candidate_ref": candidate_ref,
        "baseline_cwd": baseline_cwd,
        "run_mounted_packs": run_mounted_packs,
        "pack_ids": pack_ids,
        "suite": suite,
        "runtime_root": resolved_runtime_root,
    }


def handle_goal_acceptance_command(
    args: argparse.Namespace,
    *,
    registry_path: Path,
    runtime_root_arg: str | None,
    output_format: Any,
    print_payload: Any,
) -> int | None:
    if args.command != "goal-acceptance":
        return None
    try:
        validated = _validated_inputs(
            args, registry_path=registry_path, runtime_root_arg=runtime_root_arg
        )
        goal_id = validated["goal_id"]
        proposal_id = validated["proposal_id"]
        operation_id = validated["operation_id"]
        expected_revision = validated["expected_provider_revision"]
        document_path: Path | None = validated["document"]
        resolved_runtime_root: str | None = validated["runtime_root"]
        common = {
            "registry_path": registry_path,
            "goal_id": goal_id,
            "runtime_root": resolved_runtime_root,
            "agent_id": validated["agent_id"],
        }
        if proposal_id and args.action not in {"inspect-proposal", "apply-proposal"}:
            raise ValueError("--proposal-id requires inspect-proposal or apply-proposal")
        if args.action in {"inspect-proposal", "apply-proposal"}:
            from ..control_plane.goals.goal_objective_actions import objective_revision_proposal
            if not proposal_id or document_path or operation_id or expected_revision:
                raise ValueError("inspect-proposal/apply-proposal requires only --proposal-id, not a new document, operation or revision")
            if args.action == "inspect-proposal" and args.execute:
                raise ValueError("inspect-proposal is read-only")
            payload = objective_revision_proposal(**common, proposal_id=proposal_id,
                execute=args.action == "apply-proposal" and args.execute)
        elif args.action in {"revise-objective", "adopt-objective"}:
            if document_path is None or not operation_id or not expected_revision:
                raise ValueError("objective updates require --document, --operation-id and --expected-provider-revision from inspect")
            document = _read_document_json(document_path, require_object=False)
            payload = public_goal_acceptance(update_goal_objective(**common, operation=args.action,
                document=document, operation_id=operation_id, expected_provider_revision=expected_revision, execute=args.execute))
        elif args.action == "prepare-objective":
            from ..control_plane.goals.goal_objective_actions import prepare_objective_revision
            if document_path is None or not operation_id or expected_revision:
                raise ValueError("prepare-objective requires --document and --operation-id; it reads the current basis")
            document = _read_document_json(document_path, require_object=False)
            payload = prepare_objective_revision(**common, document=document, operation_id=operation_id, execute=args.execute)
        elif args.action == "handoff":
            if document_path is None or not operation_id or not expected_revision:
                raise ValueError("handoff requires --document, --operation-id and --expected-provider-revision from inspect")
            document = _read_document_json(document_path, object_error="outcome handoff requires a selection document")
            payload = public_goal_acceptance(handoff_goal_outcomes(**common, document=document, operation_id=operation_id,
                expected_provider_revision=expected_revision, execute=args.execute))
        elif args.action == "refine":
            if document_path is None or not operation_id or not expected_revision:
                raise ValueError("refine requires --document, --operation-id and --expected-provider-revision from inspect")
            refinement = _read_document_json(document_path, object_error="outcome refinement must be a JSON object")
            payload = public_goal_acceptance(refine_goal_outcome(**common, refinement=refinement,
                operation_id=operation_id, expected_provider_revision=expected_revision, execute=args.execute))
        elif args.action == "prepare":
            from ..control_plane.goals.acceptance_actions import prepare_acceptance_check
            if document_path is None or not operation_id:
                raise ValueError("prepare requires --document and a stable --operation-id")
            if expected_revision:
                raise ValueError("prepare reads the current basis itself")
            document = _read_document_json(document_path, object_error="acceptance document must be a JSON object")
            payload = prepare_acceptance_check(**common, document=document,
                operation_id=operation_id, execute=args.execute)
        elif args.action == "run-tree":
            from ..capabilities.machine_configuration.verify_tree_packs import run_goal_acceptance_tree
            if not expected_revision or not operation_id:
                raise ValueError(
                    "run-tree requires --expected-provider-revision from inspect and a stable --operation-id"
                )
            run_opts: dict[str, Any] = (
                _read_document_json(document_path, object_error="run-tree --document must be a JSON object")
                if document_path is not None
                else {}
            )
            if validated["candidate_ref"]:
                run_opts["candidate_ref"] = validated["candidate_ref"]
            if validated["baseline_cwd"] is not None:
                run_opts["baseline_workspace_root"] = str(validated["baseline_cwd"])
            if validated["run_mounted_packs"]:
                run_opts["run_mounted_packs"] = True
            if validated["pack_ids"]:
                run_opts["pack_ids"] = list(validated["pack_ids"])
            if validated["suite"]:
                run_opts["suite"] = validated["suite"]
            payload = run_goal_acceptance_tree(
                **common,
                expected_provider_revision=expected_revision,
                operation_id=operation_id,
                options=run_opts,
                execute=args.execute,
            )
        elif args.action in {
            "bootstrap-tree",
            "evolve-tree",
            "evaluate-tree",
            "resolve-tree-gate",
        }:
            if not expected_revision or not operation_id:
                raise ValueError(
                    f"{args.action} requires --expected-provider-revision from inspect and a stable --operation-id"
                )
            document = (
                _read_document_json(document_path, object_error="AcceptanceTree document must be a JSON object")
                if document_path is not None
                else {}
            )
            if args.action != "bootstrap-tree" and document_path is None:
                raise ValueError(f"{args.action} requires --document")
            tree_op_map = {
                "bootstrap-tree": "bootstrap",
                "evolve-tree": "evolve",
                "evaluate-tree": "evaluate",
                "resolve-tree-gate": "resolve_owner_gate",
            }
            payload = public_goal_acceptance(
                mutate_goal_acceptance_tree(
                    **common,
                    tree_operation=tree_op_map[args.action],
                    document=document,
                    expected_provider_revision=expected_revision,
                    operation_id=operation_id,
                    execute=args.execute,
                )
            )
        elif args.action in {"configure", "clear-checks"}:
            if not expected_revision:
                raise ValueError(
                    "configure/clear-checks requires --expected-provider-revision from inspect"
                )
            if args.action == "configure" and document_path is None:
                raise ValueError("configure requires --document")
            if args.action == "clear-checks" and document_path is not None:
                raise ValueError("disable does not accept --document")
            document = (
                _read_document_json(document_path, object_error="acceptance document must be a JSON object")
                if document_path is not None
                else None
            )
            payload = public_goal_acceptance(
                configure_goal_acceptance(
                    **common,
                    document=document,
                    expected_provider_revision=expected_revision,
                    operation_id=operation_id,
                    execute=args.execute,
                )
            )
        else:
            if document_path or expected_revision or operation_id:
                raise ValueError("configuration arguments require configure or disable")
            if args.action == "inspect":
                if args.execute:
                    raise ValueError("inspect is read-only")
                payload = public_goal_acceptance(inspect_goal_acceptance(**common))
            else:
                payload = verify_goal_acceptance(**common, execute=args.execute)
        if (payload.get("proposal") or {}).get("action_kind") == "goal.update":
            prefix = ["loopx", "--registry", str(registry_path), "--format", "json"]
            if resolved_runtime_root:
                prefix.extend(["--runtime-root", resolved_runtime_root])
            proposal_args = ["--goal-id", goal_id, "--proposal-id", payload["proposal"]["proposal_id"]]
            payload["next_cli_actions"] = [shlex.join(prefix + ["goal-acceptance", "inspect-proposal"] + proposal_args)]
            if payload["proposal"]["status"] in {"preview_ready", "deferred", "applying"}:
                payload["next_cli_actions"].append(shlex.join(prefix + ["goal-acceptance", "apply-proposal"] + proposal_args + ["--execute"]))
            payload["next_action"] = "Surface this proposal once and continue independently authorized work under the current Goal. Apply only under existing explicit local-owner authorization; do not ask again for an already authorized unchanged proposal. After apply, each Agent reviews and adopts for itself."
        code = (
            1
            if payload.get("ok") is False
            or payload.get("checks_passed") is False
            or payload.get("acceptance_ready") is False
            else 0
        )
    except (OSError, TypeError, ValueError, RuntimeError) as exc:
        payload, code = {
            "ok": False, "error": str(exc),
            **({"error_code": exc.code, **exc.payload} if isinstance(exc, GoalAcceptanceRejected) else {}),
        }, 1
    print_payload(payload, output_format(args), render_goal_acceptance)
    return code
