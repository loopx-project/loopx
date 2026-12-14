"""Regression and property tests for `benchmark` frontier CLI validation and safe file IO."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.benchmark_toolkit import frontier_qualification as fq

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli(
    *args: str,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout: float = 5.0,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    merged_env["PYTHONPATH"] = (
        f"{REPO_ROOT}{os.pathsep}{merged_env['PYTHONPATH']}"
        if merged_env.get("PYTHONPATH")
        else str(REPO_ROOT)
    )
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *args],
        cwd=str(cwd or REPO_ROOT),
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _assert_json_cli_error(proc: subprocess.CompletedProcess[str], match: str = "") -> dict[str, Any]:
    assert proc.returncode == 1, f"expected rc=1, got {proc.returncode}; stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert "Traceback" not in proc.stderr
    assert "Traceback" not in proc.stdout
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert isinstance(payload.get("error"), str) and payload["error"].strip()
    if match:
        assert match in payload["error"], f"expected {match!r} in {payload['error']!r}"
    return payload


def _base_manual_metric_args() -> list[str]:
    return [
        "--format",
        "json",
        "benchmark",
        "metric-efficiency-receipt",
        "--metric-node-id",
        "m1",
        "--metric",
        "score",
        "--unit",
        "pct",
        "--higher-is-better",
        "--turn-index",
        "1",
        "--candidate-ref",
        "commit:abc123",
        "--value",
        "1.5",
        "--cli-steps",
        "2",
        "--input-tokens",
        "100",
        "--output-tokens",
        "50",
        "--duration-ms",
        "250",
    ]


class TestFrontierCliFloatAndJsonValidation:
    @pytest.mark.parametrize(
        ("flag", "bad_value"),
        [
            ("--value", "nan"),
            ("--value", "inf"),
            ("--value", "-inf"),
            ("--duration-ms", "nan"),
            ("--duration-ms", "inf"),
            ("--duration-ms", "-1"),
            ("--relative-variance", "nan"),
            ("--relative-variance", "inf"),
            ("--relative-variance", "-0.1"),
            ("--baseline-value", "nan"),
            ("--baseline-value", "inf"),
            ("--previous-best-value", "-inf"),
        ],
    )
    def test_metric_efficiency_receipt_rejects_non_finite_and_negative_floats_fast(
        self, flag: str, bad_value: str
    ) -> None:
        args = _base_manual_metric_args()
        if flag in args:
            idx = args.index(flag)
            if bad_value.startswith("-"):
                args[idx : idx + 2] = [f"{flag}={bad_value}"]
            else:
                args[idx + 1] = bad_value
        else:
            args.append(f"{flag}={bad_value}" if bad_value.startswith("-") else flag)
            if not bad_value.startswith("-"):
                args.append(bad_value)
        proc = _run_cli(*args, timeout=4.0)
        _assert_json_cli_error(proc, flag)

    @pytest.mark.parametrize(
        "bad_json",
        [
            "",
            "   ",
            "[]",
            '{"gate_id": "g1", "verdict": "passed", "score": NaN}',
            '{"gate_id": "g1", "verdict": "passed", "score": Infinity}',
            '{"gate_id": "g1", "verdict": "passed", "score": -Infinity}',
            "{broken",
        ],
    )
    def test_gate_evaluation_json_rejects_blank_malformed_and_non_finite(
        self, bad_json: str
    ) -> None:
        args = [*_base_manual_metric_args(), "--gate-evaluation-json", bad_json]
        proc = _run_cli(*args, timeout=4.0)
        _assert_json_cli_error(proc, "--gate-evaluation-json")

    def test_python_api_rejects_non_finite_values_before_effect_runtime(self) -> None:
        with pytest.raises(ValueError, match="value"):
            fq.build_acceptance_metric_efficiency_receipt(
                metric_node_id="m1",
                metric="score",
                unit="pct",
                higher_is_better=True,
                turn_index=1,
                candidate_ref="c1",
                value=float("nan"),
                efficiency={"cli_steps": 1, "input_tokens": 1, "output_tokens": 1, "duration_ms": 1.0},
            )
        with pytest.raises(ValueError, match="duration_ms"):
            fq.build_acceptance_metric_efficiency_receipt(
                metric_node_id="m1",
                metric="score",
                unit="pct",
                higher_is_better=True,
                turn_index=1,
                candidate_ref="c1",
                value=1.0,
                efficiency={
                    "cli_steps": 1,
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "duration_ms": float("inf"),
                },
            )
        with pytest.raises(ValueError, match="non-finite"):
            fq.build_acceptance_metric_efficiency_receipt(
                metric_node_id="m1",
                metric="score",
                unit="pct",
                higher_is_better=True,
                turn_index=1,
                candidate_ref="c1",
                value=1.0,
                efficiency={"cli_steps": 1, "input_tokens": 1, "output_tokens": 1, "duration_ms": 1.0},
                gate_evaluations=[{"gate_id": "g1", "verdict": "passed", "extra": float("nan")}],
            )


class TestFrontierCliBlankControlAndNumericValidation:
    @pytest.mark.parametrize(
        "extra_args",
        [
            ["--model", "   "],
            ["--model", "gpt-6.2-sol\x1f"],
            ["--workload-class", ""],
            ["--model-source", "  "],
            ["--effort", ""],
            ["--effort", "high\x07"],
            ["--underlying-model", "   "],
            ["--allow-frontier-model", ""],
            ["--allow-frontier-model", "   "],
        ],
    )
    def test_qualify_model_route_rejects_blank_and_control_char_flags(
        self, extra_args: list[str]
    ) -> None:
        base = {
            "--model": "gpt-6.2-sol",
            "--workload-class": "systems_reasoning",
            "--model-source": "explicit",
        }
        cmd = ["--format", "json", "benchmark", "qualify-model-route"]
        override_flag = extra_args[0]
        for k, v in base.items():
            if k != override_flag:
                cmd.extend([k, v])
        cmd.extend(extra_args)
        proc = _run_cli(*cmd)
        _assert_json_cli_error(proc)

    @pytest.mark.parametrize(
        ("flag", "value"),
        [
            ("--turn-index", "-1"),
            ("--cli-steps", "-1"),
            ("--input-tokens", "-2"),
            ("--cached-input-tokens", "-1"),
            ("--cache-write-input-tokens", "-1"),
            ("--output-tokens", "-1"),
            ("--reasoning-output-tokens", "-1"),
            ("--total-tokens", "-1"),
            ("--metric-node-id", "   "),
            ("--metric", ""),
            ("--unit", "  "),
            ("--candidate-ref", "c1\x1f"),
            ("--acceptance-basis-ref", ""),
            ("--runner-strategy", "   "),
            ("--prerequisite-gate-id", ""),
            ("--failing-gate-id", "   "),
            ("--passed-gate-id", ""),
            ("--gate-candidate-ref", "   "),
            ("--gate-acceptance-basis-ref", ""),
            ("--recorded-at", "   "),
        ],
    )
    def test_metric_efficiency_receipt_rejects_invalid_text_and_negative_ints(
        self, flag: str, value: str
    ) -> None:
        args = _base_manual_metric_args()
        if flag in args:
            idx = args.index(flag)
            args[idx + 1] = value
        else:
            args.extend([flag, value])
        proc = _run_cli(*args)
        _assert_json_cli_error(proc, flag)

    @pytest.mark.parametrize(
        "manual_flag",
        [
            ["--cli-steps", "1"],
            ["--input-tokens", "10"],
            ["--cached-input-tokens", "5"],
            ["--cache-write-input-tokens", "5"],
            ["--output-tokens", "10"],
            ["--reasoning-output-tokens", "2"],
            ["--total-tokens", "20"],
        ],
    )
    def test_metric_efficiency_receipt_rejects_rollout_combined_with_any_manual_counter(
        self, tmp_path: Path, manual_flag: list[str]
    ) -> None:
        rollout = tmp_path / "rollout.jsonl"
        rollout.write_text(
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}) + "\n",
            encoding="utf-8",
        )
        proc = _run_cli(
            "--format",
            "json",
            "benchmark",
            "metric-efficiency-receipt",
            "--metric-node-id",
            "m1",
            "--metric",
            "score",
            "--unit",
            "pct",
            "--higher-is-better",
            "--turn-index",
            "1",
            "--candidate-ref",
            "c1",
            "--value",
            "1.0",
            "--codex-rollout",
            str(rollout),
            *manual_flag,
        )
        _assert_json_cli_error(proc, "--codex-rollout/--session-rollout")

    def test_audit_clean_slate_allows_multiline_goal_prompt_and_rejects_blank_or_control(
        self, tmp_path: Path
    ) -> None:
        ws = tmp_path / "clean_ws"
        ws.mkdir()
        (ws / "README.md").write_text("# Clean\n", encoding="utf-8")

        ok_proc = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            str(ws),
            "--model",
            "gpt-6.2-sol",
            "--effort",
            "high",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "Line 1\n\tLine 2",
        )
        assert ok_proc.returncode == 0
        assert json.loads(ok_proc.stdout)["ok"] is True

        for bad_prompt in ("   ", "bad\x1fprompt"):
            bad_proc = _run_cli(
                "--format",
                "json",
                "benchmark",
                "audit-clean-slate",
                "--workspace",
                str(ws),
                "--model",
                "gpt-6.2-sol",
                "--effort",
                "high",
                "--workload-class",
                "systems_reasoning",
                "--goal-prompt",
                bad_prompt,
            )
            _assert_json_cli_error(bad_proc, "--goal-prompt")

        bad_md = _run_cli(
            "--format",
            "markdown",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            "",
            "--model",
            "gpt-6.2-sol",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "test",
        )
        assert bad_md.returncode == 1
        assert bad_md.stdout.startswith("Error: ")
        assert "Traceback" not in bad_md.stderr


class TestFrontierSafePathAndNonBlockingIO:
    @pytest.mark.parametrize("blank_path", ["", "   ", "bad\x1fpath"])
    def test_audit_clean_slate_rejects_blank_and_control_paths(
        self, tmp_path: Path, blank_path: str
    ) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()

        proc_ws = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            blank_path,
            "--model",
            "gpt-6.2-sol",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "test",
            cwd=tmp_path,
        )
        _assert_json_cli_error(proc_ws, "--workspace")

        proc_cp = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            str(ws),
            "--runtime-control-plane-root",
            blank_path,
            "--model",
            "gpt-6.2-sol",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "test",
            cwd=tmp_path,
        )
        _assert_json_cli_error(proc_cp, "--runtime-control-plane-root")

    def test_unknown_tilde_user_fails_closed_without_traceback(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        unknown_tilde = "~nonexistent_loopx_user_987654321/path"

        p1 = _run_cli(*_base_manual_metric_args(), "--acceptance-tree-json", unknown_tilde)
        _assert_json_cli_error(p1, "home directory")

        p2 = _run_cli(
            "--format",
            "json",
            "benchmark",
            "metric-efficiency-receipt",
            "--metric-node-id",
            "m1",
            "--metric",
            "score",
            "--unit",
            "pct",
            "--higher-is-better",
            "--turn-index",
            "1",
            "--candidate-ref",
            "c1",
            "--value",
            "1.0",
            "--codex-rollout",
            unknown_tilde,
        )
        _assert_json_cli_error(p2, "home directory")

        p3 = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            unknown_tilde,
            "--model",
            "gpt-6.2-sol",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "test",
        )
        _assert_json_cli_error(p3, "home directory")

        p4 = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            str(ws),
            "--runtime-control-plane-root",
            unknown_tilde,
            "--model",
            "gpt-6.2-sol",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "test",
        )
        _assert_json_cli_error(p4, "home directory")

    def test_tilde_expansion_and_symlink_to_regular_file_positive_controls(
        self, tmp_path: Path
    ) -> None:
        fake_home = tmp_path / "fake_home"
        fake_home.mkdir()
        real_tree = tmp_path / "real_tree.json"
        real_tree.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_goal_acceptance_tree_v0",
                    "goal_id": "g1",
                    "acceptance_basis_ref": "basis:v1",
                    "gate_nodes": [{"gate_id": "g_ok", "required": True}],
                    "metric_nodes": [
                        {
                            "metric_node_id": "m1",
                            "metric": "score",
                            "unit": "pct",
                            "higher_is_better": True,
                            "prerequisite_gate_ids": ["g_ok"],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        real_rollout = tmp_path / "real_rollout.jsonl"
        real_rollout.write_text(
            json.dumps(
                {
                    "type": "turn.completed",
                    "timestamp": "2026-12-14T10:00:00Z",
                    "usage": {"input_tokens": 100, "output_tokens": 25},
                }
            )
            + "\n"
            + json.dumps(
                {
                    "type": "item.completed",
                    "timestamp": "2026-12-14T10:00:02Z",
                    "item": {"type": "command_execution"},
                }
            )
            + "\n",
            encoding="utf-8",
        )
        tree_link = fake_home / "tree_link.json"
        rollout_link = fake_home / "rollout_link.jsonl"
        tree_link.symlink_to(real_tree)
        rollout_link.symlink_to(real_rollout)

        ws = fake_home / "ws_clean"
        ws.mkdir()
        (ws / "README.md").write_text("# ok\n", encoding="utf-8")

        home_env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
        proc = _run_cli(
            "--format",
            "json",
            "benchmark",
            "metric-efficiency-receipt",
            "--metric-node-id",
            "m1",
            "--metric",
            "score",
            "--unit",
            "pct",
            "--higher-is-better",
            "--turn-index",
            "1",
            "--candidate-ref",
            "c1",
            "--value",
            "95.5",
            "--acceptance-tree-json",
            "~/tree_link.json",
            "--codex-rollout",
            "~/rollout_link.jsonl",
            env=home_env,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is True
        assert payload["metric_trajectory_point"]["efficiency"]["cli_steps"] == 1
        assert payload["metric_trajectory_point"]["efficiency"]["duration_ms"] == 2000.0

        ws_proc = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            "~/ws_clean",
            "--model",
            "gpt-6.2-sol",
            "--effort",
            "high",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "verify tilde workspace",
            env=home_env,
        )
        assert ws_proc.returncode == 0, ws_proc.stdout + ws_proc.stderr
        assert json.loads(ws_proc.stdout)["workspace_clean"] is True

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
    def test_posix_fifo_and_symlink_to_fifo_fail_closed_without_blocking(
        self, tmp_path: Path
    ) -> None:
        fifo = tmp_path / "pipe.json"
        os.mkfifo(fifo)
        fifo_link = tmp_path / "pipe_link.json"
        fifo_link.symlink_to(fifo)
        ws = tmp_path / "ws"
        ws.mkdir()

        for target in (fifo, fifo_link):
            p_tree = _run_cli(
                *_base_manual_metric_args(),
                "--acceptance-tree-json",
                str(target),
                timeout=3.0,
            )
            _assert_json_cli_error(p_tree, "regular file")

            p_rollout = _run_cli(
                "--format",
                "json",
                "benchmark",
                "metric-efficiency-receipt",
                "--metric-node-id",
                "m1",
                "--metric",
                "score",
                "--unit",
                "pct",
                "--higher-is-better",
                "--turn-index",
                "1",
                "--candidate-ref",
                "c1",
                "--value",
                "1.0",
                "--codex-rollout",
                str(target),
                timeout=3.0,
            )
            _assert_json_cli_error(p_rollout, "regular file")

        p_cp = _run_cli(
            "--format",
            "json",
            "benchmark",
            "audit-clean-slate",
            "--workspace",
            str(ws),
            "--runtime-control-plane-root",
            str(fifo),
            "--model",
            "gpt-6.2-sol",
            "--workload-class",
            "systems_reasoning",
            "--goal-prompt",
            "test",
            timeout=3.0,
        )
        _assert_json_cli_error(p_cp, "directory")

    def test_directory_broken_symlink_invalid_utf8_malformed_json_and_size_caps(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sub_dir = tmp_path / "a_dir"
        sub_dir.mkdir()
        broken_link = tmp_path / "broken.json"
        broken_link.symlink_to(tmp_path / "does_not_exist.json")
        bad_utf8 = tmp_path / "bad_utf8.json"
        bad_utf8.write_bytes(b"\xff\xfe\xfd")
        nan_tree = tmp_path / "nan_tree.json"
        nan_tree.write_text('{"score": NaN}\n', encoding="utf-8")
        bad_rollout = tmp_path / "bad_rollout.jsonl"
        bad_rollout.write_text(
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": "not_an_int"}}) + "\n",
            encoding="utf-8",
        )
        nan_rollout = tmp_path / "nan_rollout.jsonl"
        nan_rollout.write_text(
            '{"type": "turn.completed", "timestamp": Infinity, "usage": {"input_tokens": 1}}\n',
            encoding="utf-8",
        )
        regular_file = tmp_path / "not_a_dir.txt"
        regular_file.write_text("hi\n", encoding="utf-8")

        with pytest.raises(ValueError, match="directory"):
            fq._load_acceptance_tree_json(sub_dir)
        with pytest.raises(FileNotFoundError):
            fq._load_acceptance_tree_json(broken_link)
        with pytest.raises(ValueError, match="UTF-8"):
            fq._load_acceptance_tree_json(bad_utf8)
        with pytest.raises(ValueError, match="Non-finite"):
            fq._load_acceptance_tree_json(nan_tree)

        with pytest.raises(ValueError, match="directory"):
            fq.extract_codex_rollout_efficiency_metrics(sub_dir)
        with pytest.raises(FileNotFoundError):
            fq.extract_codex_rollout_efficiency_metrics(broken_link)
        with pytest.raises(ValueError, match="UTF-8"):
            fq.extract_codex_rollout_efficiency_metrics(bad_utf8)
        with pytest.raises(ValueError, match="non-negative integer"):
            fq.extract_codex_rollout_efficiency_metrics(bad_rollout)
        with pytest.raises(ValueError, match="Non-finite"):
            fq.extract_codex_rollout_efficiency_metrics(nan_rollout)

        with pytest.raises(NotADirectoryError):
            fq.audit_stage2_clean_slate_workspace(
                workspace=sub_dir,
                model_id="gpt-6.2-sol",
                workload_class="systems_reasoning",
                goal_prompt="test",
                runtime_control_plane_root=regular_file,
            )

        # Enforce size caps on both tree JSON and rollout JSONL
        oversized = tmp_path / "oversized.json"
        oversized.write_text("{" + " " * 200 + "}", encoding="utf-8")
        monkeypatch.setattr(fq, "_MAX_ACCEPTANCE_TREE_JSON_BYTES", 64)
        monkeypatch.setattr(fq, "_MAX_SESSION_ROLLOUT_BYTES", 64)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            fq._load_acceptance_tree_json(oversized)
        with pytest.raises(ValueError, match="exceeds maximum size"):
            fq.extract_codex_rollout_efficiency_metrics(oversized)
