from __future__ import annotations

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.turn_driver import execution_profile as mod


def test_execution_profile_env_wire_excludes_unrelated_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []
    real_fn = effect_runtime.effect_runtime_projection_result

    def _capture(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.append({"method": method, "params": params})
        return dict(real_fn(method, params))

    monkeypatch.setattr(mod, "effect_runtime_projection_result", _capture)

    profile = mod.managed_execution_profile(
        {
            "DSH_PROVIDER": "\u00a0alt-provider\u00a0",
            "LOOPX_TURN_MODEL": "custom-model",
            "DEEPSEEK_API_KEY": "sk-secret-do-not-send",
            "OPENAI_API_KEY": "sk-other-secret",
        }
    )
    assert profile["provider"] == "alt-provider"
    assert profile["provider_env_var"] == "DSH_PROVIDER"
    assert profile["model"] == "custom-model"
    assert profile["model_env_var"] == "LOOPX_TURN_MODEL"
    assert profile["reasoning_effort_supported"] is True
    assert mod.managed_execution_profile_line(profile) == "alt-provider/custom-model@high"

    assert len(captured) >= 1
    assert "sk-secret-do-not-send" not in str(captured[0]["params"])
    assert "DEEPSEEK_API_KEY" not in str(captured[0]["params"])


def test_execution_profile_invalid_effort_and_short_circuit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    profile = mod.managed_execution_profile({}, reasoning_effort="bogus")
    assert profile["reasoning_effort_supported"] is False
    assert mod.managed_profile_unavailable_reason(profile) == mod.INVALID_REASONING_EFFORT

    with pytest.raises(ValueError, match="unsupported reasoning effort 'bogus'"):
        mod.require_supported_reasoning_effort("bogus")

    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("supported=True should short-circuit with 0 RPCs")

    monkeypatch.setattr(mod, "effect_runtime_projection_result", _fail)
    assert mod.managed_profile_unavailable_reason({"reasoning_effort_supported": True}) is None
