from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..capabilities.benchmark_toolkit import (
    BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION,
    BENCHMARK_FOUR_ARM_CONTRACT_SCHEMA_VERSION,
    BENCHMARK_FOUR_ARM_QUALIFICATION_SCOPE,
    BENCHMARK_INTEGRITY_QUALIFICATION_SCHEMA_VERSION,
    BENCHMARK_MODEL_ROUTE_RECEIPT_SCHEMA_VERSION,
    BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
    BENCHMARK_RUNTIME_CONTINUITY_SCHEMA_VERSION,
    BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION,
    BENCHMARK_TREATMENT_CONTINUATION_RECEIPT_SCHEMA_VERSION,
    BILLING_WINDOW_SELECTORS,
    INPUT_ACCOUNTING_MODES,
    REWARD_CONTRACT_SCHEMA_VERSION,
    TRAE_BENCHMARK_EVIDENCE_SCHEMA_VERSION,
    BenchmarkCostAttributionError,
    BenchmarkEventWindowState,
    BenchmarkJobReceiptState,
    BenchmarkRunnerOwnerState,
    BenchmarkRuntimeContinuityClassification,
    BenchmarkRuntimeContinuityTransition,
    BenchmarkSourceRevisionFenceError,
    build_benchmark_candidate_source_boundary,
    build_benchmark_cost_attribution,
    build_benchmark_four_arm_contract_from_spec,
    build_benchmark_integrity_qualification,
    build_benchmark_runtime_continuity,
    build_benchmark_runtime_observation,
    build_benchmark_treatment_continuation_receipt,
    capture_traex_benchmark_evidence,
    compact_benchmark_four_arm_contract,
    compact_benchmark_source_revision_fence_receipt,
    filter_public_benchmark_artifact_paths,
    inspect_benchmark_source_revision_fence,
    verify_verifier_reward_file,
)

PrintPayload = Callable[
    [dict[str, object], str, Callable[[dict[str, object]], str]],
    None,
]
OutputFormat = Callable[[argparse.Namespace], str]

_BENCHMARK_COMMANDS = (
    "candidate-source-boundary",
    "classify-artifacts",
    "cost-attribution",
    "four-arm-contract",
    "integrity-qualification",
    "runtime-continuity",
    "runtime-observation",
    "source-revision-fence",
    "traex-evidence",
    "treatment-continuation-receipt",
    "verify-verifier-reward",
)
BENCHMARK_TOOLKIT_COMMANDS = set(_BENCHMARK_COMMANDS)


_MAX_BENCHMARK_JSON_BYTES = 16 * 1024 * 1024


def read_benchmark_json_object(
    path_text: str,
    label: str,
    *,
    max_bytes: int = _MAX_BENCHMARK_JSON_BYTES,
) -> dict[str, object]:
    if not isinstance(path_text, str) or not path_text.strip():
        raise ValueError(f"{label} must not be empty")
    if path_text == "-":
        raw = sys.stdin.read(max_bytes + 1)
        if len(raw.encode("utf-8")) > max_bytes:
            raise ValueError(f"{label} exceeds maximum size")
    else:
        try:
            path = Path(path_text).expanduser()
        except RuntimeError as exc:
            raise ValueError(f"{label} refers to an unknown user home directory") from exc
        flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
        descriptor = os.open(path, flags)
        try:
            st = os.fstat(descriptor)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError(f"{label} must be a regular file")
            if st.st_size > max_bytes:
                raise ValueError(f"{label} exceeds maximum size")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(descriptor, min(65536, max_bytes - total + 1))
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError(f"{label} exceeds maximum size")
                chunks.append(chunk)
        finally:
            os.close(descriptor)
        raw = b"".join(chunks).decode("utf-8-sig")
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise TypeError(f"{label} must contain a JSON object")
    return loaded


_read_json_object = read_benchmark_json_object


def _render_artifact_filter(payload: dict[str, object]) -> str:
    return (
        "# Benchmark Artifact Boundary\n\n"
        f"- Allowed: `{payload.get('allowed_to_read_count')}`\n"
        f"- Blocked: `{payload.get('blocked_count')}`\n"
        f"- Full paths recorded: `{payload.get('path_recorded')}`\n"
    )


def _render_candidate_boundary(payload: dict[str, object]) -> str:
    return (
        "# Benchmark Candidate Source Boundary\n\n"
        f"- Clean: `{payload.get('clean')}`\n"
        f"- Allowed: `{payload.get('allowed_source_count')}`\n"
        f"- Blocked: `{payload.get('blocked_source_count')}`\n"
        f"- Full paths recorded: `{payload.get('path_recorded')}`\n"
    )


