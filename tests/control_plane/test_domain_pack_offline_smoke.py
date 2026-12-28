"""The local network check never supplies production qualification evidence."""

from __future__ import annotations

import errno
import json
import runpy
import socket
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from loopx.control_plane.runtime import byoc_zero_egress

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "examples/control_plane/domain-pack-local-worktree-smoke.py"
)


def test_linux_worker_requires_live_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    check = runpy.run_path(str(SCRIPT))["check_worker_network"]
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LOOPX_BYOC_ZERO_EGRESS", "1")
    guard = MagicMock(side_effect=[None, {"ready": False}, {"ready": True}])
    monkeypatch.setattr(byoc_zero_egress, "inspect_byoc_zero_egress", guard)
    for _ in range(2):
        with pytest.raises(SystemExit, match="Linux BYOC"):
            check()
    check()
    assert guard.call_count == 3


def test_macos_requires_both_denials(monkeypatch: pytest.MonkeyPatch) -> None:
    check = runpy.run_path(str(SCRIPT))["check_worker_network"]
    monkeypatch.setattr(sys, "platform", "darwin")
    probe = MagicMock()
    probe.return_value.__enter__.return_value.connect_ex.side_effect = [
        errno.ECONNREFUSED,
        errno.EPERM,
    ]
    monkeypatch.setattr(socket, "socket", probe)
    node = MagicMock(
        return_value=subprocess.CompletedProcess([], 0, stdout="ECONNREFUSED\n")
    )
    monkeypatch.setattr(subprocess, "run", node)
    with pytest.raises(SystemExit, match="Python network"):
        check()
    node.assert_not_called()
    with pytest.raises(SystemExit, match="Node network"):
        check()


def test_failed_worker_never_retries_unrestricted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launch = runpy.run_path(str(SCRIPT))["run_offline"]
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LOOPX_BYOC_ZERO_EGRESS", "1")
    monkeypatch.setenv("NODE_OPTIONS", "--inspect")
    worker = MagicMock(return_value=subprocess.CompletedProcess([], 1, stdout=""))
    monkeypatch.setattr(subprocess, "run", worker)
    with pytest.raises(SystemExit, match="Offline smoke failed"):
        launch()
    worker.assert_called_once()
    assert "NODE_OPTIONS" not in worker.call_args.kwargs["env"]
    assert worker.call_args.kwargs["env"]["LOOPX_EFFECT_RUNTIME_TRANSPORT"] == "stdio"
    assert worker.call_args.kwargs["env"]["LOOPX_USAGE_PING"] == "0"


@pytest.mark.skipif(
    sys.platform != "darwin" or not Path("/usr/bin/sandbox-exec").is_file(),
    reason="requires the macOS network sandbox",
)
def test_offline_samples_retain_counterexamples_and_refusals() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--offline"],
        check=True,
        capture_output=True,
        text=True,
        timeout=150,
    )
    report = json.loads(result.stdout)
    assert report["network_check"] == "macos_network_denied"
    assert report["ok"] and report["scope"] == "local_synthetic"
    samples = {sample["pack"]: sample for sample in report["samples"]}
    for name in ("sample.pipeline", "sample.interaction"):
        sample = samples[name]
        assert len(sample["counterexamples"]) == sample["cases_passed"] >= 2
        assert all(
            case["expected"] != case["observed"] for case in sample["counterexamples"]
        )
        assert "WRITE_BOUNDARY_VIOLATION" in sample["verify_tree_violations"]
        assert (
            "byoc_zero_egress_guard_unavailable" in sample["qualification_violations"]
        )
