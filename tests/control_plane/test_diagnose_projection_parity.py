"""Exercise a whole multi-goal diagnosis with structured host inputs."""

from __future__ import annotations

from enum import Enum
from types import MappingProxyType
import pytest

from pathlib import Path
from loopx import diagnose
from loopx.control_plane.effect_runtime import effect_runtime_projection_result
from loopx.control_plane.status import diagnose_projection


class WaitingEnum(str, Enum):
    EXTERNAL_EVIDENCE = "external_evidence"


def test_multi_goal_diagnosis_bounded_and_non_mutating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real_rpc = effect_runtime_projection_result

    def spy_rpc(method: str, params: dict[str, object]) -> object:
        for row in params.get("rows", []):
            assert "work_lane_contract" not in row["quota"] and "goal_boundary" not in row["quota"]
        calls.append(f"{method}:{params.get('operation')}")
        return real_rpc(method, params)

    monkeypatch.setattr(diagnose_projection, "effect_runtime_projection_result", spy_rpc)

    quota_source = MappingProxyType(
        {
            "ok": True,
            "decision": "hold",
            "should_run": False,
            "agent_scope_frontier": {"allowed": {"lane-b", "lane-a"}, "caps": ("net",)},
            "work_lane_contract": {"lane": "test"},
            "goal_boundary": {"mode": "bounded"},
            "untracked_key": "drop-me",
        }
    )
    items = [MappingProxyType({"goal_id": str(i), "waiting_on": WaitingEnum.EXTERNAL_EVIDENCE}) for i in range(8)]
    monkeypatch.setattr(diagnose, "collect_status", lambda **kw: {"ok": True, "attention_queue": {"items": items}})
    monkeypatch.setattr(diagnose, "build_quota_should_run", lambda *a, **kw: quota_source)
    packet = diagnose.collect_diagnosis(registry_path=Path("registry.json"), runtime_root_override=None, limit=8)
    markdown = diagnose.render_diagnosis_markdown(packet)
    assert [g["goal_id"] for g in packet["goals"]] == [str(i) for i in range(8)]
    assert "external_evidence_attention" in markdown
    assert len(calls) <= 3
    assert isinstance(quota_source["agent_scope_frontier"]["allowed"], set)
    assert packet["selected"]["work_lane_contract"] == {"lane": "test"}
    assert packet["selected"]["goal_boundary"] == {"mode": "bounded"}
    signals = packet["selected"]["quota_signals"]
    assert "untracked_key" not in signals
    assert signals["agent_scope_frontier"] == {"allowed": ["lane-a", "lane-b"], "caps": ["net"]}
    assert signals["action_required"] is False
    assert signals["open_count"] == 0


def test_diagnose_can_report_a_missing_runtime_once(monkeypatch, capsys):
    from loopx.cli import main
    from loopx.control_plane.runtime.effect_client_errors import EffectRuntimeStartupError

    calls = []

    def unavailable(*args, **kwargs):
        calls.append(True)
        raise EffectRuntimeStartupError("offline", diagnostic_code="test")

    monkeypatch.setattr(diagnose, "collect_status", lambda **kw: {})
    monkeypatch.setattr(diagnose_projection, "effect_runtime_projection_result", unavailable)
    assert main(["--registry", "registry.json", "--format", "markdown", "diagnose"]) == 1
    output = capsys.readouterr().out
    assert "offline" in output and "loopx doctor" in output
    assert calls == [True]
