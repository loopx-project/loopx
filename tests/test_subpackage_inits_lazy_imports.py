from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_fresh(code: str) -> dict[str, object]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    env["PYTHONSAFEPATH"] = "1"
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        text=True,
        capture_output=True,
        check=True,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_importing_dsh_sinks_and_openviking_packages_defers_submodules() -> None:
    result = _run_fresh(
        """
import json, sys, warnings
with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    import loopx.dsh_goal_mode as dsh_compat
import loopx.hosts.dsh as dsh
import loopx.presentation.sinks as sinks
import loopx.extensions.openviking_periodic_report as ov_report
import loopx.extensions.openviking_semantic_preference as ov_pref

forbidden = [
    "loopx.hosts.dsh.turn_host_adapter",
    "loopx.presentation.sinks.openviking_periodic_report",
    "loopx.extensions.openviking_periodic_report.activation",
    "loopx.extensions.openviking_semantic_preference.provider",
]
print(json.dumps({
    "dsh_mod": dsh.ADAPTER_MODULE,
    "compat_all": len(dsh_compat.__all__) >= 20,
    "sinks_all": sinks.__all__,
    "ov_report_all": len(ov_report.__all__) == 5,
    "ov_pref_all": ov_pref.__all__,
    "loaded_forbidden": [mod for mod in forbidden if mod in sys.modules],
}))
"""
    )
    assert result["dsh_mod"] == "loopx.hosts.dsh"
    assert result["compat_all"] is True
    assert result["sinks_all"] == ["periodic_report_openviking_sink_adapter"]
    assert result["ov_report_all"] is True
    assert result["ov_pref_all"] == ["main", "run"]
    assert result["loaded_forbidden"] == []


def test_lazy_subpackage_inits_preserve_exact_identity_and_attribute_error() -> None:
    from loopx.extensions import openviking_periodic_report, openviking_semantic_preference
    from loopx.extensions.openviking_periodic_report import activation
    from loopx.extensions.openviking_semantic_preference import provider
    from loopx.hosts import dsh
    from loopx.hosts.dsh import turn_host_adapter
    from loopx.presentation import sinks
    from loopx.presentation.sinks import openviking_periodic_report as sink_mod

    assert dsh.run_dsh_turn is turn_host_adapter.run_dsh_turn
    assert dsh.DSH_HOST_CAPABILITIES is turn_host_adapter.DSH_HOST_CAPABILITIES
    assert sinks.periodic_report_openviking_sink_adapter is sink_mod.periodic_report_openviking_sink_adapter
    assert (
        openviking_periodic_report.resolve_openviking_periodic_report_activation
        is activation.resolve_openviking_periodic_report_activation
    )
    assert openviking_semantic_preference.run is provider.run
    for mod in (dsh, sinks, openviking_periodic_report, openviking_semantic_preference):
        try:
            getattr(mod, "__nonexistent_lazy_pkg_symbol__")
        except AttributeError:
            pass
        else:
            raise AssertionError(f"{mod.__name__} must raise AttributeError")
