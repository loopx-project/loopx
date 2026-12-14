"""Real CLI validation regressions for `loopx worker-bridge`."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

GOAL = "worker-bridge-cli-val"


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert "Traceback (most recent call last):" not in proc.stderr, proc.stderr
    assert "Traceback (most recent call last):" not in proc.stdout, proc.stdout
    payload = json.loads(proc.stdout)
    return proc.returncode, payload, proc.stderr


def _seed_registry(
    base: Path, *, runtime_name: str = "runtime", common_runtime_root: Any = ...
) -> tuple[Path, Path, Path, Path]:
    project = base / "project"
    project.mkdir(parents=True, exist_ok=True)
    runtime = project / runtime_name
    runtime.mkdir(parents=True, exist_ok=True)
    state = project / "state.md"
    state.write_text("# Worker Bridge Validation\n", encoding="utf-8")
    registry_dir = project / ".loopx"
    registry_dir.mkdir(parents=True, exist_ok=True)
    registry = registry_dir / "registry.json"
    reg_payload: dict[str, Any] = {
        "goals": [
            {
                "id": GOAL,
                "repo": str(project),
                "state_file": state.name,
                "coordination": {"registered_agents": ["agent-a"]},
            }
        ],
    }
    if common_runtime_root is ...:
        reg_payload["common_runtime_root"] = str(runtime)
    elif common_runtime_root is not None:
        reg_payload["common_runtime_root"] = common_runtime_root
    registry.write_text(json.dumps(reg_payload), encoding="utf-8")
    elsewhere = base / "elsewhere"
    elsewhere.mkdir(parents=True, exist_ok=True)
    return project, runtime, registry, elsewhere


@pytest.mark.parametrize(
    "global_flags,sub_args,expected",
    [
        (["--runtime-root", ""], ["attached-session-list"], "--runtime-root"),
        (["--runtime-root", "   "], ["attached-session-list"], "--runtime-root"),
        (["--registry", ""], ["attached-session-list"], "--registry"),
        (["--registry", "   "], ["attached-session-list"], "--registry"),
        ([], ["attached-session-list", "--goal-id", ""], "--goal-id"),
        ([], ["attached-session-list", "--goal-id", "   "], "--goal-id"),
        ([], ["attached-session-list", "--goal-id", "../escape"], "single path segment"),
        ([], ["attached-session-list", "--agent-id", "   "], "--agent-id"),
        (
            [],
            [
                "attached-session-bind",
                "--goal-id",
                "../escape",
                "--agent-id",
                "agent-a",
                "--host-surface",
                "codex",
                "--host-session-id",
                "h1",
                "--executor-endpoint-id",
                "ep1",
            ],
            "single path segment",
        ),
        (
            [],
            [
                "attached-session-bind",
                "--goal-id",
                GOAL,
                "--agent-id",
                "agent-a",
                "--host-surface",
                "codex",
                "--host-session-id",
                "h1",
                "--executor-endpoint-id",
                "ep1",
                "--channel-id",
                "   ",
            ],
            "--channel-id",
        ),
        (
            [],
            [
                "attached-session-claim",
                "--session-id",
                "   ",
                "--host-surface",
                "codex",
                "--host-session-id",
                "h1",
                "--claim-id",
                "c1",
            ],
            "--session-id",
        ),
        (
            [],
            [
                "attached-session-complete",
                "--session-id",
                "s1",
                "--turn-id",
                "t1",
                "--host-surface",
                "codex",
                "--host-session-id",
                "h1",
                "--claim-id",
                "c1",
                "--completion-id",
                "comp1",
                "--response-json",
                "   ",
            ],
            "--response-json",
        ),
    ],
)
def test_attached_session_rejects_blank_and_traversal_inputs(
    tmp_path: Path, global_flags: list[str], sub_args: list[str], expected: str
) -> None:
    _project, _runtime, registry, elsewhere = _seed_registry(tmp_path)
    base_global = [] if "--registry" in global_flags else ["--registry", str(registry)]
    rc, payload, _ = _run_cli(
        [*base_global, *global_flags, "--format", "json", "worker-bridge", *sub_args],
        cwd=elsewhere,
    )
    assert rc == 1, payload
    assert payload["ok"] is False
    assert payload["mode"] == "worker-bridge"
    assert expected in payload["error"]


def test_attached_session_invalid_filesystem_targets_and_common_runtime_root(
    tmp_path: Path,
) -> None:
    _project, _runtime, registry, elsewhere = _seed_registry(tmp_path)
    reg_dir = tmp_path / "reg-dir"
    reg_dir.mkdir()
    regular_file = tmp_path / "blocker-file"
    regular_file.write_text("file", encoding="utf-8")

    cases: list[tuple[list[str], list[str], str]] = [
        (["--registry", str(reg_dir)], ["attached-session-list"], "not a directory"),
        (["--registry", str(registry), "--runtime-root", str(regular_file)], ["attached-session-list"], "--runtime-root"),
        (["--registry", str(registry), "--runtime-root", str(regular_file / "rt")], ["attached-session-list"], "--runtime-root"),
        (
            ["--registry", str(registry)],
            [
                "attached-session-complete",
                "--session-id",
                "s1",
                "--turn-id",
                "t1",
                "--host-surface",
                "codex",
                "--host-session-id",
                "h1",
                "--claim-id",
                "c1",
                "--completion-id",
                "comp1",
                "--response-json",
                str(reg_dir),
            ],
            "not a directory",
        ),
    ]
    if sys.platform in {"darwin", "linux"}:
        broken = tmp_path / "broken-target"
        broken.symlink_to(tmp_path / "missing-target")
        cases.extend(
            [
                (["--registry", str(broken)], ["attached-session-list"], "broken symlink"),
                (["--registry", str(registry), "--runtime-root", str(broken)], ["attached-session-list"], "broken symlink"),
                (["--registry", str(registry), "--runtime-root", "~loopx-missing-account/rt"], ["attached-session-list"], "--runtime-root home directory expansion failed"),
                (
                    ["--registry", str(registry)],
                    [
                        "attached-session-complete",
                        "--session-id",
                        "s1",
                        "--turn-id",
                        "t1",
                        "--host-surface",
                        "codex",
                        "--host-session-id",
                        "h1",
                        "--claim-id",
                        "c1",
                        "--completion-id",
                        "comp1",
                        "--response-json",
                        "~loopx-missing-account/resp.json",
                    ],
                    "--response-json home directory expansion failed",
                ),
            ]
        )

    for global_flags, sub_args, expected in cases:
        rc, payload, _ = _run_cli(
            [*global_flags, "--format", "json", "worker-bridge", *sub_args],
            cwd=elsewhere,
        )
        assert rc == 1, (global_flags, sub_args, payload)
        assert payload["ok"] is False
        assert expected in payload["error"]

    for index, bad_common in enumerate(["", "   ", 123, str(regular_file)]):
        _p, valid_rt, bad_reg, other = _seed_registry(
            tmp_path / f"common-{index}", common_runtime_root=bad_common
        )
        rc, payload, _ = _run_cli(
            ["--registry", str(bad_reg), "--format", "json", "worker-bridge", "attached-session-list"],
            cwd=other,
        )
        assert rc == 1, (bad_common, payload)
        assert "common_runtime_root" in payload["error"]

        # Valid explicit --runtime-root override still works.
        rc, ok_payload, _ = _run_cli(
            [
                "--registry",
                str(bad_reg),
                "--runtime-root",
                str(valid_rt),
                "--format",
                "json",
                "worker-bridge",
                "attached-session-list",
            ],
            cwd=other,
        )
        assert rc == 0, ok_payload
        assert ok_payload["ok"] is True


def test_attached_session_relative_runtime_root_anchors_and_home_tilde_expands(
    tmp_path: Path,
) -> None:
    home = tmp_path / "fake-home"
    home.mkdir()
    _project, _runtime, registry, elsewhere = _seed_registry(home, runtime_name="rel-rt")
    (elsewhere / "rel-rt").write_text("caller cwd collision", encoding="utf-8")

    rc, payload, _ = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "rel-rt",
            "--format",
            "json",
            "worker-bridge",
            "attached-session-list",
        ],
        cwd=elsewhere,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert (elsewhere / "rel-rt").is_file()

    rc, tilde_payload, _ = _run_cli(
        [
            "--registry",
            "~/project/.loopx/registry.json",
            "--runtime-root",
            "~/project/rel-rt",
            "--format",
            "json",
            "worker-bridge",
            "attached-session-list",
        ],
        cwd=elsewhere,
        env={"HOME": str(home)},
    )
    assert rc == 0, tilde_payload
    assert tilde_payload["ok"] is True


@pytest.mark.parametrize(
    "sub_args,expected",
    [
        (["contract", "--project-root", "   "], "--project-root"),
        (["contract", "--runtime-root", "   "], "--runtime-root"),
        (["contract", "--python-bin", "   "], "--python-bin"),
        (["contract", "--module", ""], "--module"),
        (["contract", "--scan-path", "   "], "--scan-path"),
        (["contract", "--counter-trace-json", ""], "--counter-trace-json"),
        (["contract", "--classification", "   "], "--classification"),
        (["active-user-contract", "--project-root", ""], "--project-root"),
        (["active-user-contract", "--feed-jsonl", "   "], "--feed-jsonl"),
        (["active-user-codex-simulator-contract", "--codex-bin", "   "], "--codex-bin"),
        (["active-user-codex-simulator-contract", "--prompt-json", ""], "--prompt-json"),
        (["active-user-intervention", "--seq", "1", "--message", "   "], "--message"),
        (["active-user-intervention", "--seq", "1", "--message", "hi", "--trigger", "   "], "--trigger"),
        (["active-user-simulator-output", "--seq", "1", "--simulator-output-json", "   "], "--simulator-output-json"),
        (["active-user-observe", "--feed-jsonl", "   "], "--feed-jsonl"),
        (["active-user-observe", "--feed-jsonl", "feed.jsonl", "--worker-start-seq", "-1"], "--worker-start-seq"),
        (["active-user-observe", "--feed-jsonl", "feed.jsonl", "--observation-json", ""], "--observation-json"),
        (["active-user-observe", "--feed-jsonl", "feed.jsonl", "--counter-trace-json", "   "], "--counter-trace-json"),
        (["active-user-observe", "--feed-jsonl", "feed.jsonl", "--goal-id", "../escape"], "single path segment"),
        (["active-user-observe", "--feed-jsonl", "feed.jsonl", "--bridge-mode", "   "], "--bridge-mode"),
    ],
)
def test_non_attached_worker_bridge_rejects_blank_and_invalid_options(
    tmp_path: Path, sub_args: list[str], expected: str
) -> None:
    rc, payload, _ = _run_cli(
        ["--format", "json", "worker-bridge", *sub_args],
        cwd=tmp_path,
    )
    assert rc == 1, payload
    assert payload["ok"] is False
    assert payload["mode"] == "worker-bridge"
    assert expected in payload["error"]


def test_observe_and_simulator_output_invalid_file_targets_fail_closed(tmp_path: Path) -> None:
    existing_dir = tmp_path / "some-dir"
    existing_dir.mkdir()
    blocker_file = tmp_path / "blocker"
    blocker_file.write_text("file", encoding="utf-8")
    feed = tmp_path / "feed.jsonl"

    cases: list[tuple[list[str], str]] = [
        (["active-user-observe", "--feed-jsonl", str(existing_dir)], "not a directory"),
        (["active-user-observe", "--feed-jsonl", str(feed), "--observation-json", str(existing_dir)], "not a directory"),
        (["active-user-observe", "--feed-jsonl", str(feed), "--counter-trace-json", str(blocker_file / "trace.jsonl")], "must be a directory"),
        (["active-user-simulator-output", "--seq", "1", "--simulator-output-json", str(existing_dir)], "not a directory"),
    ]
    if sys.platform in {"darwin", "linux"}:
        broken = tmp_path / "broken.json"
        broken.symlink_to(tmp_path / "missing.json")
        cases.extend(
            [
                (["active-user-observe", "--feed-jsonl", str(broken)], "broken symlink"),
                (["active-user-observe", "--feed-jsonl", "~loopx-missing-account/feed.jsonl"], "home directory expansion failed"),
                (["active-user-observe", "--feed-jsonl", str(feed), "--observation-json", str(broken)], "broken symlink"),
                (["active-user-simulator-output", "--seq", "1", "--simulator-output-json", "~loopx-missing-account/sim.json"], "home directory expansion failed"),
            ]
        )

    for sub_args, expected in cases:
        rc, payload, _ = _run_cli(
            ["--format", "json", "worker-bridge", *sub_args],
            cwd=tmp_path,
        )
        assert rc == 1, (sub_args, payload)
        assert payload["ok"] is False
        assert expected in payload["error"]