def _render_integrity(payload: dict[str, object]) -> str:
    blockers = payload.get("blockers")
    blocker_text = ""
    if isinstance(blockers, list) and blockers:
        blocker_text = (
            "- Blockers: " + ", ".join(f"`{item}`" for item in blockers) + "\n"
        )
    review = payload.get("restricted_access_review")
    review = review if isinstance(review, dict) else {}
    return (
        "# Benchmark Integrity Qualification\n\n"
        f"- Classification: `{payload.get('classification')}`\n"
        f"- Integrity qualified: `{payload.get('integrity_qualified')}`\n"
        f"- Score claim eligible: `{payload.get('score_claim_eligible')}`\n"
        f"- Cheating detected: `{payload.get('benchmark_cheating_detected')}`\n"
        f"- Restricted access review: `{review.get('state')}`\n" + blocker_text
    )


def _render_four_arm_contract(payload: dict[str, object]) -> str:
    parity = payload.get("prompt_parity")
    parity = parity if isinstance(parity, dict) else {}
    return (
        "# Benchmark Four-Arm Contract\n\n"
        f"- Qualified: `{payload.get('qualified')}`\n"
        f"- Qualification scope: `{payload.get('qualification_scope')}`\n"
        f"- Execution qualified: `{payload.get('execution_qualified')}`\n"
        f"- Hint id: `{payload.get('hint_id')}`\n"
        f"- Plain Goal/LoopX prompt parity: `{parity.get('plain_pair_equal')}`\n"
        "- Domain-hint Goal/LoopX prompt parity: "
        f"`{parity.get('domain_hint_pair_equal')}`\n"
        f"- Prompt text recorded: `{payload.get('prompt_text_recorded')}`\n"
    )


def _render_source_revision_fence(payload: dict[str, object]) -> str:
    companion_lines = ""
    if payload.get("companion_fence_configured"):
        companion_lines = (
            f"- Companion fence configured: `{payload.get('companion_fence_configured')}`\n"
            f"- Companion clean: `{payload.get('companion_clean')}`\n"
            "- Companion local matches expected: "
            f"`{payload.get('companion_local_matches_expected')}`\n"
            "- Companion observed reference matches expected: "
            f"`{payload.get('companion_observed_reference_matches_expected')}`\n"
            f"- Companion manifest verified: `{payload.get('companion_manifest_verified')}`\n"
        )
    return (
        "# Benchmark Source Revision Fence\n\n"
        f"- Admitted: `{payload.get('admitted')}`\n"
        f"- Reason: `{payload.get('reason_code')}`\n"
        f"- Source clean: `{payload.get('source_clean')}`\n"
        f"- Local matches expected: `{payload.get('local_matches_expected')}`\n"
        "- Observed reference matches expected: "
        f"`{payload.get('observed_reference_matches_expected')}`\n"
        + companion_lines
        + f"- Source path recorded: `{payload.get('source_path_recorded')}`\n"
        f"- Revision values recorded: `{payload.get('revision_values_recorded')}`\n"
    )


def _render_cost_attribution(payload: dict[str, object]) -> str:
    if not payload.get("ok"):
        return (
            "# Benchmark Cost Attribution\n\n"
            f"- OK: `{payload.get('ok')}`\n"
            f"- Reason: `{payload.get('reason_code')}`\n"
        )
    paired = payload.get("paired_comparison")
    paired_lines = ""
    if isinstance(paired, dict):
        paired_lines = (
            "- Paired billing window resolution: "
            f"`{paired.get('billing_window_resolution')}`\n"
            f"- Cost delta: `{paired.get('cost_delta')}` `{payload.get('currency')}`\n"
            "- Direction-adjusted metric gain: "
            f"`{paired.get('direction_adjusted_metric_gain')}`\n"
            "- Marginal cost per metric gain: "
            f"`{paired.get('marginal_cost_per_metric_gain')}`\n"
        )
    return (
        "# Benchmark Cost Attribution\n\n"
        f"- Model: `{payload.get('resolved_model_id')}`\n"
        f"- Billing window: `{payload.get('billing_window')}` (`{payload.get('billing_window_source')}`)\n"
        f"- Input accounting: `{payload.get('input_accounting')}`\n"
        f"- Total prompt tokens: `{payload.get('total_prompt_tokens')}`\n"
        f"- Cache read tokens: `{payload.get('cache_read_tokens')}`\n"
        f"- Cache miss tokens: `{payload.get('cache_miss_tokens')}`\n"
        f"- Output tokens: `{payload.get('output_tokens')}`\n"
        f"- Cache hit ratio: `{payload.get('cache_hit_ratio')}`\n"
        f"- Billed cost: `{payload.get('billed_cost')}` `{payload.get('currency')}`\n"
        "- Uncached counterfactual cost: "
        f"`{payload.get('uncached_counterfactual_cost')}` `{payload.get('currency')}`\n"
        "- Cache discount savings: "
        f"`{payload.get('cache_discount_savings')}` `{payload.get('currency')}`\n"
        f"- Cache savings ratio: `{payload.get('cache_savings_ratio')}`\n"
        + paired_lines
    )


