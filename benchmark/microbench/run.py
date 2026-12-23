"""CLI entrypoint for Tier-0 deterministic differential & Tier-1 dual-model microbench."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any

from .m4_session_retrieval import (
    M4_MAX_HIT_CHARS,
    M4_MAX_READ_SLICE_CHARS,
    M4_MAX_SEARCH_TOTAL_CHARS,
    M4_SCENARIO_IDS,
    normalize_m4_scenario_id,
)
from .m5_goal_frontier_vision import (
    M5_SCENARIO_IDS,
    normalize_m5_scenario_id,
)
from .metrics import assert_public_safe_payload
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


def _normalize_scenario_arg(raw: str) -> str:
    return normalize_m5_scenario_id(normalize_m4_scenario_id(raw))


def render_microbench_markdown(payload: dict[str, Any]) -> str:
    """Render concise Behavior Constraint x Efficiency table without leaking private details."""
    tier0 = payload.get("tier0")
    has_ext = isinstance(tier0, dict) and ("m4_tier0_gate" in tier0 or "m5_tier0_gate" in tier0)
    lines = ["## LoopX Microbenchmark" if has_ext else "## Dual-Model Microbenchmark (M1/M2/M3)", ""]
    if isinstance(tier0, dict):
        raw_base = str(tier0["base_ref"])
        short_base = raw_base[:12] if len(raw_base) == 40 else raw_base
        lines.append(
            f"- **Tier-0 Deterministic Differential:** `passed={tier0['passed']}` "
            f"(`wall={tier0['wall_seconds']}s`, `base={short_base}`)"
        )
        if any("comparison" in row for row in tier0.get("scenarios", [])):
            lines.extend([
                "",
                "| Scenario | Scope | Behavior Preserved | Wire Bytes Delta | Prompt Tokens Delta |",
                "|---|---|---:|---:|---:|",
            ])
        for row in tier0.get("scenarios", []):
            if "comparison" not in row:
                continue
            cmp = row["comparison"]
            d = cmp["deltas"]
            attr = row.get("source_attribution") if isinstance(row.get("source_attribution"), dict) else {}
            scope_lbl = str(attr.get("comparison_kind") or "unspecified")
            lines.append(
                f"| `{row['scenario_id']}` | `{scope_lbl}` | `{cmp['behavior_preserved']}` | "
                f"`{d.get('wire_bytes')}` | `{d.get('prompt_tokens')}` |"
            )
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
        m5_gate = tier0.get("m5_tier0_gate")
        if isinstance(m5_gate, dict):
            backends = m5_gate.get("backends", {})
            lines.append(
                f"- **M5 Goal/Frontier/Vision P0 Baseline:** `passed={m5_gate['passed']}` "
                f"(`wall={m5_gate.get('wall_seconds')}s`, "
                f"`sqlite={backends.get('sqlite')}`, `file={backends.get('file_state')}`, "
                f"`postgresql={backends.get('postgresql')}`)"
            )
            for scenario in m5_gate.get("scenarios", []):
                status_tag = "PASS" if scenario.get("passed") else f"FAIL ({', '.join(scenario.get('violations') or [])})"
                lines.append(f"- `{scenario['scenario_id']}` · `{status_tag}`")
            lines.append("")

    tier1 = payload.get("tier1")
    if "m4_live_replay" in payload:
        lines.append("- M4 live replay is unavailable. Run `--tier 0 --suite m4` for provider checks.")
    if "m5_live_replay" in payload:
        lines.append("- M5 live replay is unavailable. Run `--tier 0 --suite m5` for deterministic P0 baseline checks.")
    if isinstance(tier1, dict) and tier1.get("passed") is not None:
        lines.append(
            f"- **Tier-1 Dual-Model Suite:** `passed={tier1['passed']}` "
            f"(`wall={tier1['wall_seconds']}s`)"
        )
        lines.extend(
            [
                "",
                "| Scenario | Model | Scope | Base Pass | Head Pass | Base Peak Ctx | Head Peak Ctx | Peak Ctx Delta | Window / Ratio / Kind | Wire Delta | Prompt Tok Delta | Comp Tok Delta | Wall Delta(s) |",
                "|---|---|---|---|---:|---:|---:|---:|---|---:|---:|---:|---:|",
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
                f"`{d.get('wire_bytes')}` | `{d.get('prompt_tokens')}` | "
                f"`{d.get('completion_tokens')}` | `{d.get('wall_seconds')}` |"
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
        help="0 = <15s deterministic differential, 1 = bounded 1-3m dual-model, both = Tier-0 + Tier-1.",
    )
    parser.add_argument(
        "--suite",
        choices=("m1_m3", "m4", "m5", "all"),
        default="m1_m3",
        help="Scenario suite: m1_m3 (default core invariants), m4 (Workbench session retrieval), m5 (Goal/Frontier/Vision P0 baseline), or all.",
    )
    parser.add_argument(
        "--scenario",
        action="append",
        type=_normalize_scenario_arg,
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
    args = _parser().parse_args(argv)
    if args.scenario:
        selected_scenarios: tuple[str, ...] = tuple(args.scenario)
    elif args.suite == "m4":
        selected_scenarios = M4_SCENARIO_IDS
    elif args.suite == "m5":
        selected_scenarios = M5_SCENARIO_IDS
    elif args.suite == "all":
        selected_scenarios = ALL_MICROBENCH_SCENARIO_IDS
    else:
        selected_scenarios = MICROBENCH_SCENARIO_IDS
    report: dict[str, Any] = {
        "schema_version": "loopx_microbench_suite_run_v0",
        "passed": True,
        "suite": args.suite,
        "context_delivery_mode": args.context_delivery,
    }
    if args.tier in {"0", "both"}:
        tier0 = run_tier0_differential(
            scenarios=selected_scenarios,
            base_ref=args.base_ref,
            main_ref=args.main_ref,
            include_cli_output_differential=args.include_cli_output_differential,
            context_delivery=args.context_delivery,
        )
        report["tier0"] = tier0
        report["passed"] = report["passed"] and bool(tier0["passed"])

    if args.tier in {"1", "both"}:
        if any(s in M4_SCENARIO_IDS for s in selected_scenarios):
            report["m4_live_replay"] = "unimplemented"
            report["passed"] = False
        if any(s in M5_SCENARIO_IDS for s in selected_scenarios):
            report["m5_live_replay"] = "unimplemented"
            report["passed"] = False
        tier1_scenarios = tuple(s for s in selected_scenarios if s in MICROBENCH_SCENARIO_IDS)
        if not tier1_scenarios:
            report["tier1"] = {
                "schema_version": "loopx_microbench_receipt_v0",
                "tier": "tier1_dual_model",
                "skipped": True,
                "reason": "tier0_only_suite_selected",
                "passed": None,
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
                main_ref=args.main_ref,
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
    rendered = render_microbench_markdown(report) if args.format == "markdown" else json_payload
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    if args.output_json is not None:
        assert_public_safe_payload(report, label="microbench_output_json")
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json_payload + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
