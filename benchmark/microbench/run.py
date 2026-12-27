"""CLI entrypoint for Tier-0 deterministic differential & Tier-1 dual-model microbench."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any

from .m4_live_replay import DEFAULT_M4_LIVE_CODEX_MODEL, run_m4_live_pilot
from .m4_session_retrieval import (
    M4_MAX_HIT_CHARS,
    M4_MAX_READ_SLICE_CHARS,
    M4_MAX_SEARCH_TOTAL_CHARS,
    M4_SCENARIO_IDS,
    normalize_m4_scenario_id,
)
from .m5_goal_frontier_vision import M5_IDS
from .m6_discovery import M6_IDS
from .metrics import CONTEXT_PROTOCOL, assert_public_safe_payload
from .models import (
    DEFAULT_ARK_FLASH_MODEL,
    DEFAULT_CODEX_MODEL,
    CodexGptMicrobenchRunner,
    DeepSeekArkMicrobenchRunner,
    MicrobenchModelRunner,
    require_positive_finite_float,
)
from .scenarios import MICROBENCH_SCENARIO_IDS
from .tier0 import ALL_MICROBENCH_SCENARIO_IDS, run_tier0_differential
from .tier1 import run_tier1_dual_model_suite


def render_microbench_markdown(payload: dict[str, Any]) -> str:
    """Render concise Behavior Constraint x Efficiency table without leaking private details."""
    tier0 = payload.get("tier0")
    extended = isinstance(tier0, dict) and any(r["scenario_id"] in (*M4_SCENARIO_IDS, *M5_IDS, *M6_IDS) for r in tier0["scenarios"])
    lines = ["## LoopX Microbenchmark" if extended else "## Dual-Model Microbenchmark (M1/M2/M3)", ""]
    if isinstance(tier0, dict):
        raw_base = str(tier0["base_ref"])
        short_base = raw_base[:12] if len(raw_base) == 40 else raw_base
        lines.append(
            f"- **Tier-0 Deterministic Differential:** `passed={tier0['passed']}` "
            f"(`wall={tier0['wall_seconds']}s`, `base={short_base}`)"
        )
        measured = [r for r in tier0["scenarios"] if "head" in r]
        if measured:
            lines.extend([
                "", "Offline context replay · input tokens only · no provider usage", "",
                "| Scenario | Behavior | Peak (base → head) | Cumulative (base → head) | Head requests |",
                "|---|---|---:|---:|---|",
            ])
        for row in measured:
            base = row.get("base", {}).get("efficiency", {})
            head = row["head"]["efficiency"]
            samples = head.get("per_turn_context_tokens") or []
            lines.append(
                f"| `{row['scenario_id']}` | {row['passed']} | "
                f"{base.get('peak_context_tokens', '—')} → {head.get('peak_context_tokens')} | "
                f"{base.get('replay_input_tokens', '—')} → {head.get('replay_input_tokens')} | "
                f"{', '.join(map(str, samples)) or 'unknown'} |"
            )
        lines.append("")
        for row in measured:
            if row["scenario_id"] in M5_IDS:
                lines.append(f"- {row['scenario_id']} · next `{row['next_action']}` · "
                             f"unexpected wakes {row['spurious_wakes']}/{row['quiet_checks']}")
        lines.append("")
        m4_gate = tier0.get("m4_tier0_gate")
        if isinstance(m4_gate, dict):
            caps = m4_gate.get("observed_caps", {})
            bnd = m4_gate.get("boundary", {})
            idle = m4_gate["prompt_probe"]["gated_idle_byte_identical_to_off"]
            lines.append(f"- Provider only · gated idle parity `{idle if idle is not None else 'unverified'}` · no model outcomes")
            lines.append(
                f"- **M4 Session Retrieval (Workbench TS Engine):** `passed={m4_gate['passed']}` "
                f"(`scope_rejection={bnd.get('rejection_rate')}`, "
                f"`max_hit={caps.get('max_hit_chars')}/{M4_MAX_HIT_CHARS}`, "
                f"`max_search={caps.get('max_search_total_chars')}/{M4_MAX_SEARCH_TOTAL_CHARS}`, "
                f"`max_slice={caps.get('max_slice_chars')}/{M4_MAX_READ_SLICE_CHARS}`)"
            )
            for pair in m4_gate["public_handoff_pairs"]:
                lines.append(
                    f"- `{pair['family']}` · evidence check `{pair['with_evidence_passed']}` "
                    f"· removal control `{pair['control_passed']}`"
                )
            for scenario in m4_gate["scenarios"]:
                if scenario["violations"]:
                    lines.append(f"- `{scenario['scenario_id']}` failed {', '.join(scenario['violations'])}")
            lines.append("")

    tier1 = payload.get("tier1")
    if "m6_live_replay" in payload:
        lines.append("- M6 uses the separate interactive discovery study. This run contains no M6 model result.")
    if "m5_live_replay" in payload:
        lines.append("- M5 requires Tier-0. Live replay is unavailable.")
    if payload.get("m4_live_replay") == "unimplemented":
        lines.append("- M4 live replay requires `--live`. Run `--tier 0 --suite m4` for deterministic provider checks.")
    if isinstance(tier1, dict) and not tier1.get("skipped") and tier1.get("passed") is not None:
        lines.append(
            f"- **Tier-1 Dual-Model Suite:** `passed={tier1['passed']}` "
            f"(`wall={tier1['wall_seconds']}s`)"
        )
        lines.extend(
            [
                "",
                "| Scenario | Model | Scope | Base Pass | Head Pass | Base Peak Ctx | Head Peak Ctx | Peak Ctx Delta | Window / Ratio / Kind | Input (base → head) | Uncached input Δ | Output Δ | Total (base → head) | Total Δ |",
                "|---|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|---:|",
            ]
        )
        for row in tier1.get("results", []):
            cmp = row["comparison"]
            d = cmp["deltas"]
            attr = row.get("source_attribution") if isinstance(row.get("source_attribution"), dict) else {}
            scope_lbl = str(attr.get("comparison_kind") or "unspecified")
            base_eff = row["base"].get("efficiency", {})
            head_eff = row["head"].get("efficiency", {})
            base_peak = base_eff.get("peak_context_tokens")
            head_peak = head_eff.get("peak_context_tokens")
            win = head_eff.get("effective_context_window") or base_eff.get("effective_context_window")
            ratio = head_eff.get("peak_window_ratio")
            kind = str(head_eff.get("occupancy_measurement_kind") or base_eff.get("occupancy_measurement_kind") or "unknown")
            win_str = f"{win or 'n/a'} / {ratio if ratio is not None else 'n/a'} / {kind}"
            lines.append(
                f"| `{row['scenario_id']}` | `{row['model_id']}` | `{scope_lbl}` | "
                f"`{row['base']['behavior_constraint']['passed']} ({row['base']['status']})` | "
                f"`{row['head']['behavior_constraint']['passed']} ({row['head']['status']})` | "
                f"`{base_peak}` | `{head_peak}` | `{d.get('peak_context_tokens')}` | `{win_str}` | "
                f"{base_eff.get('prompt_tokens')} → {head_eff.get('prompt_tokens')} | "
                f"{d.get('uncached_input_tokens')} | {d.get('completion_tokens')} | "
                f"{base_eff.get('total_tokens')} → {head_eff.get('total_tokens')} | {d.get('total_tokens')} |"
            )
        lines.append("")
    m4_live = payload.get("m4_tier1_live")
    if isinstance(m4_live, dict) and not m4_live.get("skipped"):
        lines.extend(
            [
                f"- **M4 Stage 1B Live Replay (`model={m4_live['model_id']}`, `pairs={m4_live['pair_count']}`, `wall={m4_live['wall_seconds']}s`):**",
                "",
                "No probe counts main trials without an accepted probe. History + probe + pass requires a nonempty "
                "history read, an accepted probe, no repeated dead end and a verified pass across all main trials. "
                "Co-occurrence does not establish adoption.",
                "",
                "| Arm | Pass Rate | Uptake Rate | No probe | History + probe + pass (ITT) | Dead-End Rate | Harmful Adoption | Uncached Tok | Total Tok | Sentinel OK |",
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
            ]
        )
        for arm_id, row in m4_live.get("arms", {}).items():
            lines.append(
                f"| `{arm_id}` | `{row['pass_rate']}` | `{row['uptake_rate']}` | "
                f"`{row.get('no_probe_count', 'n/a')}` | `{row.get('history_probe_pass_without_repeat_rate_itt', 'n/a')}` | "
                f"`{row['repeated_dead_end_rate']}` | `{row['harmful_adoption_rate']}` | "
                f"`{row['uncached_input_tokens_sum']}` | `{row['total_tokens_sum']}` | `{row['sentinel_passed']}` |"
            )
        lines.append("")
    return "\n".join(lines)


def _positive_finite_float(raw: str) -> float:
    try:
        return require_positive_finite_float(raw, label="timeout")
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run LoopX Dual-Model Behavior Constraint x Efficiency Microbenchmark (M1/M2/M3)."
    )
    parser.add_argument(
        "--tier",
        choices=("0", "1", "both"),
        default="0",
        help="0 = offline deterministic differential, 1 = bounded 1-3m dual-model, both = Tier-0 + Tier-1.",
    )
    parser.add_argument(
        "--suite",
        choices=("m1_m3", "m4", "m5", "m6", "all"),
        default="m1_m3",
        help="Scenario suite: m1_m3 (default core invariants), m4 (Workbench session retrieval), m5 (Vision reentry), m6 (repair discovery), or all.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        type=normalize_m4_scenario_id,
        choices=ALL_MICROBENCH_SCENARIO_IDS,
        default=None,
        help="Filter specific scenario(s). Overrides --suite when provided.",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="Optional Git base ref for Base checkout materialization (defaults to matched local contrast).",
    )
    parser.add_argument("--main-ref", default="origin/main")
    parser.add_argument(
        "--pin-exact-base-ref",
        action="store_true",
        help="Compare strictly against --base-ref without promoting ancestors to --main-ref (use for release tags like v2.4.5).",
    )
    parser.add_argument(
        "--include-cli-output-differential",
        action="store_true",
        help="Also execute examples/control_plane/cli-output-base-head-differential-smoke.py in Tier-0.",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Required to invoke live external models in Tier-1.",
    )
    parser.add_argument(
        "--models",
        default="codex,ark",
        help="Comma-separated Tier-1 models to include: codex,ark.",
    )
    parser.add_argument("--codex-model", default=DEFAULT_CODEX_MODEL)
    parser.add_argument("--ark-model", default=DEFAULT_ARK_FLASH_MODEL)
    parser.add_argument("--codex-auth-json", type=Path, default=None)
    parser.add_argument(
        "--context-delivery",
        choices=("auto", "off", "on"),
        default="auto",
        help="M1 context-delivery mode: auto = Base off vs Head on; off/on = pin both arms to same setting.",
    )
    parser.add_argument("--m4-permuted-comparison", action="store_true", help="Live M4 only: pair A0 with bounded automatic history on seed-530 candidate permutations")
    parser.add_argument(
        "--m4-pair-limit",
        type=int,
        default=24,
        help="Number of paired M4 decision points to replay in Tier-1 live runs (default: 24 = 12 M4a + 12 M4b).",
    )
    parser.add_argument("--max-total-seconds", type=_positive_finite_float, default=180.0)
    parser.add_argument("--per-call-timeout-seconds", type=_positive_finite_float, default=45.0)
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to write public-safe JSON receipt regardless of stdout --format.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.m4_pair_limit < 1:
        parser.error("--m4-pair-limit must be positive")
    if args.pin_exact_base_ref and not args.base_ref:
        parser.error("--pin-exact-base-ref requires --base-ref")
    effective_main_ref = args.base_ref if args.pin_exact_base_ref else args.main_ref
    if args.scenario:
        selected_scenarios: tuple[str, ...] = tuple(args.scenario)
    elif args.suite == "m4":
        selected_scenarios = M4_SCENARIO_IDS
    elif args.suite == "m5":
        selected_scenarios = M5_IDS
    elif args.suite == "m6":
        selected_scenarios = M6_IDS
    elif args.suite == "all":
        selected_scenarios = ALL_MICROBENCH_SCENARIO_IDS
    else:
        selected_scenarios = MICROBENCH_SCENARIO_IDS
    report: dict[str, Any] = {
        "schema_version": "loopx_microbench_suite_run_v0",
        "context_protocol": CONTEXT_PROTOCOL,
        "passed": True,
        "suite": "custom" if args.scenario and args.suite in ("all", "m6") else args.suite,
        "context_delivery_mode": args.context_delivery,
    }
    if args.tier in {"0", "both"}:
        tier0 = run_tier0_differential(
            scenarios=selected_scenarios,
            base_ref=args.base_ref,
            main_ref=effective_main_ref,
            include_cli_output_differential=args.include_cli_output_differential,
            context_delivery=args.context_delivery,
        )
        report["tier0"] = tier0
        report["passed"] = report["passed"] and bool(tier0["passed"])

    if args.tier in {"1", "both"}:
        if any(s in M6_IDS for s in selected_scenarios):
            report["m6_live_replay"] = "use_separate_discovery_study"
            report["passed"] = False
        if any(s in M5_IDS for s in selected_scenarios):
            report["m5_live_replay"] = "unimplemented"
            report["passed"] = False
        tier1_scenarios = tuple(s for s in selected_scenarios if s in MICROBENCH_SCENARIO_IDS)
        m4_selected = tuple(s for s in selected_scenarios if s in M4_SCENARIO_IDS)
        if m4_selected:
            if not args.live:
                report["m4_live_replay"] = "unimplemented"
                report["passed"] = False
                report["m4_tier1_live"] = {
                    "schema_version": "loopx_m4_live_stage1b_pilot_v0",
                    "skipped": True,
                    "reason": "live_opt_in_required",
                }
            else:
                m4_model = DEFAULT_M4_LIVE_CODEX_MODEL if args.codex_model == DEFAULT_CODEX_MODEL else args.codex_model
                report["m4_tier1_live"] = run_m4_live_pilot(
                    pair_limit=args.m4_pair_limit,
                    **({"permuted_comparison": True, "max_parallel": 1} if args.m4_permuted_comparison else {}),
                    scenarios=m4_selected,
                    model_id=m4_model,
                    per_trial_timeout_seconds=args.per_call_timeout_seconds,
                )
                report["passed"] = report["passed"] and report["m4_tier1_live"]["passed"]
        if not tier1_scenarios:
            report["tier1"] = {
                "schema_version": "loopx_microbench_receipt_v0",
                "tier": "tier1_dual_model",
                "skipped": True,
                "reason": "m6_separate_study" if "m6_live_replay" in report else "m5_live_replay_unimplemented" if "m5_live_replay" in report else "m4_only_suite_selected" if args.live else "m4_live_replay_unimplemented",
                "passed": report["passed"] if args.live and m4_selected else None,
            }
        elif not args.live:
            report["tier1"] = {
                "schema_version": "loopx_microbench_receipt_v0",
                "tier": "tier1_dual_model",
                "skipped": True,
                "reason": "live_opt_in_required",
                "passed": True,
            }
        else:
            selected_models = {item.strip().lower() for item in args.models.split(",") if item.strip()}
            unknown_models = sorted(selected_models - {"codex", "ark"})
            if unknown_models:
                raise SystemExit(f"Unsupported --models entries: {', '.join(unknown_models)}")
            runners: list[MicrobenchModelRunner] = []
            if "codex" in selected_models:
                runners.append(
                    CodexGptMicrobenchRunner(
                        model=args.codex_model,
                        auth_json_path=args.codex_auth_json,
                    )
                )
            if "ark" in selected_models:
                runners.append(DeepSeekArkMicrobenchRunner(model=args.ark_model))
            tier1 = run_tier1_dual_model_suite(
                runners=runners,
                scenarios=tier1_scenarios,
                base_ref=args.base_ref,
                main_ref=effective_main_ref,
                codex_model=args.codex_model,
                ark_model=args.ark_model,
                codex_auth_json_path=args.codex_auth_json,
                max_total_seconds=args.max_total_seconds,
                per_call_timeout_seconds=args.per_call_timeout_seconds,
                context_delivery=args.context_delivery,
            )
            report["tier1"] = tier1
            report["passed"] = report["passed"] and bool(tier1["passed"])

    assert_public_safe_payload(report, label="microbench_suite_report")
    json_payload = json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
    if args.output_json is not None:
        assert_public_safe_payload(report, label="microbench_output_json")
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json_payload + "\n", encoding="utf-8")
    rendered = render_microbench_markdown(report) if args.format == "markdown" else json_payload
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