def _render_runtime_observation(payload: dict[str, object]) -> str:
    return (
        "# Benchmark Runtime Observation\n\n"
        f"- Classification: `{payload.get('classification')}`\n"
        f"- Healthy active: `{payload.get('healthy_active')}`\n"
        f"- Reconciliation required: `{payload.get('reconciliation_required')}`\n"
        f"- Recommended transition: `{payload.get('recommended_transition')}`\n"
        "- Admission ledger alone proves liveness: `False`\n"
    )


def _render_runtime_continuity(payload: dict[str, object]) -> str:
    return (
        "# Benchmark Runtime Continuity\n\n"
        f"- Classification: `{payload.get('classification')}`\n"
        f"- Qualified: `{payload.get('qualified')}`\n"
        f"- Closeout write allowed: `{payload.get('closeout_write_allowed')}`\n"
        f"- Recommended transition: `{payload.get('recommended_transition')}`\n"
    )


def _render_treatment_continuation(payload: dict[str, object]) -> str:
    return (
        "# Benchmark Treatment Continuation Receipt\n\n"
        f"- Classification: `{payload.get('classification')}`\n"
        f"- Startup: `{payload.get('startup_state')}`\n"
        "- Post-start control observed: "
        f"`{payload.get('post_start_control_observed')}`\n"
        f"- Terminal control: `{payload.get('terminal_control_state')}`\n"
        "- Score and countability changed: `False`\n"
    )


def _render_traex_evidence(payload: dict[str, object]) -> str:
    route = payload.get("model_route")
    route = route if isinstance(route, dict) else {}
    return (
        "# TraeX Benchmark Evidence\n\n"
        f"- Captured: `{payload.get('ok')}`\n"
        f"- Steps: `{payload.get('step_count')}`\n"
        f"- Tool calls: `{payload.get('tool_call_count')}`\n"
        f"- Runtime route: `{route.get('status')}`\n"
        "- Raw content recorded in receipt: `False`\n"
    )


