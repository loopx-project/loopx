from __future__ import annotations

from pathlib import Path
import json
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.chat.goal_configuration_api import (
    CHAT_GOAL_CONFIGURATION_APPLY_PATH,
    CHAT_GOAL_CONFIGURATION_PATH,
    CHAT_GOAL_CONFIGURATION_PREVIEW_PATH,
    GoalConfigurationRequestMixin,
    _goal_capability_options,
)
from loopx.control_plane.goals import configure_goal_service


def _catalog_payload(*, explore_enabled: bool = False) -> dict[str, Any]:
    return {
        "goal_id": "goal-example",
        "configuration_catalog": {
            "features": [
                {
                    "feature_id": "explore_graph",
                    "display_name": "Explore Graph",
                    "effect": "Durable evidence graph.",
                    "default": {"enabled": False},
                    "current": {"enabled": explore_enabled},
                }
            ],
            "capability_catalog": {
                "schema_version": "capability_configuration_catalog_v0",
                "capabilities": [
                    {
                        "capability_id": "explore_graph",
                        "display_name": "Explore Graph",
                        "description": "Durable evidence graph.",
                        "available_scopes": ["goal"],
                        "goal_feature_id": "explore_graph",
                        "current": {"enabled": explore_enabled},
                        "configuration_editor": {
                            "schema_version": "capability_configuration_editor_v0",
                            "editable": True,
                            "supported_scopes": ["goal"],
                            "fields": [],
                        },
                    }
                ],
            }
        },
        "registry": "/private/path/that/must/not/project",
        "backup_path": "/private/backup/that/must/not/project",
    }


def test_explore_composition_options_keep_typed_scope_and_reject_coercion() -> None:
    options = _goal_capability_options("explore_harness", {
        "enabled": True, "composition_mode": "explicit_only", "composition_scope_id": "joint-scope",
    })
    assert options["explore_composition_mode"] == "explicit_only"
    assert options["explore_composition_scope_id"] == "joint-scope"
    assert _goal_capability_options("explore_harness", {"enabled": True, "composition_mode": ""})["explore_composition_mode"] == "disabled"
    for field, value in [("composition_mode", True), ("composition_scope_id", 0), ("composition_scope_id", [])]:
        with pytest.raises(TypeError, match="must be strings"):
            _goal_capability_options("explore_harness", {"enabled": True, field: value})


def _periodic_catalog_payload(*, override_present: bool) -> dict[str, Any]:
    feature: dict[str, Any] = {
        "feature_id": "periodic_report",
        "display_name": "Periodic reports",
        "effect": "Complete Goal-specific report route.",
        "default": {"enabled": False, "timezone": "UTC"},
    }
    if override_present:
        feature["current"] = {
            "enabled": True,
            "profile_preset": "goal-weekly",
            "route_ref": "existing-goal-binding",
            "timezone": "UTC",
        }
    return {
        "goal_id": "goal-example",
        "configuration_catalog": {
            "features": [feature],
            "capability_catalog": {
                "schema_version": "capability_configuration_catalog_v0",
                "capabilities": [],
            },
        },
    }


class _Handler(GoalConfigurationRequestMixin):
    def __init__(self, path: str, result: dict[str, Any] | Exception) -> None:
        self.path = path
        self.result = result
        self.server = SimpleNamespace(registry_path=Path("/tmp/registry.json"))
        self.responses: list[dict[str, Any]] = []

    def _goal_configuration_reader(self):
        def read(**kwargs: Any) -> dict[str, Any]:
            assert kwargs == {
                "registry_path": Path("/tmp/registry.json"),
                "goal_id": "goal-example",
                "execute": False,
            }
            if isinstance(self.result, Exception):
                raise self.result
            return self.result

        return read

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        self.responses.append({"status_code": status, **payload})

    def _send_error(
        self,
        message: str,
        *,
        status: int,
        error_code: str,
        **_kwargs: Any,
    ) -> None:
        self.responses.append(
            {
                "ok": False,
                "status_code": status,
                "error": message,
                "error_code": error_code,
            }
        )


class _MachineAwareHandler(_Handler):
    def _goal_configuration_machine_namespaces(self):
        return [
            {
                "namespace": "periodic_report",
                "title": "Periodic reports",
                "description": "Live report defaults.",
                "configuration_template": {"enabled": False, "timezone": "UTC"},
                "current": {
                    "enabled": True,
                    "profile_preset": "weekly-progress",
                    "route_ref": "loopx-manager",
                    "timezone": "Asia/Shanghai",
                },
            }
        ]


