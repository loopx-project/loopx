from __future__ import annotations

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.handoff import cross_runtime_impl_review as review_mod


def test_cross_runtime_impl_review_packet_and_markdown_roundtrip() -> None:
    packet = review_mod.build_cross_runtime_impl_review_demo_packet(
        goal_id="demo-goal",
        requirement="Implement\u00a0bounded\nchange",
        verifier="pytest -q tests/smoke.py",
    )
    assert packet["ok"] is True
    assert packet["schema_version"] == review_mod.CROSS_RUNTIME_IMPL_REVIEW_DEMO_SCHEMA_VERSION
    assert packet["requirement"] == "Implement bounded change"
    assert packet["writes_state"] is False
    assert packet["launches_runtime"] is False
    assert len(packet["planned_todos"]) == 2
    assert len(packet["commands"]) == 6

    markdown = review_mod.render_cross_runtime_impl_review_demo_markdown(packet)
    assert "# Cross-Runtime Impl/Review Demo Packet" in markdown
    assert "- goal_id: `demo-goal`" in markdown
    assert "## Planned Todos" in markdown
    assert "## Commands" in markdown
    assert "## Review Verdict" in markdown
    assert "## Boundary" in markdown
    assert markdown.endswith("\n")


def test_cross_runtime_impl_review_rejects_private_and_non_dry_run_inputs() -> None:
    non_dry = review_mod.build_cross_runtime_impl_review_demo_packet(dry_run=False)
    assert non_dry["ok"] is False
    assert non_dry["error"] == "impl-review demo is dry-run only; pass --dry-run"
    assert (
        "- error: impl-review demo is dry-run only; pass --dry-run"
        in review_mod.render_cross_runtime_impl_review_demo_markdown(non_dry)
    )

    private_req = review_mod.build_cross_runtime_impl_review_demo_packet(
        requirement="inspect /Users/alice/private.txt"
    )
    assert private_req["ok"] is False
    assert "private" in str(private_req["error"]).lower()


def test_cross_runtime_impl_review_markdown_uses_compact_wire_projection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packet = review_mod.build_cross_runtime_impl_review_demo_packet(goal_id="wire-check")
    packet["oversized_unused_blob"] = "x" * 1024

    captured: list[dict[str, object]] = []
    real_fn = effect_runtime.effect_runtime_projection_result

    def _capture(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.append({"method": method, "params": params})
        return dict(real_fn(method, params))

    monkeypatch.setattr(review_mod, "effect_runtime_projection_result", _capture)
    markdown = review_mod.render_cross_runtime_impl_review_demo_markdown(packet)

    assert "- goal_id: `wire-check`" in markdown
    assert len(captured) == 1
    assert captured[0]["method"] == "handoff.cross_runtime_impl_review.project"
    sent_payload = captured[0]["params"]["payload"]  # type: ignore[index]
    assert isinstance(sent_payload, dict)
    assert "oversized_unused_blob" not in sent_payload


def test_cross_runtime_impl_review_rejects_non_bool_dry_run() -> None:
    with pytest.raises(effect_runtime.EffectRuntimeRejected):
        review_mod.build_cross_runtime_impl_review_demo_packet(
            dry_run="false",  # type: ignore[arg-type]
        )
