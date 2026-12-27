"""Bridge parity tests for TypeScript-owned diagnose_projection policy."""

from __future__ import annotations

from enum import Enum
from types import MappingProxyType
import pytest

from loopx.control_plane.effect_runtime import effect_runtime_projection_result
from loopx.control_plane.status import diagnose_projection


class WaitingEnum(str, Enum):
    EXTERNAL_EVIDENCE = "external_evidence"


def test_diagnose_projection_ts_bridge_handles_enum_sets_and_non_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real_rpc = effect_runtime_projection_result

    def spy_rpc(method: str, params: dict[str, object]) -> object:
        calls.append(f"{method}:{params.get('operation')}")
        return real_rpc(method, params)

    monkeypatch.setattr(diagnose_projection, "effect_runtime_projection_result", spy_rpc)

    signal = diagnose_projection._machine_signal(
        status_payload=MappingProxyType({"ok": True}),
        item=MappingProxyType({"goal_id": "g-enum", "waiting_on": WaitingEnum.EXTERNAL_EVIDENCE}),
        quota=MappingProxyType({"ok": True, "should_run": False}),
    )
    assert signal == "external_evidence_attention"
    assert calls == ["status.diagnose_projection.project:machine_signal"]

    calls.clear()
    quota_source = MappingProxyType(
        {
            "ok": True,
            "decision": "hold",
            "should_run": False,
            "agent_scope_frontier": {"allowed": {"lane-b", "lane-a"}, "caps": ("net",)},
            "untracked_key": "drop-me",
        }
    )
    signals = diagnose_projection._compact_quota_signals(quota_source)
    assert calls == ["status.diagnose_projection.project:compact_quota_signals"]
    assert "untracked_key" not in signals
    assert signals["agent_scope_frontier"] == {"allowed": ["lane-a", "lane-b"], "caps": ["net"]}
    assert signals["action_required"] is False
    assert signals["open_count"] == 0

    calls.clear()
    packet: dict[str, object] = {
        "goal_id": "g-enum",
        "interaction_contract": {
            "agent_channel": {"required_reads": ("GOAL.md",), "mode": "read"},
        },
    }
    assert diagnose_projection._goal_list_view(packet, selected=False) is packet
    assert calls == []

    overview = diagnose_projection._goal_list_view(packet, selected=True)
    assert calls == ["status.diagnose_projection.project:goal_list_view"]
    ov_ic = overview["interaction_contract"]
    orig_ic = packet["interaction_contract"]
    assert isinstance(ov_ic, dict) and ov_ic["agent_channel"] == {"mode": "read"}
    assert isinstance(orig_ic, dict) and orig_ic["agent_channel"] == {
        "required_reads": ("GOAL.md",),
        "mode": "read",
    }