def register_benchmark_boundary_commands(
    benchmark_subparsers: argparse._SubParsersAction[Any],
    add_subcommand_format: Callable[[argparse.ArgumentParser], None],
) -> None:
    four_arm_parser = benchmark_subparsers.add_parser(
        "four-arm-contract",
        help="Qualify a Goal/LoopX by plain/domain-hint factorial contract.",
    )
    add_subcommand_format(four_arm_parser)
    four_arm_parser.add_argument(
        "--spec-json",
        required=True,
        help="benchmark_four_arm_spec_v0 JSON path, or - for stdin.",
    )
    four_arm_parser.add_argument(
        "--include-prompt-text",
        action="store_true",
        help="Include runner prompt text; default output contains hashes only.",
    )
    four_arm_parser.add_argument("--require-qualified", action="store_true")

    artifact_parser = benchmark_subparsers.add_parser(
        "classify-artifacts",
        help="Classify compact benchmark artifact paths without reading files.",
    )
    add_subcommand_format(artifact_parser)
    artifact_parser.add_argument("artifact_paths", nargs="+")
    artifact_parser.add_argument("--allow-public-filename", action="append", default=[])

    source_parser = benchmark_subparsers.add_parser(
        "candidate-source-boundary",
        help="Reject raw/private candidate-selection sources before reading them.",
    )
    add_subcommand_format(source_parser)
    source_parser.add_argument("source_paths", nargs="+")
    source_parser.add_argument("--allow-public-filename", action="append", default=[])
    source_parser.add_argument("--require-clean", action="store_true")

    revision_parser = benchmark_subparsers.add_parser(
        "source-revision-fence",
        help="Fail closed when a clean pinned source no longer matches its ref head.",
    )
    add_subcommand_format(revision_parser)
    revision_parser.add_argument("--source-checkout", required=True)
    revision_parser.add_argument("--expected-revision", required=True)
    revision_parser.add_argument("--observed-reference-revision", required=True)
    revision_parser.add_argument(
        "--companion-checkout",
        "--verify-tree-checkout",
        dest="companion_checkout_values",
        action="append",
        default=None,
        help="Optional companion VerifyTree or private benchmark-pack checkout root.",
    )
    revision_parser.add_argument("--expected-companion-revision")
    revision_parser.add_argument("--observed-companion-reference-revision")
    revision_parser.add_argument("--companion-manifest-relpath")
    revision_parser.add_argument("--expected-companion-manifest-sha256")
    revision_parser.add_argument("--require-admitted", action="store_true")

    cost_parser = benchmark_subparsers.add_parser(
        "cost-attribution",
        help="Compute deterministic API cost attribution and KV-cache discount savings.",
    )
    add_subcommand_format(cost_parser)
    cost_parser.add_argument("--model", help="Canonical model id or alias.")
    cost_parser.add_argument(
        "--usage-json",
        help="Optional compact token-usage JSON path, or - for stdin.",
    )
    cost_parser.add_argument("--input-tokens", type=int)
    cost_parser.add_argument("--cache-read-tokens", type=int)
    cost_parser.add_argument("--cache-write-tokens", type=int)
    cost_parser.add_argument("--output-tokens", type=int)
    cost_parser.add_argument(
        "--input-accounting",
        choices=list(INPUT_ACCOUNTING_MODES),
    )
    cost_parser.add_argument(
        "--billing-window",
        choices=list(BILLING_WINDOW_SELECTORS),
    )
    cost_parser.add_argument(
        "--observed-at",
        help="Optional ISO-8601 timestamp with timezone for --billing-window auto.",
    )
    cost_parser.add_argument(
        "--pricing-catalog-json",
        help="Optional benchmark_pricing_catalog_v0 override/extension JSON path.",
    )
    cost_parser.add_argument(
        "--baseline-usage-json",
        help="Optional baseline compact token-usage JSON path for paired comparison.",
    )
    cost_parser.add_argument(
        "--baseline-observed-at",
        help=(
            "Optional baseline ISO-8601 timestamp with timezone for "
            "--billing-window auto when not embedded in --baseline-usage-json."
        ),
    )
    cost_parser.add_argument("--baseline-metric", type=float)
    cost_parser.add_argument("--treatment-metric", type=float)
    direction_group = cost_parser.add_mutually_exclusive_group()
    direction_group.add_argument(
        "--higher-is-better",
        dest="metric_direction",
        action="store_const",
        const="higher",
    )
    direction_group.add_argument(
        "--lower-is-better",
        dest="metric_direction",
        action="store_const",
        const="lower",
    )

    runtime_parser = benchmark_subparsers.add_parser(
        "runtime-observation",
        help="Classify exact-job runtime evidence without trusting ledger occupancy.",
    )
    add_subcommand_format(runtime_parser)
    runtime_parser.add_argument("--admission-active", action="store_true")
    runtime_parser.add_argument(
        "--job-receipt-state",
        choices=[item.value for item in BenchmarkJobReceiptState],
        required=True,
    )
    runtime_parser.add_argument(
        "--runner-owner-state",
        choices=[item.value for item in BenchmarkRunnerOwnerState],
        required=True,
    )
    runtime_parser.add_argument("--terminal-result-present", action="store_true")
    runtime_parser.add_argument("--typed-fatal-runner-error", action="store_true")
    runtime_parser.add_argument("--require-healthy", action="store_true")

    continuity_parser = benchmark_subparsers.add_parser(
        "runtime-continuity",
        help="Require launch and closeout runtime evidence to remain continuous.",
    )
    add_subcommand_format(continuity_parser)
    continuity_parser.add_argument("--launch-runtime-digest", required=True)
    continuity_parser.add_argument("--closeout-runtime-digest", required=True)
    continuity_parser.add_argument("--launch-generation-digest", required=True)
    continuity_parser.add_argument("--closeout-generation-digest", required=True)
    continuity_parser.add_argument(
        "--event-window-state",
        choices=[item.value for item in BenchmarkEventWindowState],
        required=True,
    )
    continuity_parser.add_argument("--require-qualified", action="store_true")

    integrity_parser = benchmark_subparsers.add_parser(
        "integrity-qualification",
        help="Reduce private trajectory and runner attestations to a compact receipt.",
    )
    add_subcommand_format(integrity_parser)
    integrity_parser.add_argument("--trajectory-json", required=True)
    integrity_parser.add_argument("--runtime-attestation-json", required=True)
    integrity_parser.add_argument("--policy-json")
    integrity_parser.add_argument(
        "--restricted-access-adjudication-json",
        help=(
            "Optional compact post-run analyst decision. Suspicion remains "
            "countable unless this confirms disclosure and causal use."
        ),
    )
    integrity_parser.add_argument("--sensitive-value-env", action="append", default=[])
    integrity_parser.add_argument("--require-qualified", action="store_true")

    treatment_continuation_parser = benchmark_subparsers.add_parser(
        "treatment-continuation-receipt",
        help=(
            "Separate treatment control persistence from score and countability."
        ),
    )
    add_subcommand_format(treatment_continuation_parser)
    treatment_continuation_parser.add_argument(
        "--observation-json",
        required=True,
        help="Compact post-run mechanism observation JSON path, or - for stdin.",
    )

    traex_parser = benchmark_subparsers.add_parser(
        "traex-evidence",
        help="Convert private TraeX JSONL to ATIF and a safe route receipt.",
    )
    add_subcommand_format(traex_parser)
    traex_parser.add_argument("--source-jsonl", required=True)
    traex_parser.add_argument(
        "--route-source-jsonl",
        help=(
            "Optional archived TraeX JSONL containing runtime token-count route "
            "events. Stdout JSONL alone normally cannot audit the model route."
        ),
    )
    traex_parser.add_argument("--atif-output", required=True)
    traex_parser.add_argument("--route-receipt-output", required=True)
    traex_parser.add_argument("--requested-model", required=True)
    traex_parser.add_argument("--requested-provider", default="trae")
    traex_parser.add_argument("--require-runtime-route", action="store_true")
    traex_parser.add_argument(
        "--execute",
        action="store_true",
        help="Write the private ATIF and public-safe route receipt.",
    )

    reward_parser = benchmark_subparsers.add_parser(
        "verify-verifier-reward",
        help="Validate a verifier reward.json against the numeric-only contract.",
    )
    add_subcommand_format(reward_parser)
    reward_parser.add_argument("reward_json", help="Path to a verifier reward.json.")
    reward_parser.add_argument("--require-valid", action="store_true")


