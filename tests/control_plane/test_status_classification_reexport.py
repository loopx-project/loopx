from __future__ import annotations

import loopx.control_plane.runtime.status_classifications as classifications
import loopx.status as status
from loopx.status import DREAMING_ADVISORY_CLASSIFICATIONS


REEXPORTED_NAMES = (
    "CODEX_READY_CLASSIFICATIONS",
    "HANDOFF_READY_CLASSIFICATIONS",
    "DREAMING_ADVISORY_CLASSIFICATIONS",
    "USER_OR_CONTROLLER_CLASSIFICATIONS",
    "BLOCKING_CLASSIFICATIONS",
)


def test_status_reexports_classification_sets_unchanged() -> None:
    for name in REEXPORTED_NAMES:
        status_value = getattr(status, name)
        read_model_value = getattr(classifications, name)
        assert status_value == read_model_value
        assert type(status_value) is type(read_model_value)
    assert DREAMING_ADVISORY_CLASSIFICATIONS == classifications.DREAMING_ADVISORY_CLASSIFICATIONS


def test_status_classification_membership_is_stable() -> None:
    assert "state_refreshed" in status.CODEX_READY_CLASSIFICATIONS
    assert "operator_gate_approved" in status.HANDOFF_READY_CLASSIFICATIONS
    assert "dreaming_refactor_warning" in status.USER_OR_CONTROLLER_CLASSIFICATIONS
    assert "blocked_by_safety" in status.BLOCKING_CLASSIFICATIONS


def test_monitor_quiet_stall_observation_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.scheduler import arbitration

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"required": False}

    monkeypatch.setattr(
        arbitration,
        "exact_blocked_successor_wait_state",
        lambda _payload: {"state": "waiting"},
    )
    monkeypatch.setattr(arbitration, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    required = arbitration.monitor_quiet_stall_observation_required(
        {"interaction_contract": {}}
    )
    assert required is False
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
