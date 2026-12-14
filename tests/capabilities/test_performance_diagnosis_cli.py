"""Preserve CLI compatibility while loading only the requested command."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]


def run_cli(
    module: str, args: list[str], *, environment: dict[str, str] | None = None,
    forbidden_modules: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    # A common program name makes argparse output directly comparable.
    script = f"""
import sys
sys.argv[0] = 'loopx'
from {module} import main
code = main()
for module in {forbidden_modules!r}:
    assert module not in sys.modules, 'unexpected import: ' + module
raise SystemExit(code)
"""
    return subprocess.run(
        [sys.executable, "-c", script, *args],
        cwd=ROOT, env={**os.environ, **(environment or {}), "LOOPX_USAGE_PING": "0"},
        capture_output=True, text=True, timeout=45,
    )


@pytest.mark.parametrize("args,code", [
    (["performance-diagnosis", "--help"], 0),
    (["performance-diagnosis", "plan", "--help"], 0),
    (["performance-diagnosis", "inspect", "--help"], 0),
    (["--format=json", "performance-diagnosis", "plan", "--help"], 0),
    (["--registry=missing.json", "--runtime-root=missing", "--cli-bin=loopx", "performance-diagnosis", "inspect", "--help"], 0),
    (["performance-diagnosis"], 2),
    (["performance-diagnosis", "unknown"], 2),
    (["performance-diagnosis", "plan"], 2),
    (["performance-diagnosis", "plan", "--tool", "node-cpu"], 2),
    (["performance-diagnosis", "inspect"], 2),
    (["performance-diagnosis", "inspect", "--profile-json", "missing.json", "--top", "invalid"], 2),
    (["performance-diagnosis", "inspect", "--profile-json", "missing.json", "--unknown"], 2),
    (["performance-diagnosis", "inspect", "--profile-json", "missing.json", "--format", "invalid"], 2),
    (["performance-diagnosis", "inspect", "--profile", "missing.json"], 2),
    (["--format", "invalid", "performance-diagnosis", "inspect", "--help"], 2),
    (["--registry"], 2),
])
def test_parser_matches_full_cli(args: list[str], code: int) -> None:
    full = run_cli("loopx.cli", args)
    entry = run_cli("loopx.entrypoint", args)
    assert full.returncode == entry.returncode == code
    assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)


@pytest.mark.parametrize("action", ["plan", "inspect"])
@pytest.mark.parametrize("global_format,local_format", [("json", None), ("markdown", None), ("markdown", "json")])
def test_real_dispatch_matches_full_cli(tmp_path: Path, action, global_format, local_format) -> None:
    source = tmp_path / "input.json"
    if action == "plan":
        source.write_text(json.dumps(["node", "work.js"]), encoding="utf-8")
        options = ["--tool=node-cpu", f"--command-json={source}", f"--output-directory={tmp_path / 'capture'}"]
    else:
        source.write_text(json.dumps({
            "startTime": 0, "endTime": 1000,
            "nodes": [{"id": 1, "callFrame": {"functionName": "work"}}],
            "samples": [1], "timeDeltas": [1000],
        }), encoding="utf-8")
        options = [f"--profile-json={source}", "--top=1"]
    args = ["--registry", str(tmp_path / "absent-registry.json"),
            "--runtime-root", str(tmp_path / "absent-runtime"), "--cli-bin", "loopx",
            "--format", global_format, "performance-diagnosis", action, *options]
    if local_format:
        args += ["--format", local_format]
    full = run_cli("loopx.cli", args)
    entry = run_cli("loopx.entrypoint", args, forbidden_modules=("loopx.cli", "loopx.chat"))
    assert full.returncode == entry.returncode == 0, full.stderr + entry.stderr
    assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)
    assert not (tmp_path / "absent-registry.json").exists()
    assert not (tmp_path / "capture").exists()
    payload = json.loads(entry.stdout) if (local_format or global_format) == "json" else None
    if payload is not None:
        claim = "execution_performed" if action == "plan" else "root_cause_proven"
        assert payload[claim] is False


@pytest.mark.parametrize("content", [None, "{invalid", "{}"])
def test_input_errors_match_full_cli(tmp_path: Path, content) -> None:
    source = tmp_path / "profile.json"
    if content is not None:
        source.write_text(content, encoding="utf-8")
    args = ["performance-diagnosis", "inspect", "--profile-json", str(source), "--format=json"]
    full = run_cli("loopx.cli", args)
    entry = run_cli("loopx.entrypoint", args)
    assert full.returncode == entry.returncode == 1
    assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)
    assert json.loads(entry.stdout)["ok"] is False


def test_missing_node_has_same_actionable_failure(tmp_path: Path) -> None:
    source = tmp_path / "argv.json"
    source.write_text('["node", "work.js"]', encoding="utf-8")
    args = ["performance-diagnosis", "plan", "--tool=node-cpu", "--command-json", str(source),
            "--output-directory", str(tmp_path / "capture"), "--format=json"]
    environment = {"PATH": str(tmp_path / "empty-path"), "TMPDIR": str(tmp_path)}
    full = run_cli("loopx.cli", args, environment=environment)
    entry = run_cli("loopx.entrypoint", args, environment=environment)
    assert full.returncode == entry.returncode == 1
    assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)
    payload = json.loads(entry.stdout)
    assert payload["ok"] is False
    assert "Node.js" in payload["error"]


@pytest.mark.parametrize("action", [[], ["plan"], ["inspect"]])
def test_help_needs_no_runtime_or_optional_stack(tmp_path: Path, action) -> None:
    script = f"""