class _MutationHandler(GoalConfigurationRequestMixin):
    def __init__(self, body: dict[str, Any]) -> None:
        self.path = CHAT_GOAL_CONFIGURATION_PREVIEW_PATH
        self.body = body
        self.applied = False
        self.server = SimpleNamespace(
            registry_path=Path("/tmp/registry.json"),
            runtime_root_override=None,
        )
        self.responses: list[dict[str, Any]] = []

    def _read_json(self) -> dict[str, Any]:
        return self.body

    def _goal_configuration_reader(self):
        def read(**_kwargs: Any) -> dict[str, Any]:
            return _catalog_payload(explore_enabled=self.applied)

        return read

    def _goal_configuration_writer(self):
        def write(*, execute: bool, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["goal_id"] == "goal-example"
            assert kwargs["explore_graph_enabled"] is True
            if execute:
                self.applied = True
            return {
                **_catalog_payload(explore_enabled=True),
                "ok": True,
                "changed": not self.applied,
                "changed_fields": ["explore_graph"],
            }

        return write

    def _send_json(self, payload: dict[str, Any], *, status: int = 200) -> None:
        self.responses.append({"status_code": status, **payload})

    def _send_error(
        self,
        message: str,
        *,
        status: int,
        error_code: str,
        **_kwargs: Any,
    ) -> None:
        self.responses.append(
            {
                "ok": False,
                "status_code": status,
                "error": message,
                "error_code": error_code,
            }
        )


class _PeriodicClearHandler(_MutationHandler):
    def __init__(self, body: dict[str, Any]) -> None:
        super().__init__(body)
        self.override_present = True

    def _goal_configuration_machine_namespaces(self):
        return _MachineAwareHandler._goal_configuration_machine_namespaces(self)

    def _goal_configuration_reader(self):
        def read(**_kwargs: Any) -> dict[str, Any]:
            return _periodic_catalog_payload(
                override_present=self.override_present,
            )

        return read

    def _goal_configuration_writer(self):
        def write(*, execute: bool, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["goal_id"] == "goal-example"
            assert kwargs["clear_periodic_report_configuration"] is True
            if execute:
                self.override_present = False
            return {
                **_periodic_catalog_payload(override_present=False),
                "ok": True,
                "changed": True,
                "changed_fields": ["periodic_report"],
            }

        return write


class _PartialWriteHandler(_MutationHandler):
    def _goal_configuration_writer(self):
        def write(*, execute: bool, **kwargs: Any) -> dict[str, Any]:
            assert kwargs["goal_id"] == "goal-example"
            assert kwargs["explore_graph_enabled"] is True
            if not execute:
                return {
                    **_catalog_payload(explore_enabled=True),
                    "ok": True,
                    "changed": True,
                    "changed_fields": ["explore_graph"],
                }
            self.applied = True
            return {
                **_catalog_payload(explore_enabled=True),
                "ok": False,
                "written": True,
                "partial_write": True,
                "changed": True,
                "changed_fields": ["explore_graph"],
                "error": "configure-goal shared registry readback did not verify",
                "recommended_action": (
                    "rerun loopx sync-global --goal-id goal-example after repairing "
                    "the shared runtime route"
                ),
            }

        return write


class _PartialWriteReadbackFailureHandler(_PartialWriteHandler):
    def _goal_configuration_reader(self):
        def read(**_kwargs: Any) -> dict[str, Any]:
            if self.applied:
                raise OSError("source readback unavailable")
            return _catalog_payload(explore_enabled=False)

        return read


def test_goal_configuration_inspection_is_path_free_and_revisioned() -> None:
    handler = _Handler(
        f"{CHAT_GOAL_CONFIGURATION_PATH}?goal_id=goal-example",
        _catalog_payload(),
    )

    handler._goal_configuration_inspect()

    response = handler.responses[0]
    assert response["status_code"] == 200
    assert response["schema_version"] == "goal_configuration_inspection_v0"
    assert response["goal_id"] == "goal-example"
    assert response["available_capabilities"] == ["explore_graph"]
    assert str(response["revision"]).startswith("sha256:")
    assert "registry" not in response
    assert "backup_path" not in response


def test_goal_configuration_merges_live_machine_defaults_without_goal_override() -> None:
    handler = _MachineAwareHandler(
        f"{CHAT_GOAL_CONFIGURATION_PATH}?goal_id=goal-example",
        _catalog_payload(),
    )

    handler._goal_configuration_inspect()

    response = handler.responses[0]
    capabilities = {
        item["capability_id"]: item
        for item in response["capability_catalog"]["capabilities"]
    }
    periodic = capabilities["periodic_report"]
    assert periodic["available_scopes"] == ["machine", "goal"]
    assert "current" not in periodic
    assert periodic["machine_current"]["route_ref"] == "loopx-manager"
    assert periodic["effective_configuration"]["source"] == "machine_default"
    assert periodic["effective_configuration"]["inherited"] is True


def test_machine_inheritable_goal_capabilities_can_clear_their_overrides() -> None:
    assert _goal_capability_options("todo_replan_cadence", None) == {
        "clear_execution_replan_after_todos": True,
        "clear_execution_replan_after_turns": True,
        "clear_execution_planning_horizon_goal": True,
        "clear_execution_yardstick_enabled": True,
    }
    assert _goal_capability_options("change_quality_qualification", None) == {
        "clear_change_quality_configuration": True
    }
    assert _goal_capability_options("reward_memory", None) == {
        "clear_reward_memory_config": True
    }


def test_reward_memory_goal_editor_reuses_the_capability_owned_configurator() -> None:
    assert _goal_capability_options(
        "reward_memory",
        {
            "config_path": ".loopx/config/reward-memory/private.json",
            "enabled_agents": ["researcher"],
        },
    ) == {
        "reward_memory_config": ".loopx/config/reward-memory/private.json",
        "reward_memory_agents": ["researcher"],
    }
    assert _goal_capability_options(
        "reward_memory", {"enabled_agents": ["researcher"]}
    ) == {
        "reward_memory_config": None,
        "reward_memory_agents": ["researcher"],
    }


def test_coordination_runtime_shadow_editor_uses_the_transaction_bound_owner() -> None:
    assert _goal_capability_options(
        "coordination_runtime_shadow", {"enabled": True}
    ) == {"coordination_runtime_shadow_file": True}
    assert _goal_capability_options(
        "coordination_runtime_shadow", {"enabled": False}
    ) == {"clear_coordination_runtime_shadow": True}


def test_goal_configuration_inspection_requires_one_goal_id() -> None:
    handler = _Handler(CHAT_GOAL_CONFIGURATION_PATH, _catalog_payload())
    handler._goal_configuration_inspect()

    assert handler.responses == [
        {
            "ok": False,
            "status_code": 400,
            "error": "goal_id is required exactly once",
            "error_code": "invalid_goal_configuration_request",
        }
    ]


def test_goal_configuration_inspection_sanitizes_unexpected_failures() -> None:
    handler = _Handler(
        f"{CHAT_GOAL_CONFIGURATION_PATH}?goal_id=goal-example",
        RuntimeError("private failure"),
    )
    handler._goal_configuration_inspect()

    assert handler.responses == [
        {
            "ok": False,
            "status_code": 500,
            "error": "Goal configuration could not be inspected.",
            "error_code": "goal_configuration_inspection_failed",
        }
    ]


def test_goal_configuration_preview_and_apply_are_revision_locked() -> None:
    body = {
        "goal_id": "goal-example",
        "capability_id": "explore_graph",
        "configuration": {"enabled": True},
    }
    preview_handler = _MutationHandler(body)
    preview_handler._goal_configuration_update(execute=False)
    preview = preview_handler.responses[0]

    assert preview["status_code"] == 201
    assert preview["status"] == "preview"
    assert preview["action"] == "update"
    assert preview["goal_configuration"] == {"enabled": True}

    apply_handler = _MutationHandler(
        {**body, "expected_plan_revision": preview["plan_revision"]}
    )
    apply_handler.path = CHAT_GOAL_CONFIGURATION_APPLY_PATH
    apply_handler._goal_configuration_update(execute=True)
    receipt = apply_handler.responses[0]

    assert receipt["status_code"] == 200
    assert receipt["status"] == "applied"
    assert receipt["readback_verified"] is True
    assert receipt["goal_configuration"] == {"enabled": True}


def test_goal_configuration_apply_rejects_stale_preview() -> None:
    handler = _MutationHandler(
        {
            "goal_id": "goal-example",
            "capability_id": "explore_graph",
            "configuration": {"enabled": True},
            "expected_plan_revision": "sha256:" + "0" * 64,
        }
    )

    handler._goal_configuration_update(execute=True)

    assert handler.responses[0]["status_code"] == 409
    assert handler.responses[0]["error_code"] == "goal_configuration_preview_stale"


def test_research_policy_api_applies_and_reads_real_source_and_shared_registry(tmp_path: Path) -> None:
    project, runtime, shared = tmp_path / "project", tmp_path / "runtime", tmp_path / "shared"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps({"common_runtime_root": str(runtime), "goals": [{
        "id": "goal-example", "repo": str(project), "status": "active",
        "spawn_policy": {"explore_harness": {"enabled": False}},
    }]}))

    class RealHandler(_MutationHandler):
        _goal_configuration_reader = GoalConfigurationRequestMixin._goal_configuration_reader
        _goal_configuration_writer = GoalConfigurationRequestMixin._goal_configuration_writer

        def __init__(self, body):
            super().__init__(body)
            self.server = SimpleNamespace(registry_path=registry, runtime_root=runtime,
                                          runtime_root_override=str(shared))

        def _goal_configuration_machine_namespaces(self):
            return []

    for configuration in [
        {"mode": "planning", "composition_mode": "explicit_only", "composition_scope_id": "joint-scope"},
        {"mode": "planning", "composition_mode": "disabled", "composition_scope_id": "joint-scope"},
    ]:
        body = {"goal_id": "goal-example", "capability_id": "explore_harness", "configuration": configuration}
        before = registry.read_bytes()
        preview = RealHandler(body)
        preview._goal_configuration_update(execute=False)
        plan = preview.responses[0]
        assert plan["status_code"] == 201, plan
        assert registry.read_bytes() == before
        applied = RealHandler({**body, "expected_plan_revision": plan["plan_revision"]})
        applied.path = CHAT_GOAL_CONFIGURATION_APPLY_PATH
        applied._goal_configuration_update(execute=True)
        receipt = applied.responses[0]
        assert receipt["status_code"] == 200, receipt
        assert receipt["readback_verified"] is True
        assert {key: receipt["goal_configuration"][key] for key in configuration} == configuration
        stored_goal = json.loads(registry.read_text())["goals"][0]
        source = stored_goal["spawn_policy"]["explore_harness"]
        mirror = json.loads((shared / "registry.global.json").read_text())["goals"][0]["spawn_policy"]["explore_harness"]
        assert source["enabled"] is True
        assert stored_goal["explore_graph"]["enabled"] is True
        assert {key: source[key] for key in ("composition_mode", "composition_scope_id")} == {
            key: configuration[key] for key in ("composition_mode", "composition_scope_id")
        }
        assert mirror == source
        stale = RealHandler({**body, "expected_plan_revision": plan["plan_revision"]})
        stale.path = CHAT_GOAL_CONFIGURATION_APPLY_PATH
        after = registry.read_bytes(), (shared / "registry.global.json").read_bytes()
        stale._goal_configuration_update(execute=True)
        assert stale.responses[0]["status_code"] == 409
        assert (registry.read_bytes(), (shared / "registry.global.json").read_bytes()) == after


def test_goal_configuration_clear_override_is_revision_locked() -> None:
    body = {
        "goal_id": "goal-example",
        "capability_id": "periodic_report",
        "configuration": None,
    }
    preview_handler = _PeriodicClearHandler(body)
    preview_handler._goal_configuration_update(execute=False)
    preview = preview_handler.responses[0]

    assert preview["status_code"] == 201
    assert preview["action"] == "delete"
    assert preview["goal_configuration"] is None

    apply_handler = _PeriodicClearHandler(
        {**body, "expected_plan_revision": preview["plan_revision"]}
    )
    apply_handler.path = CHAT_GOAL_CONFIGURATION_APPLY_PATH
    apply_handler._goal_configuration_update(execute=True)
    receipt = apply_handler.responses[0]

    assert receipt["status_code"] == 200
    assert receipt["readback_verified"] is True
    assert receipt["goal_configuration"] is None
    periodic = next(
        item
        for item in receipt["capability_catalog"]["capabilities"]
        if item["capability_id"] == "periodic_report"
    )
    assert periodic["effective_configuration"]["source"] == "machine_default"


def test_goal_configuration_apply_preserves_partial_write_receipt() -> None:
    body = {
        "goal_id": "goal-example",
        "capability_id": "explore_graph",
        "configuration": {"enabled": True},
    }
    preview_handler = _PartialWriteHandler(body)
    preview_handler._goal_configuration_update(execute=False)
    preview = preview_handler.responses[0]

    apply_handler = _PartialWriteHandler(
        {**body, "expected_plan_revision": preview["plan_revision"]}
    )
    apply_handler.path = CHAT_GOAL_CONFIGURATION_APPLY_PATH
    apply_handler._goal_configuration_update(execute=True)

    receipt = apply_handler.responses[0]
    assert receipt["status_code"] == 207
    assert receipt["ok"] is False
    assert receipt["status"] == "partial_write"
    assert receipt["source_written"] is True
    assert receipt["shared_sync_pending"] is True
    assert receipt["readback_verified"] is True
    assert receipt["goal_configuration"] == {"enabled": True}
    assert receipt["recommended_action"].startswith("rerun loopx sync-global")
    assert "prior state was preserved" not in receipt.get("error", "")


def test_goal_configuration_partial_write_survives_source_readback_failure() -> None:
    body = {
        "goal_id": "goal-example",
        "capability_id": "explore_graph",
        "configuration": {"enabled": True},
    }
    preview_handler = _PartialWriteReadbackFailureHandler(body)
    preview_handler._goal_configuration_update(execute=False)
    preview = preview_handler.responses[0]
    apply_handler = _PartialWriteReadbackFailureHandler(
        {**body, "expected_plan_revision": preview["plan_revision"]}
    )
    apply_handler._goal_configuration_update(execute=True)

    receipt = apply_handler.responses[0]
    assert receipt["status_code"] == 207
    assert receipt["status"] == "partial_write"
    assert receipt["source_written"] is True
    assert receipt["readback_verified"] is False
    assert receipt["applied_revision"] is None
    assert receipt["goal_configuration"] is None


def test_goal_configuration_service_rechecks_revision_before_write(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry_path = tmp_path / "registry.json"
    import json
    initial_registry = json.dumps({"common_runtime_root": str(tmp_path / "runtime"),
        "goals": [{"id": "goal-example", "repo": str(tmp_path)}]}) + "\n"
    registry_path.write_text(initial_registry, encoding="utf-8")
    calls: list[dict[str, Any]] = []

    def configure_goal_stub(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        assert kwargs["execute"] is False
        return _catalog_payload(explore_enabled=True)

    monkeypatch.setattr(
        configure_goal_service,
        "configure_goal",
        configure_goal_stub,
    )

    with pytest.raises(ValueError, match="preview again"):
        configure_goal_service.configure_goal_with_global_sync(
            registry_path=registry_path,
            goal_id="goal-example",
            runtime_root_override=None,
            execute=True,
            expected_goal_configuration_revision="sha256:" + "0" * 64,
            explore_graph_enabled=True,
        )

    assert len(calls) == 1
    assert registry_path.read_text(encoding="utf-8") == initial_registry


def _make_blocker_digest_goal_config_handler_class(
    *,
    registry_path: Path,
    runtime_root: Path,
    shared_root: Path,
    controller: Any,
):
    class _BlockerDigestConfigHandler(_MutationHandler):
        _goal_configuration_reader = GoalConfigurationRequestMixin._goal_configuration_reader
        _goal_configuration_writer = GoalConfigurationRequestMixin._goal_configuration_writer

        def __init__(self, body: dict[str, Any] | None = None, *, path: str = CHAT_GOAL_CONFIGURATION_PREVIEW_PATH) -> None:
            super().__init__(body or {})
            self.path = path
            self.server = SimpleNamespace(
                registry_path=registry_path,
                runtime_root=runtime_root,
                runtime_root_override=str(shared_root),
                runtime_controller=controller,
            )

        def _goal_configuration_machine_namespaces(self):
            return []

    return _BlockerDigestConfigHandler


def test_blocker_digest_goal_configuration_preview_apply_and_readback_preserves_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Goal settings forward blocker_digest options through preview/apply/readback and reject invalid inputs."""
    import threading

    from loopx.chat_store import ChatSessionStore
    from tests.capabilities.test_periodic_report_blocker_digest_delivery import (
        _SESSION_ID,
        _setup_blocker_digest_goal,
    )

    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(tmp_path, monkeypatch, goal_id=goal_id)
    shared_root = tmp_path / "shared"

    store = ChatSessionStore(runtime_root)
    store.create_session(
        goal_id=goal_id,
        goal_instance_id=f"{goal_id}-instance",
        managed_agent_id="worker-alpha",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-config-1",
        session_id=_SESSION_ID,
    )
    registry_doc = json.loads(registry_path.read_text(encoding="utf-8"))
    registry_doc["goals"].append(
        {
            "id": "other-goal",
            "status": "active",
            "goal_instance_id": "other-goal-instance",
            "domain": "engineering",
            "adapter": {"kind": "generic"},
            "repo": str(tmp_path),
            "state_file": "ACTIVE_GOAL_STATE.md",
            "coordination": {"registered_agents": ["worker-beta"]},
        }
    )
    registry_path.write_text(json.dumps(registry_doc, indent=2), encoding="utf-8")
    other_session_id = "f0e1d2c3b4a5968778695a4b3c2d1e0f"
    store.create_session(
        goal_id="other-goal",
        goal_instance_id="other-goal-instance",
        managed_agent_id="worker-beta",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-beta",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-other-1",
        session_id=other_session_id,
    )

    class _Controller:
        def __init__(self) -> None:
            self.store = store
            self.registry_path = registry_path
            self.coordination_runtime_root = runtime_root
            self.closed = threading.Event()
            self.lock = threading.Lock()
            self.project_contexts = SimpleNamespace(conversation_bindings=None)

    controller = _Controller()
    RealHandler = _make_blocker_digest_goal_config_handler_class(
        registry_path=registry_path,
        runtime_root=runtime_root,
        shared_root=shared_root,
        controller=controller,
    )

    base_config = dict(json.loads(registry_path.read_text(encoding="utf-8"))["goals"][0]["control_plane"]["periodic_report"])

    # 1. Default subscription (without explicit blocker_digest options) previews cleanly.
    default_preview = RealHandler(
        {"goal_id": goal_id, "capability_id": "periodic_report", "configuration": base_config}
    )
    default_preview._goal_configuration_update(execute=False)
    assert default_preview.responses[0]["status_code"] == 201, default_preview.responses[0]

    # 2. Explicit valid blocker_digest options pass preview -> apply -> GET readback with exact preservation.
    explicit_options = {
        "collapse_after_runs": 1,
        "locale": "zh",
        "group_by_owner": True,
        "default_fallback_owner": "ops-lead",
        "owner_routing": {"repo-a": "alice"},
    }
    explicit_config = {**base_config, "blocker_digest": explicit_options}
    body = {"goal_id": goal_id, "capability_id": "periodic_report", "configuration": explicit_config}
    before_bytes = registry_path.read_bytes()

    preview = RealHandler(body)
    preview._goal_configuration_update(execute=False)
    plan = preview.responses[0]
    assert plan["status_code"] == 201, plan
    assert registry_path.read_bytes() == before_bytes
    assert plan["goal_configuration"]["blocker_digest"] == explicit_options

    applied = RealHandler(
        {**body, "expected_plan_revision": plan["plan_revision"]},
        path=CHAT_GOAL_CONFIGURATION_APPLY_PATH,
    )
    applied._goal_configuration_update(execute=True)
    receipt = applied.responses[0]
    assert receipt["status_code"] == 200, receipt
    assert receipt["readback_verified"] is True
    assert receipt["goal_configuration"]["blocker_digest"] == explicit_options

    inspect = RealHandler(path=f"{CHAT_GOAL_CONFIGURATION_PATH}?goal_id={goal_id}")
    inspect._goal_configuration_inspect()
    inspected = inspect.responses[0]
    assert inspected["status_code"] == 200, inspected
    periodic_entry = next(
        item
        for item in inspected["capability_catalog"]["capabilities"]
        if item["capability_id"] == "periodic_report"
    )
    assert periodic_entry["current"]["blocker_digest"] == explicit_options
    stored_periodic = json.loads(registry_path.read_text(encoding="utf-8"))["goals"][0]["control_plane"]["periodic_report"]
    assert stored_periodic["blocker_digest"] == explicit_options

    # 3. Explicitly disabling folding via collapse_after_runs=None also survives preview -> apply -> readback.
    null_threshold_body = {
        "goal_id": goal_id,
        "capability_id": "periodic_report",
        "configuration": {**base_config, "blocker_digest": {"collapse_after_runs": None}},
    }
    null_preview = RealHandler(null_threshold_body)
    null_preview._goal_configuration_update(execute=False)
    assert null_preview.responses[0]["status_code"] == 201, null_preview.responses[0]
    null_apply = RealHandler(
        {**null_threshold_body, "expected_plan_revision": null_preview.responses[0]["plan_revision"]},
        path=CHAT_GOAL_CONFIGURATION_APPLY_PATH,
    )
    null_apply._goal_configuration_update(execute=True)
    assert null_apply.responses[0]["status_code"] == 200, null_apply.responses[0]
    assert null_apply.responses[0]["goal_configuration"]["blocker_digest"] == {"collapse_after_runs": None}

    # 4. Domain and API rejections remain enforced.
    rejected_cases = [
        (
            {**base_config, "blocker_digest": {"collapse_after_runs": 0}},
            "positive integer or null",
        ),
        (
            {**base_config, "blocker_digest": {"unexpected_flag": True}},
            "unknown blocker_digest option(s): unexpected_flag",
        ),
        (
            {**base_config, "unexpected_top_field": True},
            "unknown periodic_report configuration field(s): unexpected_top_field",
        ),
        (
            {**base_config, "profile_preset": "weekly-progress", "blocker_digest": {"collapse_after_runs": 1}},
            "blocker_digest options require the explicit blocker-digest profile",
        ),
        (
            {**base_config, "route_ref": f"managed-session:{other_session_id}", "blocker_digest": {"collapse_after_runs": 1}},
            "select the original managed Agent Session in this Goal",
        ),
    ]
    for bad_config, expected_error in rejected_cases:
        bad_preview = RealHandler(
            {"goal_id": goal_id, "capability_id": "periodic_report", "configuration": bad_config}
        )
        bad_preview._goal_configuration_update(execute=False)
        resp = bad_preview.responses[0]
        assert resp["status_code"] == 400, (bad_config, resp)
        assert resp["error_code"] == "invalid_goal_configuration", resp
        assert expected_error in resp["error"], resp


def test_blocker_digest_goal_configuration_api_pending_reconciliation_pause_restore_and_rejections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With a pending blocker_digest_intent and options set, preview/apply allow pure pause+restore and reject edits/rebinds."""
    from datetime import datetime, timezone
    import threading

    from loopx.capabilities.native_chat.managed_blocker_digest import ManagedSessionBlockerDigest
    from loopx.capabilities.periodic_report.cadence_journal import read_cadence_journal
    from loopx.chat_store import ChatSessionStore
    from loopx.control_plane.todos.mutation_api import add_goal_todo, update_goal_todo
    from loopx.extensions.lark.blocker_digest_delivery import deliver_blocker_digest_to_goal_channel
    from tests.capabilities.test_periodic_report_blocker_digest_delivery import (
        _SESSION_ID,
        _make_lark_cli_double,
        _setup_blocker_digest_goal,
        _write_demo_goal_channel_binding,
    )

    goal_id = "demo-blocker-goal"
    registry_path, runtime_root = _setup_blocker_digest_goal(
        tmp_path,
        monkeypatch,
        goal_id=goal_id,
        blocker_digest_options={"collapse_after_runs": 1},
    )
    shared_root = tmp_path / "shared"
    binding_path = _write_demo_goal_channel_binding(tmp_path, goal_id, chat_id="oc_demo_chat_api_guard")
    monkeypatch.setattr(
        "loopx.extensions.lark.blocker_digest_delivery.default_goal_channel_binding_path",
        lambda _rp: binding_path,
    )

    common = {
        "registry_path": registry_path,
        "runtime_root_arg": str(runtime_root),
        "goal_id": goal_id,
        "agent_id": "worker-alpha",
    }
    created = add_goal_todo(**common, role="agent", priority="P0", text="Pending reconciliation blocker")
    update_goal_todo(
        **common,
        todo_id=created["todo"]["todo_id"],
        role="agent",
        status="blocked",
        reason="Waiting on readback verification",
    )

    store = ChatSessionStore(runtime_root)
    store.create_session(
        goal_id=goal_id,
        goal_instance_id=f"{goal_id}-instance",
        managed_agent_id="worker-alpha",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-api-guard-1",
        session_id=_SESSION_ID,
    )
    second_session_id = "11223344556677889900aabbccddeeff"
    store.create_session(
        goal_id=goal_id,
        goal_instance_id=f"{goal_id}-instance",
        managed_agent_id="worker-alpha",
        managed_workspace_path=str(tmp_path),
        channel_id="agent.worker-alpha",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-api-guard-2",
        session_id=second_session_id,
    )

    class _Controller:
        def __init__(self) -> None:
            self.store = store
            self.registry_path = registry_path
            self.coordination_runtime_root = runtime_root
            self.closed = threading.Event()
            self.lock = threading.Lock()
            self.project_contexts = SimpleNamespace(conversation_bindings=None)

        def recover_exited_turn(self, session_id: str, turn_id: str | None = None) -> None:
            return None

        def submit_turn(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("blocker-digest must never submit an LLM turn")

    controller = _Controller()
    cli_double, cli_state = _make_lark_cli_double(fail_first_mget=True)
    runner = ManagedSessionBlockerDigest(
        controller,  # type: ignore[arg-type]
        deliver_fn=lambda **kwargs: deliver_blocker_digest_to_goal_channel(
            **kwargs,
            execute=True,
            runner=cli_double,
        ),
    )

    day1 = datetime(2026, 12, 14, 1, 35, tzinfo=timezone.utc)
    with pytest.raises(RuntimeError, match="could not verify project-Bot send and readback"):
        runner.deliver_due(_SESSION_ID, now=day1)

    assert cli_state["send_calls"] == 1
    journal = read_cadence_journal(runtime_root=runtime_root, goal_id=goal_id)
    assert journal is not None
    assert journal.get("blocker_digest_intent") is not None
    assert journal.get("blocker_digest_delivery") is None

    RealHandler = _make_blocker_digest_goal_config_handler_class(
        registry_path=registry_path,
        runtime_root=runtime_root,
        shared_root=shared_root,
        controller=controller,
    )
    original_config = dict(json.loads(registry_path.read_text(encoding="utf-8"))["goals"][0]["control_plane"]["periodic_report"])
    assert original_config["blocker_digest"] == {"collapse_after_runs": 1}

    # 1. Pure pause keeping blocker_digest={"collapse_after_runs": 1} succeeds through preview -> apply -> readback.
    pause_body = {
        "goal_id": goal_id,
        "capability_id": "periodic_report",
        "configuration": {**original_config, "enabled": False},
    }
    pause_preview = RealHandler(pause_body)
    pause_preview._goal_configuration_update(execute=False)
    pause_plan = pause_preview.responses[0]
    assert pause_plan["status_code"] == 201, pause_plan
    assert pause_plan["goal_configuration"]["enabled"] is False
    assert pause_plan["goal_configuration"]["blocker_digest"] == {"collapse_after_runs": 1}

    pause_apply = RealHandler(
        {**pause_body, "expected_plan_revision": pause_plan["plan_revision"]},
        path=CHAT_GOAL_CONFIGURATION_APPLY_PATH,
    )
    pause_apply._goal_configuration_update(execute=True)
    pause_receipt = pause_apply.responses[0]
    assert pause_receipt["status_code"] == 200, pause_receipt
    assert pause_receipt["readback_verified"] is True
    assert pause_receipt["goal_configuration"]["enabled"] is False
    assert pause_receipt["goal_configuration"]["blocker_digest"] == {"collapse_after_runs": 1}

    # 2. Mutating options, changing delivery target, or clearing while pending are rejected with 400.
    pending_rejected = [
        {**original_config, "blocker_digest": {"collapse_after_runs": 2}},
        {**original_config, "enabled": False, "blocker_digest": {"collapse_after_runs": 2}},
        {**original_config, "route_ref": f"managed-session:{second_session_id}"},
        None,
    ]
    for bad_config in pending_rejected:
        bad_preview = RealHandler(
            {"goal_id": goal_id, "capability_id": "periodic_report", "configuration": bad_config}
        )
        bad_preview._goal_configuration_update(execute=False)
        resp = bad_preview.responses[0]
        assert resp["status_code"] == 400, (bad_config, resp)
        assert resp["error_code"] == "invalid_goal_configuration", resp
        assert "reconcil" in resp["error"], resp

    # 3. Restoring original config (enabled=True with blocker_digest={"collapse_after_runs": 1}) succeeds.
    restore_body = {
        "goal_id": goal_id,
        "capability_id": "periodic_report",
        "configuration": original_config,
    }
    restore_preview = RealHandler(restore_body)
    restore_preview._goal_configuration_update(execute=False)
    restore_plan = restore_preview.responses[0]
    assert restore_plan["status_code"] == 201, restore_plan

    restore_apply = RealHandler(
        {**restore_body, "expected_plan_revision": restore_plan["plan_revision"]},
        path=CHAT_GOAL_CONFIGURATION_APPLY_PATH,
    )
    restore_apply._goal_configuration_update(execute=True)
    restore_receipt = restore_apply.responses[0]
    assert restore_receipt["status_code"] == 200, restore_receipt
    assert restore_receipt["readback_verified"] is True
    assert restore_receipt["goal_configuration"]["enabled"] is True
    assert restore_receipt["goal_configuration"]["blocker_digest"] == {"collapse_after_runs": 1}

    # 4. Pending delivery reconciles cleanly with zero duplicate send, after which edits succeed.
    receipt, mutated = runner.deliver_due(_SESSION_ID, now=day1)
    assert mutated is True
    assert receipt["outcome"] == "delivered"
    assert cli_state["send_calls"] == 1

    post_edit_body = {
        "goal_id": goal_id,
        "capability_id": "periodic_report",
        "configuration": {**original_config, "blocker_digest": {"collapse_after_runs": 2}},
    }
    post_preview = RealHandler(post_edit_body)
    post_preview._goal_configuration_update(execute=False)
    assert post_preview.responses[0]["status_code"] == 201, post_preview.responses[0]
    post_apply = RealHandler(
        {**post_edit_body, "expected_plan_revision": post_preview.responses[0]["plan_revision"]},
        path=CHAT_GOAL_CONFIGURATION_APPLY_PATH,
    )
    post_apply._goal_configuration_update(execute=True)
    assert post_apply.responses[0]["status_code"] == 200, post_apply.responses[0]
    assert post_apply.responses[0]["goal_configuration"]["blocker_digest"] == {"collapse_after_runs": 2}