def _invalid_integrity_input() -> dict[str, object]:
    return {
        "ok": False,
        "schema_version": BENCHMARK_INTEGRITY_QUALIFICATION_SCHEMA_VERSION,
        "classification": "trajectory_audit_input_invalid",
        "integrity_qualified": False,
        "integrity_countable": False,
        "score_claim_eligible": False,
        "score_claim_countable": False,
        "matched_pair_countable": False,
        "benchmark_cheating_detected": False,
        "blockers": ["benchmark_integrity_input_invalid"],
        "public_boundary": {
            "raw_content_recorded": False,
            "input_paths_recorded": False,
            "sensitive_values_recorded": False,
        },
    }


def _render_reward_contract(payload: dict[str, object]) -> str:
    raw_invalid = payload.get("invalid_keys")
    invalid_keys = (
        [str(item) for item in raw_invalid]
        if isinstance(raw_invalid, list)
        else []
    )
    return (
        "# Verifier Reward Contract\n\n"
        f"- Valid: `{payload.get('valid')}`\n"
        f"- Reason: `{payload.get('reason_code')}`\n"
        f"- Entries: `{payload.get('entry_count')}`\n"
        f"- Invalid keys: `{','.join(invalid_keys)}`\n"
    )


def _invalid_source_revision_fence_input(
    *,
    companion_configured: bool = False,
    manifest_configured: bool = False,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "schema_version": BENCHMARK_SOURCE_REVISION_FENCE_SCHEMA_VERSION,
        "admitted": False,
        "reason_code": "source_revision_fence_input_invalid",
        "source_clean": False,
        "local_matches_expected": False,
        "observed_reference_matches_expected": False,
        "source_path_recorded": False,
        "revision_values_recorded": False,
        "network_access_performed": False,
        "write_performed": False,
    }
    if companion_configured:
        payload.update(
            {
                "companion_fence_configured": True,
                "companion_clean": False,
                "companion_local_matches_expected": False,
                "companion_observed_reference_matches_expected": False,
                "companion_manifest_verified": (
                    False if manifest_configured else None
                ),
            }
        )
    return payload


