from loopx.control_plane.todos.update_intent import build_canonical_update_intent


def test_update_intent_keeps_explicit_clears_and_empty_scalars() -> None:
    intent = build_canonical_update_intent(
        reason="",
        required_capabilities=[],
        clear_claim=True,
        clear_global_gate=True,
    )

    assert intent == {
        "reason": "",
        "required_capabilities": [],
        "clear_global_gate": True,
        "clear_claim": True,
    }


def test_require_monitor_metadata_scope_pins_request_runtime_revision(monkeypatch) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.todos import monitor_metadata

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {
            "schema_version": "loopx_todo_monitor_metadata_result_v0",
            "metadata": {"cadence": "30m"},
        }

    monkeypatch.setattr(monitor_metadata, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    metadata = monitor_metadata.require_monitor_metadata_scope(
        monitor_metadata={"cadence": "30m"},
        role="agent",
        task_class="continuous_monitor",
    )
    assert metadata == {"cadence": "30m"}
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
