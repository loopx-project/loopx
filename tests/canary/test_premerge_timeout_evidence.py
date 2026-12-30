from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.canary import runner
from loopx.canary.planner import REPO_ROOT
from loopx.canary.premerge import _gate_status, _run_gate_check, downgrade_inherited_baseline_failures
from loopx.canary.runner import run_canary_smoke_check
from loopx.extensions import process_runtime


@pytest.mark.parametrize(("script", "override", "expected"), [
    ("install-local-smoke.py", None, 600),
    ("codex-cli-packaged-install-smoke.py", None, 600),
    ("other/install-local-smoke.py", None, 120),
    ("install-local-smoke.py", 120, 120),
])
def test_install_check_limit(tmp_path, monkeypatch, script, override, expected):
    path = tmp_path / "examples" / script
    path.parent.mkdir(parents=True)
    path.touch()
    communicate = subprocess.Popen.communicate

    def capture(process, *, timeout):
        assert timeout == expected
        return communicate(process, timeout=timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", capture)
    result = run_canary_smoke_check(
        {"command": f"python3 examples/{script}"}, repo_root=tmp_path, timeout_seconds=override,
    )
    assert result["ok"] and result["timeout_seconds"] == expected


@pytest.mark.skipif(os.name != "posix", reason="POSIX subprocess partial timeout capture")
@pytest.mark.parametrize("entrypoint", ["catalog", "direct"])
def test_timeout_retains_bounded_utf8_diagnostics(tmp_path: Path, entrypoint: str) -> None:
    script = tmp_path / "examples" / "timeout.py"
    script.parent.mkdir()
    script.write_text(
        "import sys, time\n"
        "sys.stdout.reconfigure(encoding='utf-8')\n"
        "sys.stderr.reconfigure(encoding='utf-8')\n"
        "print('🔎' * 900 + 'validation started', flush=True)\n"
        "print('正在校验', file=sys.stderr, flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    if entrypoint == "catalog":
        result = run_canary_smoke_check(
            {"command": "python3 examples/timeout.py"},
            repo_root=tmp_path,
            timeout_seconds=2,
        )
    else:
        result = _run_gate_check(
            check_id="timeout",
            argv=[sys.executable, str(script)],
            reason="Timeout evidence fixture",
            execute=True,
            timeout_seconds=2,
            repo_root=tmp_path,
        )

    assert result["status"] == "timed_out"
    assert result["ok"] is False
    assert result["returncode"] is None
    assert result["stdout_tail"] == ("🔎" * 900 + "validation started\n")[-800:]
    assert result["stderr_tail"] == "正在校验\n"


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group cleanup observation")
def test_timeout_retains_evidence_when_group_exit_is_unconfirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "examples" / "timeout.py"
    script.parent.mkdir()
    script.write_text(
        "import time\n"
        "print('validation started', flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(runner.tempfile, "tempdir", str(tmp_path))
    terminate = runner.force_terminate_process

    def unconfirmed(process, *, process_tree_owned):
        # Retire the actual test process before simulating an unavailable
        # observation, so the retained fixture is safe for pytest to remove.
        terminate(process, process_tree_owned=process_tree_owned)
        raise TimeoutError("process group exit could not be confirmed")

    monkeypatch.setattr(runner, "force_terminate_process", unconfirmed)
    result = run_canary_smoke_check(
        {"command": "python3 examples/timeout.py"}, repo_root=tmp_path, timeout_seconds=2,
    )

    assert result["status"] == "timed_out"
    assert result["ok"] is False and result["returncode"] is None
    assert result["stdout_tail"] == "validation started\n"
    fixture_root, = tmp_path.glob("loopx-smoke-*")
    assert fixture_root.is_dir()
    assert str(fixture_root) in result["reason"]
    assert "process group exit could not be confirmed" in result["reason"]


def test_timeout_preserves_fixture_when_windows_leader_exited_but_pipes_are_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = tmp_path / "examples" / "timeout.py"
    script.parent.mkdir()
    script.touch()
    monkeypatch.setattr(runner.tempfile, "tempdir", str(tmp_path))
    # Model Windows process ownership, but keep the real fixture link checks.
    monkeypatch.setattr(
        process_runtime, "os", SimpleNamespace(name="nt", path=os.path, lstat=os.lstat),
    )

    def close():
        pytest.fail("a descendant can still own the output pipe")

    def communicate(*, timeout):
        raise subprocess.TimeoutExpired(str(script), timeout, output=b"partial output")

    pipe = SimpleNamespace(close=close)
    exited_leader = SimpleNamespace(
        stdout=pipe, stderr=pipe, communicate=communicate, poll=lambda: 0, wait=lambda *, timeout: 0,
    )
    monkeypatch.setattr(runner.subprocess, "Popen", lambda *args, **kwargs: exited_leader)
    result = run_canary_smoke_check(
        {"command": "python3 examples/timeout.py"}, repo_root=tmp_path, timeout_seconds=2,
    )

    assert result["status"] == "timed_out"
    assert result["ok"] is False and result["returncode"] is None
    assert result["stdout_tail"] == "partial output"
    fixture_root, = tmp_path.glob("loopx-smoke-*")
    assert fixture_root.is_dir()
    assert str(fixture_root) in result["reason"]
    assert "cleanup unconfirmed after leader exit" in result["reason"]
    assert "fixture cleanup failed" not in result["reason"]


@pytest.mark.parametrize(
    ("status", "diagnostic"),
    [("timed_out", "scanning started\n"), ("failed", "")],
)
def test_incomplete_ratchet_stays_failed(status: str, diagnostic: str) -> None:
    run = {
        "ok": False,
        "failure_count": 1,
        "selected_checks": [{
            "ok": False,
            "status": status,
            "returncode": None if status == "timed_out" else 1,
            "command": "python3 examples/control_plane/control-plane-maintainability-ratchet-smoke.py",
            "stdout_tail": diagnostic,
        }],
    }

    result = downgrade_inherited_baseline_failures(run, changed_files=["loopx/canary/premerge.py"])

    assert result is not None
    assert result["ok"] is False
    assert result["failure_count"] == 1
    assert result["selected_checks"][0]["status"] == status



def test_premerge_rejects_ratchet_config_error_before_report(tmp_path: Path) -> None:
    relative_script = Path("examples/control_plane/control-plane-maintainability-ratchet-smoke.py")
    script = tmp_path / relative_script
    script.parent.mkdir(parents=True)
    bad_baseline = tmp_path / "broken-baseline.json"
    bad_baseline.write_text("{", encoding="utf-8")
    script.write_text(
        "import runpy\n"
        "from pathlib import Path\n"
        "from loopx.canary import maintainability_ratchet\n"
        f"maintainability_ratchet.MODULE_METRIC_BASELINE_PATH = Path({str(bad_baseline)!r})\n"
        f"runpy.run_path({str(REPO_ROOT / relative_script)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    result = run_canary_smoke_check(
        {"command": f"python3 {relative_script.as_posix()}"},
        repo_root=tmp_path,
    )
    assert result["returncode"] == 1
    assert "JSONDecodeError" in result["stderr_tail"]

    changed_files = ["loopx/canary/premerge.py"]
    run = downgrade_inherited_baseline_failures(
        {"ok": False, "failure_count": 1, "selected_checks": [result]},
        changed_files=changed_files,
    )
    assert run is not None
    gate = _gate_status(
        execute=True,
        changed_files=changed_files,
        direct_checks=[],
        catalog_run=run,
        risk_profile_run=None,
        boundary_run=None,
        manual_holds=[],
    )
    assert gate["merge_gate_passed"] is False
    assert result["status"] == "failed"
