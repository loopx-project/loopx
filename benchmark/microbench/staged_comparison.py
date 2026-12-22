"""RFC #11976 Staged A/B/C/D Comparative Evaluator for LoopX Tier-0 Microbench.

Ingests real ``python -m benchmark.microbench.run --tier 0 --format json``
receipts across ordered stages (e.g., Stage A -> B -> C -> D or baseline ->
candidate), enforces suite/scenario comparability and M4 bounded-retrieval hard
ceilings (``420 / 3400 / 8000`` chars, ``rejection_rate == 1.0``), computes
adjacent and cumulative wire-byte, prompt-token, tool-call, and wall-time
deltas, and emits public-safe JSON/Markdown scorecards.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sys
from typing import Any, Mapping, Sequence


STAGED_COMPARISON_SCHEMA_VERSION = "benchmark_microbench_staged_comparison_v0"
M4_HARD_CAP_HIT_CHARS = 420
M4_HARD_CAP_SEARCH_TOTAL_CHARS = 3400
M4_HARD_CAP_SLICE_CHARS = 8000
DEFAULT_MAX_WALL_REGRESSION_RATIO = 1.5
DEFAULT_MIN_WALL_DELTA_SECONDS = 0.5

_SAFE_STAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")


def _require_safe_stage_id(value: str) -> str:
    stripped = value.strip()
    if not _SAFE_STAGE_RE.fullmatch(stripped):
        raise ValueError(f"Invalid stage_id: {value!r}")
    return stripped


def _as_opt_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _as_opt_float(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    return None


def _as_map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _pct_change(base_val: int | float | None, head_val: int | float | None) -> float | None:
    if base_val is None or head_val is None or base_val == 0:
        return None
    return ((head_val - base_val) / abs(base_val)) * 100.0


@dataclass(frozen=True)
class ScenarioStageMetrics:
    scenario_id: str
    passed: bool
    behavior_preserved: bool
    head_wire_bytes: int | None
    head_prompt_tokens: int | None
    head_tool_calls: int | None
    head_round_trips: int | None
    internal_delta_wire_bytes: int | None
    internal_delta_prompt_tokens: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "passed": self.passed,
            "behavior_preserved": self.behavior_preserved,
            "head_wire_bytes": self.head_wire_bytes,
            "head_prompt_tokens": self.head_prompt_tokens,
            "head_tool_calls": self.head_tool_calls,
            "head_round_trips": self.head_round_trips,
            "internal_delta_wire_bytes": self.internal_delta_wire_bytes,
            "internal_delta_prompt_tokens": self.internal_delta_prompt_tokens,
        }


@dataclass(frozen=True)
class M4GateMetrics:
    passed: bool
    max_hit_chars: int | None
    max_search_total_chars: int | None
    max_slice_chars: int | None
    rejection_rate: float | None
    disabled_ok: bool
    preview_ok: bool

    @property
    def caps_within_limits(self) -> bool:
        if not self.passed or not self.disabled_ok or not self.preview_ok:
            return False
        if self.rejection_rate is None or self.rejection_rate < 1.0:
            return False
        if self.max_hit_chars is None or self.max_hit_chars > M4_HARD_CAP_HIT_CHARS:
            return False
        if self.max_search_total_chars is None or self.max_search_total_chars > M4_HARD_CAP_SEARCH_TOTAL_CHARS:
            return False
        if self.max_slice_chars is None or self.max_slice_chars > M4_HARD_CAP_SLICE_CHARS:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "caps_within_limits": self.caps_within_limits,
            "max_hit_chars": self.max_hit_chars,
            "max_search_total_chars": self.max_search_total_chars,
            "max_slice_chars": self.max_slice_chars,
            "rejection_rate": self.rejection_rate,
            "disabled_ok": self.disabled_ok,
            "preview_ok": self.preview_ok,
        }


@dataclass(frozen=True)
class StageSnapshot:
    stage_id: str
    head_commit: str | None
    context_delivery_mode: str | None
    passed: bool
    wall_seconds: float | None
    scenarios: tuple[ScenarioStageMetrics, ...]
    m4_gate: M4GateMetrics | None

    @property
    def total_head_wire_bytes(self) -> int:
        return sum(s.head_wire_bytes for s in self.scenarios if s.head_wire_bytes is not None)

    @property
    def total_head_prompt_tokens(self) -> int:
        return sum(s.head_prompt_tokens for s in self.scenarios if s.head_prompt_tokens is not None)

    @property
    def total_head_tool_calls(self) -> int:
        return sum(s.head_tool_calls for s in self.scenarios if s.head_tool_calls is not None)

    @property
    def all_scenarios_passed(self) -> bool:
        return all(s.passed and s.behavior_preserved for s in self.scenarios)

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage_id": self.stage_id,
            "head_commit": self.head_commit,
            "context_delivery_mode": self.context_delivery_mode,
            "passed": self.passed,
            "all_scenarios_passed": self.all_scenarios_passed,
            "wall_seconds": None if self.wall_seconds is None else round(self.wall_seconds, 4),
            "total_head_wire_bytes": self.total_head_wire_bytes,
            "total_head_prompt_tokens": self.total_head_prompt_tokens,
            "total_head_tool_calls": self.total_head_tool_calls,
            "scenarios": [s.to_dict() for s in self.scenarios],
            "m4_gate": None if self.m4_gate is None else self.m4_gate.to_dict(),
        }


@dataclass(frozen=True)
class ScenarioTransitionDelta:
    scenario_id: str
    delta_wire_bytes: int | None
    pct_wire_bytes: float | None
    delta_prompt_tokens: int | None
    pct_prompt_tokens: float | None
    delta_tool_calls: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario_id": self.scenario_id,
            "delta_wire_bytes": self.delta_wire_bytes,
            "pct_wire_bytes": None if self.pct_wire_bytes is None else round(self.pct_wire_bytes, 2),
            "delta_prompt_tokens": self.delta_prompt_tokens,
            "pct_prompt_tokens": None if self.pct_prompt_tokens is None else round(self.pct_prompt_tokens, 2),
            "delta_tool_calls": self.delta_tool_calls,
        }


@dataclass(frozen=True)
class StageTransitionDelta:
    from_stage: str
    to_stage: str
    delta_total_wire_bytes: int
    pct_total_wire_bytes: float | None
    delta_total_prompt_tokens: int
    pct_total_prompt_tokens: float | None
    delta_total_tool_calls: int
    delta_wall_seconds: float | None
    wall_ratio: float | None
    scenario_deltas: tuple[ScenarioTransitionDelta, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_stage": self.from_stage,
            "to_stage": self.to_stage,
            "delta_total_wire_bytes": self.delta_total_wire_bytes,
            "pct_total_wire_bytes": (
                None if self.pct_total_wire_bytes is None else round(self.pct_total_wire_bytes, 2)
            ),
            "delta_total_prompt_tokens": self.delta_total_prompt_tokens,
            "pct_total_prompt_tokens": (
                None if self.pct_total_prompt_tokens is None else round(self.pct_total_prompt_tokens, 2)
            ),
            "delta_total_tool_calls": self.delta_total_tool_calls,
            "delta_wall_seconds": (
                None if self.delta_wall_seconds is None else round(self.delta_wall_seconds, 4)
            ),
            "wall_ratio": None if self.wall_ratio is None else round(self.wall_ratio, 4),
            "scenario_deltas": [s.to_dict() for s in self.scenario_deltas],
        }


@dataclass(frozen=True)
class StagedComparisonReport:
    schema_version: str
    stage_ids: tuple[str, ...]
    scenario_ids: tuple[str, ...]
    stages: tuple[StageSnapshot, ...]
    transitions: tuple[StageTransitionDelta, ...]
    cumulative: StageTransitionDelta
    improvement_signals: tuple[str, ...]
    regression_flags: tuple[str, ...]
    verdict: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "stage_ids": list(self.stage_ids),
            "scenario_ids": list(self.scenario_ids),
            "verdict": self.verdict,
            "improvement_signals": list(self.improvement_signals),
            "regression_flags": list(self.regression_flags),
            "cumulative": self.cumulative.to_dict(),
            "transitions": [t.to_dict() for t in self.transitions],
            "stages": [s.to_dict() for s in self.stages],
        }


def parse_stage_snapshot(stage_id: str, payload: Mapping[str, Any]) -> StageSnapshot:
    """Parse a real benchmark.microbench.run Tier-0 JSON payload into a StageSnapshot."""
    clean_stage = _require_safe_stage_id(stage_id)
    if not isinstance(payload, Mapping):
        raise ValueError(f"Stage {clean_stage} payload must be a JSON object")

    tier0 = payload.get("tier0") if isinstance(payload.get("tier0"), Mapping) else payload
    if not isinstance(tier0, Mapping):
        raise ValueError(f"Stage {clean_stage} missing tier0 mapping")

    raw_scenarios = tier0.get("scenarios")
    if not isinstance(raw_scenarios, list) or not raw_scenarios:
        raise ValueError(f"Stage {clean_stage} must contain a non-empty 'scenarios' list")

    parsed_scenarios: list[ScenarioStageMetrics] = []
    seen_ids: set[str] = set()
    for entry in raw_scenarios:
        if not isinstance(entry, Mapping):
            raise ValueError(f"Stage {clean_stage} scenario entry must be an object")
        sid = str(entry.get("scenario_id") or "").strip()
        if not sid:
            raise ValueError(f"Stage {clean_stage} scenario missing scenario_id")
        if sid in seen_ids:
            raise ValueError(f"Stage {clean_stage} contains duplicate scenario_id: {sid}")
        seen_ids.add(sid)

        passed = bool(entry.get("passed"))
        comparison = _as_map(entry.get("comparison"))
        behavior_preserved = bool(comparison.get("behavior_preserved", passed))
        deltas = _as_map(comparison.get("deltas"))
        head = _as_map(entry.get("head"))
        eff = _as_map(head.get("efficiency"))

        parsed_scenarios.append(
            ScenarioStageMetrics(
                scenario_id=sid,
                passed=passed,
                behavior_preserved=behavior_preserved,
                head_wire_bytes=_as_opt_int(eff.get("wire_bytes")),
                head_prompt_tokens=_as_opt_int(eff.get("prompt_tokens")),
                head_tool_calls=_as_opt_int(eff.get("tool_calls")),
                head_round_trips=_as_opt_int(eff.get("round_trips")),
                internal_delta_wire_bytes=_as_opt_int(deltas.get("wire_bytes")),
                internal_delta_prompt_tokens=_as_opt_int(deltas.get("prompt_tokens")),
            )
        )

    m4_gate: M4GateMetrics | None = None
    raw_m4 = tier0.get("m4_tier0_gate")
    if isinstance(raw_m4, Mapping):
        caps = _as_map(raw_m4.get("observed_caps"))
        boundary = _as_map(raw_m4.get("boundary"))
        m4_gate = M4GateMetrics(
            passed=bool(raw_m4.get("passed")),
            max_hit_chars=_as_opt_int(caps.get("max_hit_chars")),
            max_search_total_chars=_as_opt_int(caps.get("max_search_total_chars")),
            max_slice_chars=_as_opt_int(caps.get("max_slice_chars")),
            rejection_rate=_as_opt_float(boundary.get("rejection_rate")),
            disabled_ok=bool(boundary.get("disabled_ok")),
            preview_ok=bool(boundary.get("preview_ok")),
        )

    head_commit_raw = tier0.get("head_commit")
    head_commit = str(head_commit_raw).strip() if isinstance(head_commit_raw, str) and head_commit_raw.strip() else None
    mode_raw = tier0.get("context_delivery_mode") or payload.get("context_delivery_mode")
    mode = str(mode_raw).strip() if isinstance(mode_raw, str) and mode_raw.strip() else None

    return StageSnapshot(
        stage_id=clean_stage,
        head_commit=head_commit,
        context_delivery_mode=mode,
        passed=bool(tier0.get("passed")) and bool(payload.get("passed", True)),
        wall_seconds=_as_opt_float(tier0.get("wall_seconds")),
        scenarios=tuple(sorted(parsed_scenarios, key=lambda item: item.scenario_id)),
        m4_gate=m4_gate,
    )


def _compute_transition(prev: StageSnapshot, curr: StageSnapshot) -> StageTransitionDelta:
    prev_map = {s.scenario_id: s for s in prev.scenarios}
    curr_map = {s.scenario_id: s for s in curr.scenarios}
    scenario_deltas: list[ScenarioTransitionDelta] = []
    for sid in sorted(prev_map):
        ps = prev_map[sid]
        cs = curr_map[sid]
        d_wire = (
            (cs.head_wire_bytes - ps.head_wire_bytes)
            if (ps.head_wire_bytes is not None and cs.head_wire_bytes is not None)
            else None
        )
        d_tok = (
            (cs.head_prompt_tokens - ps.head_prompt_tokens)
            if (ps.head_prompt_tokens is not None and cs.head_prompt_tokens is not None)
            else None
        )
        d_tools = (
            (cs.head_tool_calls - ps.head_tool_calls)
            if (ps.head_tool_calls is not None and cs.head_tool_calls is not None)
            else None
        )
        scenario_deltas.append(
            ScenarioTransitionDelta(
                scenario_id=sid,
                delta_wire_bytes=d_wire,
                pct_wire_bytes=_pct_change(ps.head_wire_bytes, cs.head_wire_bytes),
                delta_prompt_tokens=d_tok,
                pct_prompt_tokens=_pct_change(ps.head_prompt_tokens, cs.head_prompt_tokens),
                delta_tool_calls=d_tools,
            )
        )

    delta_wire_total = curr.total_head_wire_bytes - prev.total_head_wire_bytes
    delta_tok_total = curr.total_head_prompt_tokens - prev.total_head_prompt_tokens
    delta_tools_total = curr.total_head_tool_calls - prev.total_head_tool_calls

    delta_wall: float | None = None
    wall_ratio: float | None = None
    if prev.wall_seconds is not None and curr.wall_seconds is not None:
        delta_wall = curr.wall_seconds - prev.wall_seconds
        if prev.wall_seconds > 0.0:
            wall_ratio = curr.wall_seconds / prev.wall_seconds

    return StageTransitionDelta(
        from_stage=prev.stage_id,
        to_stage=curr.stage_id,
        delta_total_wire_bytes=delta_wire_total,
        pct_total_wire_bytes=_pct_change(prev.total_head_wire_bytes, curr.total_head_wire_bytes),
        delta_total_prompt_tokens=delta_tok_total,
        pct_total_prompt_tokens=_pct_change(prev.total_head_prompt_tokens, curr.total_head_prompt_tokens),
        delta_total_tool_calls=delta_tools_total,
        delta_wall_seconds=delta_wall,
        wall_ratio=wall_ratio,
        scenario_deltas=tuple(scenario_deltas),
    )


def compare_staged_microbench(
    stages: Sequence[StageSnapshot],
    *,
    max_wall_regression_ratio: float = DEFAULT_MAX_WALL_REGRESSION_RATIO,
    min_wall_delta_seconds: float = DEFAULT_MIN_WALL_DELTA_SECONDS,
    max_wire_bytes_regression_pct: float = 0.0,
    max_prompt_tokens_regression_pct: float = 0.0,
) -> StagedComparisonReport:
    """Compare >=2 ordered Tier-0 microbench stages with fail-closed comparability & regression gates."""
    if len(stages) < 2:
        raise ValueError("Staged comparison requires at least 2 ordered StageSnapshots")
    seen_stages: set[str] = set()
    for stage in stages:
        if stage.stage_id in seen_stages:
            raise ValueError(f"Duplicate stage_id in staged comparison: {stage.stage_id}")
        seen_stages.add(stage.stage_id)

    baseline_scenarios = tuple(s.scenario_id for s in stages[0].scenarios)
    for stage in stages[1:]:
        current_scenarios = tuple(s.scenario_id for s in stage.scenarios)
        if current_scenarios != baseline_scenarios:
            raise ValueError(
                f"Scenario set mismatch between {stages[0].stage_id} ({list(baseline_scenarios)}) "
                f"and {stage.stage_id} ({list(current_scenarios)})"
            )

    transitions = tuple(
        _compute_transition(stages[i], stages[i + 1]) for i in range(len(stages) - 1)
    )
    cumulative = _compute_transition(stages[0], stages[-1])

    regressions: list[str] = []
    for stage in stages:
        if not stage.passed or not stage.all_scenarios_passed:
            regressions.append(f"stage_failed:{stage.stage_id}")
        if stage.m4_gate is not None and not stage.m4_gate.caps_within_limits:
            regressions.append(f"m4_cap_violated:{stage.stage_id}")

    for tr in transitions:
        if tr.pct_total_wire_bytes is not None and tr.pct_total_wire_bytes > max_wire_bytes_regression_pct:
            regressions.append(f"wire_bytes_regressed:{tr.from_stage}->{tr.to_stage}")
        if (
            tr.pct_total_prompt_tokens is not None
            and tr.pct_total_prompt_tokens > max_prompt_tokens_regression_pct
        ):
            regressions.append(f"prompt_tokens_regressed:{tr.from_stage}->{tr.to_stage}")
        if (
            tr.wall_ratio is not None
            and tr.delta_wall_seconds is not None
            and tr.wall_ratio > max_wall_regression_ratio
            and tr.delta_wall_seconds > min_wall_delta_seconds
        ):
            regressions.append(f"wall_latency_regressed:{tr.from_stage}->{tr.to_stage}")

    improvements: list[str] = []
    if cumulative.delta_total_wire_bytes < 0:
        improvements.append("cumulative_wire_bytes_reduced")
    if cumulative.delta_total_prompt_tokens < 0:
        improvements.append("cumulative_prompt_tokens_reduced")
    if cumulative.delta_total_tool_calls < 0:
        improvements.append("cumulative_tool_calls_reduced")
    if cumulative.delta_wall_seconds is not None and cumulative.delta_wall_seconds < -min_wall_delta_seconds:
        improvements.append("cumulative_wall_seconds_reduced")

    if regressions and improvements:
        verdict = "mixed"
    elif regressions:
        verdict = "regressed"
    elif improvements:
        verdict = "improved"
    else:
        verdict = "neutral"

    return StagedComparisonReport(
        schema_version=STAGED_COMPARISON_SCHEMA_VERSION,
        stage_ids=tuple(s.stage_id for s in stages),
        scenario_ids=baseline_scenarios,
        stages=tuple(stages),
        transitions=transitions,
        cumulative=cumulative,
        improvement_signals=tuple(improvements),
        regression_flags=tuple(regressions),
        verdict=verdict,
    )


def _fmt_pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:+.2f}%"


def render_staged_comparison_markdown(report: StagedComparisonReport) -> str:
    cum = report.cumulative
    lines = [
        "# RFC #11976 Staged Microbench Comparison",
        "",
        f"- Schema: `{report.schema_version}`",
        f"- Stages: `{' -> '.join(report.stage_ids)}`",
        f"- Verdict: `{report.verdict}`",
        f"- Cumulative wire bytes delta: `{cum.delta_total_wire_bytes:+d}` ({_fmt_pct(cum.pct_total_wire_bytes)})",
        f"- Cumulative prompt tokens delta: `{cum.delta_total_prompt_tokens:+d}` ({_fmt_pct(cum.pct_total_prompt_tokens)})",
        f"- Improvements: `{', '.join(report.improvement_signals) or 'none'}`",
        f"- Regressions: `{', '.join(report.regression_flags) or 'none'}`",
        "",
        "## Stage Snapshots",
        "",
        "| Stage | Passed | Wire Bytes | Prompt Tokens | Tool Calls | Wall (s) | M4 Caps OK |",
        "| --- | --- | ---: | ---: | ---: | ---: | --- |",
    ]
    for stage in report.stages:
        wall_text = "n/a" if stage.wall_seconds is None else f"{stage.wall_seconds:.2f}"
        m4_text = "n/a" if stage.m4_gate is None else str(stage.m4_gate.caps_within_limits)
        lines.append(
            f"| `{stage.stage_id}` | `{stage.passed and stage.all_scenarios_passed}` | "
            f"{stage.total_head_wire_bytes} | {stage.total_head_prompt_tokens} | "
            f"{stage.total_head_tool_calls} | {wall_text} | `{m4_text}` |"
        )

    lines.extend(
        [
            "",
            "## Adjacent Transitions",
            "",
            "| Transition | Wire Bytes Delta | Wire % | Prompt Tokens Delta | Tokens % | Tool Calls Delta | Wall Ratio |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for tr in report.transitions:
        ratio_text = "n/a" if tr.wall_ratio is None else f"{tr.wall_ratio:.2f}x"
        lines.append(
            f"| `{tr.from_stage} -> {tr.to_stage}` | {tr.delta_total_wire_bytes:+d} | "
            f"{_fmt_pct(tr.pct_total_wire_bytes)} | {tr.delta_total_prompt_tokens:+d} | "
            f"{_fmt_pct(tr.pct_total_prompt_tokens)} | {tr.delta_total_tool_calls:+d} | {ratio_text} |"
        )
    return "\n".join(lines).rstrip() + "\n"


def _parse_stage_arg(spec: str) -> tuple[str, Path]:
    if "=" not in spec:
        raise ValueError(f"--stage must have format <stage_id>=<path>; got {spec!r}")
    stage_id, raw_path = spec.split("=", 1)
    return _require_safe_stage_id(stage_id), Path(raw_path)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compare ordered RFC #11976 Tier-0 microbench receipts (e.g. Stage A/B/C/D).",
    )
    parser.add_argument(
        "--stage",
        dest="stages",
        action="append",
        required=True,
        help="Ordered stage receipt in format <stage_id>=<json_path> (provide at least 2).",
    )
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit non-zero (2) if any regression flag is detected.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    snapshots: list[StageSnapshot] = []
    for raw_spec in args.stages:
        stage_id, path = _parse_stage_arg(raw_spec)
        payload = json.loads(path.read_text(encoding="utf-8"))
        snapshots.append(parse_stage_snapshot(stage_id, payload))

    report = compare_staged_microbench(snapshots)
    if args.format == "markdown":
        sys.stdout.write(render_staged_comparison_markdown(report))
    else:
        sys.stdout.write(json.dumps(report.to_dict(), indent=2, sort_keys=True) + "\n")
    if args.fail_on_regression and report.regression_flags:
        return 2
    return 0


__all__ = [
    "DEFAULT_MAX_WALL_REGRESSION_RATIO",
    "DEFAULT_MIN_WALL_DELTA_SECONDS",
    "M4_HARD_CAP_HIT_CHARS",
    "M4_HARD_CAP_SEARCH_TOTAL_CHARS",
    "M4_HARD_CAP_SLICE_CHARS",
    "STAGED_COMPARISON_SCHEMA_VERSION",
    "M4GateMetrics",
    "ScenarioStageMetrics",
    "ScenarioTransitionDelta",
    "StageSnapshot",
    "StageTransitionDelta",
    "StagedComparisonReport",
    "compare_staged_microbench",
    "main",
    "parse_stage_snapshot",
    "render_staged_comparison_markdown",
]


if __name__ == "__main__":
    raise SystemExit(main())
