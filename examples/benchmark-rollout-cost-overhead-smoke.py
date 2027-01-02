#!/usr/bin/env python3
"""Offline public smoke for benchmark.runtime.rollout_cost_overhead.

Verifies deterministic streaming analysis of Codex rollout JSONL logs across:
1. Prompt-cache hit accounting with billing_usd preserved as "unknown".
2. Active-clock isolation of intra-turn idle/retry gaps and inter-turn pauses.
3. 3D control-plane overhead pass (<5%) vs. fail-closed exit code 2 (>=5%).
4. Markdown output and public-safe text cleanliness (no host paths or user IDs).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def _write_fixture(path: Path, *, cp_calls: int) -> None:
    rows: list[dict[str, object]] = [
        {
            "type": "session_meta",
            "timestamp": "2026-12-22T00:00:00.000Z",
            "payload": {"model_provider": "openai", "cli_version": "0.162.1"},
        },
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:00:01.000Z",
            "payload": {"type": "task_started", "turn_id": "t1", "model_context_window": 400000},
        },
        {
            "type": "turn_context",
            "timestamp": "2026-12-22T00:00:02.000Z",
            "payload": {"model": "gpt-pro-smoke", "effort": "xhigh"},
        },
        {
            "type": "token_usage_record",
            "timestamp": "2026-12-22T00:00:10.000Z",
            "payload": {
                "usage": {
                    "input_tokens": 100000,
                    "cached_input_tokens": 92000,
                    "output_tokens": 1200,
                    "reasoning_output_tokens": 700,
                    "total_tokens": 101200,
                },
                "thread_token_usage": {
                    "input_tokens": 100000,
                    "cached_input_tokens": 92000,
                    "output_tokens": 1200,
                    "reasoning_output_tokens": 700,
                    "total_tokens": 101200,
                },
            },
        },
    ]
    for i in range(25):
        rows.append(
            {
                "type": "response_item",
                "timestamp": f"2026-12-22T00:{1 + i // 5:02d}:{(i % 5) * 10:02d}.000Z",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": f"s_{i}",
                    "name": "exec",
                    "input": f"python3 bench_solver.py --step {i}",
                },
            }
        )
        rows.append(
            {
                "type": "response_item",
                "timestamp": f"2026-12-22T00:{1 + i // 5:02d}:{(i % 5) * 10 + 2:02d}.000Z",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": f"s_{i}",
                    "output": [
                        {"type": "input_text", "text": "Script completed\nWall time 2.0 seconds\nOutput:\n"},
                        {"type": "input_text", "text": "o" * 200},
                    ],
                },
            }
        )
    for j in range(cp_calls):
        rows.append(
            {
                "type": "response_item",
                "timestamp": f"2026-12-22T00:07:{j * 10:02d}.000Z",
                "payload": {
                    "type": "custom_tool_call",
                    "call_id": f"cp_{j}",
                    "name": "exec",
                    "input": "loopx status --format json",
                },
            }
        )
        rows.append(
            {
                "type": "response_item",
                "timestamp": f"2026-12-22T00:07:{j * 10 + 1:02d}.000Z",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": f"cp_{j}",
                    "output": [
                        {
                            "type": "input_text",
                            "text": (
                                "Script completed\nWall time 15.0 seconds\nOutput:\n"
                                if cp_calls > 1
                                else "Script completed\nWall time 0.5 seconds\nOutput:\n"
                            ),
                        },
                        {"type": "input_text", "text": "x" * (800 if cp_calls > 1 else 20)},
                    ],
                },
            }
        )
    # 500s retry/backoff gap excluded from active compute
    rows.append(
        {
            "type": "event_msg",
            "timestamp": "2026-12-22T00:16:00.000Z",
            "payload": {"type": "task_complete", "turn_id": "t1", "duration_ms": 959000},
        }
    )
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")


def main() -> int:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    with tempfile.TemporaryDirectory(prefix="rollout-cost-smoke-") as tmp_dir:
        tmp = Path(tmp_dir)
        good_path = tmp / "good.jsonl"
        bad_path = tmp / "over_budget.jsonl"
        _write_fixture(good_path, cp_calls=1)
        _write_fixture(bad_path, cp_calls=4)

        good_json = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.rollout_cost_overhead",
                "--rollout",
                str(good_path),
                "--label",
                "smoke-good.jsonl",
                "--fail-on-overhead-exceeded",
                "--fail-on-malformed",
            ],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        payload = json.loads(good_json.stdout)
        assert payload["token_and_cache"]["prompt_cache_hit_ratio"] == 0.92
        assert payload["token_and_cache"]["billing_usd"] == "unknown"
        assert payload["active_clock"]["excluded_idle_gap_seconds"] >= 500.0
        assert payload["control_plane_overhead"]["under_limit"] is True
        assert classify_private_text(good_json.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        good_md = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.rollout_cost_overhead",
                "--rollout",
                str(good_path),
                "--label",
                "smoke-good.jsonl",
                "--format",
                "markdown",
            ],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        assert "## 3D Control-Plane Overhead" in good_md.stdout
        assert classify_private_text(good_md.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        bad_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.rollout_cost_overhead",
                "--rollout",
                str(bad_path),
                "--fail-on-overhead-exceeded",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert bad_proc.returncode == 2
        bad_payload = json.loads(bad_proc.stdout)
        assert bad_payload["control_plane_overhead"]["under_limit"] is False

    print("benchmark-rollout-cost-overhead-smoke: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
