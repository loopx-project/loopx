"""Tests for streaming Codex rollout cost, prompt-cache, active-clock, and 3D overhead analysis."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from benchmark.runtime.rollout_cost_overhead import (
    SCHEMA_VERSION,
    analyze_rollout_file,
    analyze_rollout_lines,
    is_control_plane_tool_call,
    render_rollout_cost_markdown,
    to_experiment_board_effort,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _jsonl(records: list[dict[str, object]]) -> list[str]:
    return [json.dumps(item) + "\n" for item in records]


def _synthetic_rollout_records(*, heavy_control_plane: bool = False) -> list[dict[str, object]]:
    records: list[dict[str, object]] = [
        {
            "type": "session_meta",
            "timestamp": "2026-12-22T00:00:00.000Z",
            "payload": {
                "model_provider": "openai",
                "cli_version": "0.162.1",
                "history_mode": "paginated",
                "memory_mode": "disabled",
                "cwd": "/var/sandbox/example-workspace",
                "creator_user_id": "user-should-never-appear",
            },
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:00:01.000Z",
            "payload": {
                "type": "task_started",
                "turn_id": "turn-1",
                "model_context_window": 400000,
            },
        },
        {
            "type": "turn_context",
            "timestamp": "2026-12-22T00:00:02.000Z",
            "payload": {"model": "gpt-pro-test", "effort": "xhigh"},
        },
        {
            "type": "token_usage_record",
            "timestamp": "2026-12-22T00:00:10.000Z",
            "payload": {
                "usage": {
                    "input_tokens": 20000,
                    "cached_input_tokens": 16000,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 500,
                    "reasoning_output_tokens": 300,
                    "total_tokens": 20500,
                },
                "thread_token_usage": {
                    "input_tokens": 20000,
                    "cached_input_tokens": 16000,
                    "cache_write_input_tokens": 0,
                    "output_tokens": 500,
                    "reasoning_output_tokens": 300,
                    "total_tokens": 20500,
                },
            },
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:00:11.000Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "model_context_window": 400000,
                    "last_token_usage": {"input_tokens": 20000, "cached_input_tokens": 16000, "output_tokens": 500},
                    "total_token_usage": {"input_tokens": 20000, "cached_input_tokens": 16000, "output_tokens": 500},
                },
                "rate_limits": {"plan_type": "promax", "primary": {"used_percent": 12.0}},
            },
        },
    ]

    # Add 20 solver calls and either 0 or 3 control-plane calls to test <5% vs >=5%
    second = 15
    for idx in range(20):
        call_id = f"solver_{idx}"
        records.append(
            {
                "type": "response_item",
                "timestamp": f"2026-12-22T00:01:{second % 60:02d}.000Z" if idx < 4 else f"2026-12-22T00:{2 + idx // 4:02d}:{(idx % 4) * 10:02d}.000Z",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": call_id,
                    "name": "exec",
                    "input": f"python3 solver_kernel.py --iter {idx} --repo /home/workspace/loopx",
                },
            }
        )
        records.append(
            {
                "type": "response_item",
                "timestamp": f"2026-12-22T00:01:{(second + 2) % 60:02d}.000Z" if idx < 4 else f"2026-12-22T00:{2 + idx // 4:02d}:{(idx % 4) * 10 + 2:02d}.000Z",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": call_id,
                    "output": [
                        {"type": "input_text", "text": "Script completed\nWall time 2.0 seconds\nOutput:\n"},
                        {"type": "input_text", "text": "x" * 200},
                    ],
                },
            }
        )
        second += 10

    if heavy_control_plane:
        for cp_idx in range(3):
            cp_id = f"cp_{cp_idx}"
            records.append(
                {
                    "type": "response_item",
                    "timestamp": f"2026-12-22T00:08:{cp_idx * 10:02d}.000Z",
                    "payload": {
                        "type": "custom_tool_call",
                        "call_id": cp_id,
                        "name": "exec",
                        "input": f"loopx quota context-read --select /task_context #{cp_idx}",
                    },
                }
            )
            records.append(
                {
                    "type": "response_item",
                    "timestamp": f"2026-12-22T00:08:{cp_idx * 10 + 8:02d}.000Z",
                    "payload": {
                        "type": "custom_tool_call_output",
                        "call_id": cp_id,
                        "output": [
                            {"type": "input_text", "text": "Script completed\nWall time 15.0 seconds\nOutput:\n"},
                            {"type": "input_text", "text": "c" * 1000},
                        ],
                    },
                }
            )
    else:
        # 1 tiny control-plane call out of 21 -> 4.76% tool overhead, <5% context & wall
        records.append(
            {
                "type": "response_item",
                "timestamp": "2026-12-22T00:08:00.000Z",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": "cp_0",
                    "name": "exec",
                    "input": "loopx status --format json",
                },
            }
        )
        records.append(
            {
                "type": "response_item",
                "timestamp": "2026-12-22T00:08:01.000Z",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "cp_0",
                    "output": [
                        {"type": "input_text", "text": "Script completed\nWall time 0.5 seconds\nOutput:\n"},
                        {"type": "input_text", "text": "ok"},
                    ],
                },
            }
        )

    # Simulate a 600s intra-turn retry/quota-wait stall (must be excluded from active compute!)
    records.append(
        {
            "type": "compacted",
            "timestamp": "2026-12-22T00:18:01.000Z",
            "payload": {
                "window_number": 1,
                "latest_token_usage_record": {"usage": {"input_tokens": 320000}},
            },
        }
    )
    records.append(
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:18:11.000Z",
            "payload": {
                "type": "task_complete",
                "turn_id": "turn-1",
                "duration_ms": 1090000,
                "time_to_first_token_ms": 4200,
            },
        }
    )
    # Inter-turn pause of 120s (also excluded from active compute!)
    records.append(
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:20:11.000Z",
            "payload": {"type": "task_started", "turn_id": "turn-2"},
        }
    )
    records.append(
        {
            "type": "token_usage_record",
            "timestamp": "2026-12-22T00:20:21.000Z",
            "payload": {
                "usage": {
                    "input_tokens": 80000,
                    "cached_input_tokens": 74000,
                    "cache_write_input_tokens": 1000,
                    "output_tokens": 1500,
                    "reasoning_output_tokens": 900,
                    "total_tokens": 81500,
                },
                "thread_token_usage": {
                    "input_tokens": 100000,
                    "cached_input_tokens": 90000,
                    "cache_write_input_tokens": 1000,
                    "output_tokens": 2000,
                    "reasoning_output_tokens": 1200,
                    "total_tokens": 102000,
                },
            },
        }
    )
    records.append(
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:20:31.000Z",
            "payload": {
                "type": "task_complete",
                "turn_id": "turn-2",
                "duration_ms": 20000,
                "time_to_first_token_ms": 3800,
            },
        }
    )
    return records


def test_control_plane_classifier_avoids_repo_path_false_positives() -> None:
    assert is_control_plane_tool_call("exec", "loopx status --format json") is True
    assert is_control_plane_tool_call("exec", "cd work && /opt/bin/loopx-context session x timeline") is True
    assert is_control_plane_tool_call("exec", "python3 -m loopx.cli status") is True
    assert is_control_plane_tool_call("mcp__loopx_board", "{}") is True
    # Ordinary solver command inside a path containing "loopx" must NOT be classified as control-plane
    assert is_control_plane_tool_call("exec", "python3 /home/workspace/loopx/solver.py") is False
    assert is_control_plane_tool_call("exec", "pytest tests/test_kernel.py") is False


def test_streaming_analysis_accounts_cache_active_clock_and_under_5pct_overhead() -> None:
    report = analyze_rollout_lines(
        _jsonl(_synthetic_rollout_records(heavy_control_plane=False)),
        rollout_label="/var/sandbox/runs/vliw-1098.jsonl",
        active_gap_threshold_seconds=300.0,
    )
    assert report["schema_version"] == SCHEMA_VERSION
    # Host directory must be stripped from rollout_label
    assert report["rollout_label"] == "vliw-1098.jsonl"
    assert report["integrity"]["parse_clean"] is True
    assert report["session_metadata"]["billing_usd"] == "unknown"
    assert report["token_and_cache"]["usage_source"] == "token_usage_record"
    assert report["token_and_cache"]["input_tokens"] == 100000
    assert report["token_and_cache"]["cached_input_tokens"] == 90000
    assert report["token_and_cache"]["uncached_input_tokens"] == 10000
    assert report["token_and_cache"]["prompt_cache_hit_ratio"] == 0.9
    assert report["token_and_cache"]["peak_context_tokens"] == 320000
    assert report["token_and_cache"]["peak_context_utilization_ratio"] == 0.8
    assert report["token_and_cache"]["compaction_event_count"] == 1

    # Active clock must exclude both the 600s intra-turn idle gap and the 120s inter-turn gap
    clk = report["active_clock"]
    assert clk["excluded_idle_gap_seconds"] == 600.0
    assert clk["excluded_inter_turn_gap_seconds"] == 120.0
    assert clk["excluded_non_active_seconds"] == 720.0
    assert clk["active_compute_seconds"] == 511.0
    assert clk["raw_wall_span_seconds"] == 1231.0
    assert clk["meets_eight_hour_slot_floor"] is False
    assert clk["avg_time_to_first_token_ms"] == 4000.0

    # 3D control-plane overhead under 5%
    ovh = report["control_plane_overhead"]
    assert ovh["total_tool_calls"] == 21
    assert ovh["control_plane_tool_calls"] == 1
    assert ovh["under_limit"] is True
    assert ovh["exceeded_dimensions"] == []
    assert ovh["control_plane_tool_overhead_ratio"] < 0.05
    assert ovh["control_plane_context_overhead_ratio"] < 0.05
    assert ovh["control_plane_wall_overhead_ratio"] < 0.05

    # Public-safety audit on JSON + Markdown output
    rendered_json = json.dumps(report, ensure_ascii=False)
    rendered_md = render_rollout_cost_markdown(report)
    assert "example-workspace" not in rendered_json
    assert "user-should-never-appear" not in rendered_json
    assert classify_private_text(rendered_json, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(rendered_md, categories=TEXT_OWNER_CATEGORIES) is None


def test_overhead_violation_and_cli_exit_code_2(tmp_path: Path) -> None:
    rollout = tmp_path / "heavy_cp_rollout.jsonl"
    rollout.write_text("".join(_jsonl(_synthetic_rollout_records(heavy_control_plane=True))), encoding="utf-8")

    report = analyze_rollout_file(rollout, active_gap_threshold_seconds=300.0)
    ovh = report["control_plane_overhead"]
    assert ovh["under_limit"] is False
    assert set(ovh["exceeded_dimensions"]) == {"tool", "context", "wall"}

    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.rollout_cost_overhead",
            "--rollout",
            str(rollout),
            "--fail-on-overhead-exceeded",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 2
    parsed = json.loads(proc.stdout)
    assert parsed["control_plane_overhead"]["under_limit"] is False


def test_token_count_fallback_and_unmeasured_dimensions_preserve_none() -> None:
    records: list[dict[str, object]] = [
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T01:00:00.000Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "model_context_window": 256000,
                    "last_token_usage": {
                        "input_tokens": 10000,
                        "cached_input_tokens": 5000,
                        "output_tokens": 250,
                    },
                    "total_token_usage": {
                        "input_tokens": 10000,
                        "cached_input_tokens": 5000,
                        "output_tokens": 250,
                        "total_tokens": 10250,
                    },
                },
            },
        },
        # Duplicate token_count snapshot should be deduplicated
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T01:00:05.000Z",
            "payload": {
                "type": "token_count",
                "info": {
                    "model_context_window": 256000,
                    "last_token_usage": {
                        "input_tokens": 10000,
                        "cached_input_tokens": 5000,
                        "output_tokens": 250,
                    },
                    "total_token_usage": {
                        "input_tokens": 10000,
                        "cached_input_tokens": 5000,
                        "output_tokens": 250,
                        "total_tokens": 10250,
                    },
                },
            },
        },
    ]
    report = analyze_rollout_lines(_jsonl(records))
    assert report["token_and_cache"]["usage_source"] == "event_msg:token_count"
    assert report["token_and_cache"]["request_count"] == 1
    assert report["token_and_cache"]["prompt_cache_hit_ratio"] == 0.5
    # Zero tool calls => ratios and under_limit must stay None (never fabricate pass)
    ovh = report["control_plane_overhead"]
    assert ovh["control_plane_tool_overhead_ratio"] is None
    assert ovh["control_plane_context_overhead_ratio"] is None
    assert ovh["control_plane_wall_overhead_ratio"] is None
    assert ovh["under_limit"] is None


def test_malformed_jsonl_fails_closed_when_requested(tmp_path: Path) -> None:
    bad = tmp_path / "malformed.jsonl"
    bad.write_text("{not-json}\n" + json.dumps({"type": "session_meta", "payload": {}}) + "\n", encoding="utf-8")
    report = analyze_rollout_file(bad)
    assert report["integrity"]["malformed_line_count"] == 1
    assert report["integrity"]["parse_clean"] is False

    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.rollout_cost_overhead",
            "--rollout",
            str(bad),
            "--fail-on-malformed",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 2


def test_partial_3d_overhead_fails_closed_and_still_fails_on_exceeded() -> None:
    # Build tool calls without timestamps so wall overhead cannot be measured (None),
    # while tool and context dimensions ARE measured.
    base_records: list[dict[str, object]] = []
    for idx in range(25):
        base_records.append(
            {
                "type": "response_item",
                "payload": {"type": "custom_tool_call", "call_id": f"s_{idx}", "name": "exec", "input": "python3 solve.py"},
            }
        )
        base_records.append(
            {
                "type": "response_item",
                "payload": {"type": "custom_tool_call_output", "call_id": f"s_{idx}", "output": "x" * 200},
            }
        )
    # 1 tiny CP call (tool=1/26=3.8%, context < 5%, wall=None) -> MUST NOT certify under_limit=True!
    partial_under = list(base_records) + [
        {
            "type": "response_item",
            "payload": {"type": "custom_tool_call", "call_id": "cp_small", "name": "exec", "input": "loopx status"},
        },
        {
            "type": "response_item",
            "payload": {"type": "custom_tool_call_output", "call_id": "cp_small", "output": "ok"},
        },
    ]
    rep_partial = analyze_rollout_lines(_jsonl(partial_under))
    ovh_p = rep_partial["control_plane_overhead"]
    assert ovh_p["control_plane_wall_overhead_ratio"] is None
    assert ovh_p["missing_dimensions"] == ["wall"]
    assert ovh_p["exceeded_dimensions"] == []
    assert ovh_p["under_limit"] is None
    assert "INCOMPLETE (missing: wall)" in render_rollout_cost_markdown(rep_partial)

    # Even with wall=None, a >=5% context violation MUST fail closed as under_limit=False!
    partial_over = list(base_records) + [
        {
            "type": "response_item",
            "payload": {"type": "custom_tool_call", "call_id": "cp_big", "name": "exec", "input": "loopx quota context-read"},
        },
        {
            "type": "response_item",
            "payload": {"type": "custom_tool_call_output", "call_id": "cp_big", "output": "c" * 2000},
        },
    ]
    rep_over = analyze_rollout_lines(_jsonl(partial_over))
    ovh_o = rep_over["control_plane_overhead"]
    assert ovh_o["missing_dimensions"] == ["wall"]
    assert ovh_o["exceeded_dimensions"] == ["context"]
    assert ovh_o["under_limit"] is False


def test_to_experiment_board_effort_preserves_invariants_and_omits_unknown_billing() -> None:
    report = analyze_rollout_lines(_jsonl(_synthetic_rollout_records(heavy_control_plane=False)))
    effort = to_experiment_board_effort(report)
    assert effort["duration_ms"] >= effort["active_compute_ms"] + effort["excluded_non_active_ms"]
    assert effort["active_compute_ms"] == 511_000
    assert effort["excluded_non_active_ms"] == 720_000
    assert effort["token_count"] == 102_000
    assert "estimated_cost_usd" not in effort
    assert effort["control_plane_wall_overhead_ratio"] < 0.05
    assert effort["control_plane_context_overhead_ratio"] < 0.05
    assert effort["control_plane_tool_overhead_ratio"] < 0.05

    # Missing dimensions must stay omitted rather than coerced to 0.0.
    empty_report = analyze_rollout_lines(_jsonl([{"type": "session_meta", "timestamp": "2026-12-22T00:00:00Z", "payload": {}}]))
    empty_effort = to_experiment_board_effort(empty_report)
    assert "control_plane_wall_overhead_ratio" not in empty_effort
    assert "control_plane_context_overhead_ratio" not in empty_effort
    assert "control_plane_tool_overhead_ratio" not in empty_effort
    assert "token_count" not in empty_effort


def test_turn_aborted_stops_active_clock_across_inter_turn_wait() -> None:
    from datetime import datetime, timedelta, timezone

    base = datetime(2026, 12, 22, 0, 0, 0, tzinfo=timezone.utc)

    def _iso(sec: int) -> str:
        return (base + timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

    def _build_timeline(*, first_turn_end_type: str, inter_turn_gap_s: int) -> list[dict[str, object]]:
        recs: list[dict[str, object]] = [
            {"type": "event_msg", "timestamp": _iso(0), "payload": {"type": "task_started", "turn_id": "t1"}},
            {"type": "event_msg", "timestamp": _iso(10), "payload": {"type": first_turn_end_type, "turn_id": "t1"}},
        ]
        t2_start = 10 + inter_turn_gap_s
        recs.append({"type": "event_msg", "timestamp": _iso(t2_start), "payload": {"type": "task_started", "turn_id": "t2"}})
        # Emit intra-turn heartbeats every 240s (<300s idle threshold) across 28,700s of active compute.
        offset = 240
        while offset < 28700:
            recs.append(
                {
                    "type": "response_item",
                    "timestamp": _iso(t2_start + offset),
                    "payload": {"type": "message", "text": "step"},
                }
            )
            offset += 240
        recs.append(
            {
                "type": "event_msg",
                "timestamp": _iso(t2_start + 28700),
                "payload": {"type": "task_complete", "turn_id": "t2"},
            }
        )
        return recs

    rep_complete = analyze_rollout_lines(
        _jsonl(_build_timeline(first_turn_end_type="task_complete", inter_turn_gap_s=120)),
        active_gap_threshold_seconds=300.0,
    )
    rep_aborted = analyze_rollout_lines(
        _jsonl(_build_timeline(first_turn_end_type="turn_aborted", inter_turn_gap_s=120)),
        active_gap_threshold_seconds=300.0,
    )
    rep_zero_gap = analyze_rollout_lines(
        _jsonl(_build_timeline(first_turn_end_type="turn_aborted", inter_turn_gap_s=0)),
        active_gap_threshold_seconds=300.0,
    )

    for rep in (rep_complete, rep_aborted, rep_zero_gap):
        assert rep["active_clock"]["active_compute_seconds"] == 28710.0
        assert rep["active_clock"]["meets_eight_hour_slot_floor"] is False

    assert rep_complete["active_clock"]["excluded_inter_turn_gap_seconds"] == 120.0
    assert rep_complete["active_clock"]["turn_complete_count"] == 2
    assert rep_complete["active_clock"]["turn_aborted_count"] == 0

    assert rep_aborted["active_clock"]["excluded_inter_turn_gap_seconds"] == 120.0
    assert rep_aborted["active_clock"]["turn_complete_count"] == 1
    assert rep_aborted["active_clock"]["turn_aborted_count"] == 1

    assert rep_zero_gap["active_clock"]["excluded_inter_turn_gap_seconds"] == 0.0
    assert rep_zero_gap["active_clock"]["turn_complete_count"] == 1
    assert rep_zero_gap["active_clock"]["turn_aborted_count"] == 1


def test_unmeasured_control_plane_tool_wall_keeps_wall_dimension_missing() -> None:
    # 20 timed solver calls + 1 control-plane call whose output is missing (unmeasured wall time).
    # Solver timings MUST NOT cause wall overhead to read 0.0 / under_limit=True.
    records = _synthetic_rollout_records(heavy_control_plane=False)
    without_cp_output = [
        rec
        for rec in records
        if not (
            rec.get("type") == "response_item"
            and isinstance(rec.get("payload"), dict)
            and rec["payload"].get("type") == "custom_tool_call_output"
            and rec["payload"].get("call_id") == "cp_0"
        )
    ]
    rep = analyze_rollout_lines(_jsonl(without_cp_output), active_gap_threshold_seconds=300.0)
    ovh = rep["control_plane_overhead"]
    assert ovh["total_tool_calls"] == 21
    assert ovh["control_plane_tool_calls"] == 1
    assert ovh["control_plane_wall_overhead_ratio"] is None
    assert ovh["missing_dimensions"] == ["wall"]
    assert ovh["exceeded_dimensions"] == []
    assert ovh["under_limit"] is None

    # When another measured dimension exceeds 5% (tool=2/22=9.09%), under_limit MUST still fail closed (False).
    extra_cp = list(without_cp_output) + [
        {
            "type": "response_item",
            "timestamp": "2026-12-22T00:20:25.000Z",
            "payload": {
                "type": "custom_tool_call",
                "call_id": "call_cp_extra",
                "name": "exec",
                "input": "loopx status",
            },
        }
    ]
    rep_over = analyze_rollout_lines(_jsonl(extra_cp), active_gap_threshold_seconds=300.0)
    ovh_over = rep_over["control_plane_overhead"]
    assert ovh_over["control_plane_wall_overhead_ratio"] is None
    assert ovh_over["missing_dimensions"] == ["wall"]
    assert "tool" in ovh_over["exceeded_dimensions"]
    assert ovh_over["under_limit"] is False


def test_quoted_loopx_command_is_detected_without_misclassifying_quoted_semicolons(
    tmp_path: Path,
) -> None:
    # 1. Quoting the leading executable ("loopx" / 'loopx' / "/usr/local/bin/loopx")
    # in the heavy_control_plane trajectory MUST still be attributed identically and exit 2.
    records = _synthetic_rollout_records(heavy_control_plane=True)
    quoted_records: list[dict[str, object]] = []
    cp_rewritten = 0
    for rec in records:
        copied = json.loads(json.dumps(rec))
        payload = copied.get("payload")
        if (
            copied.get("type") == "response_item"
            and isinstance(payload, dict)
            and payload.get("type") == "custom_tool_call"
            and isinstance(payload.get("input"), str)
            and payload["input"].startswith("loopx ")
        ):
            payload["input"] = '"loopx" ' + payload["input"][len("loopx ") :]
            cp_rewritten += 1
        quoted_records.append(copied)
    assert cp_rewritten == 3

    rollout_path = tmp_path / "quoted_heavy.jsonl"
    rollout_path.write_text("\n".join(_jsonl(quoted_records)) + "\n", encoding="utf-8")

    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.rollout_cost_overhead",
            "--rollout",
            str(rollout_path),
            "--fail-on-overhead-exceeded",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 2
    rep = json.loads(proc.stdout)
    ovh = rep["control_plane_overhead"]
    assert ovh["control_plane_tool_calls"] == 3
    assert ovh["control_plane_tool_overhead_ratio"] > 0.05
    assert ovh["control_plane_wall_overhead_ratio"] > 0.05
    assert ovh["under_limit"] is False

    # 2. Direct unit checks: quoted executables & wrappers match, while semicolons inside quotes DO NOT.
    assert is_control_plane_tool_call("exec", '"loopx" status') is True
    assert is_control_plane_tool_call("exec", "'/opt/bin/loopx-context' read") is True
    assert is_control_plane_tool_call("exec", 'env FOO=1 "timeout" 10 "loopx" status') is True
    assert is_control_plane_tool_call("exec", '"uv" run --extra test "loopx" status') is True
    assert is_control_plane_tool_call("exec", '"python3" -m "loopx.cli" status') is True
    assert is_control_plane_tool_call("exec", 'echo "ok"; "loopx" status') is True
    assert is_control_plane_tool_call("exec", 'echo "foo; loopx status"') is False
    assert is_control_plane_tool_call("exec", "python3 -c 'print(\"x; loopx status\")'") is False
    assert is_control_plane_tool_call("exec", 'grep "; loopx" notes.txt') is False


def test_shell_comment_preserves_newline_boundary_for_following_loopx_command(
    tmp_path: Path,
) -> None:
    # 1. Prepending `echo ready # note\n` before each of the 3 loopx commands in
    # heavy_control_plane MUST keep all 3 attributed and exit 2 on --fail-on-overhead-exceeded.
    records = _synthetic_rollout_records(heavy_control_plane=True)
    commented_records: list[dict[str, object]] = []
    cp_rewritten = 0
    for rec in records:
        copied = json.loads(json.dumps(rec))
        payload = copied.get("payload")
        if (
            copied.get("type") == "response_item"
            and isinstance(payload, dict)
            and payload.get("type") == "custom_tool_call"
            and isinstance(payload.get("input"), str)
            and payload["input"].startswith("loopx ")
        ):
            payload["input"] = "echo ready # note\n" + payload["input"]
            cp_rewritten += 1
        commented_records.append(copied)
    assert cp_rewritten == 3

    rollout_path = tmp_path / "comment_heavy.jsonl"
    rollout_path.write_text("\n".join(_jsonl(commented_records)) + "\n", encoding="utf-8")

    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.rollout_cost_overhead",
            "--rollout",
            str(rollout_path),
            "--fail-on-overhead-exceeded",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 2
    rep = json.loads(proc.stdout)
    ovh = rep["control_plane_overhead"]
    assert ovh["control_plane_tool_calls"] == 3
    assert ovh["control_plane_tool_overhead_ratio"] > 0.05
    assert ovh["control_plane_wall_overhead_ratio"] > 0.05
    assert ovh["under_limit"] is False

    # 2. Comment text itself remains ignored, and quoted `# ... \nloopx` stays quoted (not a command).
    assert is_control_plane_tool_call("exec", "echo ready # note\nloopx status") is True
    assert is_control_plane_tool_call("exec", "# header comment\nloopx status") is True
    assert is_control_plane_tool_call("exec", "echo ready # loopx status\npython3 solve.py") is False
    assert is_control_plane_tool_call("exec", 'echo "ready # note\nloopx status"') is False
    assert is_control_plane_tool_call("exec", "echo 'ready # note\nloopx status'") is False


def test_non_finite_and_boolean_parameters_and_floats_fail_closed() -> None:
    sample_lines = _jsonl(_synthetic_rollout_records(heavy_control_plane=False))

    # Non-finite or boolean gap threshold / overhead limit / min active seconds MUST raise ValueError.
    for bad_gap in (float("nan"), float("inf"), float("-inf"), True, False, 0.0, -1.0):
        with pytest.raises(ValueError, match="active_gap_threshold_seconds"):
            analyze_rollout_lines(sample_lines, active_gap_threshold_seconds=bad_gap)  # type: ignore[arg-type]

    for bad_ratio in (float("nan"), float("inf"), True, False, 0.0, -0.05, 1.5):
        with pytest.raises(ValueError, match="max_control_plane_overhead_ratio"):
            analyze_rollout_lines(sample_lines, max_control_plane_overhead_ratio=bad_ratio)  # type: ignore[arg-type]

    for bad_min in (float("nan"), float("inf"), True, False, 0.0, -10.0):
        with pytest.raises(ValueError, match="min_active_compute_seconds"):
            analyze_rollout_lines(sample_lines, min_active_compute_seconds=bad_min)  # type: ignore[arg-type]

    # Overflowing wall time text in tool output MUST NOT inject Infinity into wall overhead stats.
    overflow_records = [
        {
            "timestamp": "2026-12-22T00:00:00Z",
            "type": "event_msg",
            "payload": {"type": "task_started"},
        },
        {
            "timestamp": "2026-12-22T00:00:05Z",
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call",
                "name": "exec",
                "call_id": "c_over",
                "input": "loopx status",
            },
        },
        {
            "timestamp": "2026-12-22T00:00:10Z",
            "type": "response_item",
            "payload": {
                "type": "custom_tool_call_output",
                "call_id": "c_over",
                "output": f"Wall time {'9' * 400}.0 seconds\nok",
            },
        },
        {
            "timestamp": "2026-12-22T00:00:20Z",
            "type": "event_msg",
            "payload": {"type": "task_complete", "duration_ms": 20000},
        },
    ]
    rep = analyze_rollout_lines(_jsonl(overflow_records))
    # Must serialize as strict RFC 8259 JSON (allow_nan=False) and fall back to timestamp delta (5.0s).
    encoded = json.dumps(rep, allow_nan=False)
    assert "Infinity" not in encoded and "NaN" not in encoded
    assert rep["control_plane_overhead"]["control_plane_tool_wall_seconds"] == pytest.approx(5.0)

    # Non-finite ratios in synthetic report mappings MUST be ignored by to_experiment_board_effort.
    board_effort = to_experiment_board_effort(
        {
            "active_clock": {
                "active_compute_ms": 1000,
                "excluded_non_active_ms": 200,
                "raw_wall_span_seconds": float("inf"),
            },
            "control_plane_overhead": {
                "control_plane_wall_overhead_ratio": float("inf"),
                "control_plane_context_overhead_ratio": 0.02,
                "control_plane_tool_overhead_ratio": float("nan"),
            },
        }
    )
    assert board_effort["duration_ms"] == 1200
    assert "control_plane_wall_overhead_ratio" not in board_effort
    assert "control_plane_tool_overhead_ratio" not in board_effort
    assert board_effort["control_plane_context_overhead_ratio"] == pytest.approx(0.02)
