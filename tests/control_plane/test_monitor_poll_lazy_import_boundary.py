from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _probe_loaded_modules(module_name: str, forbidden: list[str]) -> list[str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "PYTHONSAFEPATH": "1",
    }
    script = (
        "import importlib, json, sys\n"
        f"importlib.import_module({module_name!r})\n"
        f"forbidden = {forbidden!r}\n"
        "print(json.dumps([name for name in forbidden if name in sys.modules]))\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return list(json.loads(completed.stdout))


@pytest.mark.parametrize(
    "module_name",
    [
        "loopx.history",
        "loopx.control_plane.quota.recent_runs",
        "loopx.control_plane.quota.slot_preview_settlement",
        "loopx.quota",
    ],
)
def test_monitor_poll_runtime_is_not_eagerly_imported_for_classification_constant(
    module_name: str,
) -> None:
    loaded = _probe_loaded_modules(
        module_name,
        [
            "loopx.control_plane.quota.monitor_poll",
            "loopx.control_plane.quota.monitor_poll_lease_transport",
        ],
    )
    assert loaded == []


def test_quota_monitor_poll_classification_and_lazy_reexport_parity() -> None:
    import loopx.history as history_mod
    import loopx.quota as quota_mod
    from loopx.control_plane.quota import monitor_poll, monitor_poll_lease_transport, policy_constants

    assert policy_constants.QUOTA_MONITOR_POLL_CLASSIFICATION == "quota_monitor_poll"
    assert history_mod.QUOTA_MONITOR_POLL_CLASSIFICATION == policy_constants.QUOTA_MONITOR_POLL_CLASSIFICATION
    assert monitor_poll.QUOTA_MONITOR_POLL_CLASSIFICATION == policy_constants.QUOTA_MONITOR_POLL_CLASSIFICATION
    assert (
        monitor_poll_lease_transport.QUOTA_MONITOR_POLL_CLASSIFICATION
        == policy_constants.QUOTA_MONITOR_POLL_CLASSIFICATION
    )
    assert quota_mod.build_quota_monitor_poll_event is monitor_poll.build_quota_monitor_poll_event
    assert (
        quota_mod.record_quota_monitor_poll_for_decision
        is monitor_poll.record_quota_monitor_poll_for_decision
    )
    assert quota_mod.resolve_monitor_poll_target is monitor_poll.resolve_monitor_poll_target


def test_record_quota_monitor_poll_honors_falsy_bound_callables(monkeypatch, tmp_path) -> None:
    import loopx.quota as quota_mod
    from loopx.control_plane.quota import monitor_poll

    class FalsyResolver(list):
        def __call__(self, *args, **kwargs):
            self.append((args, kwargs))
            return ("todo_falsy_resolved", None)

    class FalsyRecorder(list):
        def __call__(self, *args, **kwargs):
            self.append((args, kwargs))
            return {"ok": True, "dry_run": True, "recorded_via": "falsy_recorder"}

    def _boom(*_args, **_kwargs):
        raise AssertionError("underlying monitor_poll function must not be called")

    falsy_resolve = FalsyResolver()
    falsy_record = FalsyRecorder()
    assert not bool(falsy_resolve) and not bool(falsy_record)

    monkeypatch.setattr(monitor_poll, "resolve_monitor_poll_target", _boom)
    monkeypatch.setattr(monitor_poll, "record_quota_monitor_poll_for_decision", _boom)
    monkeypatch.setattr(quota_mod, "resolve_monitor_poll_target", falsy_resolve, raising=False)
    monkeypatch.setattr(quota_mod, "record_quota_monitor_poll_for_decision", falsy_record, raising=False)
    monkeypatch.setattr(quota_mod, "overlay_active_turn_retries", lambda status, **_kw: status)
    monkeypatch.setattr(
        quota_mod,
        "build_quota_should_run",
        lambda *_a, **_kw: {"ok": True, "goal_id": "demo-goal", "runtime_root": str(tmp_path)},
    )

    result = quota_mod.record_quota_monitor_poll(
        {"ok": True, "runtime_root": str(tmp_path), "goals": []},
        registry_path=tmp_path / "registry.json",
        goal_id="demo-goal",
        execute=False,
    )
    assert result["recorded_via"] == "falsy_recorder"
    assert len(falsy_resolve) == 1
    assert len(falsy_record) == 1
    assert quota_mod.resolve_monitor_poll_target is falsy_resolve
    assert quota_mod.record_quota_monitor_poll_for_decision is falsy_record
