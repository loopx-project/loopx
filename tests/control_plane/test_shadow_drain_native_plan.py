"""The retained Python drain adapter stays inert when no history exists."""
from __future__ import annotations

from dataclasses import asdict
import json

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.coordination import local_authority_shadow_adapter as adapter


def test_disabled_without_history_does_not_start_native_runtime(
    tmp_path,
    monkeypatch,
):
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": "goal-e2e"}]}))

    def unexpected(*args, **kwargs):
        raise AssertionError("feature-off drain must not invoke the runtime")

    monkeypatch.setattr(adapter, "effect_runtime_result", unexpected)
    result = adapter.drain_local_authority_shadow_outbox(
        registry_path=registry,
        runtime_root=tmp_path / "runtime",
        goal_id="goal-e2e",
        max_entries=20,
        budget_seconds=10,
    )
    assert result.ok
    assert result.outcome == "nothing_pending"
    assert not (tmp_path / "runtime").exists()


def test_drain_local_authority_shadow_outbox_enters_effect_runtime_request_scope(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": "goal-e2e"}]}))
    runtime_root = tmp_path / "runtime"
    state_path = adapter.shadow_management_state_path(runtime_root, "goal-e2e")
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text("{}")
    entered: list[bool] = []

    def stub(_method: str, _params: dict[str, object], **_kwargs: object) -> object:
        entered.append(effect_runtime._REQUEST_RUNTIME_REVISION.get() is not None)
        payload = asdict(adapter.DrainResult(goal_id="goal-e2e"))
        payload["schema_version"] = adapter.SHADOW_DRAIN_SCHEMA
        return payload

    monkeypatch.setattr(adapter, "effect_runtime_result", stub)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None

    result = adapter.drain_local_authority_shadow_outbox(
        registry_path=registry,
        runtime_root=runtime_root,
        goal_id="goal-e2e",
        max_entries=20,
        budget_seconds=10,
    )

    assert result.ok
    assert entered == [True]
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