def _invalid_cost_attribution_input(
    reason_code: str = "cost_attribution_input_invalid",
) -> dict[str, object]:
    return {
        "ok": False,
        "schema_version": BENCHMARK_COST_ATTRIBUTION_SCHEMA_VERSION,
        "pricing_catalog_schema_version": BENCHMARK_PRICING_CATALOG_SCHEMA_VERSION,
        "reason_code": reason_code,
        "public_boundary": {
            "pricing_catalog_path_recorded": False,
            "usage_path_recorded": False,
            "network_access_performed": False,
        },
        "write_performed": False,
    }


def _invalid_runtime_continuity_input() -> dict[str, object]:
    return {
        "schema_version": BENCHMARK_RUNTIME_CONTINUITY_SCHEMA_VERSION,
        "classification": BenchmarkRuntimeContinuityClassification.INPUT_INVALID.value,
        "qualified": False,
        "closeout_write_allowed": False,
        "runtime_artifact_matches": False,
        "generation_matches": False,
        "event_window_state": "invalid",
        "event_window_qualified": False,
        "recommended_transition": (
            BenchmarkRuntimeContinuityTransition.REPAIR_CONTINUITY_EVIDENCE.value
        ),
        "public_boundary": {
            "runtime_artifact_digest_recorded": False,
            "generation_digest_recorded": False,
            "event_payload_recorded": False,
            "run_identity_recorded": False,
            "path_recorded": False,
        },
        "write_performed": False,
    }


def _invalid_treatment_continuation_input() -> dict[str, object]:
    return {
        "schema_version": BENCHMARK_TREATMENT_CONTINUATION_RECEIPT_SCHEMA_VERSION,
        "ok": False,
        "classification": "input_invalid",
        "startup_state": "unknown",
        "observation_complete": False,
        "post_start_control_observed": False,
        "post_start_control_event_count": 0,
        "terminal_control_state": "unknown",
        "precommit_validation_state": "unknown",
        "reason_codes": ["treatment_continuation_input_invalid"],
        "score_semantics": {
            "score_countability_unchanged": True,
            "integrity_qualification_unchanged": True,
            "treatment_fidelity_unchanged": True,
            "claim_scope": "post_run_mechanism_analysis_only",
        },
        "public_boundary": {
            "raw_content_recorded": False,
            "path_recorded": False,
            "run_identity_recorded": False,
        },
        "write_performed": False,
    }


def _invalid_traex_evidence_input() -> dict[str, object]:
    return {
        "ok": False,
        "schema_version": TRAE_BENCHMARK_EVIDENCE_SCHEMA_VERSION,
        "source_runtime": "traex",
        "status": "input_invalid",
        "event_count": 0,
        "route_event_count": 0,
        "route_source_bound": False,
        "step_count": 0,
        "tool_call_count": 0,
        "private_atif_written": False,
        "route_receipt_written": False,
        "write_performed": False,
        "model_route": {
            "schema_version": BENCHMARK_MODEL_ROUTE_RECEIPT_SCHEMA_VERSION,
            "runtime": "traex",
            "status": "route_requested_not_runtime_audited",
            "runtime_audited": False,
            "matched": False,
            "observed_route_count": 0,
            "raw_content_recorded": False,
            "input_path_recorded": False,
        },
        "public_boundary": {
            "raw_content_recorded": False,
            "input_path_recorded": False,
            "output_path_recorded": False,
        },
    }


