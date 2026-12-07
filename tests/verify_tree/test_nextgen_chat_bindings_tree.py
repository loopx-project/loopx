"""Next-generation VerifyTree contract suite for Chat Conversation Bindings (Wave 7).

Exercises caller-visible Chat Conversation Bindings contracts strictly across
the public `ChatConversationBindings`, `ChatProjectContexts`, `ChatSessionStore`,
`ChatRuntimeController`, and `ChatExternalConversations` API boundaries with
zero private helper imports and zero monkeypatching:

- VT-CHAT-BIND-01: Binding lifecycle (`configure` / `read` / `rebind` / `disconnect`),
  optimistic revision CAS fencing, and idempotent replay.
- VT-CHAT-BIND-02: Goal-scope & portfolio scope resolution (`all_registered` vs
  `selected`), changed scope rebinding, creation-receipt adoption, and multi-goal
  isolation.
- VT-CHAT-BIND-03: Channel/transport trust-tier, sender/group allowlist,
  external-ingress authorization boundaries, mid-observation race fencing, and
  non-owner refusal.
- VT-CHAT-BIND-04: Persistence across store/runtime restart, atomic write
  durability (`0o600`), legacy/lock-holder recovery, and corrupt/missing/revoked
  binding fail-closed behavior.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.capabilities.native_chat.project_context import ChatProjectContexts
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore


def _obs(
    transport_ref: str,
    *,
    provider_char: str = "c",
    operator_char: str = "d",
    verified: bool = True,
    bot_display_name: str = "Bot",
) -> dict[str, Any]:
    return {
        "transport_ref": transport_ref,
        "provider_ref": provider_char * 24,
        "operator_ref": operator_char * 24,
        "verified": verified,
        "bot_display_name": bot_display_name,
    }


def _write_registry(registry_path: Path, runtime_root: Path, goals: list[dict[str, Any]]) -> None:
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": "0.1",
                "runtime_root": str(runtime_root),
                "goals": goals,
            }
        ),
        encoding="utf-8",
    )


def test_vt_chat_bind_01_lifecycle_cas_fencing_and_idempotent_replay(tmp_path: Path) -> None:
    """VT-CHAT-BIND-01: Binding lifecycle, CAS revision fencing, rebind invalidation, and idempotent replay."""
    proj_a = tmp_path / "workspace-a"
    proj_b = tmp_path / "workspace-b"
    proj_a.mkdir()
    proj_b.mkdir()

    contexts = ChatProjectContexts([proj_a, proj_b], workspace_grant="workspace_read")
    store = ChatSessionStore(tmp_path / "runtime")
    observations = {
        "notes-app": _obs("notes-app", provider_char="a", operator_char="1"),
        "steward-app": _obs("steward-app", provider_char="b", operator_char="2"),
    }
    bindings = ChatConversationBindings(
        root=store.root,
        project_contexts=contexts,
        observe=lambda profile: dict(observations[profile]),
    )

    # 1. Fresh state reads empty without creating a file.
    initial = bindings.read()
    assert initial == {
        "schema_version": "loopx_chat_conversation_bindings_v0",
        "revision": 0,
        "bindings": [],
    }
    assert not bindings.path.exists()

    available = {Path(row["workspace_path"]).name: row["project_ref"] for row in contexts.available()}
    ref_a, ref_b = available["workspace-a"], available["workspace-b"]

    # 2. Configure initial project binding and verify 0o600 persistence + idempotent replay.
    first = bindings.configure(
        transport_ref="notes-app",
        project_ref=ref_a,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
    )
    assert first["enabled"] is True
    assert first["context_kind"] == "project"
    assert first["grant"] == "workspace_read"
    assert first["project_ref"] == ref_a
    assert bindings.path.stat().st_mode & 0o777 == 0o600

    state_after_first = bindings.read()
    assert state_after_first["revision"] == 1
    assert len(state_after_first["bindings"]) == 1
    bytes_after_first = bindings.path.read_bytes()

    replayed = bindings.configure(
        transport_ref="notes-app",
        project_ref=ref_a,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
    )
    assert replayed["binding_id"] == first["binding_id"]
    assert bindings.read()["revision"] == 1
    assert bindings.path.read_bytes() == bytes_after_first

    # 3. Pre-publication expected provider/operator CAS guards fail closed without mutation.
    with pytest.raises(ValueError, match="App changed"):
        bindings.configure(
            transport_ref="notes-app",
            project_ref=ref_b,
            executor_endpoint_id="codex",
            expected_provider_ref="f" * 24,
        )
    with pytest.raises(ValueError, match="owner changed"):
        bindings.configure(
            transport_ref="notes-app",
            project_ref=ref_b,
            executor_endpoint_id="codex",
            expected_operator_ref="f" * 24,
        )
    assert bindings.read()["revision"] == 1

    # 4. Rebind to another workspace allocates a new binding_id and revokes the old context.
    saved_first = bindings.resolve(
        binding_id=first["binding_id"],
        source_ref="e" * 24,
        sender_ref=observations["notes-app"]["operator_ref"],
        private_human_message=True,
    )["context"]
    rebound = bindings.configure(
        transport_ref="notes-app",
        project_ref=ref_b,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
    )
    assert rebound["binding_id"] != first["binding_id"]
    assert rebound["project_ref"] == ref_b
    assert bindings.read()["revision"] == 2
    with pytest.raises(ValueError, match="no longer authorized"):
        bindings.session_context(saved_first)

    # 5. Escalating grant on the same workspace also allocates a fresh binding_id.
    contexts.workspace_grant = "workspace_write"
    write_binding = bindings.configure(
        transport_ref="notes-app",
        project_ref=ref_b,
        executor_endpoint_id="codex",
        project_grant="workspace_write",
    )
    assert write_binding["binding_id"] != rebound["binding_id"]
    assert write_binding["grant"] == "workspace_write"
    assert bindings.read()["revision"] == 3

    # 6. Optimistic revision CAS fencing on disconnect + idempotent disconnect replay.
    with pytest.raises(ValueError, match="revision"):
        bindings.disconnect(write_binding["binding_id"], expected_revision=0)
    assert len(bindings.read()["bindings"]) == 1
    assert bindings.read()["revision"] == 3

    disconnected = bindings.disconnect(write_binding["binding_id"], expected_revision=3)
    assert disconnected["revision"] == 4
    assert disconnected["bindings"] == []

    # Idempotent replay on already-disconnected binding keeps revision unchanged.
    replay_disconnect = bindings.disconnect(write_binding["binding_id"], expected_revision=4)
    assert replay_disconnect["revision"] == 4
    assert replay_disconnect["bindings"] == []

    # 7. App steward selection enforces steward-only + CAS revision + idempotent clear.
    proj_only = bindings.configure(
        transport_ref="notes-app",
        project_ref=ref_a,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
    )
    with pytest.raises(ValueError, match="steward"):
        bindings.select_app_steward(proj_only["binding_id"], expected_revision=bindings.read()["revision"])

    steward_row = bindings.configure(
        transport_ref="steward-app",
        project_ref=ref_a,
        executor_endpoint_id="codex",
        context_kind="steward",
    )
    rev = bindings.read()["revision"]
    with pytest.raises(ValueError, match="revision"):
        bindings.select_app_steward(steward_row["binding_id"], expected_revision=rev - 1)
    selected_state = bindings.select_app_steward(steward_row["binding_id"], expected_revision=rev)
    assert selected_state["app_steward_binding_id"] == steward_row["binding_id"]
    assert selected_state["revision"] == rev + 1
    # Selecting same steward again is idempotent.
    assert bindings.select_app_steward(steward_row["binding_id"], expected_revision=rev + 1)["revision"] == rev + 1
    cleared = bindings.select_app_steward(None, expected_revision=rev + 1)
    assert cleared["app_steward_binding_id"] is None
    assert cleared["revision"] == rev + 2
    assert bindings.select_app_steward(None, expected_revision=rev + 2)["revision"] == rev + 2


def test_vt_chat_bind_02_goal_scope_portfolio_resolution_rebinding_and_isolation(tmp_path: Path) -> None:
    """VT-CHAT-BIND-02: Steward portfolio scope (`all_registered` vs `selected`), rebinding, and multi-goal isolation."""
    workspace = tmp_path / "portfolio-root"
    other_workspace = tmp_path / "other-root"
    workspace.mkdir()
    other_workspace.mkdir()

    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    _write_registry(
        registry_path,
        runtime_root,
        [
            {"id": "goal-alpha", "repo": str(workspace)},
            {"id": "goal-beta", "repo": str(other_workspace)},
        ],
    )

    contexts = ChatProjectContexts([workspace, other_workspace], workspace_grant="workspace_write")
    store = ChatSessionStore(runtime_root)
    controller = ChatRuntimeController(
        store=store,
        codex_bin="/nonexistent/codex",
        project_contexts=contexts,
        registry_path=registry_path,
    )
    observations = {
        "steward-primary": _obs("steward-primary", provider_char="a", operator_char="1"),
        "steward-peer": _obs("steward-peer", provider_char="b", operator_char="2"),
    }
    bindings = ChatConversationBindings(
        root=store.root,
        project_contexts=contexts,
        observe=lambda profile: dict(observations[profile]),
    )
    bindings.controller = controller
    contexts.conversation_bindings = bindings

    refs = {Path(row["workspace_path"]).name: row["project_ref"] for row in contexts.available()}
    primary_ref = refs["portfolio-root"]
    other_ref = refs["other-root"]

    # 1. Reject invalid scope/grant combinations.
    with pytest.raises(ValueError, match="Goal scope"):
        bindings.configure(
            transport_ref="steward-primary",
            project_ref=primary_ref,
            executor_endpoint_id="codex",
            context_kind="project",
            goal_scope="all_registered",
        )
    with pytest.raises(ValueError, match="workspace write"):
        bindings.configure(
            transport_ref="steward-primary",
            project_ref=primary_ref,
            executor_endpoint_id="codex",
            context_kind="steward",
            project_grant="workspace_write",
        )

    # 2. Configure `all_registered` steward and verify dynamic portfolio resolution.
    primary = bindings.configure(
        transport_ref="steward-primary",
        project_ref=primary_ref,
        executor_endpoint_id="codex",
        context_kind="steward",
        goal_scope="all_registered",
    )
    assert primary["grant"] == "portfolio_read"
    assert primary["goal_scope"] == "all_registered"

    source_primary = {
        "source_ref": "a" * 24,
        "sender_ref": observations["steward-primary"]["operator_ref"],
        "private_human_message": True,
    }
    resolved_all = bindings.resolve(binding_id=primary["binding_id"], **source_primary)
    assert resolved_all["owner_manager_audience"] is True
    assert resolved_all["channel_id"] == f"manager.external.native.{primary['binding_id']}.{'a' * 24}"
    assert resolved_all["context"]["kind"] == "bound_steward"
    assert resolved_all["context"]["grant"] == "portfolio_read"
    assert sorted(resolved_all["context"]["goal_ids"]) == ["goal-alpha", "goal-beta"]

    session_stub = {
        "goal_id": "loopx-manager",
        "channel_id": resolved_all["channel_id"],
        "steward_context": resolved_all["context"],
    }
    assert sorted(bindings.steward_scope(session_stub) or []) == ["goal-alpha", "goal-beta"]

    # Adding a third registered goal is reflected immediately under `all_registered`.
    _write_registry(
        registry_path,
        runtime_root,
        [
            {"id": "goal-alpha", "repo": str(workspace)},
            {"id": "goal-beta", "repo": str(other_workspace)},
            {"id": "goal-gamma", "repo": str(workspace)},
        ],
    )
    assert sorted(bindings.steward_scope(session_stub) or []) == ["goal-alpha", "goal-beta", "goal-gamma"]

    # 3. Rebind `goal_scope` from `all_registered` -> `selected` keeps binding_id and narrows scope.
    rev_before = bindings.read()["revision"]
    rebound_selected = bindings.configure(
        transport_ref="steward-primary",
        project_ref=primary_ref,
        executor_endpoint_id="codex",
        context_kind="steward",
        goal_scope="selected",
    )
    assert rebound_selected["binding_id"] == primary["binding_id"]
    assert rebound_selected["goal_scope"] == "selected"
    assert bindings.read()["revision"] == rev_before + 1

    resolved_selected = bindings.resolve(binding_id=primary["binding_id"], **source_primary)
    assert resolved_selected["context"]["goal_ids"] == []
    selected_session = {
        "goal_id": "loopx-manager",
        "channel_id": resolved_selected["channel_id"],
        "steward_context": resolved_selected["context"],
    }
    assert bindings.steward_scope(selected_session) == []

    # 4. Adopt a single created goal via verified receipt without leaking peer goals.
    valid_proposal = {
        "proposal_id": "prop-create-alpha",
        "action_kind": "goal.create",
        "status": "applied",
        "context": {
            "binding_id": primary["binding_id"],
            "source_ref": source_primary["source_ref"],
            "provider_ref": primary["provider_ref"],
            "operator_ref": primary["operator_ref"],
        },
        "receipt": {
            "outcome": "goal_created",
            "projection_verified": True,
            "resource_ids": {"goal_id": "goal-alpha"},
        },
    }
    valid_goal = {
        "id": "goal-alpha",
        "repo": str(workspace),
        "creation_operation_id": "prop-create-alpha",
    }
    bindings.adopt_created_goal(
        binding_id=primary["binding_id"],
        source=source_primary,
        proposal=valid_proposal,
        goal=valid_goal,
    )
    assert bindings.steward_scope(selected_session) == ["goal-alpha"]
    rev_after_adopt = bindings.read()["revision"]
    # Replaying exact adoption is idempotent.
    bindings.adopt_created_goal(
        binding_id=primary["binding_id"],
        source=source_primary,
        proposal=valid_proposal,
        goal=valid_goal,
    )
    assert bindings.read()["revision"] == rev_after_adopt

    # Forged receipt pointing to another workspace or another audience must fail closed.
    with pytest.raises(ValueError, match="receipt"):
        bindings.adopt_created_goal(
            binding_id=primary["binding_id"],
            source=source_primary,
            proposal={
                **valid_proposal,
                "receipt": {
                    "outcome": "goal_created",
                    "projection_verified": True,
                    "resource_ids": {"goal_id": "goal-beta"},
                },
            },
            goal={
                "id": "goal-beta",
                "repo": str(other_workspace),
                "creation_operation_id": "prop-create-alpha",
            },
        )
    assert bindings.steward_scope(selected_session) == ["goal-alpha"]

    # 5. Peer steward and topic-scoped channel remain strictly isolated.
    peer = bindings.configure(
        transport_ref="steward-peer",
        project_ref=other_ref,
        executor_endpoint_id="codex",
        context_kind="steward",
        goal_scope="selected",
    )
    peer_resolved = bindings.resolve(
        binding_id=peer["binding_id"],
        source_ref="b" * 24,
        sender_ref=observations["steward-peer"]["operator_ref"],
        private_human_message=True,
    )
    assert peer_resolved["context"]["goal_ids"] == []
    assert peer_resolved["channel_id"] != resolved_selected["channel_id"]

    topic_resolved = bindings.resolve(
        binding_id=primary["binding_id"],
        source_ref="a" * 24,
        topic_ref="f" * 24,
        sender_ref=observations["steward-primary"]["operator_ref"],
        private_human_message=True,
    )
    assert topic_resolved["channel_id"] == (
        f"manager.external.native.{primary['binding_id']}.{'a' * 24}.topic.{'f' * 24}"
    )

    # Mismatched channel_id or non-manager goal_id fails closed on steward_scope().
    with pytest.raises(ValueError, match="audience changed"):
        bindings.steward_scope({**selected_session, "channel_id": peer_resolved["channel_id"]})
    with pytest.raises(ValueError, match="audience changed"):
        bindings.steward_scope({**selected_session, "goal_id": "goal-alpha"})


def test_vt_chat_bind_03_trust_tier_sender_allowlist_ingress_and_non_owner_refusal(tmp_path: Path) -> None:
    """VT-CHAT-BIND-03: Trust-tier, sender/group allowlists, external-ingress fences, and mid-observation race guards."""
    workspace = tmp_path / "project"
    workspace.mkdir()

    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    _write_registry(registry_path, runtime_root, [])

    contexts = ChatProjectContexts([workspace], workspace_grant="workspace_write")
    store = ChatSessionStore(runtime_root)
    controller = ChatRuntimeController(
        store=store,
        codex_bin="/nonexistent/codex",
        project_contexts=contexts,
        registry_path=registry_path,
    )

    observations = {
        "owner-app": _obs("owner-app", provider_char="a", operator_char="1", bot_display_name="OwnerBot"),
        "group-app": _obs("group-app", provider_char="b", operator_char="2", bot_display_name="GroupBot"),
        "steward-app": _obs("steward-app", provider_char="c", operator_char="3", bot_display_name="StewardBot"),
    }
    observe_calls: list[str] = []
    race_action: dict[str, Any] = {"fn": None}

    def observe(profile: str) -> dict[str, Any]:
        observe_calls.append(profile)
        result = dict(observations[profile])
        hook = race_action.pop("fn", None)
        if hook is not None:
            hook()
        return result

    bindings = ChatConversationBindings(root=store.root, project_contexts=contexts, observe=observe)
    bindings.controller = controller
    contexts.conversation_bindings = bindings
    project_ref = contexts.available()[0]["project_ref"]

    # 1. Private owner binding: opt-in observation freshness, non-owner refusal, and origin checks.
    owner_binding = bindings.configure(
        transport_ref="owner-app",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        project_grant="workspace_write",
    )
    owner_source = {
        "binding_id": owner_binding["binding_id"],
        "source_ref": "a" * 24,
        "sender_ref": observations["owner-app"]["operator_ref"],
        "private_human_message": True,
    }
    observe_calls.clear()
    plain = bindings.resolve(**owner_source)
    assert "observation" not in plain and "observation" not in plain["context"]
    assert observe_calls == ["owner-app"]

    with_obs = bindings.resolve(**owner_source, include_observation=True)
    assert with_obs["context"] == plain["context"]
    assert with_obs["observation"]["bot_display_name"] == "OwnerBot"
    observations["owner-app"]["bot_display_name"] = "RenamedBot"
    fresh_obs = bindings.resolve(**owner_source, include_observation=True)
    assert fresh_obs["observation"]["bot_display_name"] == "RenamedBot"
    assert with_obs["observation"]["bot_display_name"] == "OwnerBot"

    # Non-owner sender and group-message spoof are refused.
    with pytest.raises(ValueError, match="outside the binding grant"):
        bindings.resolve(**{**owner_source, "sender_ref": "9" * 24})
    with pytest.raises(ValueError, match="outside the binding grant"):
        bindings.resolve(**{**owner_source, "private_human_message": False, "group_human_message": True})

    # Local `web` origin requires an existing private session_context + private_human_message=False.
    with pytest.raises(ValueError, match="local input requires"):
        bindings.resolve(**{**owner_source, "origin": "web"})
    with pytest.raises(ValueError, match="local input requires"):
        bindings.resolve(**{**owner_source, "origin": "web", "session_context": plain["context"]})
    web_ok = bindings.resolve(
        **{
            **owner_source,
            "origin": "web",
            "private_human_message": False,
            "session_context": plain["context"],
        }
    )
    assert web_ok["context"] == plain["context"]
    with pytest.raises(ValueError, match="unsupported bound input origin"):
        bindings.resolve(**{**owner_source, "origin": "cli"})

    # Provider verification failure or drifted provider/operator identity fails closed.
    observations["owner-app"]["verified"] = False
    with pytest.raises(ValueError, match="independently verified"):
        bindings.resolve(**owner_source)
    observations["owner-app"]["verified"] = True
    observations["owner-app"]["provider_ref"] = "e" * 24
    with pytest.raises(ValueError, match="independently verified"):
        bindings.session_context(plain["context"])
    observations["owner-app"]["provider_ref"] = "a" * 24

    # Downgrading workspace grant from workspace_write -> workspace_read fails closed on existing write binding.
    contexts.workspace_grant = "workspace_read"
    with pytest.raises(ValueError, match="workspace write grant is no longer available"):
        bindings.resolve(**owner_source)
    contexts.workspace_grant = "workspace_write"

    # 2. Steward trust-tier (`manager_runtime_owner`): host_default vs workspace_only vs project binding.
    steward_binding = bindings.configure(
        transport_ref="steward-app",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        context_kind="steward",
    )
    steward_resolved = bindings.resolve(
        binding_id=steward_binding["binding_id"],
        source_ref="c" * 24,
        sender_ref=observations["steward-app"]["operator_ref"],
        private_human_message=True,
    )
    assert bindings.manager_runtime_owner(steward_resolved["context"], steward_resolved["channel_id"]) is True
    assert bindings.manager_runtime_owner(plain["context"], plain["channel_id"]) is False
    with pytest.raises(ValueError, match="audience changed"):
        bindings.manager_runtime_owner(steward_resolved["context"], plain["channel_id"])

    ws_only_contexts = ChatProjectContexts([workspace], workspace_grant="workspace_read", filesystem_scope="workspace_only")
    ws_only_bindings = ChatConversationBindings(
        root=store.root,
        project_contexts=ws_only_contexts,
        observe=lambda profile: dict(observations[profile]),
    )
    ws_only_bindings.controller = controller
    ws_only_resolved = ws_only_bindings.resolve(
        binding_id=steward_binding["binding_id"],
        source_ref="c" * 24,
        sender_ref=observations["steward-app"]["operator_ref"],
        private_human_message=True,
    )
    assert ws_only_resolved["owner_manager_audience"] is False
    assert ws_only_bindings.manager_runtime_owner(ws_only_resolved["context"], ws_only_resolved["channel_id"]) is False

    # 3. Group audience binding: allowlist enforcement, workspace_only confinement, and non-owner participant access.
    allowed_group = "1" * 24
    denied_group = "2" * 24
    with pytest.raises(ValueError, match="selected groups"):
        bindings.configure(
            transport_ref="group-app",
            project_ref=project_ref,
            executor_endpoint_id="codex",
            audience="group",
            group_refs=[allowed_group],
            available_group_refs=[denied_group],
        )
    with pytest.raises(ValueError, match="native project executor"):
        bindings.configure(
            transport_ref="group-app",
            project_ref=project_ref,
            executor_endpoint_id="codex",
            context_kind="steward",
            audience="group",
            group_refs=[allowed_group],
            available_group_refs=[allowed_group],
        )

    group_binding = bindings.configure(
        transport_ref="group-app",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
        audience="group",
        group_refs=[allowed_group],
        available_group_refs=[allowed_group],
    )
    topic_ref = "3" * 24
    group_ok = bindings.resolve(
        binding_id=group_binding["binding_id"],
        source_ref=topic_ref,
        sender_ref="7" * 24,  # Distinct group member (not operator_ref)
        private_human_message=False,
        group_ref=allowed_group,
        topic_ref=topic_ref,
        group_human_message=True,
    )
    assert group_ok["context"]["audience"] == "bound_group"
    assert group_ok["context"]["filesystem_scope"] == "workspace_only"
    assert group_ok["owner_manager_audience"] is False

    # Group allowlist, topic match, private-message spoof, local web origin, and local_sessions all fail closed.
    with pytest.raises(ValueError, match="outside the binding grant"):
        bindings.resolve(
            binding_id=group_binding["binding_id"],
            source_ref=topic_ref,
            sender_ref="7" * 24,
            private_human_message=False,
            group_ref=denied_group,
            topic_ref=topic_ref,
            group_human_message=True,
        )
    with pytest.raises(ValueError, match="outside the binding grant"):
        bindings.resolve(
            binding_id=group_binding["binding_id"],
            source_ref=topic_ref,
            sender_ref="7" * 24,
            private_human_message=False,
            group_ref=allowed_group,
            topic_ref="4" * 24,
            group_human_message=True,
        )
    with pytest.raises(ValueError, match="local input requires"):
        bindings.resolve(
            binding_id=group_binding["binding_id"],
            source_ref=topic_ref,
            sender_ref=observations["group-app"]["operator_ref"],
            private_human_message=False,
            group_ref=allowed_group,
            topic_ref=topic_ref,
            group_human_message=True,
            origin="web",
            session_context=group_ok["context"],
        )
    with pytest.raises(ValueError, match="private binding"):
        bindings.local_sessions(group_binding["binding_id"])

    # 4. External ingress authorization & idempotency via ChatExternalConversations.
    core = ChatExternalConversations(controller)
    ext_args = {
        "binding_id": owner_binding["binding_id"],
        "source": {
            "source_ref": "a" * 24,
            "sender_ref": observations["owner-app"]["operator_ref"],
            "private_human_message": True,
        },
        "request_ref": "d" * 24,
        "message": "/help",
        "command": "help",
        "origin": "external",
    }
    admitted = core.admit(**ext_args)
    assert core.admit(**ext_args) == admitted
    with pytest.raises(ValueError, match="identity"):
        core.admit(**{**ext_args, "origin": "lark"})
    with pytest.raises(ValueError, match="origin"):
        core.admit(**{**ext_args, "request_ref": "e" * 24, "origin": "web"})
    with pytest.raises(ValueError, match="audience"):
        core.admit(
            **{
                **ext_args,
                "request_ref": "e" * 24,
                "source": {**ext_args["source"], "sender_ref": "9" * 24},
            }
        )
    assert store.list_sessions() == []

    # 5. Mid-observation binding revocation (owner) and replacement (group) fail closed.
    race_action["fn"] = lambda: bindings.disconnect(
        owner_binding["binding_id"], expected_revision=bindings.read()["revision"]
    )
    with pytest.raises(ValueError, match="changed during identity verification"):
        bindings.resolve(**owner_source)

    def replace_group_mid_observe() -> None:
        observations["group-app"]["provider_ref"] = "9" * 24
        bindings.configure(
            transport_ref="group-app",
            project_ref=project_ref,
            executor_endpoint_id="codex",
            project_grant="workspace_read",
            audience="group",
            group_refs=[allowed_group],
            available_group_refs=[allowed_group],
        )

    race_action["fn"] = replace_group_mid_observe
    with pytest.raises(ValueError, match="changed during identity verification"):
        bindings.resolve(
            binding_id=group_binding["binding_id"],
            source_ref=topic_ref,
            sender_ref="7" * 24,
            private_human_message=False,
            group_ref=allowed_group,
            topic_ref=topic_ref,
            group_human_message=True,
        )


def test_vt_chat_bind_04_restart_persistence_atomic_durability_and_fail_closed_recovery(tmp_path: Path) -> None:
    """VT-CHAT-BIND-04: Cold restart persistence, atomic durability, legacy/lock hygiene, and corrupt/revoked recovery."""
    proj_dir = tmp_path / "durable-workspace"
    proj_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    registry_path = tmp_path / "registry.json"
    _write_registry(registry_path, runtime_root, [{"id": "goal-1", "repo": str(proj_dir)}])

    observations = {
        "proj-app": _obs("proj-app", provider_char="a", operator_char="1"),
        "steward-primary": _obs("steward-primary", provider_char="b", operator_char="2"),
        "steward-peer": _obs("steward-peer", provider_char="c", operator_char="3"),
    }

    def open_stack() -> tuple[ChatProjectContexts, ChatSessionStore, ChatRuntimeController, ChatConversationBindings]:
        contexts = ChatProjectContexts([proj_dir], workspace_grant="workspace_read")
        store = ChatSessionStore(runtime_root)
        controller = ChatRuntimeController(
            store=store,
            codex_bin="/nonexistent/codex",
            project_contexts=contexts,
            registry_path=registry_path,
        )
        bindings = ChatConversationBindings(
            root=store.root,
            project_contexts=contexts,
            observe=lambda profile: dict(observations[profile]),
        )
        bindings.controller = controller
        contexts.conversation_bindings = bindings
        return contexts, store, controller, bindings

    contexts, store, controller, bindings = open_stack()
    project_ref = contexts.available()[0]["project_ref"]

    proj_binding = bindings.configure(
        transport_ref="proj-app",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        project_grant="workspace_read",
    )
    steward_binding = bindings.configure(
        transport_ref="steward-primary",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        context_kind="steward",
    )
    peer_steward = bindings.configure(
        transport_ref="steward-peer",
        project_ref=project_ref,
        executor_endpoint_id="codex",
        context_kind="steward",
    )
    bindings.select_app_steward(steward_binding["binding_id"], expected_revision=bindings.read()["revision"])

    saved_proj_ctx = bindings.resolve(
        binding_id=proj_binding["binding_id"],
        source_ref="a" * 24,
        sender_ref=observations["proj-app"]["operator_ref"],
        private_human_message=True,
    )["context"]
    saved_state = bindings.read()
    saved_bytes = bindings.path.read_bytes()

    # Atomic write hygiene: file permissions 0o600 and no stray temp files in store root.
    assert bindings.path.stat().st_mode & 0o777 == 0o600
    assert not list(store.root.glob("conversation-bindings.json.*.tmp"))

    # 1. Cold restart recovers exact state and accepts JSON-key-reordered saved context.
    _ctx2, _store2, _ctrl2, restarted = open_stack()
    assert restarted.read() == saved_state
    reordered_ctx = dict(reversed(list(saved_proj_ctx.items())))
    assert restarted.session_context(reordered_ctx)["binding"]["binding_id"] == proj_binding["binding_id"]

    # 2. Corrupt JSON and schema/type mutations fail closed without overwriting or falling back.
    corrupt_bytes = b"{corrupt-json"
    restarted.path.write_bytes(corrupt_bytes)
    with pytest.raises(ValueError):
        restarted.app_steward_target()
    with pytest.raises((ValueError, KeyError)):
        restarted.configure(
            transport_ref="proj-app",
            project_ref=project_ref,
            executor_endpoint_id="codex",
            project_grant="workspace_read",
        )
    with pytest.raises((ValueError, KeyError)):
        restarted.resolve(
            binding_id=proj_binding["binding_id"],
            source_ref="a" * 24,
            sender_ref=observations["proj-app"]["operator_ref"],
            private_human_message=True,
        )
    assert restarted.path.read_bytes() == corrupt_bytes

    unselected_valid = {**saved_state, "app_steward_binding_id": None}
    for mutation in (
        {"schema_version": "unrecognized"},
        {"revision": True},
        {"bindings": None},
        {"app_steward_binding_id": "invalid-short"},
        {"bindings": [proj_binding, {**steward_binding, "transport_ref": "proj-app"}]},
    ):
        restarted.path.write_text(json.dumps({**unselected_valid, **mutation}), encoding="utf-8")
        with pytest.raises(ValueError):
            restarted.app_steward_target()

    # Restore exact valid state and verify readback.
    restarted.path.write_bytes(saved_bytes)
    assert restarted.read() == saved_state

    # 3. Legacy external request without `origin` + lock-holder metadata hygiene.
    core = ChatExternalConversations(_ctrl2)
    req_args = {
        "binding_id": proj_binding["binding_id"],
        "source": {
            "source_ref": "a" * 24,
            "sender_ref": observations["proj-app"]["operator_ref"],
            "private_human_message": True,
        },
        "request_ref": "e" * 24,
        "message": "/help",
        "command": "help",
    }
    legacy_row = core.admit(**req_args)
    legacy_path = core.root / f"{req_args['request_ref']}.json"
    legacy_payload = dict(legacy_row)
    legacy_payload.pop("origin", None)
    legacy_path.write_text(json.dumps(legacy_payload), encoding="utf-8")
    assert core.admit(**req_args) == legacy_payload
    with pytest.raises(ValueError, match="identity"):
        core.admit(**req_args, origin="external")

    # Lock-holder metadata files left on disk are ignored when listing pending requests.
    (core.root / f"{req_args['request_ref']}.json.lock.holder.json").write_text(
        json.dumps({"schema_version": "file_lock_holder_v0", "pid": 1}),
        encoding="utf-8",
    )
    second_row = core.admit(**{**req_args, "request_ref": "f" * 24})
    assert second_row["status"] == legacy_row["status"]
    assert [row["request_ref"] for row in core.pending()] == ["e" * 24, "f" * 24]

    # 4. Revoked binding persists across cold restart and never silently falls back to a peer steward.
    restarted.disconnect(steward_binding["binding_id"], expected_revision=restarted.read()["revision"])
    restarted.disconnect(proj_binding["binding_id"], expected_revision=restarted.read()["revision"])

    _ctx3, _store3, _ctrl3, post_revoke = open_stack()
    remaining_ids = [row["binding_id"] for row in post_revoke.read()["bindings"]]
    assert remaining_ids == [peer_steward["binding_id"]]
    # Retained `app_steward_binding_id` still references the revoked steward -> fails closed instead of switching to peer.
    assert post_revoke.read()["app_steward_binding_id"] == steward_binding["binding_id"]
    with pytest.raises(ValueError, match="no longer authorized"):
        post_revoke.app_steward_target()
    with pytest.raises(ValueError, match="no longer authorized"):
        post_revoke.session_context(saved_proj_ctx)
    with pytest.raises(ValueError, match="no longer authorized"):
        post_revoke.local_sessions(proj_binding["binding_id"])

    # 5. Missing workspace root fails closed on remaining active binding.
    proj_dir.rmdir()
    with pytest.raises(ValueError, match="workspace grant"):
        post_revoke.resolve(
            binding_id=peer_steward["binding_id"],
            source_ref="c" * 24,
            sender_ref=observations["steward-peer"]["operator_ref"],
            private_human_message=True,
        )
