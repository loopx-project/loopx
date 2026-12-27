"""The preflight accepts only cadence values supported by the owning CLI."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from benchmark.LHTB.scripts.preflight import cli_supports_replan_count
from benchmark.runtime.codex import DEFAULT_REPLAN_AFTER_TURNS


@pytest.mark.parametrize("help_text,option,count,expected", [
    ("--execution-replan-after-turns {1,2,3,4,5,6}", "--execution-replan-after-turns", 6, True),
    ("--execution-replan-after-turns {1,2,3,4,5,6}", "--execution-replan-after-turns", 3, True),
    ("--execution-replan-after-turns {1,2,3,4,5}", "--execution-replan-after-turns", 6, False),
    ("--execution-replan-after-todos {1,2,3,4,5}", "--execution-replan-after-todos", 3, True),
    ("--execution-replan-after-todos {1,2,3,4,5}", "--execution-replan-after-todos", 6, False),
    ("--execution-replan-after-turns\n  {1,2,3,4,5,6}", "--execution-replan-after-turns", 6, True),
    ("--execution-replan-after-turns-extra {1,2,3,4,5,6}", "--execution-replan-after-turns", 6, False),
    ("--execution-replan-after-turns {1,2,3,4,5,6}", "--execution-replan-after-todos", 3, False),
])
def test_resolved_cadence_uses_its_own_cli_choices(help_text, option, count, expected):
    assert cli_supports_replan_count(help_text, option, count) is expected


def test_current_cli_accepts_the_benchmark_default():
    help_result = subprocess.run(
        [sys.executable, "-m", "loopx.cli", "configure-goal", "--help"],
        capture_output=True, text=True, check=True, timeout=30,
    )
    assert cli_supports_replan_count(
        help_result.stdout, "--execution-replan-after-turns", DEFAULT_REPLAN_AFTER_TURNS,
    )


@pytest.mark.parametrize("legacy_limit", [None, 300])
@pytest.mark.parametrize("context", [None, "fresh", "resume"])
def test_config_renderer_removes_only_legacy_null_planning_limit(tmp_path, monkeypatch, legacy_limit, context):
    import yaml
    from benchmark.LHTB.scripts.render_config import main

    template = tmp_path / "template.yaml"
    template.write_text(yaml.safe_dump({"datasets": [{"task_names": [f"task-{i}" for i in range(46)]}],
        "agents": [{"kwargs": {"planning_timeout_sec": legacy_limit}}]}))
    output = tmp_path / "candidate.yaml"
    monkeypatch.setattr(sys, "argv", ["render_config", "--template", str(template),
        "--output", str(output), "--job-name", "fixture", "--jobs-dir", "runs",
        "--concurrency", "1", "--model", "fixture", "--effort", "high", "--timeout", "1000",
        *(["--iteration-context", context] if context else [])])
    if legacy_limit is not None:
        with pytest.raises(SystemExit) as error:
            main()
        assert error.value.code == 2 and not output.exists()
    else:
        assert main() == 0
        kwargs = yaml.safe_load(output.read_text())["agents"][0]["kwargs"]
        assert "planning_timeout_sec" not in kwargs
        assert kwargs["task_entry"] == "loopx-planned"
        assert kwargs["iteration_context"] == (context or "resume")
        assert kwargs["scheduler_timeout_sec"] == 5080


def _render_config_flags(run_sh: str) -> set[str]:
    """Collect every option run.sh hands to render_config.py, including argv arrays."""
    lines = run_sh.splitlines()
    start = next(i for i, line in enumerate(lines) if 'scripts/render_config.py"' in line)
    command = []
    for line in lines[start:]:
        command.append(line)
        if not line.rstrip().endswith("\\"):
            break
    text = "\n".join(command)
    flags = set(re.findall(r"(--[a-z][a-z-]*)", text))
    for array in re.findall(r'"\$\{(\w+)\[@\]\}"', text):
        flags.update(re.findall(rf"{array}=\((--[a-z][a-z-]*)", run_sh))
    return flags


def test_run_sh_passes_only_options_the_renderer_accepts():
    lhtb = Path(__file__).resolve().parents[1] / "LHTB"
    help_result = subprocess.run(
        [sys.executable, "-m", "benchmark.LHTB.scripts.render_config", "--help"],
        cwd=lhtb.parents[1], capture_output=True, text=True, check=True, timeout=30,
    )
    accepted = set(re.findall(r"(--[a-z][a-z-]*)", help_result.stdout))
    passed = _render_config_flags((lhtb / "run.sh").read_text())
    assert passed and passed <= accepted, passed - accepted


def test_run_sh_rejects_the_retired_planning_cap(tmp_path):
    run_sh = Path(__file__).resolve().parents[1] / "LHTB" / "run.sh"
    (tmp_path / "upstream" / "tasks").mkdir(parents=True)
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    for name in ("harbor", "python"):
        (venv_bin / name).write_text("#!/bin/sh\nexit 0\n")
        (venv_bin / name).chmod(0o755)
    result = subprocess.run(
        ["bash", str(run_sh), "preflight"],
        capture_output=True, text=True, timeout=30,
        env={"PATH": os.environ["PATH"], "LHTB_ROOT": str(tmp_path),
             "OPENAI_BASE_URL": "http://192.0.2.1:8000/v1", "OPENAI_API_KEY": "x",
             "LOOPX_PLANNING_TIMEOUT_SEC": "300"},
    )
    assert result.returncode == 1
    assert "Remove LOOPX_PLANNING_TIMEOUT_SEC" in result.stderr


def _run_lhtb_sh_preflight_stub(tmp_path: Path, extra_env: dict[str, str]):
    """Run benchmark/LHTB/run.sh through numeric/timeout checks and config rendering."""
    run_sh = Path(__file__).resolve().parents[1] / "LHTB" / "run.sh"
    (tmp_path / "upstream" / "tasks").mkdir(parents=True, exist_ok=True)
    venv_bin = tmp_path / ".venv" / "bin"
    venv_bin.mkdir(parents=True, exist_ok=True)
    (venv_bin / "harbor").write_text("#!/bin/sh\nexit 0\n")
    (venv_bin / "harbor").chmod(0o755)
    recorded_args = tmp_path / "render_args.txt"
    recorded_env = tmp_path / "preflight_env.txt"
    # Proxy python: record render_config.py argv, record preflight.py env then exit 99
    # before touching Docker/gateway/real preflight, and delegate other -c calls.
    (venv_bin / "python").write_text(
        f"#!{sys.executable}\n"
        "import os, subprocess, sys\n"
        "if len(sys.argv) > 1 and sys.argv[1].endswith('render_config.py'):\n"
        f"    open({str(recorded_args)!r}, 'w').write('\\n'.join(sys.argv[2:]))\n"
        "    raise SystemExit(0)\n"
        "if len(sys.argv) > 1 and sys.argv[1].endswith('preflight.py'):\n"
        "    val = os.environ.get('LOOPX_CODEX_TURN_TIMEOUT_SEC', '<UNSET>')\n"
        f"    open({str(recorded_env)!r}, 'w').write(val)\n"
        "    raise SystemExit(99)\n"
        f"raise SystemExit(subprocess.call([{sys.executable!r}, *sys.argv[1:]]))\n"
    )
    (venv_bin / "python").chmod(0o755)
    stub_bin = tmp_path / "stub_bin"
    stub_bin.mkdir(exist_ok=True)
    for exe in (stub_bin / "codex", tmp_path / "py" / "bin" / "python3", tmp_path / "node" / "bin" / "node"):
        exe.parent.mkdir(parents=True, exist_ok=True)
        exe.write_text("#!/bin/sh\nexit 0\n")
        exe.chmod(0o755)
    (stub_bin / "docker").write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *'.Internal'*) echo true ;;\n"
        "  *'.Gateway'*) echo 192.0.2.1 ;;\n"
        "  *) exit 0 ;;\n"
        "esac\n"
    )
    (stub_bin / "docker").chmod(0o755)
    env = {
        "PATH": f"{stub_bin}:{os.environ['PATH']}",
        "LHTB_ROOT": str(tmp_path),
        "OPENAI_BASE_URL": "http://192.0.2.1:8000/v1",
        "OPENAI_API_KEY": "x",
        "CODEX_BIN": str(stub_bin / "codex"),
        "LOOPX_PORTABLE_PYTHON": str(tmp_path / "py"),
        "LOOPX_NODE_DIR": str(tmp_path / "node"),
        "LOOPX_ITERATION_CONTEXT": "resume",
        **extra_env,
    }
    result = subprocess.run(
        ["bash", str(run_sh), "preflight"],
        capture_output=True, text=True, timeout=30, env=env,
    )
    return result, recorded_args, recorded_env


def test_run_sh_allows_unset_turn_timeout_by_default_and_unsets_env(tmp_path):
    result, recorded_args, recorded_env = _run_lhtb_sh_preflight_stub(tmp_path, {})
    assert result.returncode == 99, result.stderr
    args_text = recorded_args.read_text()
    assert "--turn-timeout" not in args_text
    assert recorded_env.read_text() == "<UNSET>"


def test_run_sh_accepts_valid_turn_timeout_override_and_forwards_it(tmp_path):
    result, recorded_args, recorded_env = _run_lhtb_sh_preflight_stub(
        tmp_path, {"LOOPX_CODEX_TURN_TIMEOUT_SEC": "4700"},
    )
    assert result.returncode == 99, result.stderr
    args_lines = recorded_args.read_text().splitlines()
    idx = args_lines.index("--turn-timeout")
    assert args_lines[idx + 1] == "4700"
    assert recorded_env.read_text() == "4700"


@pytest.mark.parametrize("bad_value,expected_error", [
    ("abc", "numeric configuration expected, got: abc"),
    ("0", "LOOPX_CODEX_TURN_TIMEOUT_SEC must be positive, got: 0"),
    ("4930", "scheduler timeout must exceed Codex timeout plus 150s cleanup allowance"),
])
def test_run_sh_rejects_invalid_turn_timeout_override(tmp_path, bad_value, expected_error):
    result, recorded_args, _ = _run_lhtb_sh_preflight_stub(
        tmp_path, {"LOOPX_CODEX_TURN_TIMEOUT_SEC": bad_value},
    )
    assert result.returncode == 1
    assert expected_error in result.stderr
    assert not recorded_args.exists()


def test_lhtb_env_example_leaves_turn_timeout_unset_by_default():
    env_example = Path(__file__).resolve().parents[1] / "LHTB" / ".env.example"
    active_lines = [
        line.strip()
        for line in env_example.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert not any(line.startswith("LOOPX_CODEX_TURN_TIMEOUT_SEC=") for line in active_lines)