def handle_benchmark_boundary_command(
    args: argparse.Namespace,
    *,
    print_payload: PrintPayload,
    output_format: OutputFormat,
) -> int | None:
    if args.benchmark_command not in BENCHMARK_TOOLKIT_COMMANDS:
        return None

    if args.benchmark_command == "classify-artifacts":
        payload = filter_public_benchmark_artifact_paths(
            args.artifact_paths,
            extra_public_filenames=args.allow_public_filename,
        )
        print_payload(payload, output_format(args), _render_artifact_filter)
        return 0

    if args.benchmark_command == "candidate-source-boundary":
        payload = build_benchmark_candidate_source_boundary(
            args.source_paths,
            extra_public_filenames=args.allow_public_filename,
        )
        print_payload(payload, output_format(args), _render_candidate_boundary)
        return 1 if args.require_clean and not payload.get("clean") else 0

    if args.benchmark_command == "four-arm-contract":
        try:
            spec = _read_json_object(args.spec_json, "--spec-json")
            contract = build_benchmark_four_arm_contract_from_spec(spec)
            payload = (
                contract
                if args.include_prompt_text
                else compact_benchmark_four_arm_contract(contract)
            )
        except (OSError, TypeError, ValueError):
            payload = {
                "schema_version": BENCHMARK_FOUR_ARM_CONTRACT_SCHEMA_VERSION,
                "qualified": False,
                "qualification_scope": BENCHMARK_FOUR_ARM_QUALIFICATION_SCOPE,
                "execution_qualified": False,
                "reason_code": "four_arm_contract_input_invalid",
                "prompt_text_recorded": False,
            }
        print_payload(payload, output_format(args), _render_four_arm_contract)
        return 1 if args.require_qualified and not payload.get("qualified") else 0

    if args.benchmark_command == "source-revision-fence":
        companion_values = args.companion_checkout_values or []
        companion_configured = bool(
            companion_values
            or args.expected_companion_revision is not None
            or args.observed_companion_reference_revision is not None
            or args.companion_manifest_relpath is not None
            or args.expected_companion_manifest_sha256 is not None
        )
        manifest_configured = bool(
            args.companion_manifest_relpath is not None
            or args.expected_companion_manifest_sha256 is not None
        )
        try:
            if len(companion_values) > 1:
                raise BenchmarkSourceRevisionFenceError(
                    "companion_checkout_ambiguous"
                )
            companion_checkout = companion_values[0] if companion_values else None
            fence = inspect_benchmark_source_revision_fence(
                args.source_checkout,
                expected_revision=args.expected_revision,
                observed_reference_revision=args.observed_reference_revision,
                companion_checkout=companion_checkout,
                expected_companion_revision=args.expected_companion_revision,
                observed_companion_reference_revision=(
                    args.observed_companion_reference_revision
                ),
                companion_manifest_relpath=args.companion_manifest_relpath,
                expected_companion_manifest_sha256=(
                    args.expected_companion_manifest_sha256
                ),
            )
            payload = compact_benchmark_source_revision_fence_receipt(fence)
        except BenchmarkSourceRevisionFenceError:
            payload = _invalid_source_revision_fence_input(
                companion_configured=companion_configured,
                manifest_configured=manifest_configured,
            )
        print_payload(payload, output_format(args), _render_source_revision_fence)
        return 1 if args.require_admitted and not payload.get("admitted") else 0

    if args.benchmark_command == "cost-attribution":
        try:
            stdin_sources = [
                path
                for path in (
                    args.usage_json,
                    args.pricing_catalog_json,
                    args.baseline_usage_json,
                )
                if path == "-"
            ]
            if len(stdin_sources) > 1:
                raise BenchmarkCostAttributionError(
                    "stdin_multiple_streams_denied"
                )
            direct_token_flags_present = any(
                val is not None
                for val in (
                    args.input_tokens,
                    args.cache_read_tokens,
                    args.cache_write_tokens,
                    args.output_tokens,
                )
            )
            if args.usage_json is not None and direct_token_flags_present:
                raise BenchmarkCostAttributionError("usage_source_ambiguous")
            usage_obj = (
                _read_json_object(args.usage_json, "--usage-json")
                if args.usage_json is not None
                else None
            )
            catalog_obj = (
                _read_json_object(
                    args.pricing_catalog_json, "--pricing-catalog-json"
                )
                if args.pricing_catalog_json is not None
                else None
            )
            baseline_usage_obj = (
                _read_json_object(
                    args.baseline_usage_json, "--baseline-usage-json"
                )
                if args.baseline_usage_json is not None
                else None
            )
            payload = build_benchmark_cost_attribution(
                model=args.model,
                input_tokens=args.input_tokens,
                cache_read_tokens=(
                    args.cache_read_tokens
                    if args.cache_read_tokens is not None
                    else 0
                ),
                cache_write_tokens=(
                    args.cache_write_tokens
                    if args.cache_write_tokens is not None
                    else 0
                ),
                output_tokens=(
                    args.output_tokens if args.output_tokens is not None else 0
                ),
                usage=usage_obj,
                input_accounting=args.input_accounting,
                billing_window=args.billing_window,
                observed_at=args.observed_at,
                pricing_catalog=catalog_obj,
                baseline_usage=baseline_usage_obj,
                baseline_observed_at=args.baseline_observed_at,
                baseline_metric=args.baseline_metric,
                treatment_metric=args.treatment_metric,
                higher_is_better=args.metric_direction != "lower",
            )
            json.dumps(payload, allow_nan=False)
        except BenchmarkCostAttributionError as exc:
            payload = _invalid_cost_attribution_input(exc.reason_code)
        except (OSError, UnicodeError, TypeError, ValueError):
            payload = _invalid_cost_attribution_input()
        print_payload(payload, output_format(args), _render_cost_attribution)
        return 0 if payload.get("ok") else 1

    if args.benchmark_command == "runtime-observation":
        payload = build_benchmark_runtime_observation(
            admission_active=args.admission_active,
            job_receipt_state=args.job_receipt_state,
            runner_owner_state=args.runner_owner_state,
            terminal_result_present=args.terminal_result_present,
            typed_fatal_runner_error=args.typed_fatal_runner_error,
        )
        print_payload(payload, output_format(args), _render_runtime_observation)
        return 1 if args.require_healthy and not payload.get("healthy_active") else 0

    if args.benchmark_command == "runtime-continuity":
        try:
            payload = build_benchmark_runtime_continuity(
                launch_runtime_digest=args.launch_runtime_digest,
                closeout_runtime_digest=args.closeout_runtime_digest,
                launch_generation_digest=args.launch_generation_digest,
                closeout_generation_digest=args.closeout_generation_digest,
                event_window_state=args.event_window_state,
            )
        except (TypeError, ValueError):
            payload = _invalid_runtime_continuity_input()
        print_payload(payload, output_format(args), _render_runtime_continuity)
        return 1 if args.require_qualified and not payload.get("qualified") else 0

    if args.benchmark_command == "treatment-continuation-receipt":
        try:
            observation = _read_json_object(
                args.observation_json,
                "--observation-json",
            )
            payload = build_benchmark_treatment_continuation_receipt(observation)
        except (OSError, UnicodeError, TypeError, ValueError):
            payload = _invalid_treatment_continuation_input()
        print_payload(payload, output_format(args), _render_treatment_continuation)
        return 0 if payload.get("ok") else 1

    if args.benchmark_command == "verify-verifier-reward":
        if args.reward_json == "-":
            payload = {
                "ok": False,
                "schema_version": REWARD_CONTRACT_SCHEMA_VERSION,
                "valid": False,
                "reason_code": "reward_file_invalid",
                "entry_count": 0,
                "invalid_keys": [],
            }
        else:
            payload = verify_verifier_reward_file(args.reward_json)
        print_payload(payload, output_format(args), _render_reward_contract)
        return 1 if args.require_valid and not payload.get("valid") else 0

    if args.benchmark_command == "traex-evidence":
        try:
            payload = capture_traex_benchmark_evidence(
                source_jsonl=args.source_jsonl,
                atif_output=args.atif_output,
                route_receipt_output=args.route_receipt_output,
                requested_model=args.requested_model,
                requested_provider=args.requested_provider,
                route_source_jsonl=args.route_source_jsonl,
                execute=args.execute,
            )
        except (OSError, RuntimeError, UnicodeError, TypeError, ValueError):
            payload = _invalid_traex_evidence_input()
        print_payload(payload, output_format(args), _render_traex_evidence)
        if not payload.get("ok"):
            return 1
        route = payload.get("model_route")
        route = route if isinstance(route, dict) else {}
        if (
            args.require_runtime_route
            and route.get("status") != "runtime_route_verified"
        ):
            return 1
        return 0

    try:
        stdin_sources = [
            path
            for path in (
                args.trajectory_json,
                args.runtime_attestation_json,
                args.policy_json,
                args.restricted_access_adjudication_json,
            )
            if path == "-"
        ]
        if len(stdin_sources) > 1:
            raise ValueError("multiple stdin streams are not allowed")
        trajectory = _read_json_object(args.trajectory_json, "--trajectory-json")
        attestation = _read_json_object(
            args.runtime_attestation_json,
            "--runtime-attestation-json",
        )
        policy = (
            _read_json_object(args.policy_json, "--policy-json")
            if args.policy_json is not None
            else None
        )
        restricted_access_adjudication = (
            _read_json_object(
                args.restricted_access_adjudication_json,
                "--restricted-access-adjudication-json",
            )
            if args.restricted_access_adjudication_json is not None
            else None
        )
        sensitive_values: list[str] = []
        for env_name in args.sensitive_value_env:
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_name):
                raise ValueError("invalid sensitive value environment name")
            value = os.environ.get(env_name)
            if not value:
                raise ValueError("missing sensitive value environment variable")
            sensitive_values.append(value)
        payload = build_benchmark_integrity_qualification(
            trajectory=trajectory,
            runtime_attestation=attestation,
            policy=policy,
            restricted_access_adjudication=restricted_access_adjudication,
            sensitive_values=sensitive_values,
        )
    except (OSError, UnicodeError, TypeError, ValueError):
        payload = _invalid_integrity_input()
    print_payload(payload, output_format(args), _render_integrity)
    if not payload.get("ok"):
        return 1
    return 1 if args.require_qualified and not payload.get("integrity_qualified") else 0
