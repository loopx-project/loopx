from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys


REPO_ROOT = Path(__file__).resolve().parents[2]


def _probe_import(statement: str, forbidden: list[str]) -> list[str]:
    script = (
        "import json, sys\n"
        f"{statement}\n"
        f"forbidden = {forbidden!r}\n"
        "print(json.dumps([name for name in forbidden if name in sys.modules]))\n"
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"LOOPX_RUNTIME_ROOT", "CODEX_HOME"}
    }
    env["PYTHONPATH"] = str(REPO_ROOT)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_reward_memory_experiment_import_defers_context_providers() -> None:
    loaded = _probe_import(
        "import loopx.capabilities.reward_memory.experiment",
        [
            "loopx.capabilities.context_providers",
            "loopx.capabilities.context_providers.base",
            "loopx.capabilities.context_providers.openviking_scope",
        ],
    )
    assert loaded == []


def test_periodic_report_pending_intent_import_defers_request_and_rendering_modules() -> None:
    loaded = _probe_import(
        "import loopx.capabilities.periodic_report.pending_intent",
        [
            "loopx.capabilities.periodic_report.request_action",
            "loopx.capabilities.periodic_report.presets",
            "loopx.capabilities.periodic_report.blocker_digest",
            "loopx.capabilities.periodic_report.adapters",
            "loopx.capabilities.periodic_report.bindings",
            "loopx.capabilities.periodic_report.audience",
            "loopx.capabilities.periodic_report.post_writeback_hook",
        ],
    )
    assert loaded == []


def test_lazy_exports_preserve_identity_and_monkeypatch(monkeypatch) -> None:
    from loopx.capabilities.context_providers import openviking_scope
    from loopx.capabilities.periodic_report import pending_intent
    from loopx.capabilities.reward_memory import experiment

    assert experiment.classify_openviking_scope is openviking_scope.classify_openviking_scope
    assert callable(experiment.build_context_provider)
    assert callable(pending_intent.periodic_report_request_intents)
    assert callable(pending_intent.settle_periodic_report_request)
    sentinel = object()
    monkeypatch.setattr(experiment, "build_context_provider", sentinel)
    assert experiment._lazy("build_context_provider") is sentinel