import importlib.abc
import sys

forbidden = ('loopx.cli', 'loopx.control_plane.effect_runtime',
             'loopx.chat', 'loopx.capabilities.auto_research')
class BlockOptionalImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if any(fullname == name or fullname.startswith(name + '.') for name in forbidden):
            raise AssertionError('help imported ' + fullname)
sys.meta_path.insert(0, BlockOptionalImports())
def audit(event, args):
    if event in ('subprocess.Popen', 'os.system', 'os.posix_spawn', 'socket.connect', 'socket.getaddrinfo'):
        raise AssertionError('help attempted ' + event)
sys.addaudithook(audit)
from loopx.entrypoint import main
raise SystemExit(main(['performance-diagnosis', *{action!r}, '--help']))
"""
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True, timeout=15,
        env={**os.environ, "PATH": str(tmp_path / "no-executables"), "LOOPX_USAGE_PING": "0"},
    )
    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


def test_plan_and_inspect_reject_invalid_paths_and_json_fail_closed(tmp_path: Path) -> None:
    existing_file = tmp_path / "existing.txt"
    existing_file.write_text("not a directory", encoding="utf-8")
    broken_link = tmp_path / "broken.json"
    broken_link.symlink_to(tmp_path / "missing-target.json")
    bad_utf8 = tmp_path / "bad-utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    out_dir = tmp_path / "capture"

    invalid_inputs = [
        ("", "non-empty"),
        ("   ", "non-empty"),
        (str(tmp_path), "directory"),
        (str(broken_link), "broken symlink"),
        (str(existing_file / "child.json"), "non-directory parent"),
        (str(broken_link / "child.json"), "broken symlink parent"),
        (str(bad_utf8), "valid UTF-8 JSON"),
    ]
    if os.name != "nt":
        invalid_inputs.append(("~loopx-missing-account/input.json", "home directory"))

    for raw_path, expected in invalid_inputs:
        plan_args = [
            "performance-diagnosis", "plan", "--tool=node-cpu",
            f"--command-json={raw_path}", f"--output-directory={out_dir}", "--format=json",
        ]
        inspect_args = [
            "performance-diagnosis", "inspect", f"--profile-json={raw_path}", "--format=json",
        ]
        for flag, args in (("--command-json", plan_args), ("--profile-json", inspect_args)):
            full = run_cli("loopx.cli", args)
            entry = run_cli("loopx.entrypoint", args)
            assert full.returncode == entry.returncode == 1, (flag, raw_path, entry.stdout, entry.stderr)
            assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)
            assert "Traceback" not in entry.stderr
            payload = json.loads(entry.stdout)
            assert payload["ok"] is False
            assert flag in payload["error"]
            assert expected in payload["error"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO not supported on this platform")
def test_non_regular_fifo_input_is_rejected_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "stream.json"
    os.mkfifo(fifo)
    args = ["performance-diagnosis", "inspect", "--profile-json", str(fifo), "--format=json"]
    entry = run_cli("loopx.entrypoint", args)
    assert entry.returncode == 1
    payload = json.loads(entry.stdout)
    assert payload["ok"] is False
    assert "--profile-json" in payload["error"]
    assert "regular file" in payload["error"]


def test_plan_rejects_invalid_output_directory_and_profiler_executable(tmp_path: Path) -> None:
    cmd_json = tmp_path / "cmd.json"
    cmd_json.write_text(json.dumps(["node", "work.js"]), encoding="utf-8")
    existing_file = tmp_path / "file-target"
    existing_file.write_text("file", encoding="utf-8")
    broken_link = tmp_path / "broken-dir"
    broken_link.symlink_to(tmp_path / "missing-dir")

    bad_dirs = [
        ("", "non-empty"),
        ("   ", "non-empty"),
        (str(existing_file), "directory, not a file"),
        (str(existing_file / "nested" / "capture"), "non-directory parent"),
        (str(broken_link), "broken symlink"),
        (str(broken_link / "capture"), "broken symlink parent"),
    ]
    if os.name != "nt":
        bad_dirs.append(("~loopx-missing-account/capture", "home directory"))

    for bad_dir, expected in bad_dirs:
        args = [
            "performance-diagnosis", "plan", "--tool=node-cpu",
            f"--command-json={cmd_json}", f"--output-directory={bad_dir}", "--format=json",
        ]
        full = run_cli("loopx.cli", args)
        entry = run_cli("loopx.entrypoint", args)
        assert full.returncode == entry.returncode == 1, (bad_dir, entry.stdout, entry.stderr)
        assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)
        payload = json.loads(entry.stdout)
        assert payload["ok"] is False
        assert "--output-directory" in payload["error"]
        assert expected in payload["error"]

    out_dir = tmp_path / "capture"
    bad_execs = [
        ("py-spy", "", "non-empty"),
        ("py-spy", "   ", "non-empty"),
        ("py-spy", str(tmp_path), "not a directory"),
        ("py-spy", str(broken_link), "broken symlink"),
        ("node-cpu", "/opt/bin/py-spy", "only supported for py-spy"),
        ("pyinstrument", "/opt/bin/py-spy", "only supported for py-spy"),
    ]
    if os.name != "nt":
        bad_execs.append(("py-spy", "~loopx-missing-account/py-spy", "home directory"))

    for tool, exec_arg, expected in bad_execs:
        cmd_for_tool = tmp_path / f"cmd-{tool}.json"
        cmd_for_tool.write_text(
            json.dumps(["python", "-m", "example"] if tool == "pyinstrument" else ["node", "work.js"]),
            encoding="utf-8",
        )
        args = [
            "performance-diagnosis", "plan", f"--tool={tool}",
            f"--command-json={cmd_for_tool}", f"--output-directory={out_dir}",
            f"--profiler-executable={exec_arg}", "--format=json",
        ]
        full = run_cli("loopx.cli", args)
        entry = run_cli("loopx.entrypoint", args)
        assert full.returncode == entry.returncode == 1, (tool, exec_arg, entry.stdout, entry.stderr)
        assert (entry.stdout, entry.stderr) == (full.stdout, full.stderr)
        payload = json.loads(entry.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]
    assert not out_dir.exists()


def test_plan_expands_tilde_paths_and_preserves_relative_and_bare_executable(tmp_path: Path) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    cmd_json = fake_home / "cmd.json"
    cmd_json.write_bytes(b"\xef\xbb\xbf" + json.dumps(["python", "app.py"]).encode("utf-8"))
    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}

    tilde_res = run_cli(
        "loopx.entrypoint",
        [
            "performance-diagnosis", "plan", "--tool=py-spy",
            "--command-json=~/cmd.json", "--output-directory=~/capture",
            "--profiler-executable=~/bin/py-spy", "--format=json",
        ],
        environment=env,
    )
    assert tilde_res.returncode == 0, tilde_res.stdout + tilde_res.stderr
    tilde_payload = json.loads(tilde_res.stdout)
    assert tilde_payload["profile_argv"][0] == str(fake_home / "bin" / "py-spy")
    assert tilde_payload["artifact"] == str(fake_home / "capture" / "profile.speedscope.json")
    assert not (fake_home / "capture").exists()

    # A bare executable name is resolved via PATH, so a same-named local directory must not fail validation.
    cwd_with_dir = tmp_path / "work"
    (cwd_with_dir / "py-spy").mkdir(parents=True)
    result = subprocess.run(
        [
            sys.executable, "-m", "loopx.entrypoint", "--format=json",
            "performance-diagnosis", "plan", "--tool=py-spy",
            f"--command-json={cmd_json}", "--output-directory=.local/capture",
            "--profiler-executable=py-spy",
        ],
        cwd=cwd_with_dir,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
        capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    rel_payload = json.loads(result.stdout)
    assert rel_payload["profile_argv"][0] == "py-spy"
    assert rel_payload["artifact"] == str(Path(".local/capture/profile.speedscope.json"))
    assert not (cwd_with_dir / ".local").exists()
